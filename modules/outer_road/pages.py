"""域外古路模块页面组装：运行（状态 / 控制 / 操作日志）与策略（司命优先级 / 道宝优先）。"""
from __future__ import annotations

import threading
import time
from collections import deque
from datetime import datetime, timedelta

from PySide6.QtCore import QEvent, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter

from liquid_glass import painter as P

from modules.settings.simulators import KIND_LABELS
from modules.welfare.automation.ui import RunControl
from ui.draw import LEFT_ALIGN, _glyph, _wrap
from ui.layout import (
    CONTENT_COMPACT_W,
    CONTENT_TOP,
    LAYOUT_MARGIN,
    RAIL_GAP,
    SIDEBAR_GAP,
    column_widths,
)
from ui.theme import SoftButton, SoftCard

from .automation import run as outer_road_run
from .data import DAOBAO_OPTIONS, DEFAULT_PRIORITY, OUTER_ROAD_NAV, PAGE_HEADERS, SIMING_NAMES
from .storage import load_outer_road, save_outer_road

_RUN_STATUS_H = 132.0
_STRATEGY_CARD_H = 450.0
_PRIORITY_ROW_PITCH = 40.0
_PRIORITY_ROW_H = 34.0
_DAOBAO_CARD_H = 168.0
_FLOW_CARD_H = 272.0
_LOG_LINE_H = 21.0
_LOG_WINDOW = timedelta(hours=2)
_LOG_KEEP_MAX = 5000

_ENTER_STEPS = (
    "自动启动模拟器并打开一念逍遥，检测登录状态",
    "未登录时用全局设置中的账号密码登录，再点击「踏入仙途」",
    "在游戏主界面向右滑动，依次点击「虚天之门」「域外古路」",
    "到达挑战主界面后开始托管：挑战 / 领奖 / 司命道碑 / 道宝",
)


