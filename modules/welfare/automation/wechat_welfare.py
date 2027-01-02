"""一念逍遥手游福利站（微信小程序）桌面自动化。

流程：打开微信 → 进入微信 → 打开桌面快捷方式（或微信链接）拉起小程序（未响应时清理小程序
容器重试，仍不行则在微信里搜索打开）→ 窗口置顶 → 福利 → 立即签到 → 一键领取 →
点页内返回箭头回小程序主页并重新进入福利页 → 逐个礼包确认「已领取」（未领取时重试一次）→ 全部关闭。
界面定位用窗口截图 + RapidOCR，点击用 pyautogui，均为本机桌面操作，不注入微信进程。
自动化需要电脑已安装并登录微信。
"""
from __future__ import annotations

import difflib
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Callable

import numpy as np
from PIL import ImageGrab

from .ocr import run_ocr
from .ui import AutomationStopped, RunControl

PLATFORM_NAME = "一念逍遥手游福利站"
SHORTCUT_NAME = "一念逍遥手游福利站"
WECHAT_MISSING_MSG = "自动化需要电脑下载微信"
WECHAT_LOGIN_MSG = "微信尚未登录，请先在电脑上登录微信后重试"
APPLET_URL = "weixin://launchapplet/?app_id=wxeee34e40e90274b7"
SEARCH_KEYWORD = "一念逍遥手游福利站小程序"

# 自动化任务 key → 福利模块「今日福利」里的任务标题
WELFARE_TASK_TITLES = {
    "sign": "每日签到",
    "weekly_first": "每周首签礼包",
    "week3": "周签到 3 日礼包",
    "week5": "周签到 5 日礼包",
}
# 任务 key → 签到福利页礼包行名称（OCR 文本）
GIFT_ROW_LABELS = {
    "sign": "每日签到礼包",
    "weekly_first": "每周首签礼包",
    "week3": "周签到3日礼包",
    "week5": "周签到5日礼包",
}
# 累计签到天数达到后才可领取的礼包：key → 所需天数
_WEEK_DAY_TASKS = {"week3": 3, "week5": 5}

_EXE_NAMES = ("weixin.exe", "wechat.exe")
_APPLET_PROCS = ("wechatappex.exe", "weixinappex.exe")


class StepError(RuntimeError):
    """自动化某一步失败（附带可读原因）。"""


def _sleep(control: RunControl | None, seconds: float) -> None:
    deadline = time.monotonic() + max(0.0, float(seconds))
    while True:
        if control is not None:
            control.checkpoint()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        time.sleep(min(0.1, remaining))


def _wait_for(fn, timeout: float, control: RunControl | None = None, interval: float = 0.4):
    deadline = time.monotonic() + timeout
    while True:
        if control is not None:
            control.checkpoint()
        value = fn()
        if value:
            return value
        if time.monotonic() >= deadline:
            return None
        _sleep(control, interval)


# ---------------- 进程 / 窗口 ----------------
def _proc_name(pid: int) -> str:
    try:
        import psutil
        return (psutil.Process(pid).name() or "").lower()
    except Exception:
        return ""


def _top_windows(visible_only: bool = True) -> list[tuple[int, str, int]]:
    import win32gui
    import win32process
    windows: list[tuple[int, str, int]] = []

    def collect(hwnd, _param):
        try:
            if visible_only and not win32gui.IsWindowVisible(hwnd):
                return True
            title = win32gui.GetWindowText(hwnd) or ""
            pid = win32process.GetWindowThreadProcessId(hwnd)[1]
            windows.append((hwnd, title, pid))
        except Exception:
            pass
        return True

    try:
        win32gui.EnumWindows(collect, None)
    except Exception:
        pass
    return windows


def _window_rect(hwnd: int) -> tuple[int, int, int, int]:
    import win32gui
    return win32gui.GetWindowRect(hwnd)


def _window_size(hwnd: int) -> tuple[int, int]:
    left, top, right, bottom = _window_rect(hwnd)
    return right - left, bottom - top


def _window_normal_size(hwnd: int) -> tuple[int, int]:
    """窗口还原后的尺寸：关闭到托盘时窗口最小化在 -32000，GetWindowRect 尺寸不可靠。"""
    try:
        import win32gui
        rc = win32gui.GetWindowPlacement(hwnd)[4]
        if rc and len(rc) == 4:
            return int(rc[2]) - int(rc[0]), int(rc[3]) - int(rc[1])
    except Exception:
        pass
    return 0, 0


def _plausible(hwnd: int, min_w: int = 240, min_h: int = 300) -> bool:
    try:
        w, h = _window_size(hwnd)
    except Exception:
        return False
    return w >= min_w and h >= min_h


def _is_tray_window(hwnd: int) -> bool:
    import win32gui
    try:
        cls = win32gui.GetClassName(hwnd) or ""
        title = win32gui.GetWindowText(hwnd) or ""
    except Exception:
        return True
    return "TrayIcon" in cls or "TrayIcon" in title


