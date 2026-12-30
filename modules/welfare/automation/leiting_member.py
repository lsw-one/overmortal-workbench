"""雷霆游戏会员每日任务自动化：每月签到 + 每日点赞/浏览帖子 + 每周分享帖子 + 一键领取。

步骤与手动操作一致，拆成独立小步并逐步判断「已领取 / 领取 / 去完成」状态，
重复运行不会重复操作。所有界面操作通过 ADB 完成（uiautomator 节点树 + 截图识别），
不注入进程、不读写游戏内存。
"""
from __future__ import annotations

import re
from typing import Callable

import numpy as np
from PIL import Image

from . import adb as adb_ops

from .ui import AutomationStopped, DeviceError, DeviceUI, RunControl, UiNode, filter_nodes
from .xian_codes import _clear_and_type, _clipboard_get, _clipboard_set

PACKAGE = adb_ops.APP_PACKAGES["雷霆游戏会员"]
PLATFORM_NAME = "雷霆游戏会员"
TASK_LIKE = "每日点赞1篇帖子"
TASK_BROWSE = "每日浏览3篇帖子"
TASK_SHARE = "每周累计分享10篇帖子"
_STATES = ("去完成", "领取", "已领取")

# 自动化任务 key → 福利模块「今日福利」里的任务标题
WELFARE_TASK_TITLES = {
    "sign": "每日签到",
    "like": "每日点赞 1 篇帖子",
    "browse": "每日浏览 3 篇帖子",
    "share": "每周累计分享 10 篇帖子",
}


class StepError(RuntimeError):
    """自动化某一步失败（附带可读原因）。"""


def _first(nodes: list[UiNode], **kw) -> UiNode | None:
    found = filter_nodes(nodes, **kw)
    return found[0] if found else None


def _has(nodes: list[UiNode], **kw) -> bool:
    return bool(filter_nodes(nodes, **kw))


def run(
    device: dict,
    on_log: Callable[[str], None] | None = None,
    on_task: Callable[[str], None] | None = None,
    control: RunControl | None = None,
    account: str = "",
    password: str = "",
    skip_tasks: set[str] | None = None,
) -> tuple[bool, list[str]]:
    """执行一遍雷霆游戏会员每日任务。返回 (是否全部成功, 日志行)。

    on_task(key) 在任务确认「已领取」时回调，key 见 WELFARE_TASK_TITLES。
    skip_tasks 中的任务 key 已在当前周期完成记录中，跳过不再执行。
    control 用于暂停 / 继续 / 停止；停止时抛出 AutomationStopped 并返回「已手动停止」。
    首页未登录时用 account/password 自动账密登录；已登录则不需要账号密码。
    结束后关闭 App；模拟器若是本次自动化启动的则一并关闭，还原初始状态。
    """
    lines: list[str] = []

    def note(msg: str) -> None:
        lines.append(msg)
        if on_log is not None:
            on_log(msg)

    def task_done(key: str) -> None:
        if on_task is not None:
            on_task(key)

    skip = set(skip_tasks or ())
    if all(key in skip for key in WELFARE_TASK_TITLES):
        note("雷霆游戏会员：今日任务均已在完成记录中，跳过")
        return True, lines

    ok = False
    started_simulator = False
    outcome = "执行失败"
    try:
        if control is not None:
            control.checkpoint()
        started_simulator = not adb_ops.device_online(device, control=control)
        try:
            ui = DeviceUI(device, control=control)
        except DeviceError as exc:
            note(str(exc))
            return False, lines
        _open_home(ui, note)
        _ensure_logged_in(ui, account, password, note)
        if "sign" in skip:
            note("每日签到：今日已有完成记录，跳过")
        else:
            _do_monthly_sign(ui, note, lambda: task_done("sign"))
        _open_welfare(ui, note)
        pending: list[tuple[str, str]] = []
        for title, key in ((TASK_LIKE, "like"), (TASK_BROWSE, "browse"), (TASK_SHARE, "share")):
            if key in skip:
                period = "本周" if key == "share" else "今日"
                note(f"{title}：{period}已有完成记录，跳过")
                continue
            pending.append((title, key))
        need_claim = False
        to_verify: list[tuple[str, str]] = []
        for title, key in pending:
            state, btn = _prepare_task(ui, title)
            if state == "已领取":
                note(f"{title}：已领取")
                task_done(key)
                continue
            to_verify.append((title, key))
            if state == "领取":
                note(f"{title}：已完成待领取，交给一键领取")
                need_claim = True
                continue
            try:
                _do_task_action(ui, title, btn, note)
            except StepError as exc:
                note(f"{title}：执行失败：{exc}")
                try:
                    _back_to(ui, lambda ns: _has(ns, desc="会员中心"), "会员中心")
                except StepError:
                    raise StepError(f"未能返回会员中心（{exc}）")
            else:
                need_claim = True
        if need_claim:
            _claim_all(ui, note)
            _restart_app_welfare(ui, note)
        failed: list[str] = []
        for title, key in to_verify:
            state = _verify_or_retry(ui, title, note)
            if state == "已领取":
                note(f"{title}：已领取")
                task_done(key)
            else:
                note(f"{title}：仍未「已领取」（当前状态：{state}），停止该任务")
                failed.append(title)
        if failed:
            outcome = f"雷霆游戏会员：未完成任务：{'、'.join(failed)}"
            ok = False
        else:
            outcome = "雷霆游戏会员：每日任务已完成"
            ok = True
    except AutomationStopped:
        outcome = "已手动停止"
    except StepError as exc:
        outcome = f"执行中断：{exc}"
    except Exception as exc:  # noqa: BLE001 - 自动化入口：任何异常都转成失败结果
        outcome = f"执行异常：{exc}"
    _restore_initial_state(device, started_simulator, note)
    note(outcome)
    return ok, lines


def _restore_initial_state(device: dict, started_simulator: bool, note) -> None:
    """收尾：关闭雷霆游戏会员 App；模拟器若是本次自动化启动的则一并关闭，还原初始状态。"""
    adb_ops.close_app(device, PACKAGE)
    if not started_simulator:
        note("已关闭雷霆游戏会员应用")
        return
    ok, msg = adb_ops.shutdown_device(device)
    if ok:
        note("已关闭雷霆游戏会员应用与模拟器")
    else:
        note(f"已关闭雷霆游戏会员应用；{msg}")