class OuterRoadMixin:
    """域外古路模块：由 Proto 混入，所有方法通过 self 访问页面状态与控件列表。"""

    def _load_outer_road(self) -> None:
        settings = load_outer_road()
        self._outer_priority: list[int] = settings["priority"]
        self._outer_daobao: str = settings["daobao"]
        self.outer_page = "run"
        self._outer_running = False
        self._outer_paused = False
        self._outer_failed = False
        self._outer_status = ""
        self._outer_logs: deque[tuple[datetime, str]] = deque(maxlen=_LOG_KEEP_MAX)
        self._outer_log_scroll = 0.0
        self._outer_log_scroll_max = 0.0
        self._outer_log_follow = True
        self._outer_log_card_rect = None
        self._outer_log_bar_track = None
        self._outer_log_bar_thumb = None
        self._outer_log_bar_drag = None
        self._outer_log_scroll_target = 0.0
        self._outer_log_card = None
        self._outer_log_hcache: dict = {}
        self._outer_log_anim_timer = QTimer(self)
        self._outer_log_anim_timer.setInterval(16)
        self._outer_log_anim_timer.timeout.connect(self._outer_log_anim_tick)
        self._outer_control: RunControl | None = None
        self._outer_events: deque = deque()
        self._outer_timer = QTimer(self)
        self._outer_timer.setInterval(150)
        self._outer_timer.timeout.connect(self._poll_outer_road)
        self._outer_priority_card = None
        self._outer_drag: dict | None = None
        self._outer_settle: dict | None = None
        self._outer_anim_timer = QTimer(self)
        self._outer_anim_timer.setInterval(16)
        self._outer_anim_timer.timeout.connect(self._outer_anim_tick)

    def show_outer_road_page(self, page: str) -> None:
        if self.current_module == "outer_road" and self.outer_page == page:
            return
        self._end_outer_drag()
        self._outer_log_bar_drag = None
        if self._outer_log_anim_timer.isActive():
            self._outer_log_anim_timer.stop()
            self._outer_log_scroll_target = self._outer_log_scroll
        self.current_module = "outer_road"
        self.outer_page = page
        self._start_nav_transition(self._rebuild)

    # ---------- 运行控制：后台线程 + 事件队列 ----------
    def start_outer_road(self) -> None:
        if self._outer_running:
            return
        self._outer_running = True
        self._outer_paused = False
        self._outer_failed = False
        self._outer_status = "正在启动自动化…"
        self._outer_logs.clear()
        self._outer_log_scroll = 0.0
        self._outer_log_scroll_target = 0.0
        self._outer_log_scroll_max = 0.0
        self._outer_log_follow = True
        self._outer_log_bar_drag = None
        self._outer_log_anim_timer.stop()
        self._outer_log_hcache.clear()
        self._outer_events.clear()
        control = RunControl()
        self._outer_control = control
        device = dict(self.simulator or {})
        profile = getattr(self, "profile", None) or {}
        threading.Thread(
            target=self._outer_worker,
            args=(
                device,
                list(self._outer_priority),
                self._outer_daobao,
                str(profile.get("account", "")),
                str(profile.get("password", "")),
                control,
            ),
            daemon=True,
        ).start()
        self._outer_timer.start()
        self._rebuild()

    def _outer_worker(self, device, priority, daobao, account, password, control) -> None:
        events = self._outer_events

        def emit(kind: str, payload) -> None:
            events.append((kind, payload))

        try:
            ok, lines = outer_road_run(
                device,
                priority=priority,
                daobao=daobao,
                account=account,
                password=password,
                on_log=lambda msg: emit("log", msg),
                on_status=lambda text: emit("status", text),
                on_pause=lambda: emit("paused", True),
                control=control,
            )
        except Exception as exc:  # noqa: BLE001 - 后台线程兜底，异常转成失败结果
            ok, lines = False, [f"执行异常：{exc}"]
        emit("done", (ok, lines))

    def toggle_outer_pause(self) -> None:
        control = self._outer_control
        if not self._outer_running or control is None:
            return
        if self._outer_paused:
            control.resume()
            self._outer_paused = False
        else:
            control.pause()
            self._outer_paused = True
        self._rebuild()

    def stop_outer_road(self) -> None:
        control = self._outer_control
        if not self._outer_running or control is None:
            return
        control.stop()
        self._outer_paused = False
        self._outer_status = "正在停止…"
        self._rebuild()

    def _poll_outer_road(self) -> None:
        pending = []
        while self._outer_events:
            pending.append(self._outer_events.popleft())
        if not pending:
            return
        dirty = False
        for kind, payload in pending:
            if kind == "log":
                now = datetime.now()
                self._outer_logs.append((now, str(payload)))
                self._prune_outer_logs(now)
                dirty = True
            elif kind == "status":
                self._outer_status = str(payload)
                dirty = True
            elif kind == "paused":
                self._outer_paused = True
                dirty = True
            elif kind == "done":
                ok, lines = payload
                self._outer_running = False
                self._outer_paused = False
                stopped = self._outer_control is not None and self._outer_control.stopped
                self._outer_failed = (not ok) and not stopped
                self._outer_status = str(lines[-1]) if lines else ("运行结束" if ok else "运行失败")
                self._outer_timer.stop()
                dirty = True
        if dirty and self.current_module == "outer_road" and self.outer_page == "run":
            self._rebuild()

    def _prune_outer_logs(self, now: datetime | None = None) -> None:
        cutoff = (now or datetime.now()) - _LOG_WINDOW
        kept = [entry for entry in self._outer_logs if entry[0] >= cutoff]
        if len(kept) != len(self._outer_logs):
            self._outer_logs.clear()
            self._outer_logs.extend(kept)

    def _outer_log_set_scroll(self, value: float, animate: bool) -> None:
        """更新日志滚动偏移；animate=True 用缓动动画逼近，否则直接到位。"""
        max_scroll = float(getattr(self, "_outer_log_scroll_max", 0.0))
        if max_scroll <= 0.0:
            return
        target = max(0.0, min(max_scroll, float(value)))
        self._outer_log_scroll_target = target
        if animate and abs(target - self._outer_log_scroll) > 0.4:
            if not self._outer_log_anim_timer.isActive():
                self._outer_log_anim_timer.start()
            return
        self._outer_log_anim_timer.stop()
        if abs(target - self._outer_log_scroll) > 0.001:
            self._outer_log_scroll = target
            self._apply_outer_log_scroll()

    def _apply_outer_log_scroll(self) -> None:
        """日志滚动偏移变化后的局部刷新：同步滑块位置并重绘日志卡片前层，不重建整页。"""
        max_scroll = float(getattr(self, "_outer_log_scroll_max", 0.0))
        scroll = float(getattr(self, "_outer_log_scroll", 0.0))
        track = getattr(self, "_outer_log_bar_track", None)
        thumb = getattr(self, "_outer_log_bar_thumb", None)
        if track is not None and thumb is not None and max_scroll > 0.0:
            th = thumb.height()
            y = track.y() + (track.height() - th) * (scroll / max_scroll)
            self._outer_log_bar_thumb = QRectF(track.x(), y, track.width(), th)
        card = getattr(self, "_outer_log_card", None)
        if card is not None:
            card.front_version += 1
            card.wake()

    def _outer_log_anim_tick(self) -> None:
        if self.current_module != "outer_road" or self.outer_page != "run":
            self._outer_log_anim_timer.stop()
            return
        diff = self._outer_log_scroll_target - self._outer_log_scroll
        if abs(diff) <= 0.4:
            self._outer_log_scroll = self._outer_log_scroll_target
            self._apply_outer_log_scroll()
            self._outer_log_anim_timer.stop()
            return
        self._outer_log_scroll += diff * 0.3
        self._apply_outer_log_scroll()

    def _outer_log_scroll_by(self, pos, delta: int) -> bool:
        """操作日志滚轮滚动：默认跟随最新（最下方），向上滚查看更早日志。"""
        rect = getattr(self, "_outer_log_card_rect", None)
        if rect is None or not rect.contains(pos):
            return False
        max_scroll = float(getattr(self, "_outer_log_scroll_max", 0.0))
        if max_scroll <= 0.0:
            return False
        cur = max_scroll if self._outer_log_follow else max(0.0, min(self._outer_log_scroll_target, max_scroll))
        step = delta / 120.0 * (_LOG_LINE_H * 2.0)  # 一格滚轮约两行
        new = max(0.0, min(max_scroll, cur - step))
        follow = new >= max_scroll - 0.5
        if follow:
            new = max_scroll
        self._outer_log_follow = follow
        self._outer_log_set_scroll(new, animate=True)
        return True

    def _outer_log_scrollbar_pointer(self, etype, pos) -> bool:
        """操作日志右侧滚动条：按住拖动或点击轨道跳转，与滚轮共用滚动状态。"""
        if etype == QEvent.Type.MouseButtonPress:
            track = getattr(self, "_outer_log_bar_track", None)
            thumb = getattr(self, "_outer_log_bar_thumb", None)
            max_scroll = float(getattr(self, "_outer_log_scroll_max", 0.0))
            if track is None or thumb is None or max_scroll <= 0.0 or not track.contains(pos):
                return False
            thumb_h = thumb.height()
            span = max(1.0, track.height() - thumb_h)
            if thumb.contains(pos):
                grab = pos.y() - thumb.y()
                self._outer_log_anim_timer.stop()
                self._outer_log_scroll_target = self._outer_log_scroll
            else:
                grab = thumb_h / 2.0
                scroll = max(0.0, min(max_scroll, (pos.y() - grab - track.y()) / span * max_scroll))
                follow = scroll >= max_scroll - 0.5
                if follow:
                    scroll = max_scroll
                self._outer_log_follow = follow
                self._outer_log_set_scroll(scroll, animate=True)
            self._outer_log_bar_drag = float(grab)
            return True
        grab = getattr(self, "_outer_log_bar_drag", None)
        if grab is None:
            return False
        if etype == QEvent.Type.MouseMove:
            track = getattr(self, "_outer_log_bar_track", None)
            thumb = getattr(self, "_outer_log_bar_thumb", None)
            max_scroll = float(getattr(self, "_outer_log_scroll_max", 0.0))
            if track is None or thumb is None or max_scroll <= 0.0:
                return True
            span = max(1.0, track.height() - thumb.height())
            scroll = max(0.0, min(max_scroll, (pos.y() - grab - track.y()) / span * max_scroll))
            follow = scroll >= max_scroll - 0.5
            if follow:
                scroll = max_scroll
            self._outer_log_follow = follow
            self._outer_log_set_scroll(scroll, animate=False)
            return True
        if etype == QEvent.Type.MouseButtonRelease:
            self._outer_log_bar_drag = None
            return True
        return False

    # ---------- 策略设置：保存在本机 config.json ----------
    def reset_outer_priority(self) -> None:
        if self._outer_running:
            return
        self._end_outer_drag()
        self._outer_priority = list(DEFAULT_PRIORITY)
        save_outer_road(self._outer_priority, self._outer_daobao)
        self._rebuild()

    def set_outer_daobao(self, value: str) -> None:
        if self._outer_running or value not in ("pangu", "zaohua") or value == self._outer_daobao:
            return
        self._end_outer_drag()
        self._outer_daobao = value
        save_outer_road(self._outer_priority, self._outer_daobao)
        self._rebuild()

    def _outer_priority_row_geometry(self) -> tuple[float, float, float]:
        """策略页优先级行区域 (左边界, 首行顶部, 行宽)，与 _compose_outer_road_strategy 一致。"""
        W, _H = self._layout_size
        rail_w, side_w = column_widths(W)
        cx = LAYOUT_MARGIN + rail_w + RAIL_GAP + side_w + SIDEBAR_GAP
        cw = max(W - cx - LAYOUT_MARGIN, CONTENT_COMPACT_W)
        left_w = round((cw - 12.0) * 0.56, 1)
        return cx + 22.0, CONTENT_TOP + 20.0 + 46.0, left_w - 44.0 - 4.0

    def _wake_outer_priority_card(self) -> None:
        card = self._outer_priority_card
        if card is not None and self.current_module == "outer_road" and self.outer_page == "strategy":
            card.front_version += 1
            card.wake()

    def _release_outer_mouse(self) -> None:
        scene = getattr(self, "scene", None)
        if scene is not None:
            try:
                scene.releaseMouse()
            except RuntimeError:
                pass
            scene.unsetCursor()

    def _end_outer_drag(self) -> None:
        if self._outer_drag is None and self._outer_settle is None:
            return
        had_drag = self._outer_drag is not None
        self._outer_drag = None
        self._outer_settle = None
        self._outer_anim_timer.stop()
        if had_drag:
            self._release_outer_mouse()

    def _ensure_outer_anim(self) -> None:
        if not self._outer_anim_timer.isActive():
            self._outer_anim_timer.start()

    def _outer_anim_tick(self) -> None:
        """弹簧动画：被拖板块跟手，其余板块丝滑让位/回位。"""
        drag = self._outer_drag
        settle = self._outer_settle
        if drag is None and settle is None:
            self._outer_anim_timer.stop()
            return
        now = time.perf_counter()
        _row_x, rows_y0, _row_w = self._outer_priority_row_geometry()
        order = list(self._outer_priority)
        n = len(order)
        lo, hi = rows_y0, rows_y0 + (n - 1) * _PRIORITY_ROW_PITCH
        if drag is not None:
            dragged = order[drag["from"]]
            preview = list(order)
            preview.pop(drag["from"])
            preview.insert(drag["target"], dragged)
            targets = {num: rows_y0 + slot * _PRIORITY_ROW_PITCH for slot, num in enumerate(preview)}
            drag["pos"][dragged] = max(lo, min(hi, drag["mouse_y"] - drag["grab"]))
            state = drag
        else:
            dragged = None
            targets = {num: rows_y0 + slot * _PRIORITY_ROW_PITCH for slot, num in enumerate(order)}
            state = settle
        dt = max(0.001, min(0.04, now - state["t"]))
        state["t"] = now
        steps = 2 if dt > 0.02 else 1
        h = dt / steps
        pos_map = state["pos"]
        vel_map = state["vel"]
        pending = False
        for num in order:
            if num == dragged:
                vel_map[num] = 0.0
                continue
            cur = float(pos_map.get(num, targets[num]))
            vel = float(vel_map.get(num, 0.0))
            tgt = targets[num]
            for _ in range(steps):
                acc = (tgt - cur) * 360.0 - vel * 30.0
                vel += acc * h
                cur += vel * h
            if abs(tgt - cur) < 0.12 and abs(vel) < 0.6:
                cur, vel = float(tgt), 0.0
            else:
                pending = True
            pos_map[num] = cur
            vel_map[num] = vel
        self._wake_outer_priority_card()
        if not pending:
            if drag is None:
                self._outer_settle = None
            self._outer_anim_timer.stop()

    def _outer_scene_pointer(self, etype, pos) -> bool:
        """策略页优先级板块按住拖动排序（由 Proto.eventFilter 在场景鼠标事件前调用）。"""
        if self.current_module != "outer_road" or self.outer_page != "strategy":
            if self._outer_drag is not None:
                self._end_outer_drag()
            return False
        if etype == QEvent.Type.MouseButtonPress:
            return self._outer_drag_press(pos)
        if self._outer_drag is None:
            return False
        if etype == QEvent.Type.MouseMove:
            self._outer_drag_move(pos)
            return True
        if etype == QEvent.Type.MouseButtonRelease:
            self._outer_drag_release(pos)
            return True
        return False

    def _outer_drag_press(self, pos) -> bool:
        if self._outer_running or self._outer_drag is not None:
            return False
        row_x, rows_y0, row_w = self._outer_priority_row_geometry()
        order = list(self._outer_priority)
        n = len(order)
        if not (row_x <= pos.x() <= row_x + row_w):
            return False
        rel = pos.y() - rows_y0
        index = int(rel // _PRIORITY_ROW_PITCH)
        if not (0 <= index < n):
            return False
        top = rows_y0 + index * _PRIORITY_ROW_PITCH
        if not (top <= pos.y() <= top + _PRIORITY_ROW_H):
            return False
        self._outer_settle = None
        self._outer_drag = {
            "from": index,
            "target": index,
            "mouse_y": float(pos.y()),
            "grab": float(pos.y()) - top,
            "pos": {num: rows_y0 + i * _PRIORITY_ROW_PITCH for i, num in enumerate(order)},
            "vel": {num: 0.0 for num in order},
            "t": time.perf_counter(),
        }
        scene = getattr(self, "scene", None)
        if scene is not None:
            try:
                scene.grabMouse()
            except RuntimeError:
                pass
            scene.setCursor(Qt.CursorShape.ClosedHandCursor)
        self._ensure_outer_anim()
        self._wake_outer_priority_card()
        return True

    def _outer_drag_move(self, pos) -> None:
        drag = self._outer_drag
        if drag is None:
            return
        drag["mouse_y"] = float(pos.y())
        _row_x, rows_y0, _row_w = self._outer_priority_row_geometry()
        order = list(self._outer_priority)
        n = len(order)
        center = drag["mouse_y"] - drag["grab"] + _PRIORITY_ROW_H / 2.0
        target = int(round((center - rows_y0 - _PRIORITY_ROW_H / 2.0) / _PRIORITY_ROW_PITCH))
        drag["target"] = max(0, min(n - 1, target))
        lo, hi = rows_y0, rows_y0 + (n - 1) * _PRIORITY_ROW_PITCH
        drag["pos"][order[drag["from"]]] = max(lo, min(hi, drag["mouse_y"] - drag["grab"]))
        self._ensure_outer_anim()
        self._wake_outer_priority_card()

    def _outer_drag_release(self, pos) -> None:
        drag = self._outer_drag
        if drag is None:
            return
        self._outer_drag_move(pos)
        frm, to = drag["from"], drag["target"]
        self._outer_drag = None
        self._release_outer_mouse()
        order = list(self._outer_priority)
        if to != frm:
            num = order.pop(frm)
            order.insert(to, num)
            self._outer_priority = order
            save_outer_road(self._outer_priority, self._outer_daobao)
        _row_x, rows_y0, _row_w = self._outer_priority_row_geometry()
        self._outer_settle = {
            "pos": {num: float(drag["pos"].get(num, rows_y0 + i * _PRIORITY_ROW_PITCH))
                    for i, num in enumerate(order)},
            "vel": {num: float(drag["vel"].get(num, 0.0)) for num in order},
            "t": time.perf_counter(),
        }
        self._ensure_outer_anim()
        self._wake_outer_priority_card()

    def _paint_priority_row(self, p: QPainter, x: float, y: float, w: float, pos_no: int, num: int,
                            col, lifted: bool = False) -> None:
        P.fill_round(p, QRectF(x, y, w, _PRIORITY_ROW_H), 11, col["soft"] if lifted else col["alt"])
        P.text(p, str(pos_no), QRectF(x + 10, y, 18, _PRIORITY_ROW_H), 11, col["muted"], align=LEFT_ALIGN)
        P.text(p, SIMING_NAMES.get(num, str(num)),
               QRectF(x + 30, y, max(40.0, w - 38.0), _PRIORITY_ROW_H), 12.5, col["text"],
               weight=QFont.Weight.Medium, align=LEFT_ALIGN)

    def _paint_outer_priority_rows(self, p: QPainter, inner: QRectF, col, edit_enabled: bool) -> None:
        row_w = inner.width() - 4.0
        rows_y0 = inner.y() + 46.0
        # 拖动/回位动画记录的是页面坐标，绘制用卡片内容局部坐标：按首行偏移统一换算
        page_y0 = CONTENT_TOP + 20.0 + 46.0
        shift = rows_y0 - page_y0

        def local_y(entry: dict, num: int, slot: int) -> float:
            raw = entry["pos"].get(num)
            return raw + shift if raw is not None else rows_y0 + slot * _PRIORITY_ROW_PITCH

        order = list(self._outer_priority)
        drag = self._outer_drag
        if drag is not None and edit_enabled:
            dragged = order[drag["from"]]
            preview = list(order)
            preview.pop(drag["from"])
            preview.insert(drag["target"], dragged)
            for slot, num in enumerate(preview):
                if num == dragged:
                    continue
                y = local_y(drag, num, slot)
                self._paint_priority_row(p, inner.x(), y, row_w, slot + 1, num, col)
            y = local_y(drag, dragged, drag["from"])
            self._paint_priority_row(p, inner.x(), y, row_w, drag["target"] + 1, dragged, col, lifted=True)
            return
        settle = self._outer_settle
        if settle is not None and edit_enabled:
            for i, num in enumerate(order):
                y = local_y(settle, num, i)
                self._paint_priority_row(p, inner.x(), y, row_w, i + 1, num, col)
            return
        for i, num in enumerate(order):
            self._paint_priority_row(p, inner.x(), rows_y0 + i * _PRIORITY_ROW_PITCH, row_w, i + 1, num, col)

    # ---------- 二级侧栏 ----------
    def _compose_outer_road_sidebar(self, rail_y, rail_h, controls, col, deep, tint, tint_amount, rail_w, side_w):
        side_x = LAYOUT_MARGIN + rail_w + RAIL_GAP
        side_y = rail_y

        def side_content(p: QPainter, inner: QRectF) -> None:
            _glyph(p, QRectF(inner.x(), inner.y(), 32, 32), "路", col["soft"], col["accent"], 15, radius=10)
            P.text(p, "域外古路", QRectF(inner.x() + 40, inner.y() - 1, max(40.0, inner.width() - 40), 20), 16,
                   col["text"], weight=QFont.Weight.Bold, align=LEFT_ALIGN)
            P.text(p, "托管", QRectF(inner.x() + 2, inner.y() + 48, 100, 16), 11, col["muted"],
                   align=LEFT_ALIGN)
            ver_y = inner.bottom() - 31.0
            P.text(p, "数据仅保存在本机", QRectF(inner.x(), ver_y + 8, inner.width(), 15), 11, col["muted"],
                   align=Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter)

        controls.append(SoftCard(QRectF(side_x, side_y, side_w, rail_h), radius=30, content=side_content,
                                 tint=tint, tint_amount=tint_amount))
        btn_x = side_x + 12
        btn_w = side_w - 24
        start_y = side_y + 18 + 72
        for i, (key, name) in enumerate(OUTER_ROAD_NAV):
            active = self.current_module == "outer_road" and self.outer_page == key
            controls.append(SoftButton(
                QRectF(btn_x, start_y + i * 46, btn_w, 38),
                name,
                tint=deep if active else QColor("#ffffff"),
                tint_amount=0.78 if active else 0.05,
                text_color=QColor("#ffffff") if active else col["text"],
                on_clicked=lambda k=key: self.show_outer_road_page(k),
                font_size=13.0,
            ))

    # ---------- 运行页 ----------
    def _compose_outer_road_run(self, cx, cw, H, controls, col, accent, deep, tint, tint_amount):
        title, subtitle = PAGE_HEADERS["run"]
        if self._outer_running:
            badge_text = "已暂停" if self._outer_paused else "运行中"
        elif self._outer_failed:
            badge_text = "运行失败"
        elif self._outer_status:
            badge_text = "已停止"
        else:
            badge_text = "未运行"
        self._add_header(cx, cw, controls, col, tint, tint_amount, title, subtitle, badge_text)

        status_y = CONTENT_TOP
        device = dict(getattr(self, "simulator", None) or {})
        if device.get("adb_port"):
            kind = KIND_LABELS.get(device.get("kind", "mumu"), device.get("kind", ""))
            name = device.get("name") or f"实例 {device.get('index', '')}"
            device_line = (f"设备：{name}（{kind}） · "
                           f"ADB {device.get('adb_host') or '127.0.0.1'}:{device['adb_port']}")
            device_color = col["muted"]
        else:
            device_line = "未保存模拟器设备 · 请先在全局设置 → 用户配置中获取"
            device_color = col["danger"]

        if self._outer_running:
            status_text = ("已暂停 · " if self._outer_paused else "") + (self._outer_status or "托管中…")
            status_color = col["accent"] if self._outer_paused else col["text"]
        elif self._outer_status:
            status_text = self._outer_status
            status_color = col["danger"] if self._outer_failed else col["muted"]
        else:
            status_text = "未运行"
            status_color = col["text"]

        desc_line = "开始后自动从 0 进入挑战主界面：启动模拟器 → 检测登录 → 主界面右滑 → 虚天之门 → 域外古路"
        wrap_top_flags = (int(Qt.AlignmentFlag.AlignLeft.value)
                          | int(Qt.AlignmentFlag.AlignTop.value)
                          | int(Qt.TextFlag.TextWordWrap.value))
        inner_w = max(120.0, cw - 44.0)
        status_text_w = max(120.0, inner_w - 210.0)
        status_font = P.font(15, QFont.Weight.DemiBold)
        status_h = max(24.0, float(QFontMetricsF(status_font).boundingRect(
            QRectF(0.0, 0.0, status_text_w, 2000.0), wrap_top_flags, status_text).height()) + 1.0)
        device_text_w = max(80.0, inner_w - 4.0)
        device_h = max(18.0, float(QFontMetricsF(P.font(11.5, QFont.Weight.Medium)).boundingRect(
            QRectF(0.0, 0.0, device_text_w, 2000.0), wrap_top_flags, device_line).height()) + 1.0)
        desc_h = max(16.0, float(QFontMetricsF(P.font(11, QFont.Weight.Medium)).boundingRect(
            QRectF(0.0, 0.0, device_text_w, 2000.0), wrap_top_flags, desc_line).height()) + 1.0)
        device_y = 20.0 + status_h + 4.0
        desc_y = device_y + device_h + 6.0
        # 状态/设备/说明文字放不下时自动换行，按换行后的高度撑高状态卡
        status_card_h = max(_RUN_STATUS_H, desc_y + desc_h + 40.0)

        def status_content(p: QPainter, inner: QRectF) -> None:
            P.text(p, "运行状态", QRectF(inner.x(), inner.y(), 120, 16), 11, col["muted"], align=LEFT_ALIGN)
            text_w = max(120.0, inner.width() - 210.0)
            p.setFont(status_font)
            p.setPen(status_color)
            p.drawText(QRectF(inner.x(), inner.y() + 20.0, text_w, status_h), wrap_top_flags, status_text)
            _wrap(p, device_line, QRectF(inner.x(), inner.y() + device_y, inner.width() - 4.0, device_h),
                  11.5, device_color)
            _wrap(p, desc_line, QRectF(inner.x(), inner.y() + desc_y, inner.width() - 4.0, desc_h),
                  11, col["muted"])

        controls.append(SoftCard(QRectF(cx, status_y, cw, status_card_h), radius=26, content=status_content,
                                 tint=tint, tint_amount=tint_amount))
        btn_y = status_y + 22
        right = cx + cw - 22
        if self._outer_running:
            controls.append(SoftButton(
                QRectF(right - 76, btn_y, 76, 36),
                "停止",
                tint=QColor("#ffffff"),
                tint_amount=0.05,
                text_color=col["danger"],
                on_clicked=self.stop_outer_road,
                font_size=12.5,
            ))
            controls.append(SoftButton(
                QRectF(right - 76 - 8 - 88, btn_y, 88, 36),
                "继续" if self._outer_paused else "暂停",
                tint=deep,
                tint_amount=0.85,
                text_color=QColor("#ffffff"),
                on_clicked=self.toggle_outer_pause,
                font_size=12.5,
            ))
            self._tour_mark("outer_run_button", QRectF(right - 76 - 8 - 88, btn_y, 76 + 8 + 88, 36))
        else:
            controls.append(SoftButton(
                QRectF(right - 120, btn_y, 120, 36),
                "开始托管",
                tint=deep,
                tint_amount=0.85,
                text_color=QColor("#ffffff"),
                on_clicked=self.start_outer_road,
                font_size=12.5,
            ))
            self._tour_mark("outer_run_button", QRectF(right - 120, btn_y, 120, 36))

        log_y = status_y + status_card_h + 10.0
        log_h = max(150.0, H - log_y - 24.0)
        self._prune_outer_logs()
        logs = list(self._outer_logs)
        log_font = P.font(11.5, QFont.Weight.Normal)
        log_fm = QFontMetricsF(log_font)
        time_w = float(log_fm.horizontalAdvance("00:00:00")) + 14.0
        log_inner_w = max(100.0, cw - 44.0)
        msg_w = max(60.0, log_inner_w - 4.0 - time_w)
        log_wrap_flags = (int(Qt.AlignmentFlag.AlignLeft.value)
                          | int(Qt.AlignmentFlag.AlignTop.value)
                          | int(Qt.TextFlag.TextWordWrap.value))

        hcache = self._outer_log_hcache
        if len(hcache) > 4000:
            hcache.clear()

        def msg_metrics(msg: str) -> tuple[float, float]:
            key = (round(msg_w, 1), msg)
            cached = hcache.get(key)
            if cached is not None:
                return cached
            bh = float(log_fm.boundingRect(QRectF(0.0, 0.0, msg_w, 4000.0), log_wrap_flags, msg).height()) + 1.0
            result = (max(_LOG_LINE_H, bh + 3.0), bh)
            hcache[key] = result
            return result

        view_top_pad = 34.0
        view_h = max(_LOG_LINE_H, (log_h - 40.0) - view_top_pad)
        heights = [msg_metrics(msg)[0] for _dt, msg in logs]
        total_h = sum(heights)
        max_scroll = max(0.0, total_h - view_h)
        if self._outer_log_follow or self._outer_log_scroll >= max_scroll - 0.5:
            self._outer_log_follow = True
            scroll = max_scroll
        else:
            scroll = max(0.0, min(self._outer_log_scroll, max_scroll))
        self._outer_log_scroll = scroll
        self._outer_log_scroll_target = (
            max_scroll if self._outer_log_follow
            else max(0.0, min(float(getattr(self, "_outer_log_scroll_target", scroll)), max_scroll))
        )
        self._outer_log_scroll_max = max_scroll
        self._outer_log_card_rect = QRectF(cx, log_y, cw, log_h)
        bar_x = cx + cw - 10.0
        bar_top = log_y + 20.0 + view_top_pad
        if max_scroll > 0.0 and total_h > 0.0:
            bar_thumb_h = max(28.0, view_h * view_h / total_h)
            bar_thumb_y = bar_top + (view_h - bar_thumb_h) * (scroll / max_scroll)
            self._outer_log_bar_track = QRectF(bar_x - 4.0, bar_top, 12.0, view_h)
            self._outer_log_bar_thumb = QRectF(bar_x - 4.0, bar_thumb_y, 12.0, bar_thumb_h)
        else:
            bar_thumb_h, bar_thumb_y = 0.0, 0.0
            self._outer_log_bar_track = None
            self._outer_log_bar_thumb = None

        def log_content(p: QPainter, inner: QRectF) -> None:
            P.text(p, "操作日志", QRectF(inner.x(), inner.y() + 4, 120, 22), 16, col["text"],
                   weight=QFont.Weight.DemiBold, align=LEFT_ALIGN)
            hint = "滚轮可上下查看" if max_scroll > 0.0 else "最新在最下方"
            P.text(p, f"近 2 小时 {len(logs)} 条 · {hint}",
                   QRectF(inner.x() + inner.width() - 250, inner.y() + 8, 250, 16),
                   11, col["muted"], align=Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            if not logs:
                _wrap(p, "暂无日志：点击「开始托管」后，会自动启动模拟器、进入域外古路并开始挂机。",
                      QRectF(inner.x(), inner.y() + 38, inner.width() - 4, 56), 11.5, col["muted"])
                return
            view_top = inner.y() + view_top_pad
            view_bottom = view_top + view_h
            sc = max(0.0, min(float(getattr(self, "_outer_log_scroll", 0.0)), max_scroll))
            msg_x = inner.x() + time_w
            p.save()
            p.setClipRect(QRectF(inner.x(), view_top, inner.width(), view_h))
            y = view_top - sc
            for (dt, msg), entry_h in zip(logs, heights):
                if y + entry_h < view_top:
                    y += entry_h
                    continue
                if y > view_bottom:
                    break
                _entry_h, bh = msg_metrics(msg)
                P.text(p, dt.strftime("%H:%M:%S"), QRectF(inner.x(), y, time_w - 6.0, _LOG_LINE_H), 11.5,
                       col["muted"], align=LEFT_ALIGN)
                p.setFont(log_font)
                p.setPen(col["text"])
                # 长日志换行显示，不再单行省略
                p.drawText(QRectF(msg_x, y + max(0.0, (entry_h - bh) / 2.0), msg_w, bh),
                           log_wrap_flags, msg)
                y += entry_h
            p.restore()
            if max_scroll > 0.0:
                muted = col["muted"]
                # 内容回调使用卡片画布坐标：滚动条画在日志内容右缘（inner 右侧 12px）
                bx = inner.x() + inner.width() + 12.0
                P.fill_round(p, QRectF(bx, view_top, 4.0, view_h), 2.0,
                             QColor(muted.red(), muted.green(), muted.blue(), 40))
                thumb_h = max(28.0, view_h * view_h / total_h)
                thumb_y = view_top + (view_h - thumb_h) * (sc / max_scroll)
                P.fill_round(p, QRectF(bx, thumb_y, 4.0, thumb_h), 2.0,
                             QColor(muted.red(), muted.green(), muted.blue(), 165))

        log_card = SoftCard(QRectF(cx, log_y, cw, log_h), radius=26, content=log_content,
                            tint=tint, tint_amount=tint_amount)
        controls.append(log_card)
        self._outer_log_card = log_card
        return None

    # ---------- 策略页 ----------
    def _compose_outer_road_strategy(self, cx, cw, H, controls, col, accent, deep, tint, tint_amount):
        title, subtitle = PAGE_HEADERS["strategy"]
        self._add_header(cx, cw, controls, col, tint, tint_amount, title, subtitle, None)

        edit_enabled = not self._outer_running
        top = CONTENT_TOP
        gap = 12.0
        left_w = round((cw - gap) * 0.56, 1)
        right_x = cx + left_w + gap
        right_w = cw - gap - left_w

        def priority_content(p: QPainter, inner: QRectF) -> None:
            title_w = max(80.0, inner.width() - 110.0)
            P.text(p, "司命道碑优先级", QRectF(inner.x(), inner.y() + 2, title_w, 24), 17, col["text"],
                   weight=QFont.Weight.DemiBold, align=LEFT_ALIGN)
            P.text(p, "按此顺序检查残纹，靠前优先；按住板块拖动调整",
                   QRectF(inner.x(), inner.y() + 26, inner.width() - 4, 16), 11, col["muted"],
                   align=LEFT_ALIGN)
            self._paint_outer_priority_rows(p, inner, col, edit_enabled)

        priority_card = SoftCard(QRectF(cx, top, left_w, _STRATEGY_CARD_H), radius=26,
                                 content=priority_content, tint=tint, tint_amount=tint_amount)
        self._outer_priority_card = priority_card
        controls.append(priority_card)
        self._tour_mark("outer_priority", QRectF(cx, top, left_w, _STRATEGY_CARD_H))
        reset_btn = SoftButton(
            QRectF(cx + left_w - 22 - 96, top + 16, 96, 30),
            "恢复默认",
            tint=QColor("#ffffff"),
            tint_amount=0.05,
            text_color=col["text"],
            on_clicked=self.reset_outer_priority,
            font_size=11.5,
        )
        reset_btn.set_enabled(edit_enabled)
        controls.append(reset_btn)

        # 道宝优先
        daobao_y = top
        daobao_names = dict(DAOBAO_OPTIONS)
        current_name = daobao_names.get(self._outer_daobao, self._outer_daobao)

        def daobao_content(p: QPainter, inner: QRectF) -> None:
            P.text(p, "道宝优先", QRectF(inner.x(), inner.y() + 2, inner.width() - 4, 24), 17, col["text"],
                   weight=QFont.Weight.DemiBold, align=LEFT_ALIGN)
            _wrap(p, "进入道宝时优先选择的对象；资源不足或已满阶时自动尝试另一个。",
                  QRectF(inner.x(), inner.y() + 28, inner.width() - 4, 32), 11, col["muted"])
            P.text(p, f"当前优先：{current_name}", QRectF(inner.x(), inner.y() + 108, inner.width() - 4, 16), 11.5,
                   col["accent"], weight=QFont.Weight.Medium, align=LEFT_ALIGN)

        controls.append(SoftCard(QRectF(right_x, daobao_y, right_w, _DAOBAO_CARD_H), radius=26,
                                 content=daobao_content, tint=tint, tint_amount=tint_amount))
        self._tour_mark("outer_daobao", QRectF(right_x, daobao_y, right_w, _DAOBAO_CARD_H))
        option_w = (right_w - 44.0 - 8.0) / 2.0
        for i, (value, label) in enumerate(DAOBAO_OPTIONS):
            active = value == self._outer_daobao
            btn = SoftButton(
                QRectF(right_x + 22 + i * (option_w + 8), daobao_y + 20 + 54, option_w, 40),
                f"{label}  ✓" if active else label,
                tint=deep if active else QColor("#ffffff"),
                tint_amount=0.85 if active else 0.05,
                text_color=QColor("#ffffff") if active else col["text"],
                on_clicked=lambda v=value: self.set_outer_daobao(v),
                font_size=12.0,
            )
            btn.set_enabled(edit_enabled)
            controls.append(btn)

        # 进入流程说明
        flow_y = daobao_y + _DAOBAO_CARD_H + 12.0

        def flow_content(p: QPainter, inner: QRectF) -> None:
            P.text(p, "进入流程", QRectF(inner.x(), inner.y() + 2, inner.width() - 4, 24), 17, col["text"],
                   weight=QFont.Weight.DemiBold, align=LEFT_ALIGN)
            for i, step in enumerate(_ENTER_STEPS):
                sy = inner.y() + 36 + i * 44
                P.text(p, f"{i + 1:02d}", QRectF(inner.x(), sy, 24, 20), 11, col["accent"],
                       weight=QFont.Weight.DemiBold, align=LEFT_ALIGN)
                _wrap(p, step, QRectF(inner.x() + 28, sy, max(60.0, inner.width() - 30), 38), 11.5, col["muted"])
            P.text(p, "运行期间策略不可修改，停止后可调整" if self._outer_running else "策略修改会立即保存到本机",
                   QRectF(inner.x(), inner.y() + 36 + 4 * 44 + 2, inner.width() - 4, 16), 11,
                   col["accent"] if self._outer_running else col["muted"], align=LEFT_ALIGN)

        controls.append(SoftCard(QRectF(right_x, flow_y, right_w, _FLOW_CARD_H), radius=26,
                                 content=flow_content, tint=tint, tint_amount=tint_amount))
        return None