def _wechat_main_windows() -> list[int]:
    out = []
    for hwnd, _title, pid in _top_windows():
        if _proc_name(pid) in _EXE_NAMES and not _is_tray_window(hwnd) and _plausible(hwnd):
            out.append(hwnd)
    if out:
        return out
    # 关闭主窗口会收起到托盘（窗口隐藏但进程仍在），此时直接重新启动会弹出扫码登录窗，应优先唤起隐藏的主窗口
    import win32gui
    for hwnd, _title, pid in _top_windows(visible_only=False):
        if _proc_name(pid) not in _EXE_NAMES or _is_tray_window(hwnd):
            continue
        try:
            cls = win32gui.GetClassName(hwnd)
        except Exception:
            continue
        # 排除托盘图标消息窗等隐藏辅助窗口（Qt51514WxTrayIconMessageWindowClass 尺寸也很大）
        if "QWindowIcon" not in cls and cls != "WeChatMainWndForPC":
            continue
        if _wechat_ready(hwnd):
            out.append(hwnd)
    return out


def _wechat_main_window() -> int:
    wins = _wechat_main_windows()
    if not wins:
        return 0
    wins.sort(key=lambda h: _window_size(h)[0] * _window_size(h)[1], reverse=True)
    return wins[0]


def _mini_program_windows() -> list[tuple[int, int]]:
    """标题匹配「一念逍遥 / 福利站」的微信小程序窗口 (hwnd, pid)。"""
    out = []
    for hwnd, title, pid in _top_windows():
        if _proc_name(pid) not in _APPLET_PROCS:
            continue
        if not _plausible(hwnd):
            continue
        if "一念逍遥" in title or "福利站" in title:
            out.append((hwnd, pid))
    return out


def _mini_program_window() -> int:
    wins = _mini_program_windows()
    if not wins:
        return 0
    wins.sort(key=lambda item: _window_size(item[0])[0] * _window_size(item[0])[1], reverse=True)
    return wins[0][0]


def _bring_to_front(hwnd: int) -> None:
    import win32con
    import win32gui
    try:
        if win32gui.IsIconic(hwnd):
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        elif not win32gui.IsWindowVisible(hwnd):
            win32gui.ShowWindow(hwnd, win32con.SW_SHOW)
        win32gui.SetWindowPos(hwnd, win32con.HWND_TOPMOST, 0, 0, 0, 0,
                              win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_SHOWWINDOW)
    except Exception:
        return
    try:
        win32gui.SetForegroundWindow(hwnd)
    except Exception:
        try:
            import win32api
            win32api.keybd_event(win32con.VK_MENU, 0, 0, 0)
            win32api.keybd_event(win32con.VK_MENU, 0, win32con.KEYEVENTF_KEYUP, 0)
            win32gui.SetForegroundWindow(hwnd)
        except Exception:
            pass


def _ensure_on_screen(hwnd: int) -> None:
    """窗口超出所在显示器工作区时把它挪回屏幕内并缩到可见范围，保证点击位置可命中。"""
    import win32api
    import win32con
    import win32gui
    try:
        left, top, right, bottom = win32gui.GetWindowRect(hwnd)
        w, h = right - left, bottom - top
        monitor = win32api.MonitorFromWindow(hwnd, win32con.MONITOR_DEFAULTTONEAREST)
        work = win32api.GetMonitorInfo(monitor).get("Work")
        if not work:
            return
        wx, wy, wr, wb = work
        new_w, new_h = min(w, wr - wx), min(h, wb - wy)
        new_x = min(max(left, wx), wr - new_w)
        new_y = min(max(top, wy), wb - new_h)
        if (new_x, new_y, new_w, new_h) != (left, top, w, h):
            win32gui.SetWindowPos(hwnd, win32con.HWND_TOPMOST, new_x, new_y, new_w, new_h,
                                  win32con.SWP_SHOWWINDOW)
    except Exception:
        pass


# ---------------- 微信 / 快捷方式发现 ----------------
def _wechat_processes() -> list[tuple[int, str]]:
    out: list[tuple[int, str]] = []
    try:
        import psutil
    except Exception:
        return out
    for proc in psutil.process_iter(["pid", "name", "exe"]):
        try:
            if (proc.info.get("name") or "").lower() in _EXE_NAMES:
                out.append((int(proc.info["pid"]), str(proc.info.get("exe") or "")))
        except Exception:
            continue
    return out


def _exe_candidates(raw: str) -> list[Path]:
    text = (raw or "").strip().strip('"')
    if not text:
        return []
    text = text.split(",")[0].strip().strip('"')  # DisplayIcon 可能是 "路径,0"
    p = Path(text)
    if p.suffix.lower() == ".exe":
        return [p]
    return [p, p / "Weixin.exe", p / "WeChat.exe"]


