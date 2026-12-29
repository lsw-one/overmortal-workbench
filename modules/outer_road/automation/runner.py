"""域外古路自动托管：ADB 截图 + OpenCV 模板匹配，自动挑战、领奖、司命道碑与道宝升级。

迁移自 OuterRoad 项目，改为复用 Daily 的模拟器设备（自动启动模拟器并打开一念逍遥）、
RunControl（暂停 / 继续 / 停止）与 后台线程 + 事件队列。运行前先从 0 走到挑战主界面
（见 enter.py），之后进入主循环；超过 3 分钟未点击会进入 1 分钟故障抢救，抢救失败自动暂停。
所有操作通过 ADB 完成（screencap 截图、input tap 点击），不注入进程、不读写游戏内存。
"""
from __future__ import annotations

import random
from pathlib import Path
from typing import Callable

from modules.welfare.automation import adb as adb_ops
from modules.welfare.automation import xian_codes as xc
from modules.welfare.automation.ui import (
    AutomationStopped,
    DeviceError,
    DeviceUI,
    RunControl,
)

from ..data import BASE_H, BASE_W, SIMING_COORDS, SIMING_NAMES
from ..storage import normalize_priority
from .enter import to_challenge_main
from .templates import IMAGE_CONFIDENCE, TemplateMatcher, to_bgr

PACKAGE = adb_ops.APP_PACKAGES["一念逍遥"]
PLATFORM_NAME = "一念逍遥"

CLICK_OFFSET = 8
DAILY_CHECKBOX_OFFSET_X = 57
STUCK_TIMEOUT = 180.0   # 超过多少秒未点击判定为卡死
RESCUE_TIMEOUT = 60.0   # 卡死后的故障抢救时长
RESCUE_RESTART_AFTER = 20.0  # 常规抢救这么久仍无进展时，改为重启游戏重新进入


class StepError(RuntimeError):
    """自动化某一步失败（附带可读原因）。"""