# ---------------- 页面跳转 ----------------
def _tap_back_arrow(ui: DeviceUI, wait: float = 1.2) -> None:
    """点页面左上角的返回箭头；没有暴露可点节点时按系统返回键。"""
    for n in ui.dump():
        if not n.clickable:
            continue
        x1, _y1, x2, y2 = n.rect
        if x1 <= 100 and x2 <= int(ui.width * 0.2) and y2 <= int(ui.height * 0.12) and n.height > 40:
            ui.tap_node(n, wait)
            return
    ui.back(wait)


def _back_to(ui: DeviceUI, predicate, target: str, tries: int = 4) -> list[UiNode]:
    nodes = ui.dump()
    for _ in range(tries):
        if predicate(nodes):
            return nodes
        _tap_back_arrow(ui, wait=1.2)
        nodes = ui.dump()
    if predicate(nodes):
        return nodes
    raise StepError(f"未能返回{target}")


def _dismiss_popup(ui: DeviceUI) -> None:
    nodes = ui.dump()
    for name in ("关闭", "取消", "我知道了", "知道了"):
        btn = _first(nodes, clickable=True, text=name) or _first(nodes, clickable=True, desc=name)
        if btn is not None:
            ui.tap_node(btn, wait=1.0)
            return
    ui.back(wait=1.0)


# ---------------- 1. 首页 ----------------
def _open_home(ui: DeviceUI, note) -> None:
    ok, msg = adb_ops.open_app(ui.device, PACKAGE, control=ui.control)
    if not ok:
        raise StepError(msg)
    # 冷启动可能直接停在登录弹窗（盖住首页、节点树里没有底部导航），同样视为已到首页
    nodes = ui.wait_nodes(lambda ns: _has(ns, desc="首页") or _is_login_entry(ns), timeout=12.0)
    tries = 0
    while nodes is None and tries < 6:
        ui.back(wait=0.8)
        nodes = ui.wait_nodes(lambda ns: _has(ns, desc="首页") or _is_login_entry(ns), timeout=4.0)
        tries += 1
    if nodes is None:
        raise StepError("未能回到雷霆游戏会员首页")
    home = _first(nodes, desc="首页")
    if home is not None:
        ui.tap_node(home, wait=1.0)
    if ui.wait_nodes(lambda ns: _has(ns, desc="每月签到") or _is_login_entry(ns), timeout=10.0) is None:
        raise StepError("雷霆游戏会员首页加载超时")
    note("已打开雷霆游戏会员首页")


# ---------------- 1.5 未登录自动账密登录 ----------------
_LOGIN_ERRORS = ("账号或密码错误", "密码错误", "账号不存在", "账号已冻结")


def _needs_login(nodes: list[UiNode]) -> bool:
    """首页未登录：右上角是「立即登录」按钮，VIP 卡位置显示「登录查看VIP等级」。"""
    return (
        _has(nodes, desc="立即登录") or _has(nodes, text="立即登录")
        or _has(nodes, contains="登录查看VIP等级")
    )


def _is_account_login(nodes: list[UiNode]) -> bool:
    """雷霆账号密码登录界面。"""
    return _has(nodes, text="雷霆账号登录") or _has(nodes, text="请输入雷霆账号")


def _is_login_entry(nodes: list[UiNode]) -> bool:
    """登录弹窗（默认短信登录页，带「雷霆账密登录」入口）或账密登录界面。"""
    return (
        _is_account_login(nodes)
        or _has(nodes, text="雷霆账密登录")
        or _has(nodes, contains="短信登录")
        or _has(nodes, text="请输入手机号或雷霆账号")
    )


def _agreement_box(nodes: list[UiNode]) -> UiNode | None:
    """协议勾选框：协议文字左侧紧挨着的可点击 ImageView（没有文字/描述，按位置关系识别）。"""
    label = _first(nodes, contains="我已阅读并同意") or _first(nodes, contains="用户协议")
    if label is None:
        return None
    lx1, ly1, _lx2, ly2 = label.rect
    cy = (ly1 + ly2) // 2
    best = None
    for n in nodes:
        if not n.clickable or n is label:
            continue
        x1, y1, x2, y2 = n.rect
        if x2 <= lx1 and lx1 - x2 <= 80 and y1 <= cy <= y2 and x2 - x1 <= 120 and y2 - y1 <= 120:
            if best is None or x2 > best.rect[2]:
                best = n
    return best


def _box_fill_ratio(ui: DeviceUI, rect: tuple[int, int, int, int], img: Image.Image) -> float | None:
    """勾选框内部区域的紫蓝实心像素占比：已勾选是实心色块，未勾选是空心白底（无法判断返回 None）。"""
    x1, y1, x2, y2 = rect
    dx, dy = (x2 - x1) // 5, (y2 - y1) // 5
    sx, sy = img.width / ui.width, img.height / ui.height
    inner = (
        int((x1 + dx) * sx), int((y1 + dy) * sy),
        int((x2 - dx) * sx), int((y2 - dy) * sy),
    )
    region = np.asarray(img.crop(inner), dtype=int)
    if region.size == 0:
        return None
    r, g, b = region[..., 0], region[..., 1], region[..., 2]
    filled = (b > 180) & (r < 175) & (g < 160) & (b - r > 60)
    return float(filled.mean())


def _box_crop(ui: DeviceUI, img: Image.Image, rect: tuple[int, int, int, int]):
    x1, y1, x2, y2 = rect
    sx, sy = img.width / ui.width, img.height / ui.height
    return img.crop((int(x1 * sx), int(y1 * sy), int(x2 * sx), int(y2 * sy)))