def _common_install_dirs() -> list[Path]:
    try:
        import win32api
        import win32con
        drives = [d for d in win32api.GetLogicalDriveStrings().split("\x00") if d]
        fixed = [d.rstrip("\\/") for d in drives if win32api.GetDriveType(d) == win32con.DRIVE_FIXED]
    except Exception:
        fixed = ["C:"]
    dirs: list[Path] = []
    for drive in fixed:
        for rel in (
            r"Program Files\Tencent\Weixin",
            r"Program Files (x86)\Tencent\Weixin",
            r"Program Files\Tencent\WeChat",
            r"Program Files (x86)\Tencent\WeChat",
            r"Tencent\Weixin",
            r"Tencent\WeChat",
        ):
            dirs.append(Path(drive + "\\" + rel))
    return dirs


def find_wechat_exe() -> str:
    """定位电脑上的微信可执行文件；未安装时返回空字符串。"""
    for _pid, exe in _wechat_processes():
        if exe and Path(exe).is_file():
            return exe
    import winreg
    raw_paths: list[str] = []
    for hive, sub in (
        (winreg.HKEY_CURRENT_USER, r"Software\Tencent\Weixin"),
        (winreg.HKEY_CURRENT_USER, r"Software\Tencent\WeChat"),
        (winreg.HKEY_LOCAL_MACHINE, r"Software\Tencent\Weixin"),
        (winreg.HKEY_LOCAL_MACHINE, r"Software\Tencent\WeChat"),
        (winreg.HKEY_LOCAL_MACHINE, r"Software\WOW6432Node\Tencent\Weixin"),
        (winreg.HKEY_LOCAL_MACHINE, r"Software\WOW6432Node\Tencent\WeChat"),
    ):
        try:
            key = winreg.OpenKey(hive, sub)
        except OSError:
            continue
        for value_name in ("InstallPath", "InstallDir"):
            try:
                value = winreg.QueryValueEx(key, value_name)[0]
            except OSError:
                continue
            if isinstance(value, str):
                raw_paths.append(value)
    for root_name in (
        r"Software\Microsoft\Windows\CurrentVersion\Uninstall",
        r"Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall",
    ):
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                root = winreg.OpenKey(hive, root_name)
                count = winreg.QueryInfoKey(root)[0]
            except OSError:
                continue
            for index in range(count):
                try:
                    sub = winreg.EnumKey(root, index)
                    sk = winreg.OpenKey(root, sub)
                    display = str(winreg.QueryValueEx(sk, "DisplayName")[0])
                except OSError:
                    continue
                if not any(tag in display for tag in ("微信", "WeChat", "Weixin")):
                    continue
                for value_name in ("DisplayIcon", "InstallLocation"):
                    try:
                        value = winreg.QueryValueEx(sk, value_name)[0]
                    except OSError:
                        continue
                    if isinstance(value, str):
                        raw_paths.append(value)
    for raw in raw_paths:
        for cand in _exe_candidates(raw):
            try:
                if cand.is_file() and cand.name.lower() in _EXE_NAMES:
                    return str(cand)
            except OSError:
                continue
    for root in _common_install_dirs():
        for name in ("Weixin.exe", "WeChat.exe"):
            cand = root / name
            try:
                if cand.is_file():
                    return str(cand)
            except OSError:
                continue
    return ""


def desktop_dirs() -> list[Path]:
    home = Path.home()
    dirs = [
        home / "OneDrive" / "Desktop",
        home / "OneDrive" / "桌面",
        home / "Desktop",
        home / "桌面",
    ]
    public = os.environ.get("PUBLIC")
    if public:
        dirs.append(Path(public) / "Desktop")
    seen: list[Path] = []
    for d in dirs:
        try:
            if d.is_dir() and d not in seen:
                seen.append(d)
        except OSError:
            continue
    return seen


def find_shortcut() -> str:
    """自动查找桌面上的「一念逍遥手游福利站」快捷方式（.lnk），找不到返回空串。"""
    for folder in desktop_dirs():
        try:
            matches = sorted(folder.glob(f"*{SHORTCUT_NAME}*.lnk"))
        except OSError:
            continue
        if matches:
            return str(matches[0])
    return ""


# ---------------- 截图 / OCR / 点击 ----------------
def _ocr_items(img) -> list[tuple[str, tuple[int, int]]]:
    try:
        result = run_ocr(np.asarray(img)[:, :, ::-1])
    except Exception:
        return []
    items: list[tuple[str, tuple[int, int]]] = []
    for box, text, _score in result or []:
        xs = [float(pt[0]) for pt in box]
        ys = [float(pt[1]) for pt in box]
        items.append((str(text).strip(), (int((min(xs) + max(xs)) / 2), int((min(ys) + max(ys)) / 2))))
    return items


def _norm_text(text: str) -> str:
    return re.sub(r"[\s·・.,，。:：!！?？()（）\[\]【】\-—_]", "", text or "")


