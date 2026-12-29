"""一念逍遥「天机密令」自动化兑换：ADB 截图识别 + 点击，中文密令经系统剪贴板粘贴。

流程：打开一念逍遥 → 未登录时选「雷霆账密登录」输入账号密码并勾选隐私政策 → 登录 →
点击「踏入仙途」进入游戏 → 点击左上角头像 → 点击「天机密令」→ 依次输入选中的密令并确认
→ 结束后关闭游戏，模拟器若是本次自动化启动的则一并关闭。每个密令确认后只会闪现一条
结果横幅（有奖励为「兑换成功，成功获得…」，已兑换过/无效为「密令绑定失败：…」），
因此用连续截屏捕捉横幅文字写入日志；无论是否有奖励，处理过的密令都视为已处理。
所有操作通过 ADB 完成（screencap 截图 + RapidOCR 识别文字、input tap 点击、
KEYCODE_PASTE 粘贴剪贴板），不注入进程、不读写游戏内存。
"""
from __future__ import annotations

import difflib
import io
import re
from typing import Callable

import numpy as np
from PIL import Image

from . import adb as adb_ops
from .ocr import run_ocr
from .ui import AutomationStopped, DeviceError, DeviceUI, RunControl, _run_command

PACKAGE = adb_ops.APP_PACKAGES["一念逍遥"]
PLATFORM_NAME = "一念逍遥"

# 界面坐标以 1600×2560（MuMu 实例）为基准；没有文字可定位的元素按屏幕比例换算
BASE_W, BASE_H = 1600, 2560
AVATAR_POINT = (180, 100)                # 主界面左上角玩家头像（样式各异、位置固定）
CODE_MENU_BUTTON = (777, 1979)           # 头像菜单里的「天机密令」入口
AGREEMENT_BOX = (453, 1449, 503, 1499)   # 账密登录界面的隐私政策勾选框
AGREEMENT_POINT = (478, 1474)
ACCOUNT_FIELD = (800, 1232)
PASSWORD_FIELD = (800, 1367)
CODE_INPUT_FIELD = (797, 1516)
CONFIRM_BUTTON = (779, 1711)
ENTER_GAME_BUTTON = (795, 2125)
LOGIN_BUTTON = (800, 1583)
INPUT_REGION = (360, 1400, 1240, 1620)   # 天机密令输入框所在区域（局部 OCR 用）

_KEYCODE_PASTE = 279
_ASCII_INPUT_RE = re.compile(r"[A-Za-z0-9._@+\-]+")
# 兑换结果只在头像菜单上短暂闪现（不足 1 秒）一条横幅，需设备端连续截屏捕捉
_CAPTURE_FRAMES = 4
_BANNER_REGION = (100, 1150, 1500, 1410)
_REWARD_HINTS = ("兑换成功", "成功获得", "获得")
_FAIL_HINTS = ("密令绑定失败", "已经兑换过", "兑换码无效", "无效的密令", "已过期")


class StepError(RuntimeError):
    """自动化某一步失败（附带可读原因）。"""


def _pt(ui: DeviceUI, x: int, y: int) -> tuple[int, int]:
    return int(round(x * ui.width / BASE_W)), int(round(y * ui.height / BASE_H))