def _check_agreement(ui: DeviceUI, nodes: list[UiNode], note) -> None:
    box = _agreement_box(nodes)
    if box is None:
        raise StepError("雷霆账号登录界面未找到《用户协议》勾选框")
    before = ui.screenshot()
    if before is None:
        ui.tap_node(box, wait=0.8)  # 无法截图判断时默认未勾选，点一次
        return
    ratio = _box_fill_ratio(ui, box.rect, before)
    if ratio is not None and ratio > 0.25:
        return  # 已经是实心色块，说明已勾选
    note("勾选同意《用户协议》及《隐私政策》")
    ui.tap_node(box, wait=0.8)
    after = ui.screenshot()
    if after is None:
        return
    after_ratio = _box_fill_ratio(ui, box.rect, after)
    if after_ratio is not None and after_ratio > 0.25:
        return
    # 勾选样式与预期配色不同时退回视觉对比：点完后控件区域明显变化即视为已勾选
    diff = np.abs(
        np.asarray(_box_crop(ui, before, box.rect), dtype=int)
        - np.asarray(_box_crop(ui, after, box.rect), dtype=int)
    ).mean()
    if diff > 8.0:
        return
    raise StepError("未能勾选同意《用户协议》及《隐私政策》")


def _account_login(ui: DeviceUI, account: str, password: str, note) -> None:
    """在雷霆账密登录界面填入账号密码、勾选协议并提交，直到回到已登录首页。"""
    nodes = ui.dump()
    fields = sorted(filter_nodes(nodes, cls="EditText"), key=lambda n: n.rect[1])
    if len(fields) < 2:
        raise StepError("雷霆账号登录界面未找到账号或密码输入框")
    saved_clip = _clipboard_get()
    try:
        ui.tap_node(fields[0], wait=0.8)
        try:
            _clear_and_type(ui, account)
        except Exception as exc:  # noqa: BLE001 - 复用的一念逍遥输入函数抛自己的 StepError
            raise StepError(f"输入雷霆账号失败：{exc}")
        ui.tap_node(fields[1], wait=0.8)
        try:
            _clear_and_type(ui, password)
        except Exception as exc:  # noqa: BLE001
            raise StepError(f"输入密码失败：{exc}")
        note("已输入雷霆账号与密码")
        _check_agreement(ui, ui.dump(), note)
        btn = _first(ui.dump(), clickable=True, text="雷霆账号登录") or _first(ui.dump(), text="雷霆账号登录")
        if btn is None:
            raise StepError("未找到「雷霆账号登录」按钮")
        note("点击「雷霆账号登录」")
        ui.tap_node(btn, wait=1.5)
        deadline = ui.now() + 30.0
        while ui.now() < deadline:
            cur = ui.dump()
            for wrong in _LOGIN_ERRORS:
                if _has(cur, contains=wrong):
                    raise StepError(f"雷霆账号登录失败：{wrong}，请检查全局设置 → 用户配置的账号密码")
            if _has(cur, desc="首页") and not _is_login_entry(cur) and not _needs_login(cur):
                note("雷霆账号登录成功")
                return
            ui.sleep(0.8)
        raise StepError("雷霆账号登录超时，请检查账号密码或稍后重试")
    finally:
        if saved_clip is not None:
            _clipboard_set(saved_clip)


def _ensure_logged_in(ui: DeviceUI, account: str, password: str, note) -> None:
    """首页未登录（或停在登录弹窗）时用设置的雷霆账号密码自动登录；已登录直接返回。"""
    nodes = ui.dump()
    if not _needs_login(nodes) and not _is_login_entry(nodes):
        return
    if not account or not password:
        raise StepError("雷霆游戏会员未登录：尚未配置雷霆账号或密码，请先在全局设置 → 用户配置中填写")

    if not _is_login_entry(nodes):
        entry = _first(nodes, desc="立即登录") or _first(nodes, text="立即登录")
        if entry is None:
            raise StepError("未登录首页未找到「立即登录」按钮")
        note("雷霆游戏会员未登录：点击「立即登录」")
        ui.tap_node(entry, wait=1.5)
        nodes = ui.wait_nodes(_is_login_entry, timeout=10.0)
        if nodes is None:
            raise StepError("点击「立即登录」后未出现登录界面")

    if not _is_account_login(nodes):
        quick = _first(nodes, desc="雷霆账密登录") or _first(nodes, text="雷霆账密登录")
        if quick is None:
            raise StepError("登录界面未找到「雷霆账密登录」入口")
        note("选择「雷霆账密登录」")
        ui.tap_node(quick, wait=1.5)
        nodes = ui.wait_nodes(_is_account_login, timeout=10.0)
        if nodes is None:
            raise StepError("未出现雷霆账号登录界面")

    _account_login(ui, account, password, note)

    # 登录弹窗可能盖在任意分页上，登完回到首页再继续做任务
    home = _first(ui.dump(), desc="首页")
    if home is not None:
        ui.tap_node(home, wait=1.0)
    if ui.wait_nodes(lambda ns: _has(ns, desc="每月签到"), timeout=10.0) is None:
        raise StepError("登录后未能回到雷霆游戏会员首页")


# ---------------- 2. 每月签到 ----------------
def _sign_claim_badge(nodes: list[UiNode]) -> UiNode | None:
    """签到日卡片右上角的「领取」角标（签到后需点它才真正领到奖励）。"""
    return next((n for n in nodes if n.label.strip() == "领取"), None)


def _visible_badge(ui: DeviceUI, nodes: list[UiNode]) -> UiNode | None:
    """当前屏幕内可见的「领取」角标（展开未下滑时第 13 天起的节点 rect 为 0）。"""
    for n in nodes:
        if n.label.strip() != "领取":
            continue
        x1, y1, x2, y2 = n.rect
        if x2 > x1 and y2 > y1 and 0 <= n.center[1] < ui.height - 40:
            return n
    return None


def _smallest_clickable_at(nodes: list[UiNode], x: int, y: int) -> UiNode | None:
    parents = [
        n for n in nodes
        if n.clickable and n.rect[0] <= x <= n.rect[2] and n.rect[1] <= y <= n.rect[3]
    ]
    if not parents:
        return None
    return min(parents, key=lambda n: (n.rect[2] - n.rect[0]) * (n.rect[3] - n.rect[1]))