def _find(items, target: str, *, bottom: bool = False) -> tuple[int, int] | None:
    """定位文字中心：精确匹配优先，其次容忍个别字误读的相似匹配。"""
    t = _norm_text(target)
    exact = []
    best = None
    best_score = 0.0
    for text, pt in items:
        cand = _norm_text(text)
        if not cand:
            continue
        if cand == t:
            exact.append(pt)
            continue
        if len(cand) >= 3 and len(t) >= 3:
            ratio = difflib.SequenceMatcher(None, cand, t).ratio()
            if ratio >= 0.66 and ratio > best_score:
                best_score, best = ratio, pt
    if exact:
        return max(exact, key=lambda p: p[1]) if bottom else exact[0]
    return best


def _snap(hwnd: int):
    _bring_to_front(hwnd)
    try:
        rect = _window_rect(hwnd)
        img = ImageGrab.grab(bbox=rect, all_screens=True).convert("RGB")
    except Exception as exc:  # noqa: BLE001 - 截图失败视为页面不可用
        raise StepError(f"窗口截图失败：{exc}")
    return rect, _ocr_items(img)


def _click(rect, point, control: RunControl | None) -> None:
    if control is not None:
        control.checkpoint()
    import pyautogui
    pyautogui.click(int(rect[0] + point[0]), int(rect[1] + point[1]))


def _launch_wechat(exe: str) -> None:
    subprocess.Popen([exe], cwd=str(Path(exe).parent))


def _open_applet(shortcut: str, note) -> None:
    target = shortcut if shortcut and Path(shortcut).is_file() else find_shortcut()
    if target:
        note(f"点击快捷方式：{Path(target).name}")
        try:
            os.startfile(target)
            return
        except OSError as exc:
            note(f"快捷方式打开失败：{exc}")
    note("通过微信链接打开小程序")
    try:
        os.startfile(APPLET_URL)
    except OSError as exc:
        raise StepError(f"未能打开快捷方式或微信小程序链接：{exc}")


def _set_clipboard(text: str) -> bool:
    import win32clipboard
    import win32con
    deadline = time.monotonic() + 2.0
    while True:
        try:
            win32clipboard.OpenClipboard()
        except Exception:
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.1)
            continue
        try:
            win32clipboard.EmptyClipboard()
            win32clipboard.SetClipboardText(text, win32con.CF_UNICODETEXT)
            return True
        except Exception:
            return False
        finally:
            try:
                win32clipboard.CloseClipboard()
            except Exception:
                pass


def _kill_applet_containers(note) -> None:
    """结束卡住的小程序容器进程；微信再次打开小程序时会自动拉起新的容器。"""
    try:
        import psutil
    except Exception:
        return
    pids: list[int] = []
    for proc in psutil.process_iter(["pid", "name"]):
        try:
            if (proc.info.get("name") or "").lower() in _APPLET_PROCS:
                pids.append(int(proc.info["pid"]))
                proc.terminate()
        except Exception:
            continue
    if not pids:
        return
    deadline = time.monotonic() + 1.5
    while time.monotonic() < deadline:
        if not _pids_running(pids):
            break
        time.sleep(0.15)
    for pid in pids:
        try:
            proc = psutil.Process(pid)
            if proc.is_running():
                proc.kill()
        except Exception:
            continue
    note("已清理卡住的小程序进程")


def _pids_running(pids: list[int]) -> bool:
    try:
        import psutil
    except Exception:
        return False
    for pid in pids:
        try:
            if psutil.Process(pid).is_running():
                return True
        except Exception:
            continue
    return False


def _open_applet_via_search(main_hwnd: int, note, control: RunControl | None) -> int:
    """快捷方式/协议唤起失败时，在微信主窗口搜索小程序并点击搜一搜里的小程序结果。"""
    import pyautogui
    target_norm = _norm_text(PLATFORM_NAME)
    rect, items = (0, 0, 0, 0), []
    searched = False
    for attempt in range(2):
        _bring_to_front(main_hwnd)
        _sleep(control, 0.5)
        pyautogui.hotkey("ctrl", "f")
        _sleep(control, 0.6)
        pyautogui.hotkey("ctrl", "a")
        if attempt:
            pyautogui.press("delete")
            _sleep(control, 0.3)
        if not _set_clipboard(SEARCH_KEYWORD):
            raise StepError("写入剪贴板失败，无法在微信中搜索小程序")
        pyautogui.hotkey("ctrl", "v")
        _sleep(control, 0.9)
        # 粘贴关键词后还需回车才会真正发起搜索；首次回车有时只确认输入，再确认一次避免空等
        for _press in range(2):
            pyautogui.press("enter")
            _sleep(control, 1.4)
            rect, items = _snap(main_hwnd)
            width = rect[2] - rect[0]
            right_items = [(t, p) for t, p in items if p[0] > width * 0.5]
            if any(_norm_text(t) == target_norm for t, _p in right_items):
                searched = True
                break
        if searched:
            break
    if not searched:
        raise StepError("未能在微信搜索到小程序「一念逍遥手游福利站」")
    note("在微信中搜索「一念逍遥手游福利站」")
    for _ in range(3):
        rect, items = _snap(main_hwnd)
        width = rect[2] - rect[0]
        right_items = [(t, p) for t, p in items if p[0] > width * 0.5]
        labels = [pt for text, pt in right_items if _norm_text(text).startswith("小程序")]
        exact = [pt for text, pt in right_items if _norm_text(text) == target_norm]
        choice = None
        for pt in exact:
            if any(0 < lp[1] - pt[1] <= 90 and abs(lp[0] - pt[0]) <= 260 for lp in labels):
                choice = pt
                break
        if choice is None and exact:
            choice = min(exact, key=lambda p: p[1])
        if choice is not None:
            note("点击搜索结果中的小程序")
            _click(rect, choice, control)
            mini = _wait_for(_mini_program_window, 12, control, interval=0.6) or 0
            if mini:
                return mini
        else:
            _sleep(control, 1.5)
    return 0