class OuterRoadRunner:
    """挑战主界面上的托管状态机（改编自 OuterRoad 的 automation_loop / watchdog）。"""

    def __init__(self, ui: DeviceUI, matcher: TemplateMatcher, *, priority: list[int], daobao: str,
                 note: Callable[[str], None], on_status: Callable[[str], None],
                 on_pause: Callable[[], None] | None = None,
                 account: str = "", password: str = "") -> None:
        self.ui = ui
        self.matcher = matcher
        self.priority = normalize_priority(priority)
        self.daobao = daobao if daobao in ("pangu", "zaohua") else "pangu"
        self.account = account
        self.password = password
        self.note = note
        self._on_status = on_status
        self._on_pause = on_pause
        self.fail_count = 0
        self.force_challenge_next = False
        self.force_auto_next = False
        self.is_auto_challenging = False
        self.daobao_tried_this_round = False
        self.last_action_time = ui.now()
        self._last_click_pos = (0, 0)
        self._last_click_time = -10.0
        self._status = ""
        self._grab_key: bytes | None = None
        self._idle_key: bytes | None = None

    # ---------------- 基础：状态 / 截图 / 点击 / 匹配 ----------------
    def status(self, text: str) -> None:
        if text != self._status:
            self._status = text
            self._on_status(text)

    def grab(self):
        img = self.ui.screenshot()
        self._grab_key = getattr(self.ui, "_last_frame_bytes", None)
        if img is None:
            return None
        return to_bgr(img)

    def click(self, x: float, y: float) -> None:
        """带随机偏移与同点 0.5 秒去重的点击；更新最后操作时间供看门狗判断。"""
        self.ui.checkpoint()
        now = self.ui.now()
        if abs(x - self._last_click_pos[0]) < 10 and abs(y - self._last_click_pos[1]) < 10:
            if now - self._last_click_time < 0.5:
                return
        self._last_click_pos = (x, y)
        self._last_click_time = now
        self.last_action_time = now
        ax = int(x) + random.randint(-CLICK_OFFSET, CLICK_OFFSET)
        ay = int(y) + random.randint(-CLICK_OFFSET, CLICK_OFFSET)
        self.ui.tap(ax, ay, wait=0.0)

    def match(self, screen, img_name: str, use_gray: bool = False, conf: float | None = None):
        return self.matcher.match(screen, img_name, use_gray=use_gray, custom_confidence=conf)

    def safe(self, screen, img_name: str, min_conf: float = 0.7, min_bright: float = 0):
        return self.matcher.safe(screen, img_name, min_conf=min_conf, min_bright=min_bright)

    def find_and_click(self, screen, img_name: str) -> bool:
        loc, _val, _rect = self.match(screen, img_name)
        if loc:
            self.click(loc[0], loc[1])
            return True
        return False

    def wait_and_close_popup(self, text_img: str, wait_time: float, close_x: int, close_y: int,
                             action_name: str = "弹窗") -> None:
        """等待文字出现后点击指定坐标关闭并验证消失（最多 2 次）。"""
        self.note(f"等待 [{action_name}] 出现（最多 {wait_time:g} 秒）")
        start_t = self.ui.now()
        found = False
        last_idle_key = None
        while self.ui.now() - start_t < wait_time:
            self.ui.checkpoint()
            screen = self.grab()
            key = self._grab_key
            if screen is not None and key is not None and key == last_idle_key:
                self.ui.sleep(0.3)
                continue
            if screen is not None and self.match(screen, text_img, conf=0.7)[0]:
                found = True
                break
            last_idle_key = key if screen is not None else None
            self.ui.sleep(0.3)
        if found:
            self.note(f"发现 [{action_name}]，点击坐标关闭")
        else:
            self.note(f"未识别到 [{action_name}] 文字，直接执行坐标点击")
        for _ in range(2):
            self.click(close_x, close_y)
            self.ui.sleep(1.0)
            screen = self.grab()
            if screen is None:
                return
            if not self.match(screen, text_img, conf=0.7)[0]:
                self.note(f"[{action_name}] 已关闭")
                return
            self.note(f"[{action_name}] 未消失，重试点击")
        self.note(f"多次点击仍无法关闭 [{action_name}]，放弃")

    def check_siming_with_dot(self, screen):
        """司命道碑入口有红点时才返回点击坐标。"""
        _loc, _val, rect = self.match(screen, "btn_siming_no_dot.png")
        if rect is None:
            return False, None
        base_x, base_y, w, h = rect
        dot_region = screen[max(0, base_y - 30):min(screen.shape[0], base_y + 60),
                            max(0, base_x + w - 60):min(screen.shape[1], base_x + w + 40)]
        if dot_region.size == 0:
            return False, None
        dot_loc, _dot_val, _dot_rect = self.match(dot_region, "icon_red_dot.png")
        if dot_loc:
            return True, (base_x + w // 2, base_y + h // 2)
        return False, None

    # ---------------- 场景处理 ----------------
    def fast_track_main_ui(self, timeout: float = 4.0) -> str:
        start_t = self.ui.now()
        last_idle_key = None
        while self.ui.now() - start_t < timeout:
            self.ui.checkpoint()
            scr = self.grab()
            if scr is None:
                last_idle_key = None
                self.ui.sleep(0.05)
                continue
            key = self._grab_key
            if key is not None and key == last_idle_key:
                self.ui.sleep(0.05)
                continue
            last_idle_key = None
            if self.match(scr, "icon_daily_no_prompt.png")[0]:
                return "popup"
            if (self.match(scr, "btn_claim.png")[0] or self.match(scr, "icon_no_reward.png")[0]
                    or self.match(scr, "text_congrats.png")[0]
                    or self.match(scr, "text_upgrade_success.png")[0]):
                return "timeout"
            c_loc, _ = self.safe(scr, "btn_challenge.png", min_conf=0.8, min_bright=20)
            if c_loc:
                self.status("进入极速通道")
                self.note("极速通道点击【前往挑战】")
                self.click(c_loc[0], c_loc[1])
                self.status("正在等待战斗加载…")
                for _ in range(8):
                    self.ui.sleep(0.5)
                    chk = self.grab()
                    if chk is None or not self.safe(chk, "btn_challenge.png", min_conf=0.85, min_bright=25)[0]:
                        break
                return "challenge"
            last_idle_key = key
            self.ui.sleep(0.05)
        return "timeout"

    def handle_buff_loop(self, curr_w: int, curr_h: int) -> None:
        self.status("处理 Buff 界面")
        start_t = self.ui.now()
        while self.ui.now() - start_t < 10.0:
            self.ui.checkpoint()
            screen = self.grab()
            if screen is None:
                self.ui.sleep(0.1)
                continue
            heart_loc, _val, _rect = self.match(screen, "icon_heart.png")
            if heart_loc:
                self.note("点击推荐 Buff 选项")
                self.click(heart_loc[0] + int(145 * (curr_w / BASE_W)),
                           heart_loc[1] + int(144 * (curr_h / BASE_H)))
                self.ui.sleep(0.5)
                if self.find_and_click(screen, "btn_confirm.png"):
                    self.note("点击确定选择")
                    self.force_auto_next = True
                    self.ui.sleep(1.0)
                    return
            elif self.match(screen, "btn_confirm.png")[0]:
                self.note("点击盲选默认 Buff")
                self.click(int(curr_w * 0.505), int(curr_h * 0.409))
                self.ui.sleep(0.5)
                if self.find_and_click(screen, "btn_confirm.png"):
                    self.note("点击确定选择")
                    self.force_auto_next = True
                    self.ui.sleep(1.0)
                    return
            self.ui.sleep(0.1)
        self.note("Buff 界面超时，返回主循环")

    def handle_daily_popup(self, screen, curr_w: int, curr_h: int) -> None:
        self.status("处理弹窗")
        _loc, _val, rect = self.match(screen, "icon_daily_no_prompt.png")
        if rect is None:
            return
        text_left_x, text_top_y, _text_w, text_h = rect
        scale_x = curr_w / BASE_W
        circle_x = text_left_x - int(DAILY_CHECKBOX_OFFSET_X * scale_x)
        circle_y = text_top_y + (text_h // 2)
        self.note("勾选 [今日不再提示]")
        self.click(circle_x, circle_y)
        self.ui.sleep(0.8)
        screen = self.grab()
        if screen is not None:
            if self.find_and_click(screen, "btn_popup_confirm.png"):
                self.note("点击 [确认] 关闭弹窗")
            elif self.find_and_click(screen, "btn_popup_continue.png"):
                self.note("点击 [继续] 关闭弹窗")
            else:
                self.note("未识别到底部按钮，盲点指定位置关闭")
                self.click(int(1250 * (curr_w / BASE_W)), int(1610 * (curr_h / BASE_H)))
            self.ui.sleep(1.5)

    def handle_siming(self, screen, curr_w: int, curr_h: int, loc) -> None:
        self.status("处理司命道碑")
        self.note("发现司命红点，进入界面")
        self.click(loc[0], loc[1])
        self.ui.sleep(1.5)
        has_selected = False
        for opt_num in self.priority:
            self.ui.checkpoint()
            if opt_num not in SIMING_COORDS:
                continue
            screen = self.grab()
            if screen is None:
                continue
            opt_x = int(SIMING_COORDS[opt_num][0] * (curr_w / BASE_W))
            opt_y = int(SIMING_COORDS[opt_num][1] * (curr_h / BASE_H))
            crop_margin = 150
            crop_img = screen[max(0, opt_y - crop_margin):min(curr_h, opt_y + crop_margin),
                              max(0, opt_x - crop_margin):min(curr_w, opt_x + crop_margin)]
            if crop_img.size == 0:
                continue
            _sold_loc, sold_out_val, _sold_rect = self.match(crop_img, "icon_sold_out.png", use_gray=True)
            if sold_out_val < IMAGE_CONFIDENCE:
                has_selected = True
                name = SIMING_NAMES.get(opt_num, str(opt_num))
                self.status(f"自选残纹：{name}")
                self.note(f"点击残纹选项 {opt_num}（{name}）")
                self.click(opt_x, opt_y)
                self.ui.sleep(0.5)
                screen_confirm = self.grab()
                if screen_confirm is not None and self.find_and_click(screen_confirm, "btn_select_residue.png"):
                    self.note(f"选中 [{name}] 并点击 [选择残纹]")
                    self.close_siming_reward_flow(curr_w, curr_h)
                    break
        screen_back = self.grab()
        if screen_back is not None and self.find_and_click(screen_back, "btn_back.png"):
            self.note("点击返回，退出司命界面" if has_selected else "发现全部选满/未开启，点击返回退出")
            self.ui.sleep(2.0)

    def close_siming_reward_flow(self, curr_w: int, curr_h: int, timeout: float = 15.0) -> None:
        """司命领奖后先处理每日弹窗，再关闭恭喜获得，避免停留在弹窗上。"""
        start_t = self.ui.now()
        handled = False
        settle_since = None
        while self.ui.now() - start_t < timeout:
            self.ui.checkpoint()
            scr = self.grab()
            if scr is None:
                self.ui.sleep(0.2)
                continue
            w, h = scr.shape[1], scr.shape[0]
            if self.match(scr, "icon_daily_no_prompt.png")[0]:
                self.note("司命领奖触发每日弹窗，优先关闭")
                self.handle_daily_popup(scr, w, h)
                handled = True
                settle_since = None
                continue
            if self.match(scr, "text_congrats.png", conf=0.7)[0]:
                close_x = int(805 * (w / BASE_W))
                close_y = int(1870 * (h / BASE_H))
                self.click(close_x, close_y)
                self.note("关闭 [司命奖励] 恭喜获得")
                self.ui.sleep(1.0)
                handled = True
                settle_since = None
                continue
            if handled:
                if settle_since is None:
                    settle_since = self.ui.now()
                elif self.ui.now() - settle_since >= 1.5:
                    return
            elif self.ui.now() - start_t >= 8.0:
                return
            self.ui.sleep(0.3)
        self.note("司命领奖弹窗处理超时，交回主循环")

    def handle_daobao(self, screen, curr_w: int, curr_h: int) -> bool:
        """返回 True 表示确实进入了道宝界面（本轮不再重复尝试）。"""
        self.status("处理道宝升级")
        self.note("发现道宝可升级，进入界面")
        entry_loc, _ = self.safe(screen, "daobao/entry.png", min_conf=0.8, min_bright=40)
        if not entry_loc:
            return False
        self.click(entry_loc[0], entry_loc[1])

        is_zaohua = False
        in_choose_screen = False
        zaohua_loc = pangu_loc = None
        for _ in range(10):
            self.ui.sleep(0.5)
            self.ui.checkpoint()
            screen = self.grab()
            if screen is None:
                continue
            if self.daobao == "zaohua":
                zaohua_loc, _val, _rect = self.match(screen, "daobao/choose_zaohua.png")
                if zaohua_loc:
                    in_choose_screen, is_zaohua = True, True
                    break
                pangu_loc, _val, _rect = self.match(screen, "daobao/choose_pangu.png")
                if pangu_loc:
                    in_choose_screen, is_zaohua = True, False
                    break
            else:
                pangu_loc, _val, _rect = self.match(screen, "daobao/choose_pangu.png")
                if pangu_loc:
                    in_choose_screen, is_zaohua = True, False
                    break
                zaohua_loc, _val, _rect = self.match(screen, "daobao/choose_zaohua.png")
                if zaohua_loc:
                    in_choose_screen, is_zaohua = True, True
                    break
            cur_entry, _ = self.safe(screen, "daobao/entry.png", min_conf=0.8, min_bright=40)
            if cur_entry:
                self.note("未成功进入道宝界面，重新识别坐标并重试")
                self.click(cur_entry[0], cur_entry[1])
        if not in_choose_screen:
            self.note("等待道宝选择界面超时，放弃进入，返回主循环")
            return False

        if is_zaohua:
            self.click(zaohua_loc[0], zaohua_loc[1])
            self.note("进入造化道果")
        else:
            self.click(pangu_loc[0], pangu_loc[1])
            self.note("进入盘古神木")
        self.ui.sleep(2.0)

        screen = self.grab()
        if screen is None:
            return True
        prefix = "daobao/zaohua" if is_zaohua else "daobao/pangu"
        opts = [f"{prefix}_opt1.png", f"{prefix}_opt2.png", f"{prefix}_opt3.png"]
        exhausted_opts: list[str] = []
        loop_count = 0
        while loop_count < 30:
            loop_count += 1
            self.ui.checkpoint()
            screen = self.grab()
            if screen is None:
                break
            inside_loc, _val, _rect = self.match(screen, f"{prefix}_inside.png")
            if not inside_loc:
                self.note("掉出道宝界面，尝试退出")
                break
            if self.find_and_click(screen, "daobao/btn_upgrade_stage.png"):
                self.note("点击升阶成功！")
                close_x = int(820 * (curr_w / BASE_W))
                close_y = int(2100 * (curr_h / BASE_H))
                self.wait_and_close_popup("text_upgrade_success.png", 4.5, close_x, close_y,
                                          action_name="升阶成功")
                exhausted_opts.clear()
                continue
            green_loc, green_val, _rect = self.match(screen, "daobao/btn_nourish_green.png")
            _gray_loc, gray_val, _gray_rect = self.match(screen, "daobao/btn_nourish_gray.png")
            if green_val > gray_val:
                if green_loc:
                    self.click(green_loc[0], green_loc[1])
                    self.note("点击滋养")
                    self.ui.sleep(0.6)
                    screen_check = self.grab()
                    if screen_check is not None:
                        popup_loc, _ = self.safe(screen_check, "daobao/popup_lingye.png",
                                                 min_conf=0.8, min_bright=60)
                        if popup_loc:
                            self.note("发现 [造化灵液] 弹窗，点击关闭")
                            close_x = int(830 * (curr_w / BASE_W))
                            close_y = int(2275 * (curr_h / BASE_H))
                            self.wait_and_close_popup("daobao/popup_lingye.png", 2.0, close_x, close_y,
                                                      action_name="造化灵液")
                            self.ui.sleep(0.5)
                    continue
            else:
                self.note("当前属性滋养不可用，尝试切换其他属性…")
            clicked_opt_this_round = False
            for opt in opts:
                self.ui.checkpoint()
                if opt in exhausted_opts:
                    continue
                loc, max_val, _rect = self.match(screen, opt, use_gray=True)
                if max_val >= 0.55 and loc:
                    self.note(f"点击属性：{Path(opt).name}")
                    self.click(loc[0], loc[1])
                    self.ui.sleep(0.8)
                    screen_after = self.grab()
                    if screen_after is not None:
                        _g_loc, g_val_after, _g_rect = self.match(screen_after, "daobao/btn_nourish_green.png")
                        _gr_loc, gr_val_after, _gr_rect = self.match(screen_after, "daobao/btn_nourish_gray.png")
                        if g_val_after > gr_val_after and g_val_after > 0.6:
                            pass
                        elif gr_val_after > 0.6:
                            self.note(f"{Path(opt).name} 资源不足（变灰），拉黑")
                            exhausted_opts.append(opt)
                        else:
                            self.note(f"{Path(opt).name} 满阶（滋养消失），拉黑")
                            exhausted_opts.append(opt)
                    clicked_opt_this_round = True
                    break
            if clicked_opt_this_round:
                continue
            if len(exhausted_opts) >= 3:
                self.note("三个属性均不可升级，尝试点开内部大图")
                self.click(inside_loc[0], inside_loc[1])
                self.ui.sleep(1.5)
                break
            self.note("未找到可点击的属性文字，直接退出")
            break

        self.note("退出道宝界面")
        screen_back = self.grab()
        if screen_back is not None:
            self.find_and_click(screen_back, "btn_back.png")
            self.ui.sleep(1.5)
            screen_check = self.grab()
            if screen_check is not None:
                if (self.match(screen_check, "daobao/choose_zaohua.png")[0]
                        or self.match(screen_check, "daobao/choose_pangu.png")[0]):
                    self.note("仍在道宝选择界面，再次点击返回")
                    self.find_and_click(screen_check, "btn_back.png")
                    self.ui.sleep(1.5)
                else:
                    self.note("已回到主界面")
        return True

    # ---------------- 看门狗：卡住 3 分钟后抢救 1 分钟 ----------------
    def rescue_step(self, screen) -> bool:
        """执行一步抢救；返回 True 表示做了操作（点击/处理弹窗）。"""
        if screen is None:
            return False
        curr_h, curr_w = screen.shape[:2]
        if self.match(screen, "icon_daily_no_prompt.png")[0]:
            self.note("【抢救】发现日常弹窗，强制处理")
            self.handle_daily_popup(screen, curr_w, curr_h)
            return True
        if self.match(screen, "icon_no_reward.png")[0]:
            self.note("【抢救】发现无奖励弹窗，强制关闭")
            self.wait_and_close_popup("icon_no_reward.png", 1.0, int(804 * (curr_w / BASE_W)),
                                      int(1980 * (curr_h / BASE_H)), action_name="无奖励")
            return True
        if self.match(screen, "btn_claim.png")[0] or self.match(screen, "text_congrats.png")[0]:
            self.note("【抢救】发现领奖/恭喜获得特征，强制关闭")
            self.wait_and_close_popup("text_congrats.png", 1.0, int(805 * (curr_w / BASE_W)),
                                      int(1870 * (curr_h / BASE_H)), action_name="恭喜获得")
            return True
        if self.match(screen, "btn_fail.png")[0]:
            self.note("【抢救】发现失败界面，点击空白")
            self.click(curr_w // 2, int(curr_h * 0.30))
            return True
        if self.match(screen, "btn_win.png")[0] or self.match(screen, "icon_heart.png")[0]:
            self.note("【抢救】发现胜利/选 Buff 特征，盲点中心")
            self.click(int(curr_w * 0.505), int(curr_h * 0.409))
            self.click(int(curr_w * 0.505), int(curr_h * 0.745))
            return True
        if (self.match(screen, "text_upgrade_success.png")[0]
                or self.match(screen, "daobao/popup_lingye.png")[0]
                or self.match(screen, "daobao/zaohua/zaohua_inside.png")[0]
                or self.match(screen, "daobao/pangu/pangu_inside.png")[0]
                or self.match(screen, "btn_select_residue.png")[0]
                or self.match(screen, "btn_siming_no_dot.png")[0]):
            self.note("【抢救】确认在道宝/司命界面，点击返回")
            self.find_and_click(screen, "btn_back.png")
            return True
        self.note("【抢救】未识别到任何已知特征，等待画面变化…")
        return False

    def _at_challenge_main_safe(self, screen) -> bool:
        return bool(
            self.safe(screen, "btn_challenge.png", min_conf=0.85, min_bright=20)[0]
            or self.safe(screen, "btn_auto.png", min_conf=0.75, min_bright=40)[0]
            or self.safe(screen, "daobao/entry.png", min_conf=0.85, min_bright=40)[0]
        )

    def _restart_game(self) -> bool:
        """强制关闭并重新打开一念逍遥，重新走一遍进入流程直到挑战主界面。"""
        try:
            adb_ops.close_app(self.ui.device, PACKAGE)
            self.ui.sleep(1.0)
            opened, msg = adb_ops.open_app(self.ui.device, PACKAGE, timeout=120.0, control=self.ui.control)
            if not opened:
                self.note(f"【抢救】重新打开一念逍遥失败：{msg}")
                return False
            self.note("【抢救】已重新打开一念逍遥")
            to_challenge_main(self.ui, self.matcher, self.account, self.password, self.note)
            return True
        except AutomationStopped:
            raise
        except Exception as exc:  # noqa: BLE001 - 重启抢救失败交给调用方继续尝试
            self.note(f"【抢救】重新进入挑战主界面失败：{exc}")
            return False

    def rescue(self) -> None:
        self.note(f"超过 {int(STUCK_TIMEOUT // 60)} 分钟未操作，正在后台尝试故障抢救…")
        self.status("故障抢救中…")
        rescue_start = self.ui.now()
        rescued = False
        restarted = False
        last_idle_key = None
        while self.ui.now() - rescue_start < RESCUE_TIMEOUT:
            self.ui.checkpoint()
            screen = self.grab()
            key = self._grab_key
            static_idle = screen is not None and key is not None and key == last_idle_key
            if not static_idle and screen is not None and self._at_challenge_main_safe(screen):
                self.note("已确认回到挑战主界面，抢救结束")
                rescued = True
                break
            if not restarted and self.ui.now() - rescue_start >= RESCUE_RESTART_AFTER:
                restarted = True
                last_idle_key = None
                self.note("【抢救】常规抢救无进展，尝试关闭并重新打开一念逍遥…")
                if self._restart_game():
                    self.note("【抢救】已重新进入挑战主界面，抢救结束")
                    rescued = True
                    break
                continue
            if static_idle:
                self.ui.sleep(2.0)
                continue
            acted = self.rescue_step(screen)
            if screen is not None and key is not None and not acted:
                last_idle_key = key
            else:
                last_idle_key = None
            self.ui.sleep(2.0)
        if rescued:
            self.last_action_time = self.ui.now()
            return
        self.note("抢救未能回到主界面，自动暂停")
        control = self.ui.control
        if control is not None:
            control.pause()
            if self._on_pause is not None:
                self._on_pause()
            self.ui.checkpoint()  # 阻塞直到用户点击「继续」或「停止」
        self.last_action_time = self.ui.now()

    # ---------------- 主循环 ----------------
    def _click_challenge(self, loc) -> None:
        self.status("准备点击【前往挑战】")
        self.note("点击【前往挑战】")
        self.click(loc[0], loc[1])
        self.status("正在等待战斗加载…")
        for _ in range(8):
            self.ui.sleep(0.5)
            chk = self.grab()
            if chk is None or not self.safe(chk, "btn_challenge.png", min_conf=0.85, min_bright=25)[0]:
                break

    def loop(self) -> None:
        while True:
            self.ui.checkpoint()
            if self.ui.now() - self.last_action_time > STUCK_TIMEOUT:
                self._idle_key = None
                self.rescue()
                continue
            screen = self.grab()
            if screen is None:
                self._idle_key = None
                self.status("ADB未响应")
                self.ui.sleep(2)
                continue
            key = self._grab_key
            if key is not None and key == self._idle_key:
                # 与上一轮未命中任何特征的静止帧完全一致：匹配结果必然相同，直接跳过匹配
                self.ui.sleep(0.1)
                continue
            self._idle_key = None
            curr_h, curr_w = screen.shape[:2]

            if self.match(screen, "icon_daily_no_prompt.png")[0]:
                self.handle_daily_popup(screen, curr_w, curr_h)
                self.fast_track_main_ui()
                continue

            if self.find_and_click(screen, "icon_no_reward.png"):
                self.status("关闭 [无奖励] 弹窗")
                close_x = int(804 * (curr_w / BASE_W))
                close_y = int(1980 * (curr_h / BASE_H))
                self.wait_and_close_popup("icon_no_reward.png", 2.0, close_x, close_y, action_name="无奖励")
                self.force_challenge_next = True
                self.is_auto_challenging = False
                continue

            if self.find_and_click(screen, "btn_claim.png"):
                self.status("领取奖励")
                self.note("点击 [领取奖励] 按钮")
                close_x = int(805 * (curr_w / BASE_W))
                close_y = int(1870 * (curr_h / BASE_H))
                self.wait_and_close_popup("text_congrats.png", 2.0, close_x, close_y, action_name="战斗奖励")
                self.force_challenge_next = True
                self.is_auto_challenging = False
                self.daobao_tried_this_round = False
                continue

            if self.match(screen, "btn_fail.png")[0]:
                self.fail_count += 1
                self.status("战斗失败")
                self.note(f"本次关卡已连续失败 {self.fail_count} 次")
                close_success = False
                attempt = 1
                while True:
                    self.ui.checkpoint()
                    self.note(f"点击上方空白关闭失败界面（尝试 {attempt}）")
                    self.click(curr_w // 2, int(curr_h * 0.30))
                    self.ui.sleep(0.6)
                    check_scr = self.grab()
                    if check_scr is not None and not self.match(check_scr, "btn_fail.png")[0]:
                        close_success = True
                        break
                    attempt += 1
                if close_success:
                    self.note("失败界面已成功关闭")
                    self.force_challenge_next = True
                    self.is_auto_challenging = False
                    self.fast_track_main_ui()
                continue

            if self.find_and_click(screen, "btn_win.png"):
                self.status("战斗胜利，点击感悟")
                self.note("点击 [感悟道碑残纹]")
                if self.fail_count > 0:
                    self.note(f"战斗胜利！清空失败计数（共凹了 {self.fail_count} 次）")
                self.fail_count = 0
                self.is_auto_challenging = False
                self.ui.sleep(0.8)
                self.handle_buff_loop(curr_w, curr_h)
                continue

            has_siming, siming_click_loc = self.check_siming_with_dot(screen)
            if has_siming and siming_click_loc:
                self.handle_siming(screen, curr_w, curr_h, siming_click_loc)
                continue

            entry_loc, _ = self.safe(screen, "daobao/entry.png", min_conf=0.8, min_bright=40)
            if entry_loc and not self.daobao_tried_this_round:
                entered = self.handle_daobao(screen, curr_w, curr_h)
                if entered:
                    self.daobao_tried_this_round = True
                    self.note("本轮已尝试道宝升级，等待下一次领奖后再重试")
                continue

            if self.force_auto_next:
                auto_loc, _ = self.safe(screen, "btn_auto.png", min_conf=0.6, min_bright=40)
                if auto_loc:
                    self.click(auto_loc[0], auto_loc[1])
                    self.status("开启自动挑战")
                    self.note("点击 [自动挑战] 按钮")
                    self.force_auto_next = False
                    self.is_auto_challenging = True
                    self.ui.sleep(1.5)
                    continue
                self.note("自动挑战亮度/置信度不达标，等待")
                self.ui.sleep(0.5)
                continue

            challenge_loc, _ = self.safe(screen, "btn_challenge.png", min_conf=0.8, min_bright=20)
            if challenge_loc:
                self.ui.sleep(0.5)
                check_screen = self.grab()
                if check_screen is not None:
                    if (self.match(check_screen, "btn_claim.png")[0]
                            or self.match(check_screen, "btn_win.png")[0]
                            or self.match(check_screen, "icon_no_reward.png")[0]):
                        self.note("发现结算按钮覆盖，暂缓点挑战")
                        continue
                if self.force_challenge_next:
                    self.force_challenge_next = False
                    self._click_challenge(challenge_loc)
                    continue
                if not self.is_auto_challenging:
                    self._click_challenge(challenge_loc)
                    continue
                self.is_auto_challenging = False
                continue

            side_loc, _ = self.safe(screen, "icon_side.png", min_conf=0.75, min_bright=40)
            if side_loc:
                self.status("点击侧边道碑残纹")
                self.note("点击侧边道碑残纹图标")
                self.click(side_loc[0], side_loc[1])
                self.ui.sleep(1.0)
                self.handle_buff_loop(curr_w, curr_h)
                continue

            self.status("自动挑战中…" if self.is_auto_challenging else "等待画面刷新…")
            self._idle_key = key
            self.ui.sleep(0.1)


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


def run(
    device: dict,
    *,
    priority: list[int] | None = None,
    daobao: str = "pangu",
    account: str = "",
    password: str = "",
    on_log: Callable[[str], None] | None = None,
    on_status: Callable[[str], None] | None = None,
    on_pause: Callable[[], None] | None = None,
    control: RunControl | None = None,
) -> tuple[bool, list[str]]:
    """启动模拟器并进入域外古路挑战主界面，然后开始托管直到手动停止或出错。

    control 用于暂停 / 继续 / 停止；停止时抛出 AutomationStopped 并返回「已手动停止」。
    结束后关闭一念逍遥；模拟器若是本次自动化启动的则一并关闭，还原初始状态。
    """
    lines: list[str] = []

    def note(msg: str) -> None:
        lines.append(msg)
        if on_log is not None:
            on_log(msg)

    def status(text: str) -> None:
        if on_status is not None:
            on_status(text)

    ok = False
    started_simulator = False
    outcome = "运行失败"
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
        matcher = TemplateMatcher()
        note(f"已加载 {matcher.count} 张识别模板")
        to_challenge_main(ui, matcher, account, password, note)
        runner = OuterRoadRunner(
            ui, matcher,
            priority=list(priority or []),
            daobao=daobao,
            note=note,
            on_status=status,
            on_pause=on_pause,
            account=account,
            password=password,
        )
        status("托管中…")
        runner.loop()
        ok = True
    except AutomationStopped:
        outcome = "已手动停止"
    except (StepError, xc.StepError) as exc:
        outcome = f"运行中断：{exc}"
    except Exception as exc:  # noqa: BLE001 - 自动化入口：任何异常都转成失败结果
        outcome = f"运行异常：{exc}"
    finally:
        _restore_initial_state(device, started_simulator, note)
    note(outcome)
    return ok, lines