def _claim_one_badge(ui: DeviceUI, nodes: list[UiNode], badge: UiNode) -> None:
    """点角标所在的可点日期卡片，等「已领取」弹窗并关闭。"""
    bx, by = badge.center
    card = _smallest_clickable_at(nodes, bx, by)
    if card is not None:
        ui.tap_node(card, wait=1.5)
    else:
        ui.tap(bx, by, wait=1.5)
    popup = ui.wait_nodes(
        lambda ns: _has(ns, clickable=True, text="我知道了") or _has(ns, clickable=True, desc="我知道了")
        or _has(ns, contains="已领取") or _has(ns, contains="领取成功"),
        timeout=8.0,
    )
    if popup is None:
        raise StepError("点击签到奖励「领取」后未出现领取结果")
    close = (
        _first(popup, clickable=True, text="我知道了") or _first(popup, clickable=True, desc="我知道了")
        or _first(popup, clickable=True, text="确定") or _first(popup, clickable=True, desc="确定")
    )
    if close is not None:
        ui.tap_node(close, wait=1.2)
    ui.sleep(0.5)


def _signed_days(nodes: list[UiNode]) -> int | None:
    """本月已累计签到天数（角标只可能出现在已签到的第 1~N 天卡片上）。"""
    for n in nodes:
        m = re.search(r"累计签到\s*(\d+)\s*天", n.label)
        if m:
            return int(m.group(1))
    return None


def _day_visible(nodes: list[UiNode], day: int) -> bool:
    label = f"第{day}天"
    return any(
        n.label.strip() == label and n.rect[2] > n.rect[0] and n.rect[3] > n.rect[1]
        for n in nodes
    )


def _day_signature(nodes: list[UiNode]) -> tuple:
    return tuple(sorted(
        (n.label, n.rect) for n in nodes
        if n.label.startswith("第") and n.label.endswith("天") and n.rect[2] > n.rect[0]
    ))


def _expand_all_rewards(ui: DeviceUI) -> list[UiNode] | None:
    """点「查看全部奖励」展开全部日期卡片；返回展开后的节点树（失败返回 None）。"""
    nodes = ui.dump()
    label = next((n for n in nodes if n.label.strip() == "查看全部奖励"), None)
    if label is None:
        # 已经展开（底部有「收起」）
        return nodes if any(n.label.strip() == "收起" for n in nodes) else None
    x, y = label.center
    btn = _smallest_clickable_at(nodes, x, y)
    if btn is not None:
        ui.tap_node(btn, wait=1.5)
    else:
        ui.tap(x, y, wait=1.5)
    return ui.wait_nodes(
        lambda ns: any(n.label.strip() == "第9天" and n.rect[2] > n.rect[0] for n in ns),
        timeout=6.0,
    )


def _claim_sign_reward(ui: DeviceUI, note) -> None:
    """点签到卡片上的「领取」角标并关闭「已领取」弹窗。

    角标出现在哪张日期卡片上不固定（已签到的第 1~N 天任意一天）：当前屏可见的
    角标直接领取；累计签到超过 8 天时，第 9 天起的卡片要先点「查看全部奖励」展开、
    再下滑才能看到，逐屏下滑到第 N 天为止。今天已领过（找不到角标）则直接跳过。
    """
    nodes = ui.wait_nodes(lambda ns: _sign_claim_badge(ns) is not None, timeout=4.0) or ui.dump()
    claimed = 0
    while True:
        badge = _visible_badge(ui, nodes)
        if badge is None:
            break
        _claim_one_badge(ui, nodes, badge)
        claimed += 1
        nodes = ui.dump()
    days = _signed_days(nodes)
    if days is None or days > 8:
        nodes = _expand_all_rewards(ui)
        if nodes is not None:
            for _ in range(5):
                while True:
                    badge = _visible_badge(ui, nodes)
                    if badge is None:
                        break
                    _claim_one_badge(ui, nodes, badge)
                    claimed += 1
                    nodes = ui.dump()
                if days is not None and _day_visible(nodes, days):
                    break  # 已看到最后一个可能带角标的日期卡片
                sig = _day_signature(nodes)
                ui.scroll_up(wait=1.2)
                nodes = ui.dump()
                if _day_signature(nodes) == sig:
                    break  # 已滑到底
    if claimed:
        note("每月签到：已领取签到奖励")


def _do_monthly_sign(ui: DeviceUI, note, on_done: Callable[[], None]) -> None:
    entry = _first(ui.dump(), desc="每月签到")
    if entry is None:
        raise StepError("首页未找到「每月签到」入口")
    ui.tap_node(entry, wait=1.5)

    # 等签到活动页加载（WebView 文本加载较慢；节点树一直拿不到时 OCR 兜底确认）
    nodes: list[UiNode] = []
    deadline = ui.now() + 15.0
    while ui.now() < deadline:
        nodes = ui.dump()
        if _has(nodes, text="已签到") or _has(nodes, text="签到") or _has(nodes, text="每日签到"):
            break
        ui.sleep(0.8)
    else:
        if ui.ocr_locate("每日签到") is None:
            raise StepError("签到活动页面加载超时")

    if _has(nodes, text="已签到"):
        note("每月签到：今天已签到，跳过")
    else:
        btn = _first(nodes, text="签到", clickable=True) or _first(nodes, text="签到")
        if btn is not None:
            ui.tap_node(btn, wait=1.5)
        else:
            point = ui.ocr_locate("签到")
            if point is None:
                raise StepError("签到页面未找到「签到」按钮")
            ui.tap(point[0], point[1], wait=1.5)
        signed = ui.wait_nodes(lambda ns: _has(ns, text="已签到"), timeout=12.0) is not None
        if not signed and ui.ocr_locate("已签到") is None:
            raise StepError("点击「签到」后未出现已签到状态")
        note("每月签到：已签到")
    _claim_sign_reward(ui, note)
    on_done()

    _back_to(ui, lambda ns: _has(ns, desc="每月签到"), "首页")