# ---------------- 流程步骤 ----------------
def _wechat_ready(hwnd: int) -> bool:
    """登录后的微信主界面窗口明显大于「进入微信」确认窗（442×581）。"""
    try:
        w, h = _window_size(hwnd)
    except Exception:
        return False
    if w >= 600 and h >= 600:
        return True
    # 窗口关闭到托盘/最小化时当前尺寸不可靠，按还原后的尺寸判断
    try:
        import win32gui
        if win32gui.IsIconic(hwnd) or not win32gui.IsWindowVisible(hwnd):
            w, h = _window_normal_size(hwnd)
            return w >= 600 and h >= 600
    except Exception:
        pass
    return False


def _ready_main_window() -> int:
    for hwnd in _wechat_main_windows():
        if _wechat_ready(hwnd):
            return hwnd
    return 0


def _enter_wechat(hwnd: int, note, control: RunControl | None) -> int:
    """进入微信主界面，返回登录后的主窗口句柄（点「进入微信」后微信会重建主窗口）。"""
    _bring_to_front(hwnd)
    _sleep(control, 0.6)
    clicked = False
    for _ in range(3):
        hwnd = _wechat_main_window() or hwnd
        if _wechat_ready(hwnd):
            break
        try:
            rect = _window_rect(hwnd)
            img = ImageGrab.grab(bbox=rect, all_screens=True).convert("RGB")
        except Exception:
            hwnd = _wait_for(_ready_main_window, 10, control) or _wechat_main_window() or hwnd
            continue
        items = _ocr_items(img)
        btn = _find(items, "进入微信")
        if btn is not None:
            note("点击「进入微信」")
            _click(rect, btn, control)
            clicked = True
            _sleep(control, 2.0)
            hwnd = _wait_for(_ready_main_window, 15, control) or _wechat_main_window() or hwnd
            continue
        if _find(items, "扫码登录") or _find(items, "仅传输文件"):
            raise StepError(WECHAT_LOGIN_MSG)
        break
    else:
        raise StepError("未能进入微信")
    if clicked and not _wechat_ready(hwnd):
        raise StepError("未能进入微信")
    if clicked:
        note("已进入微信")
        # 主界面刚加载完成时协议跳转可能被微信忽略，稍等界面稳定
        _sleep(control, 1.5)
    return hwnd


def _wait_page(hwnd: int, markers, timeout: float, control: RunControl | None):
    deadline = time.monotonic() + timeout
    while True:
        rect, items = _snap(hwnd)
        if any(_find(items, marker) is not None for marker in markers):
            return rect, items
        if time.monotonic() >= deadline:
            return rect, items
        _sleep(control, 0.8)


def _on_sign_page(items) -> bool:
    return any(_find(items, m) is not None for m in ("签到福利", "立即签到", "已签到"))


def _on_mini_home(items) -> bool:
    if _find(items, "福利", bottom=True) is None:
        return False
    return any(_find(items, m) is not None for m in ("百宝箱", "微社区", "宗门查询"))


def _back_arrow_point(rect) -> tuple[int, int]:
    """小程序页内左上角返回箭头（无文字，按窗口比例定位）。"""
    w, h = rect[2] - rect[0], rect[3] - rect[1]
    return int(round(w * 0.068)), int(round(h * 0.052))


def _back_to_home(hwnd: int, control: RunControl | None):
    """点页内返回箭头回小程序主页（「开启提醒」覆盖层也会随之关闭）。"""
    rect, items = _snap(hwnd)
    for _ in range(4):
        if _on_mini_home(items):
            return rect, items
        _click(rect, _back_arrow_point(rect), control)
        _sleep(control, 1.2)
        rect, items = _snap(hwnd)
    if _on_mini_home(items):
        return rect, items
    raise StepError("未能返回小程序主页")


def _enter_welfare_page(hwnd: int, note, control: RunControl | None):
    """确保停留在签到福利页：不在主页先返回主页，再点底部「福利」进入。"""
    rect, items = _snap(hwnd)
    if _on_sign_page(items):
        return rect, items
    rect, items = _back_to_home(hwnd, control)
    for _ in range(3):
        btn = _find(items, "福利", bottom=True)
        if btn is not None:
            note("进入福利页")
            _click(rect, btn, control)
            _sleep(control, 1.5)
            rect, items = _snap(hwnd)
            if _on_sign_page(items):
                return rect, items
            continue
        rect, items = _snap(hwnd)
    raise StepError("未能进入签到福利页")