def _region(ui: DeviceUI, box: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    sx, sy = ui.width / BASE_W, ui.height / BASE_H
    x1, y1, x2, y2 = box
    return int(x1 * sx), int(y1 * sy), int(x2 * sx), int(y2 * sy)


# ---------------- 文本输入（ASCII 用 input text，中文用系统剪贴板粘贴） ----------------
def _clipboard_get() -> str | None:
    try:
        import win32clipboard
        win32clipboard.OpenClipboard()
        try:
            if win32clipboard.IsClipboardFormatAvailable(win32clipboard.CF_UNICODETEXT):
                return str(win32clipboard.GetClipboardData(win32clipboard.CF_UNICODETEXT))
        finally:
            win32clipboard.CloseClipboard()
    except Exception:  # noqa: BLE001 - 剪贴板读写失败不影响运行
        pass
    return None


def _clipboard_set(text: str) -> bool:
    try:
        import win32clipboard
        win32clipboard.OpenClipboard()
        try:
            win32clipboard.EmptyClipboard()
            win32clipboard.SetClipboardText(text, win32clipboard.CF_UNICODETEXT)
        finally:
            win32clipboard.CloseClipboard()
        return True
    except Exception:  # noqa: BLE001
        return False


def _paste_text(ui: DeviceUI, text: str, wait: float = 0.8) -> None:
    if not _clipboard_set(text):
        raise StepError("无法写入系统剪贴板，无法粘贴密令")
    ui.sleep(0.4)
    ui.shell("input", "keyevent", str(_KEYCODE_PASTE))
    ui.sleep(wait)


def _clear_field(ui: DeviceUI, count: int = 24) -> None:
    """清空当前聚焦的输入框：光标移到末尾后连按删除键（合并为一次 shell 调用）。"""
    ui.shell("input", "keyevent", "123", *(["67"] * count))  # MOVE_END + DEL×count


def _clear_and_type(ui: DeviceUI, text: str) -> None:
    """清空当前聚焦的输入框并输入文本（ASCII 直接 input text，其余走剪贴板粘贴）。"""
    _clear_field(ui, 40)
    if _ASCII_INPUT_RE.fullmatch(text):
        ui.shell("input", "text", text)
    else:
        _paste_text(ui, text)
    ui.sleep(0.5)


# ---------------- 截图 OCR 与文字定位 ----------------
def _norm(text: str) -> str:
    return re.sub(r"[\s·・.,，。:：!！?？()（）\[\]【】《》\-—_]", "", text or "")


def _ocr_items(
    ui: DeviceUI, img: Image.Image | None = None, region: tuple[int, int, int, int] | None = None
) -> list[tuple[str, tuple[int, int]]]:
    """截图并 OCR，返回 [(文字, 屏幕中心点)]；region 可只识别屏幕局部。"""
    ui.checkpoint()
    if img is None:
        img = ui.screenshot()
    if img is None:
        return []
    offset = (0, 0)
    if region is not None:
        x1, y1, x2, y2 = region
        img = img.crop((x1, y1, x2, y2))
        offset = (x1, y1)
    try:
        result = run_ocr(np.asarray(img)[:, :, ::-1])
    except Exception:  # noqa: BLE001 - OCR 不可用时视为没识别到文字
        return []
    ui.checkpoint()
    items: list[tuple[str, tuple[int, int]]] = []
    for box, text, _score in result or []:
        xs = [float(p[0]) for p in box]
        ys = [float(p[1]) for p in box]
        cx = int((min(xs) + max(xs)) / 2) + offset[0]
        cy = int((min(ys) + max(ys)) / 2) + offset[1]
        items.append((str(text).strip(), (cx, cy)))
    return items


def _find(items, target: str) -> tuple[int, int] | None:
    """按文字定位屏幕坐标：精确匹配优先，其次包含匹配与相似匹配（容忍 OCR 个别字误差）。"""
    t = _norm(target)
    if not t:
        return None
    best: tuple[int, int] | None = None
    best_ratio = 0.0
    for text, pt in items:
        cand = _norm(text)
        if not cand:
            continue
        if cand == t:
            return pt
        if t in cand or (len(cand) >= 2 and cand in t):
            if 0.9 > best_ratio:
                best_ratio, best = 0.9, pt
            continue
        if len(cand) >= 3 and len(t) >= 3:
            ratio = difflib.SequenceMatcher(None, cand, t).ratio()
            if ratio >= 0.66 and ratio > best_ratio:
                best_ratio, best = ratio, pt
    return best


def _wait_screen(ui: DeviceUI, predicate, timeout: float = 15.0, interval: float = 0.5):
    """轮询截图 OCR 直到 predicate(items) 为真，超时返回 None。

    截屏字节与上一轮完全一致时画面未变，复用上一轮 OCR 结果，不再重复识别。
    """
    deadline = ui.now() + timeout
    last_key = None
    last_items: list = []
    while True:
        ui.checkpoint()
        img = ui.screenshot()
        key = ui._last_frame_bytes
        if img is None:
            items: list = []
        elif key is not None and key == last_key:
            items = last_items
        else:
            items = _ocr_items(ui, img=img)
            last_key, last_items = key, items
        if predicate(items):
            return items
        if ui.now() >= deadline:
            return None
        ui.sleep(interval)


# ---------------- 界面状态判定 ----------------
def _is_main(items) -> bool:
    """游戏主界面（活动入口 + 社区/玩法入口；不同账号的主界面入口略有差异）。"""
    if _is_avatar_menu(items) or _is_code_dialog(items):
        return False
    if _find(items, "小世界") is not None:
        return True
    return _find(items, "活动") is not None and any(
        _find(items, t) is not None
        for t in ("社区", "社区楼", "万妖宝境", "万界天渊", "周活动", "福缘", "福缘榜")
    )


def _is_login_popup(items) -> bool:
    """未登录时的手机号/账密选择弹窗。"""
    return any(_find(items, t) is not None for t in ("雷霆账密登录", "短信登录", "请输入手机号或雷霆账号"))


def _is_account_login(items) -> bool:
    """雷霆账号密码登录界面。"""
    return any(_find(items, t) is not None for t in ("请输入雷霆账号", "请输入登录密码", "雷霆账号登录"))


def _is_server_select(items) -> bool:
    """已登录的选服界面（踏入仙途）。"""
    return _find(items, "踏入仙途") is not None


def _is_avatar_menu(items) -> bool:
    """左上角头像展开的菜单（含「天机密令」按钮）。"""
    return _find(items, "天机密令") is not None and (
        _find(items, "客服中心") is not None
        or _find(items, "音画") is not None
        or _find(items, "账号中心") is not None
    )


def _is_code_dialog(items) -> bool:
    """天机密令输入弹窗（含输入框「请输入密令」与「确认」）。"""
    return _find(items, "请输入密令") is not None or (
        _find(items, "确认") is not None and _find(items, "前往社区") is not None
    )


# ---------------- 登录 ----------------
def _agreement_checked(ui: DeviceUI) -> bool | None:
    """隐私政策勾选框是否已勾选（黑底白勾为已勾选；无法判断时返回 None）。"""
    img = ui.screenshot()
    if img is None:
        return None
    sx, sy = ui.width / BASE_W, ui.height / BASE_H
    x1, y1, x2, y2 = AGREEMENT_BOX
    region = np.asarray(img.crop((int(x1 * sx), int(y1 * sy), int(x2 * sx), int(y2 * sy))), dtype=int)
    if region.size == 0:
        return None
    dark = float((region.sum(axis=2) < 260).mean())
    return dark > 0.25


def _do_login(ui: DeviceUI, account: str, password: str, note) -> None:
    """未登录时的雷霆账密登录：填账号密码、勾选协议、提交。直到出现选服界面或主界面。"""
    if not account or not password:
        raise StepError("尚未配置雷霆账号或密码：请先在全局设置 → 用户配置中填写")
    items = _ocr_items(ui)
    if _is_login_popup(items) or not _is_account_login(items):
        btn = _find(items, "雷霆账密登录")
        if btn is not None:
            note("未登录：点击「雷霆账密登录」")
            ui.tap(btn[0], btn[1], wait=1.5)
            items = _wait_screen(ui, _is_account_login, timeout=15.0) or []
        if not _is_account_login(items):
            items = _wait_screen(ui, _is_account_login, timeout=5.0) or items
        if not _is_account_login(items):
            raise StepError("未出现雷霆账号登录界面")

    account_pt = _find(items, "请输入雷霆账号") or _pt(ui, *ACCOUNT_FIELD)
    ui.tap(account_pt[0], account_pt[1], wait=0.8)
    _clear_and_type(ui, account)
    password_pt = _find(items, "请输入登录密码") or _pt(ui, *PASSWORD_FIELD)
    ui.tap(password_pt[0], password_pt[1], wait=0.8)
    _clear_and_type(ui, password)

    checked = _agreement_checked(ui)
    if checked is False:
        note("勾选同意隐私政策")
        pt = _pt(ui, *AGREEMENT_POINT)
        ui.tap(pt[0], pt[1], wait=0.8)
        checked = _agreement_checked(ui)
    if checked is False:
        raise StepError("未能勾选同意隐私政策")

    note("输入账号密码，点击「雷霆账号登录」")
    items = _ocr_items(ui)
    login_pt = _find(items, "雷霆账号登录") or _pt(ui, *LOGIN_BUTTON)
    ui.tap(login_pt[0], login_pt[1], wait=1.5)

    deadline = ui.now() + 30.0
    last_key = None
    last_items: list = []
    while ui.now() < deadline:
        ui.checkpoint()
        img = ui.screenshot()
        key = ui._last_frame_bytes
        if img is None:
            items: list = []
        elif key is not None and key == last_key:
            items = last_items
        else:
            items = _ocr_items(ui, img=img)
            last_key, last_items = key, items
        if _is_server_select(items) or _is_main(items):
            note("雷霆账号登录成功")
            return
        for wrong in ("账号或密码错误", "密码错误", "账号不存在", "账号已冻结"):
            if _find(items, wrong) is not None:
                raise StepError(f"雷霆账号登录失败：{wrong}，请检查全局设置 → 用户配置")
        ui.sleep(0.5)
    raise StepError("雷霆账号登录超时")


def _in_game_items(items) -> bool:
    """主界面，或已在游戏内的头像菜单 / 天机密令弹窗（无需再登录选服）。"""
    return _is_main(items) or _is_avatar_menu(items) or _is_code_dialog(items)


def _enter_game(ui: DeviceUI, note) -> None:
    """点击「踏入仙途」进入游戏，直到主界面出现（处理偶发的登录失败提示）。"""
    items = _ocr_items(ui)
    if _in_game_items(items):
        return
    if not _is_server_select(items):
        items = _wait_screen(ui, lambda it: _is_server_select(it) or _in_game_items(it), timeout=15.0) or items
        if _in_game_items(items):
            return
    if not _is_server_select(items):
        raise StepError("未找到「踏入仙途」按钮")
    note("点击「踏入仙途」进入游戏")
    pt = _find(items, "踏入仙途") or _pt(ui, *ENTER_GAME_BUTTON)
    ui.tap(pt[0], pt[1], wait=2.0)

    deadline = ui.now() + 120.0
    retries = 0
    last_key = None
    last_items: list = []
    while ui.now() < deadline:
        ui.checkpoint()
        img = ui.screenshot()
        key = ui._last_frame_bytes
        if img is None:
            items: list = []
        elif key is not None and key == last_key:
            items = last_items
        else:
            items = _ocr_items(ui, img=img)
            last_key, last_items = key, items
        if _in_game_items(items):
            note("已进入游戏主界面")
            return
        if _find(items, "登录失败") is not None or (
            _find(items, "提示") is not None and _find(items, "取消") is not None
        ):
            cancel = _find(items, "取消")
            if cancel is not None:
                ui.tap(cancel[0], cancel[1], wait=1.2)
            retries += 1
            if retries > 3:
                raise StepError("进入游戏失败：登录失败，请稍后重试")
            note("进入游戏失败，重试「踏入仙途」")
            items = _ocr_items(ui)
            if _is_server_select(items):
                again = _find(items, "踏入仙途") or _pt(ui, *ENTER_GAME_BUTTON)
                ui.tap(again[0], again[1], wait=2.0)
            last_key, last_items = None, []
            continue
        if _is_login_popup(items) or _is_account_login(items):
            raise StepError("登录状态已失效，请检查雷霆账号登录")
        ui.sleep(0.5)
    raise StepError("进入游戏超时")


def _recover_to_game(ui: DeviceUI, account: str, password: str, note) -> None:
    """启动后把界面带到游戏主界面：未登录先账密登录，再点击踏入仙途。"""
    deadline = ui.now() + 150.0
    login_tries = 0
    last_key = None
    last_items: list = []
    while ui.now() < deadline:
        ui.checkpoint()
        img = ui.screenshot()
        key = ui._last_frame_bytes
        if img is None:
            items: list = []
        elif key is not None and key == last_key:
            items = last_items
        else:
            items = _ocr_items(ui, img=img)
            last_key, last_items = key, items
        if _in_game_items(items):
            note("已进入游戏主界面")
            return
        if _is_account_login(items) or _is_login_popup(items):
            login_tries += 1
            if login_tries > 2:
                raise StepError("多次登录失败，请检查账号密码或稍后重试")
            _do_login(ui, account, password, note)
            last_key, last_items = None, []
            continue
        if _is_server_select(items):
            _enter_game(ui, note)
            return
        ui.sleep(0.5)
    raise StepError("启动一念逍遥后未能进入游戏主界面")


# ---------------- 天机密令兑换 ----------------
def _dialog_placeholder_visible(ui: DeviceUI) -> bool:
    """局部 OCR 输入框区域：占位文字「请输入密令」可见即弹窗已打开（比整屏 OCR 快得多）。"""
    items = _ocr_items(ui, region=_region(ui, INPUT_REGION))
    return _find(items, "请输入密令") is not None


def _open_code_dialog_fast(ui: DeviceUI, assume_avatar_menu: bool) -> bool:
    """按固定位置快速打开天机密令弹窗；失败返回 False，交由整屏 OCR 流程兜底。

    上一条密令确认后弹窗关闭、回到头像菜单，因此第二条起 assume_avatar_menu=True 可直接点
    「天机密令」入口，不必再做整屏 OCR 判断当前界面；弹窗是否真的打开由输入框校验兜底。
    """
    if not assume_avatar_menu:
        pt = _pt(ui, *AVATAR_POINT)
        ui.tap(pt[0], pt[1], wait=1.2)
        items = _wait_screen(ui, lambda it: _is_avatar_menu(it) or _is_code_dialog(it), timeout=6.0)
        if items is None:
            return False
        if _is_code_dialog(items):
            return True
    pt = _pt(ui, *CODE_MENU_BUTTON)
    ui.tap(pt[0], pt[1], wait=1.0)
    return True


def _input_shows_code(items, code: str) -> bool:
    """输入框局部 OCR 结果中是否有与密令匹配的文字（容忍 OCR 个别字误差）。"""
    target = _norm(code)
    placeholder = _norm("请输入密令")
    if not target:
        return False
    for text, _p in items:
        norm = _norm(text)
        if not norm or norm == placeholder:
            continue
        if target in norm:
            return True
        if len(norm) >= 3 and difflib.SequenceMatcher(None, norm, target).ratio() >= 0.6:
            return True
    return False


def _open_code_dialog(ui: DeviceUI, note) -> list:
    """从主界面（点头像 → 天机密令）或头像菜单打开「天机密令」弹窗，返回界面 OCR 结果。"""
    for _ in range(4):
        items = _ocr_items(ui)
        if _is_code_dialog(items):
            return items
        if _is_avatar_menu(items):
            btn = _find(items, "天机密令")
            if btn is not None:
                ui.tap(btn[0], btn[1], wait=1.5)
                found = _wait_screen(ui, _is_code_dialog, timeout=8.0)
                if found is not None:
                    return found
                continue
        if _is_main(items):
            pt = _pt(ui, *AVATAR_POINT)
            ui.tap(pt[0], pt[1], wait=1.5)
            _wait_screen(ui, lambda it: _is_avatar_menu(it) or _is_code_dialog(it), timeout=8.0)
            continue
        ui.sleep(0.8)
    raise StepError("未能打开「天机密令」界面")


def _pull_screenshot(ui: DeviceUI, remote: str) -> Image.Image | None:
    code, out, _err = _run_command(
        [ui.adb, "-s", ui.serial, "exec-out", "cat", remote], 15.0, ui.control
    )
    if code != 0 or not out:
        return None
    try:
        return Image.open(io.BytesIO(out)).convert("RGB")
    except (OSError, ValueError):
        return None


def _redeem_confirm(ui: DeviceUI, confirm_pt: tuple[int, int]) -> tuple[bool, str]:
    """点击确认并在同一条 adb shell 里连续截屏，捕捉转瞬即逝的兑换结果横幅。

    确认后弹窗关闭回到头像菜单，并闪现约 1 秒的提示横幅：成功为「兑换成功，成功获得…」，
    已兑换过/无效为「密令绑定失败：…」。返回 (是否获得奖励, 横幅文字)。
    """
    names = [f"/sdcard/daily_xian_{i}.png" for i in range(_CAPTURE_FRAMES)]
    cmd = f"input tap {confirm_pt[0]} {confirm_pt[1]}; " + "; ".join(
        f"screencap -p {name}" for name in names
    )
    ui.shell(cmd, timeout=60)
    ui.checkpoint()
    box = _region(ui, _BANNER_REGION)
    success = False
    banner = ""
    try:
        for name in names:
            img = _pull_screenshot(ui, name)
            if img is None:
                continue
            for text, _pt_ in _ocr_items(ui, img=img, region=box):
                norm = _norm(text)
                if any(hint in norm for hint in _REWARD_HINTS):
                    success = True
                    banner = text
                    break
                if not banner and any(hint in norm for hint in _FAIL_HINTS):
                    banner = text
            if success or banner:
                break
    finally:
        ui.shell("rm", "-f", *names, timeout=10)
    return success, banner


def _redeem_one(
    ui: DeviceUI, code: str, note, *, assume_avatar_menu: bool = False
) -> tuple[bool, str]:
    """兑换一条密令：打开弹窗 → 清空并输入密令 → 确认并捕捉结果横幅。"""
    if not _open_code_dialog_fast(ui, assume_avatar_menu):
        _open_code_dialog(ui, note)

    region = _region(ui, INPUT_REGION)
    field_pt = _pt(ui, *CODE_INPUT_FIELD)
    typed = False
    for attempt in range(3):
        ui.tap(field_pt[0], field_pt[1], wait=0.5)
        _clear_field(ui, 24)
        _paste_text(ui, code)
        if _input_shows_code(_ocr_items(ui, region=region), code):
            typed = True
            break
        if attempt == 0 and not _dialog_placeholder_visible(ui):
            _open_code_dialog(ui, note)  # 弹窗没打开：走整屏 OCR 流程兜底后再试
    if not typed:
        raise StepError(f"密令「{code}」未能输入到输入框")

    success, banner = _redeem_confirm(ui, _pt(ui, *CONFIRM_BUTTON))
    if success:
        note(f"兑换成功：{banner}")
    elif banner:
        note(f"未获得奖励：{banner}")
    return success, banner


# ---------------- 入口 ----------------
def run(
    device: dict,
    codes: list[str],
    account: str = "",
    password: str = "",
    *,
    on_log: Callable[[str], None] | None = None,
    on_code: Callable[[str, bool], None] | None = None,
    control: RunControl | None = None,
) -> tuple[bool, list[str]]:
    """兑换选中的密令。返回 (是否全部处理完成, 日志行)。

    on_code(code, success) 在每条密令确认结果后回调：success 为 True 表示捕捉到兑换成功横幅，
    False 表示未获得奖励（已使用/无效），两种情况该密令都算已处理。
    control 用于暂停 / 继续 / 停止；停止时抛出 AutomationStopped 并返回「已手动停止」。
    结束后关闭一念逍遥；模拟器若是本次自动化启动的则一并关闭，还原初始状态。
    """
    lines: list[str] = []

    def note(msg: str) -> None:
        lines.append(msg)
        if on_log is not None:
            on_log(msg)

    def code_done(code: str, success: bool) -> None:
        if on_code is not None:
            on_code(code, success)

    codes = [c for c in (str(c).strip() for c in codes) if c]
    if not codes:
        note("未选中待兑换的密令")
        return False, lines

    ok = False
    started_simulator = False
    outcome = "执行失败"
    saved_clipboard = _clipboard_get()
    try:
        if control is not None:
            control.checkpoint()
        started_simulator = not adb_ops.device_online(device, control=control)
        try:
            ui = DeviceUI(device, control=control)
        except DeviceError as exc:
            note(str(exc))
            return False, lines
        opened, msg = adb_ops.open_app(ui.device, PACKAGE, timeout=120.0, control=control)
        if not opened:
            raise StepError(msg)
        note("已打开一念逍遥")
        _recover_to_game(ui, account, password, note)

        success = 0
        total = len(codes)
        for index, code in enumerate(codes):
            if control is not None:
                control.checkpoint()
            note(f"正在兑换第 {index + 1}/{total} 条：{code}")
            redeemed, _banner = _redeem_one(ui, code, note, assume_avatar_menu=index > 0)
            if redeemed:
                success += 1
                note(f"{code}：兑换成功")
            else:
                note(f"{code}：未获得奖励，标记为已使用")
            code_done(code, redeemed)
        ok = True
        if success == total:
            outcome = f"兑换完成：{total} 条密令全部获得奖励"
        else:
            outcome = (f"兑换完成：共处理 {total} 条，{success} 条获得奖励，"
                       f"{total - success} 条已使用或无奖励")
    except AutomationStopped:
        outcome = "已手动停止"
    except StepError as exc:
        outcome = f"执行中断：{exc}"
    except Exception as exc:  # noqa: BLE001 - 自动化入口：任何异常都转成失败结果
        outcome = f"执行异常：{exc}"
    finally:
        _restore_initial_state(device, started_simulator, note)
        if saved_clipboard is not None:
            _clipboard_set(saved_clipboard)
    note(outcome)
    return ok, lines


def _restore_initial_state(device: dict, started_simulator: bool, note) -> None:
    """收尾：关闭一念逍遥；模拟器若是本次自动化启动的则一并关闭，还原初始状态。"""
    adb_ops.close_app(device, PACKAGE)
    if not started_simulator:
        note("已关闭一念逍遥")
        return
    ok, msg = adb_ops.shutdown_device(device)
    if ok:
        note("已关闭一念逍遥与模拟器")
    else:
        note(f"已关闭一念逍遥；{msg}")


if __name__ == "__main__":
    import sys

    from modules.settings.storage import load_profile, load_simulator

    profile = load_profile()
    ok, _lines = run(
        load_simulator(),
        sys.argv[1:],
        profile.get("account", ""),
        profile.get("password", ""),
        on_log=lambda m: print(m, flush=True),
    )
    sys.exit(0 if ok else 1)