# ---------------- 3. 福利（会员中心） ----------------
def _find_welfare_entry(ui: DeviceUI, nodes: list[UiNode]) -> UiNode | None:
    """首页 VIP 卡右上角的「福利」按钮没有文字/描述，只能按位置特征识别。"""
    for n in filter_nodes(nodes, clickable=True, cls="ImageView"):
        if n.text or n.desc:
            continue
        cx, cy = n.center
        if 0.70 * ui.width <= cx <= 0.95 * ui.width and 0.14 * ui.height <= cy <= 0.26 * ui.height:
            return n
    return None


def _open_welfare(ui: DeviceUI, note) -> None:
    btn = _find_welfare_entry(ui, ui.dump())
    if btn is not None:
        ui.tap_node(btn, wait=1.2)
    else:
        ui.tap(int(ui.width * 0.838), int(ui.height * 0.209), wait=1.2)
    if ui.wait_nodes(lambda ns: _has(ns, desc="会员中心"), timeout=12.0) is None:
        raise StepError("福利（会员中心）页面打开超时")
    if ui.wait_nodes(lambda ns: _has(ns, desc="一键领取") or _has(ns, text="一键领取"), timeout=10.0) is None:
        raise StepError("会员中心页面内容加载超时")
    note("已进入会员中心")


def _restart_app_welfare(ui: DeviceUI, note) -> None:
    """强制结束并重新打开 App 再进会员中心：任务状态刷新可能有延迟，重启后读取最准确。"""
    note("重启雷霆游戏会员，重新进入会员中心查看最新任务状态")
    adb_ops.close_app(ui.device, PACKAGE)
    ui.sleep(1.0)
    _open_home(ui, note)
    _open_welfare(ui, note)


# ---------------- 4/5. 社区任务 ----------------
def _task_row(nodes: list[UiNode], title: str) -> tuple[str, UiNode] | None:
    """找任务标题及其右侧同一行的状态（去完成 / 领取 / 已领取）。"""
    head = _first(nodes, desc=title) or _first(nodes, text=title)
    if head is None:
        return None
    cy = head.center[1]
    best = None
    for n in nodes:
        if (n.text or n.desc).strip() not in _STATES:
            continue
        if abs(n.center[1] - cy) > 70 or n.center[0] <= head.rect[2]:
            continue
        if best is None or n.center[0] > best.center[0]:
            best = n
    if best is None:
        return None
    return best.label.strip(), best


def _prepare_task(ui: DeviceUI, title: str) -> tuple[str, UiNode]:
    """滚动并展开会员中心，直到任务行可见；返回 (状态, 右侧按钮节点)。"""
    for attempt in range(10):
        nodes = ui.dump()
        row = _task_row(nodes, title)
        if row is not None:
            return row
        if attempt < 2:
            expands = [n for n in nodes if n.desc == "展开" and n.clickable and n.rect[1] < ui.height]
            if expands:
                ui.tap_node(max(expands, key=lambda n: n.center[1]), wait=1.2)
                continue
        if attempt < 6:
            ui.scroll_up(wait=0.8)
        else:
            ui.scroll_down(wait=0.8)
    raise StepError(f"会员中心未找到任务「{title}」")


def _do_task_action(ui: DeviceUI, title: str, btn: UiNode, note) -> None:
    """点任务右侧「去完成」，进入帖子信息流执行对应操作后返回会员中心。"""
    ui.tap_node(btn, wait=1.5)
    if ui.wait_nodes(lambda ns: _has(ns, clickable=True, desc="全部"), timeout=12.0) is None:
        raise StepError(f"点击「{title}」的去完成未进入帖子列表")
    ui.sleep(1.0)  # 等帖子列表首屏加载
    if title == TASK_LIKE:
        _like_new_post(ui, note)
    elif title == TASK_BROWSE:
        _browse_posts(ui, note, count=3)
    elif title == TASK_SHARE:
        _share_posts(ui, note, count=10)
    _back_to(ui, lambda ns: _has(ns, desc="会员中心"), "会员中心")


def _verify_or_retry(ui: DeviceUI, title: str, note) -> str:
    """复检任务是否「已领取」；未领取时重试一次，返回重试后的状态。"""
    state, btn = _prepare_task(ui, title)
    if state == "已领取":
        return state
    if state == "领取":
        note(f"{title}：尚未领取，重试一键领取")
        _claim_all(ui, note)
        _restart_app_welfare(ui, note)
    elif state == "去完成":
        note(f"{title}：尚未完成，重试一次")
        try:
            _do_task_action(ui, title, btn, note)
        except StepError as exc:
            note(f"{title}：重试失败：{exc}")
            try:
                _back_to(ui, lambda ns: _has(ns, desc="会员中心"), "会员中心")
            except StepError:
                return state
        else:
            _claim_all(ui, note)
            _restart_app_welfare(ui, note)
    state, _btn = _prepare_task(ui, title)
    return state


_SORT_LABELS = ("综合", "最新发布", "最新回复")
_FLOAT_BUTTON_LABELS = ("刷新", "发布")


def _sort_control(nodes: list[UiNode]) -> UiNode | None:
    for n in nodes:
        if n.clickable and not n.cls.endswith("Button") and n.label.strip() in _SORT_LABELS:
            return n
    return None


def _select_latest_sort(ui: DeviceUI, note) -> bool:
    """把帖子信息流排序切到「最新发布」，最新发布的帖子极大概率还没点过赞。"""
    ctrl = _sort_control(ui.dump())
    if ctrl is None:
        note("每日点赞：未找到排序按钮，按当前信息流查找未点赞帖子")
        return False
    if ctrl.label.strip() == "最新发布":
        note("每日点赞：按「最新发布」排序")
        return True
    ui.tap_node(ctrl, wait=1.0)
    menu = ui.wait_nodes(
        lambda ns: _has(ns, clickable=True, desc="最新发布") or _has(ns, clickable=True, text="最新发布"),
        timeout=5.0,
    )
    item = (
        _first(menu, clickable=True, desc="最新发布") or _first(menu, clickable=True, text="最新发布")
    ) if menu else None
    if item is None:
        note("每日点赞：排序菜单未出现「最新发布」，按当前信息流查找未点赞帖子")
        return False
    ui.tap_node(item, wait=1.5)
    ctrl = _sort_control(ui.dump())
    if ctrl is not None and ctrl.label.strip() == "最新发布":
        note("每日点赞：已切换到「最新发布」")
        return True
    note("每日点赞：切换「最新发布」未生效，按当前信息流查找未点赞帖子")
    return False