def _row_point(items, label: str) -> tuple[int, int] | None:
    target = _norm_text(label)
    exact = [pt for text, pt in items if _norm_text(text) == target]
    if exact:
        return exact[0]
    # 四个礼包行名两两很相似（「每日签到礼包」与「每周首签礼包」相似度 0.667），
    # 绝不能用宽松模糊匹配串到别的礼包行，否则会把别行的「已领取」误判成本行状态
    other_rows = {_norm_text(value) for value in GIFT_ROW_LABELS.values()}
    best = None
    best_score = 0.0
    for text, pt in items:
        cand = _norm_text(text)
        if not cand or cand in other_rows or len(cand) < 3 or len(target) < 3:
            continue
        ratio = difflib.SequenceMatcher(None, cand, target).ratio()
        if ratio >= 0.8 and ratio > best_score:
            best_score, best = ratio, pt
    return best


def _row_gift_status(items, label: str) -> tuple[str | None, tuple[int, int] | None]:
    """礼包行右侧同一行的状态：返回 ('已领取' / '领取' / None, 状态文字中心点)。"""
    point = _row_point(items, label)
    if point is None:
        return None, None
    lx, ly = point
    best = None
    best_key = None
    for text, pt in items:
        t = _norm_text(text)
        if t in ("已领取", "已领完"):
            status = "已领取"
        elif t == "领取":
            status = "领取"
        else:
            continue
        if pt[0] <= lx + 20 or abs(pt[1] - ly) > 42:
            continue
        key = (abs(pt[1] - ly), pt[0])
        if best_key is None or key < best_key:
            best_key, best = key, (status, pt)
    return best if best is not None else (None, None)


def _signed_days(items) -> int | None:
    """本周已累计签到天数（本周已签到 N 天）。"""
    for text, _pt in items:
        m = re.search(r"本周已签到\s*(\d+)\s*天", text)
        if m:
            return int(m.group(1))
    return None


def _check_gifts(items, pending):
    done: list[tuple[str, str]] = []
    left: list[tuple[str, str]] = []
    for key, title in pending:
        status, _pt = _row_gift_status(items, GIFT_ROW_LABELS[key])
        if status == "已领取":
            done.append((key, title))
        else:
            left.append((key, title))
    return done, left


def _do_daily_sign(hwnd: int, rect, items, note, control: RunControl | None):
    """点击「立即签到」；返回 (rect, items, 本次是否实际执行了签到)。"""
    sign_btn = _find(items, "立即签到")
    if sign_btn is None or _find(items, "已签到") is not None:
        note("今日已签到，无需重复签到")
        return rect, items, False
    note("点击「立即签到」")
    _click(rect, sign_btn, control)
    _sleep(control, 1.5)
    rect, items = _snap(hwnd)
    if _find(items, "已签到") is None and _find(items, "签到成功") is None:
        sign_btn = _find(items, "立即签到")
        if sign_btn is not None:
            _click(rect, sign_btn, control)
            _sleep(control, 1.5)
            rect, items = _snap(hwnd)
    if _find(items, "已签到") is None and _find(items, "签到成功") is None:
        raise StepError("每日签到未成功")
    note("每日签到成功")
    return rect, items, True


def _claim_and_reenter(hwnd: int, rect, items, note, control: RunControl | None):
    """点「一键领取」→ 点页内返回箭头回主页 → 重新进入福利页并返回最新截图 OCR。"""
    claim = _find(items, "一键领取")
    if claim is None:
        rect, items = _snap(hwnd)
        claim = _find(items, "一键领取")
    if claim is not None:
        note("点击「一键领取」")
        _click(rect, claim, control)
        _sleep(control, 4.5)
    _back_to_home(hwnd, control)
    return _enter_welfare_page(hwnd, note, control)


