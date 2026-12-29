"""从 0 进入域外古路挑战主界面。

流程：自动启动模拟器并打开一念逍遥 → 未登录时账密登录 → 点击「踏入仙途」进入游戏主界面 →
在主界面向右滑动（界面内容向左移动）展开入口 → 点击「虚天之门」→ 点击「域外古路」→
等待挑战主界面（出现「前往挑战」/「自动挑战」按钮）。
"""
from __future__ import annotations

from modules.welfare.automation import xian_codes as xc
from modules.welfare.automation.ui import DeviceUI

from .templates import TemplateMatcher, to_bgr

# 主界面右滑起点与终点（按屏幕宽高比例换算）：手指从左往右滑，界面内容向左移动
SWIPE_FROM = (0.19, 0.50)
SWIPE_TO = (0.81, 0.50)
SWIPE_DURATION_MS = 500


def at_challenge_main(screen, matcher: TemplateMatcher) -> bool:
    """是否已在域外古路挑战主界面（出现「前往挑战」或「自动挑战」按钮）。"""
    if screen is None:
        return False
    if matcher.safe(screen, "btn_challenge.png", min_conf=0.8, min_bright=20)[0]:
        return True
    return bool(matcher.safe(screen, "btn_auto.png", min_conf=0.75, min_bright=40)[0])


def grab_bgr(ui: DeviceUI):
    img = ui.screenshot()
    if img is None:
        return None
    return to_bgr(img)


def _wait_challenge(ui: DeviceUI, matcher: TemplateMatcher, timeout: float = 15.0) -> bool:
    deadline = ui.now() + timeout
    last_idle_key = None
    while True:
        ui.checkpoint()
        img = ui.screenshot()
        key = ui._last_frame_bytes
        if img is not None and (key is None or key != last_idle_key):
            if at_challenge_main(to_bgr(img), matcher):
                return True
            last_idle_key = key
        if ui.now() >= deadline:
            return False
        ui.sleep(0.5)


def to_challenge_main(ui: DeviceUI, matcher: TemplateMatcher, account: str, password: str, note) -> None:
    """把界面从任意状态带到域外古路挑战主界面。"""
    if at_challenge_main(grab_bgr(ui), matcher):
        note("已在域外古路挑战主界面")
        return
    xc._recover_to_game(ui, account, password, note)

    deadline = ui.now() + 45.0
    last_idle_key = None
    while ui.now() < deadline:
        ui.checkpoint()
        img = ui.screenshot()
        key = ui._last_frame_bytes
        if img is None:
            last_idle_key = None
            ui.sleep(0.4)
            continue
        if key is not None and key == last_idle_key:
            ui.sleep(0.8)
            continue
        last_idle_key = None
        if at_challenge_main(to_bgr(img), matcher):
            note("已进入域外古路挑战主界面")
            return
        items = xc._ocr_items(ui, img=img)

        guolu = xc._find(items, "域外古路")
        if guolu is not None:
            note("点击「域外古路」")
            ui.tap(guolu[0], guolu[1], wait=2.0)
            if _wait_challenge(ui, matcher, timeout=15.0):
                note("已进入域外古路挑战主界面")
                return
            continue

        xutian = xc._find(items, "虚天之门")
        if xutian is not None:
            note("点击「虚天之门」")
            ui.tap(xutian[0], xutian[1], wait=2.0)
            if xc._wait_screen(ui, lambda it: xc._find(it, "域外古路") is not None, timeout=12.0) is None:
                note("「虚天之门」页面加载超时，重试")
            continue

        if xc._is_avatar_menu(items) or xc._is_code_dialog(items):
            ui.back(wait=1.0)
            continue

        if xc._is_main(items):
            note("在主界面向右滑动，展开入口")
            x1, y1 = int(ui.width * SWIPE_FROM[0]), int(ui.height * SWIPE_FROM[1])
            x2, y2 = int(ui.width * SWIPE_TO[0]), int(ui.height * SWIPE_TO[1])
            ui.swipe(x1, y1, x2, y2, SWIPE_DURATION_MS, wait=1.5)
            found = xc._wait_screen(
                ui,
                lambda it: xc._find(it, "虚天之门") is not None or xc._find(it, "域外古路") is not None,
                timeout=6.0,
            )
            if found is None:
                note("滑动后未识别到「虚天之门」，重试")
            continue

        last_idle_key = key
        ui.sleep(0.8)
    raise xc.StepError("未能进入域外古路挑战主界面")