def _overlap_ratio(a: tuple, b: tuple) -> float:
    ix1, iy1 = max(a[0], b[0]), max(a[1], b[1])
    ix2, iy2 = min(a[2], b[2]), min(a[3], b[3])
    if ix2 <= ix1 or iy2 <= iy1:
        return 0.0
    return ((ix2 - ix1) * (iy2 - iy1)) / max(1, (a[2] - a[0]) * (a[3] - a[1]))


def _like_button(ui: DeviceUI, card: UiNode, nodes: list[UiNode]) -> UiNode | None:
    """帖子操作栏最右侧的图标是点赞（左起：分享、评论、点赞）。"""
    icons = _action_icons(ui, card, nodes)
    if not icons:
        return None
    btn = icons[-1]
    label = btn.desc.strip()
    if label.isdigit() or label in ("赞", "点赞"):
        return btn
    return None


def _like_style(img: Image.Image, rect: tuple[int, int, int, int], nodes: list[UiNode]) -> str:
    """点赞按钮样式：liked（紫色实心拇指）/ unliked（灰色描边拇指）/ unknown（被遮挡或无法判断）。"""
    for n in nodes:
        if n.label.strip() in _FLOAT_BUTTON_LABELS and _overlap_ratio(rect, n.rect) > 0.15:
            return "unknown"  # 右下角浮动按钮盖在点赞按钮上时，点击会落到浮动按钮上
    x1, y1, x2, y2 = rect
    w, h = x2 - x1, y2 - y1
    if w <= 0 or h <= 0:
        return "unknown"
    cx, cy = (x1 + x2) / 2.0, (y1 + y2) / 2.0
    region = np.asarray(
        img.crop((int(x1 + w * 0.12), int(cy - h * 0.30), int(x2 - w * 0.04), int(cy + h * 0.30))),
        dtype=int,
    )
    if region.size == 0:
        return "unknown"
    r, g, b = region[..., 0], region[..., 1], region[..., 2]
    purple = float(((b > r + 25) & (b > g + 40) & (b > 120)).mean())
    if purple > 0.06:
        return "liked"
    grey = float(((np.abs(r - g) <= 18) & (np.abs(g - b) <= 18) & (r >= 110) & (r <= 205)).mean())
    white = float(((r >= 225) & (g >= 225) & (b >= 225)).mean())
    if purple < 0.01 and grey >= 0.025 and white >= 0.55:
        return "unliked"
    return "unknown"