def _run_welfare_page(hwnd: int, note, task_done, control: RunControl | None,
                      skip: set[str] | None = None, on_week_days=None) -> list[str]:
    """执行签到、领取并逐项确认礼包「已领取」。返回重试后仍未完成的任务标题列表。"""
    skip = set(skip or ())
    pending = [(key, title) for key, title in WELFARE_TASK_TITLES.items() if key not in skip]
    markers = ("福利", "立即签到", "已签到", "签到福利")
    rect, items = _wait_page(hwnd, markers, 20, control)
    if not any(_find(items, m) is not None for m in markers):
        raise StepError("小程序页面加载超时")

    def report_days(snapshot) -> None:
        if on_week_days is not None:
            value = _signed_days(snapshot)
            if value is not None:
                on_week_days(value)

    rect, items = _enter_welfare_page(hwnd, note, control)
    report_days(items)
    rect, items, signed_now = _do_daily_sign(hwnd, rect, items, note, control)
    report_days(items)
    if not pending:
        return []

    def absorb(snapshot, left_items):
        done, remain = _check_gifts(snapshot, left_items)
        for key, title in done:
            note(f"{title}：已领取")
            task_done(key)
        return remain

    def day_done(snapshot):
        return _row_gift_status(snapshot, GIFT_ROW_LABELS["sign"])[0] == "已领取"

    def finish(snapshot, left_items):
        days = _signed_days(snapshot)
        failed_titles: list[str] = []
        for key, title in left_items:
            need = _WEEK_DAY_TASKS.get(key)
            if need is not None and (days is None or days < need):
                if days is None:
                    note(f"{title}：尚未达到累计签到天数，暂不能领取，跳过该任务")
                else:
                    note(f"{title}：本周已签到 {days} 天，未满 {need} 天，暂不能领取，跳过该任务")
                continue
            note(f"{title}：仍未变为「已领取」，停止该任务")
            failed_titles.append(title)
        return failed_titles

    left = absorb(items, pending)
    if not left:
        return []
    # 本次刚点过签到会让每日签到礼包自动变成「已领取」，此时其余礼包仍需一键领取，
    # 不能当作「今日任务已完成」跳过；只有进入页面时就已领取才算今天已完成
    if not signed_now and day_done(items):
        note("每日签到礼包已领取，今日任务已完成；直接检查其余任务状态")
        return finish(items, left)

    for attempt in range(2):
        if attempt == 0:
            note("返回小程序主页并重新进入福利页，确认礼包领取状态")
        else:
            note("礼包仍未「已领取」，再次点击「一键领取」重试")
        rect, items = _claim_and_reenter(hwnd, rect, items, note, control)
        report_days(items)
        left = absorb(items, left)
        if not left:
            return []
        if not signed_now and day_done(items):
            note("每日签到礼包已领取，今日任务已完成；直接检查其余任务状态")
            return finish(items, left)

    return finish(items, left)


def _close_mini_program(note) -> None:
    import win32con
    import win32gui
    wins = _mini_program_windows()
    if not wins:
        return
    pids = set()
    for hwnd, pid in wins:
        try:
            win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
            pids.add(pid)
        except Exception:
            pass
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        if not _mini_program_windows():
            note("已关闭小程序窗口")
            return
        time.sleep(0.15)
    try:
        import psutil
        for pid in pids:
            try:
                proc = psutil.Process(pid)
                if (proc.name() or "").lower() in _APPLET_PROCS:
                    proc.terminate()
            except Exception:
                pass
    except Exception:
        pass
    note("已关闭小程序窗口")


def _wechat_initial_state(hwnd: int) -> str:
    """运行前微信主窗口状态：normal / minimized（任务栏最小化）/ tray（关闭到托盘）。"""
    try:
        import win32con
        import win32gui
        visible = bool(win32gui.IsWindowVisible(hwnd))
        iconic = bool(win32gui.IsIconic(hwnd))
        exstyle = int(win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE))
        owner = win32gui.GetWindow(hwnd, win32con.GW_OWNER)
    except Exception:
        return "normal"
    if not visible:
        return "tray"
    if iconic:
        # 关闭到托盘时窗口仍处于最小化，但会从任务栏移除（TOOLWINDOW 或挂到辅助窗下）
        if exstyle & win32con.WS_EX_TOOLWINDOW or owner:
            return "tray"
        return "minimized"
    return "normal"


def _restore_wechat_tray(note) -> None:
    """把微信恢复为关闭到托盘的状态：还原窗口后像点×一样发送关闭消息。"""
    import win32con
    import win32gui
    hwnd = _wechat_main_window()
    if not hwnd:
        return
    try:
        if win32gui.IsIconic(hwnd):
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        elif not win32gui.IsWindowVisible(hwnd):
            win32gui.ShowWindow(hwnd, win32con.SW_SHOW)
        time.sleep(0.4)
        hwnd = _wechat_main_window() or hwnd
        win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
        time.sleep(1.0)
    except Exception:
        return
    if _wechat_processes():
        note("已将微信恢复为托盘状态")
    else:
        note("已关闭微信")


def _restore_wechat_minimized(note) -> None:
    """把微信恢复为任务栏最小化状态。"""
    import win32con
    import win32gui
    hwnd = _wechat_main_window()
    if not hwnd:
        return
    try:
        if not win32gui.IsIconic(hwnd):
            win32gui.ShowWindow(hwnd, win32con.SW_MINIMIZE)
        note("已将微信恢复为任务栏最小化")
    except Exception:
        pass


def _close_wechat(note) -> None:
    import win32con
    import win32gui
    hwnd = _wechat_main_window()
    if hwnd:
        try:
            win32gui.PostMessage(hwnd, win32con.WM_CLOSE, 0, 0)
        except Exception:
            pass
        time.sleep(1.0)
    procs = _wechat_processes()
    if not procs:
        note("已关闭微信")
        return
    try:
        import psutil
        for pid, _exe in procs:
            try:
                proc = psutil.Process(pid)
                if (proc.name() or "").lower() in _EXE_NAMES:
                    proc.terminate()
            except Exception:
                pass
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and _wechat_processes():
            time.sleep(0.15)
        for pid, _exe in _wechat_processes():
            try:
                psutil.Process(pid).kill()
            except Exception:
                pass
    except Exception:
        pass
    note("已关闭微信")


def run(
    shortcut: str = "",
    *,
    on_log: Callable[[str], None] | None = None,
    on_task: Callable[[str], None] | None = None,
    on_week_days: Callable[[int], None] | None = None,
    control: RunControl | None = None,
    skip_tasks: set[str] | None = None,
) -> tuple[bool, list[str]]:
    """执行一遍一念逍遥手游福利站的小程序任务。返回 (是否成功, 日志行)。

    on_task(key) 在礼包确认「已领取」时回调，key 见 WELFARE_TASK_TITLES。
    on_week_days(days) 在读到「本周已签到 N 天」时回调。
    skip_tasks 中的任务 key 已在当前周期完成记录中，不再验证与执行；
    其中「每日签到」已有今日完成记录时，小程序端今天视为全部完成，直接跳过。
    control 用于暂停 / 继续 / 停止；停止时抛出 AutomationStopped 并返回「已手动停止」。
    结束后关闭小程序窗口，并把微信还原为运行前的状态（关闭 / 任务栏最小化 / 托盘）。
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
    if "sign" in skip:
        note("一念逍遥手游福利站：今日每日签到已完成，其余任务无需自动化，跳过")
        return True, lines

    exe = find_wechat_exe()
    if not exe:
        note(WECHAT_MISSING_MSG)
        return False, lines

    ok = False
    outcome = "执行失败"
    restore_state = "closed"
    try:
        if control is not None:
            control.checkpoint()
        had_wechat = bool(_wechat_processes())
        main_hwnd = _wechat_main_window()
        if not had_wechat:
            note("正在打开微信…")
            try:
                _launch_wechat(exe)
            except OSError as exc:
                raise StepError(f"微信启动失败：{exc}")
            restore_state = "closed"
            main_hwnd = _wait_for(_wechat_main_window, 25, control) or 0
            if not main_hwnd:
                raise StepError("未能打开微信窗口，请确认微信可正常启动")
        elif not main_hwnd:
            restore_state = "unknown"
            note("正在唤起微信窗口…")
            try:
                _launch_wechat(exe)
            except OSError as exc:
                raise StepError(f"微信启动失败：{exc}")
            main_hwnd = _wait_for(_wechat_main_window, 15, control) or 0
            if not main_hwnd:
                raise StepError("未能打开微信窗口，请确认微信可正常启动")
        else:
            restore_state = _wechat_initial_state(main_hwnd)
            note("微信已在运行")
        main_hwnd = _enter_wechat(main_hwnd, note, control)

        mini_hwnd = _mini_program_window()
        if mini_hwnd:
            note("小程序窗口已在，直接切换")
        else:
            _open_applet(shortcut, note)
            mini_hwnd = _wait_for(_mini_program_window, 12, control, interval=0.6) or 0
            if not mini_hwnd:
                note("小程序窗口未出现，清理卡住的小程序进程后重试…")
                _kill_applet_containers(note)
                _open_applet(shortcut, note)
                mini_hwnd = _wait_for(_mini_program_window, 15, control, interval=0.6) or 0
            if not mini_hwnd:
                note("快捷方式未能拉起小程序，改为在微信中搜索打开…")
                mini_hwnd = _open_applet_via_search(main_hwnd, note, control) or 0
            if not mini_hwnd:
                raise StepError("未能打开「一念逍遥手游福利站」小程序，请检查快捷方式或微信登录状态")
            note("已打开小程序「一念逍遥手游福利站」")
        _ensure_on_screen(mini_hwnd)
        _bring_to_front(mini_hwnd)
        _sleep(control, 0.8)
        failed = _run_welfare_page(mini_hwnd, note, task_done, control, skip, on_week_days)
        if failed:
            outcome = f"一念逍遥手游福利站：未完成任务：{'、'.join(failed)}"
            ok = False
        else:
            outcome = "一念逍遥手游福利站：福利站任务已完成"
            ok = True
    except AutomationStopped:
        outcome = "已手动停止"
    except StepError as exc:
        outcome = f"执行中断：{exc}"
    except Exception as exc:  # noqa: BLE001 - 自动化入口：任何异常都转成失败结果
        outcome = f"执行异常：{exc}"
    finally:
        _close_mini_program(note)
        if restore_state == "closed":
            _close_wechat(note)
        elif restore_state == "tray":
            _restore_wechat_tray(note)
        elif restore_state == "minimized":
            _restore_wechat_minimized(note)
        else:
            note("微信为运行前已打开，保持原状")
    note(outcome)
    return ok, lines