def _small_scroll(ui: DeviceUI) -> None:
    """小幅上滑，让被浮动按钮或广告挡住的点赞按钮移开遮挡区域。"""
    ui.swipe(ui.width // 2, int(ui.height * 0.62), ui.width // 2, int(ui.height * 0.62) - 300, 350, wait=1.0)


def _ensure_feed(ui: DeviceUI) -> None:
    for _ in range(3):
        if _has(ui.dump(), clickable=True, desc="全部"):
            return
        _tap_back_arrow(ui, wait=1.2)
    if not _has(ui.dump(), clickable=True, desc="全部"):
        raise StepError("未能回到帖子列表")


def _tap_like_and_verify(ui: DeviceUI, key: str, btn: UiNode, note) -> bool:
    before = btn.desc.strip()
    ui.tap_node(btn, wait=1.2)
    deadline = ui.now() + 8.0
    while ui.now() < deadline:
        nodes = ui.dump()
        card = _card_by_key(nodes, key)
        cur = _like_button(ui, card, nodes) if card is not None else None
        if cur is not None and cur.desc.strip() != before:
            note(f"每日点赞：已点赞一篇帖子（{before} → {cur.desc.strip()}）")
            return True
        if card is not None and cur is not None:
            img = ui.screenshot()
            if img is not None and _like_style(img, cur.rect, nodes) == "liked":
                note("每日点赞：已点赞一篇帖子")
                return True
        ui.sleep(0.5)
    return False


def _like_new_post(ui: DeviceUI, note) -> None:
    """在「最新发布」信息流里找一篇未点赞的帖子点赞，并确认点赞状态变化。

    已点过赞的帖子只跳过、不算完成；点赞按钮被浮动按钮/广告遮挡时小幅下滑后重新识别。
    """
    _select_latest_sort(ui, note)
    ui.wait_nodes(lambda ns: bool(_post_cards(ui, ns)), timeout=6.0)
    skipped: set[str] = set()
    occluded: dict[str, int] = {}
    scrolls = 0
    while scrolls <= 10:
        nodes = ui.dump()
        cards = sorted(_post_cards(ui, nodes), key=lambda n: n.rect[1])
        acted = False
        for card in cards:
            key = card.desc[:40]
            if key in skipped:
                continue
            btn = _like_button(ui, card, nodes)
            if btn is None:
                continue
            cy = btn.center[1]
            if cy < ui.height * 0.14 or cy > ui.height * 0.92:
                continue  # 点赞按钮不在可见区域内
            img = ui.screenshot()
            if img is None:
                raise StepError("无法获取屏幕截图以识别点赞按钮状态")
            style = _like_style(img, btn.rect, nodes)
            if style == "liked":
                skipped.add(key)
                continue
            if style == "unknown":
                tries = occluded.get(key, 0) + 1
                occluded[key] = tries
                if tries > 3:
                    skipped.add(key)
                    note("每日点赞：该帖点赞按钮被遮挡，跳过")
                    continue
                _small_scroll(ui)
                acted = True
                break
            if _tap_like_and_verify(ui, key, btn, note):
                return
            skipped.add(key)
            _ensure_feed(ui)
            acted = True
            break
        if acted:
            continue
        sig = tuple((c.desc[:40], c.rect) for c in cards)
        if scrolls >= 10:
            break
        ui.scroll_up(wait=1.0)
        scrolls += 1
        after = sorted(_post_cards(ui, ui.dump()), key=lambda n: n.rect[1])
        if tuple((c.desc[:40], c.rect) for c in after) == sig:
            break  # 已滑到底
    raise StepError("未找到可点赞的帖子")


def _is_post_detail(nodes: list[UiNode]) -> bool:
    """当前界面是否为帖子详情页（界面文字基本都在 content-desc，用 label 读取）。"""
    blob = " ".join(n.label for n in nodes)
    if "加载中" in blob:
        return False
    return (
        "发布于一念逍遥" in blob
        or "帖子详情" in blob
        or ("说点什么" in blob and "条评论" in blob)
    )


def _wait_post_detail(ui: DeviceUI, timeout: float = 12.0) -> bool:
    """等待帖子详情页加载完成（出现详情特征文字且不再显示「加载中」）。"""
    deadline = ui.now() + timeout
    while ui.now() < deadline:
        if _is_post_detail(ui.dump()):
            return True
        ui.sleep(0.8)
    return False


def _card_detail_point(ui: DeviceUI, card: UiNode, nodes: list[UiNode]) -> tuple[int, int]:
    """在卡片文字区选一个不落在可点子控件（头像/用户名/徽章/配图/操作图标）上的点。"""
    x1, y1, x2, y2 = card.rect
    bottom = min(y2, int(ui.height * 0.90))  # 避让底部导航栏
    blockers = [
        n.rect for n in nodes
        if n.clickable and n is not card
        and n.rect[0] < x2 and n.rect[2] > x1 and n.rect[1] < y2 and n.rect[3] > y1
    ]
    margin = 24
    for fy in (0.15, 0.22, 0.30, 0.38, 0.46, 0.54):
        y = int(y1 + (bottom - y1) * fy)
        for fx in (0.55, 0.45, 0.65, 0.35, 0.75):
            x = int(x1 + (x2 - x1) * fx)
            if all(
                not (bx1 - margin <= x <= bx2 + margin and by1 - margin <= y <= by2 + margin)
                for bx1, by1, bx2, by2 in blockers
            ):
                return x, y
    return (int((x1 + x2) / 2), int(y1 + (bottom - y1) * 0.30))


def _post_cards(ui: DeviceUI, nodes: list[UiNode]) -> list[UiNode]:
    """帖子卡片：整行宽、足够高的可点击 Button。纯图/短帖的 desc 可能只有 1 个换行，
    不能按换行数过滤（否则只配图或标题没有正文的帖子会被直接跳过）。"""
    min_w = int(ui.width * 0.9)
    return [
        n for n in filter_nodes(nodes, clickable=True, cls="Button")
        if n.rect[2] - n.rect[0] >= min_w and n.height >= 300 and n.desc.strip()
    ]


def _browse_posts(ui: DeviceUI, note, count: int = 3, stay: float = 3.0) -> None:
    visited = 0
    seen: set[str] = set()
    swipes = 0
    while visited < count and swipes <= 5:
        nodes = ui.dump()
        cards = [
            n for n in _post_cards(ui, nodes)
            if int(ui.height * 0.13) <= n.rect[1] < ui.height - 100
        ]
        card = next((c for c in cards if c.desc[:40] not in seen), None)
        if card is None:
            ui.scroll_up(wait=1.0)
            swipes += 1
            continue
        seen.add(card.desc[:40])
        x, y = _card_detail_point(ui, card, nodes)
        ui.tap(x, y, wait=1.2)
        if not _wait_post_detail(ui):
            ui.back(wait=1.2)
            continue
        ui.sleep(stay)
        _tap_back_arrow(ui, wait=1.2)
        if not _has(ui.dump(), clickable=True, desc="全部"):
            ui.back(wait=1.2)
        visited += 1
        note(f"每日浏览：已浏览 {visited}/{count} 篇帖子")
    if visited < count:
        raise StepError(f"仅成功浏览了 {visited}/{count} 篇帖子")


# ---------------- 5. 每周分享帖子 ----------------
def _card_by_key(nodes: list[UiNode], key: str) -> UiNode | None:
    return next(
        (n for n in filter_nodes(nodes, clickable=True, cls="Button")
         if n.desc[:len(key)] == key),
        None,
    )


_ACTION_TEXTS = ("分享", "评论", "赞", "点赞")


def _is_action_label(label: str) -> bool:
    return label.isdigit() or label in _ACTION_TEXTS


def _action_icons(ui: DeviceUI, card: UiNode, nodes: list[UiNode]) -> list[UiNode]:
    """卡片操作栏里的图标（分享 / 评论 / 点赞，位置和顺序不固定），按 x 从左到右。"""
    bar_top = card.rect[1] + card.height // 2
    icons = [
        n for n in filter_nodes(nodes, clickable=True, cls="ImageView")
        if _is_action_label(n.desc.strip())
        and bar_top <= n.center[1] <= card.rect[3]
        and n.height < card.height // 2
    ]
    icons.sort(key=lambda n: n.center[0])
    return icons


def _next_share_card(ui: DeviceUI, nodes: list[UiNode], seen: set[str]) -> tuple[UiNode, list[UiNode]] | None:
    """找下一张还没处理过、操作栏图标完整露出的帖子卡片。"""
    cards = _post_cards(ui, nodes)
    cards.sort(key=lambda n: n.rect[1])
    top, bottom = int(ui.height * 0.15), int(ui.height * 0.92)
    for card in cards:
        if card.desc[:40] in seen:
            continue
        icons = [n for n in _action_icons(ui, card, nodes) if top <= n.center[1] <= bottom]
        if icons:
            return card, icons
    return None


def _tap_copy_link(ui: DeviceUI, nodes: list[UiNode], card_key: str, icon_idx: int, before: str) -> None:
    """在分享面板里点「复制链接」，用「链接已复制」提示或同一图标数字变化确认成功。"""
    copy_btn = (
        _first(nodes, desc="复制链接", clickable=True) or _first(nodes, text="复制链接", clickable=True)
        or _first(nodes, desc="复制链接") or _first(nodes, text="复制链接")
    )
    ui.tap_node(copy_btn, wait=1.0)
    deadline = ui.now() + 8.0
    while ui.now() < deadline:
        cur = ui.dump()
        if _has(cur, contains="链接已复制"):
            return
        card = _card_by_key(cur, card_key)
        icons = _action_icons(ui, card, cur) if card is not None else []
        if icon_idx < len(icons) and icons[icon_idx].desc.strip() != before:
            return
        ui.sleep(0.5)
    raise StepError("点击「复制链接」后未确认分享成功")


def _recover_after_wrong_tap(ui: DeviceUI, card_key: str, icon_idx: int, before: str) -> None:
    """误点评论/点赞等图标后恢复现场：回到帖子列表，若点赞状态被切换则再点一次还原。"""
    nodes = ui.dump()
    for _ in range(3):
        if _card_by_key(nodes, card_key) is not None:
            break
        _tap_back_arrow(ui, wait=1.2)
        nodes = ui.dump()
    card = _card_by_key(nodes, card_key)
    if card is None:
        raise StepError("误点其它图标后未能回到帖子列表")
    icons = _action_icons(ui, card, nodes)
    if icon_idx < len(icons) and icons[icon_idx].desc.strip() != before:
        ui.tap_node(icons[icon_idx], wait=1.0)


def _share_one(ui: DeviceUI, card: UiNode, icons: list[UiNode], slot: int | None) -> int | None:
    """依次试探操作栏图标直到弹出分享面板（位置可能变动），完成「分享 → 复制链接」。

    返回被确认是分享按钮的图标序号（下次优先用它）；所有图标都不是分享时返回 None。
    """
    key = card.desc[:40]
    order = list(range(len(icons)))
    if slot is not None and 0 <= slot < len(icons):
        order.remove(slot)
        order.insert(0, slot)
    for idx in order:
        nodes = ui.dump()
        card_now = _card_by_key(nodes, key)
        icons_now = _action_icons(ui, card_now, nodes) if card_now is not None else []
        if idx >= len(icons_now):
            continue
        btn = icons_now[idx]
        before = btn.desc.strip()
        ui.tap_node(btn, wait=1.5)

        def settled(ns: list[UiNode], idx: int = idx, before: str = before) -> bool:
            if _has(ns, contains="复制链接"):
                return True
            card_n = _card_by_key(ns, key)
            if card_n is None:
                return True  # 打开了评论等新页面
            icons_n = _action_icons(ui, card_n, ns)
            return idx < len(icons_n) and icons_n[idx].desc.strip() != before  # 数字变了（点赞被切换）

        after = ui.wait_nodes(settled, timeout=6.0) or ui.dump()
        if _has(after, contains="复制链接"):
            _tap_copy_link(ui, after, key, idx, before)
            return idx
        _recover_after_wrong_tap(ui, key, idx, before)
    return None


def _share_posts(ui: DeviceUI, note, count: int = 10) -> None:
    """连续对 count 篇不同帖子点分享 → 复制链接（同一篇不重复分享）。

    分享图标的位置/顺序可能变动：首次在卡片操作栏里试探确认分享入口并记住序号，
    之后优先使用；若某篇换了位置会再次试探自动重新定位。
    """
    shared = 0
    seen: set[str] = set()
    swipes = 0
    slot: int | None = None
    while shared < count:
        target = _next_share_card(ui, ui.dump(), seen)
        if target is None:
            if swipes > 30:
                break
            ui.scroll_up(wait=1.0)
            swipes += 1
            continue
        card, icons = target
        seen.add(card.desc[:40])
        used = _share_one(ui, card, icons, slot)
        if used is None:
            continue  # 这篇没有分享入口，换下一篇
        slot = used
        shared += 1
        note(f"每周累计分享：已分享 {shared}/{count} 篇帖子")
    if shared < count:
        raise StepError(f"仅成功分享 {shared}/{count} 篇帖子")


# ---------------- 6. 一键领取 ----------------
def _claim_all(ui: DeviceUI, note) -> None:
    btn = None
    for _ in range(4):
        nodes = ui.dump()
        btn = _first(nodes, desc="一键领取", clickable=True) or _first(nodes, text="一键领取", clickable=True)
        if btn is not None:
            break
        ui.scroll_down(wait=0.8)
    if btn is None:
        raise StepError("会员中心未找到「一键领取」按钮")
    ui.tap_node(btn, wait=1.5)
    nodes = ui.wait_nodes(
        lambda ns: _has(ns, clickable=True, text="确认领取") or _has(ns, clickable=True, desc="确认领取")
        or _has(ns, contains="暂无可领取") or _has(ns, contains="没有可领取"),
        timeout=8.0,
    )
    if nodes is None:
        note("一键领取：没有出现确认弹窗（可能今天没有可领取的礼包）")
        return
    confirm = _first(nodes, clickable=True, text="确认领取") or _first(nodes, clickable=True, desc="确认领取")
    if confirm is None:
        note("一键领取：没有可领取的礼包")
        _dismiss_popup(ui)
        return
    ui.tap_node(confirm, wait=1.5)
    nodes = ui.wait_nodes(
        lambda ns: _has(ns, contains="成功领取") or _has(ns, contains="发放至")
        or _has(ns, clickable=True, text="关闭") or _has(ns, clickable=True, desc="关闭"),
        timeout=6.0,
    )
    if nodes is None:
        note("确认领取后未出现领取结果，继续检查领取状态")
        return
    text = next((n.label for n in nodes if "成功领取" in n.label or "发放至" in n.label), "")
    if text:
        note("一键领取：" + " ".join(text.split("\n"))[:80])
    close = _first(nodes, clickable=True, desc="关闭") or _first(nodes, clickable=True, text="关闭")
    if close is not None:
        ui.tap_node(close, wait=1.0)


if __name__ == "__main__":
    import sys

    from modules.settings.storage import load_profile, load_simulator

    _profile = load_profile()
    ok, _lines = run(
        load_simulator(),
        on_log=lambda m: print(m, flush=True),
        account=_profile.get("account", ""),
        password=_profile.get("password", ""),
    )
    sys.exit(0 if ok else 1)
