"""福利模块页面组装：今日福利 / 完成记录 / 自动化 / 密令中心（含二级侧栏）。"""
from __future__ import annotations

import threading
from collections import deque
from datetime import date, datetime, timedelta
from pathlib import Path

from PySide6.QtCore import QElapsedTimer, QEvent, QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QFontMetricsF,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import QFileDialog

from liquid_glass import painter as P

from ui.draw import (
    CENTER_ALIGN,
    LEFT_ALIGN,
    RIGHT_ALIGN,
    _glyph,
    _num_font,
    _num_text,
    _pill,
    _pill_w,
    _text_at,
    _wrap,
)
from ui.layout import CONTENT_TOP, HEAD_H, LAYOUT_MARGIN, RAIL_GAP, ROW_H
from ui.theme import SoftButton, SoftCard, SoftCheckbox, SoftSwitch

from . import codes as wechat_codes
from .data import (
    AUTOMATION_CARD_GAP,
    AUTOMATION_CARD_H,
    AUTOMATION_INTRO_H,
    CODE_FETCH_H,
    CODE_FILTERS,
    CODE_ROW_H,
    CODE_STATUS_LABELS,
    HISTORY_ENTRIES,
    HISTORY_FILTERS,
    PAGE_HEADERS,
    PLANNED_MODULES,
    PLATFORMS,
    WELFARE_NAV,
)
from .automation import RunControl, leiting_member, wechat_welfare, xian_codes
from .storage import (
    history_has_task,
    history_kept,
    load_automation_enabled,
    load_codes_state,
    load_wechat_shortcut,
    load_welfare,
    logical_today,
    period_key,
    save_automation_enabled,
    save_codes_state,
    save_wechat_shortcut,
    save_welfare,
    task_key,
)

# 今日福利页竖向节奏：标题卡 + 两张 4 任务平台卡在 1440×720 初始窗口内完整显示
_DASH_GAP = 8.0
_DASH_HEAD_H = 38.0
_DASH_ROW_H = 42.0
_DASH_PAD = 32.0
_DASH_HERO_H = 90.0


def _task_done(task: dict) -> bool:
    if task["kind"] == "binary":
        return bool(task["done"])
    return int(task["value"]) >= int(task["target"])


def _task_last_text(task: dict) -> str:
    """任务行副标题：完成时间按当前日期动态显示「今天 / 昨天 / M/D HH:MM」。"""
    raw = task.get("done_at")
    if isinstance(raw, str) and raw:
        try:
            dt = datetime.fromisoformat(raw)
        except ValueError:
            dt = None
        if dt is not None:
            today = date.today()
            if dt.date() == today:
                return f"今天 {dt.strftime('%H:%M')}"
            if dt.date() == today - timedelta(days=1):
                return f"昨天 {dt.strftime('%H:%M')}"
            return f"{dt.month}/{dt.day} {dt.strftime('%H:%M')}"
    return task["last"]


def _automation_task_status(platform_key: str, history: list) -> tuple[str, list[str], set[str]]:
    """结合完成记录返回 (平台名, 当前周期未完成任务标题, 已完成自动化任务 key)。"""
    if platform_key == "wechat_mini":
        platform_name = wechat_welfare.PLATFORM_NAME
        task_titles = wechat_welfare.WELFARE_TASK_TITLES
    elif platform_key == "leiting":
        platform_name = leiting_member.PLATFORM_NAME
        task_titles = leiting_member.WELFARE_TASK_TITLES
    else:
        return "", [], set()
    platform = next((p for p in PLATFORMS if p["name"] == platform_name), None)
    if platform is None:
        return platform_name, ["*"], set()
    now = datetime.now()
    pending_titles: list[str] = []
    cycles: dict[str, str] = {}
    for task in platform["tasks"]:
        cycles[task["title"]] = task["cycle"]
        if not history_has_task(history, platform_name, task["title"], task["cycle"], now):
            pending_titles.append(task["title"])
    done_keys = {
        key for key, title in task_titles.items()
        if title in cycles and history_has_task(history, platform_name, title, cycles[title], now)
    }
    return platform_name, pending_titles, done_keys


_WEEKDAYS = "一二三四五六日"


def _today_subtitle() -> str:
    d = date.today()
    return f"{d.year}年{d.month}月{d.day}日 · 星期{_WEEKDAYS[d.weekday()]}"


_ICON_DIR = Path(__file__).resolve().parent / "assets"
_GLYPH_ICONS = {"雷": "leiting.png", "逍": "yinian.png", "微": "yinian.png"}  # 平台字形 → 应用图标素材
_icon_cache: dict[str, QPixmap] = {}


def _platform_icon(p: QPainter, rect: QRectF, glyph: str, bg: QColor, fg: QColor, size: float,
                   radius: float = 10.0) -> None:
    """平台标识：有应用图标的平台画圆角图标，其余仍画字形徽章。"""
    name = _GLYPH_ICONS.get(glyph)
    if name is not None:
        pix = _icon_cache.get(name)
        if pix is None:
            pix = QPixmap(str(_ICON_DIR / name))
            _icon_cache[name] = pix
        if not pix.isNull():
            p.save()
            clip = QPainterPath()
            clip.addRoundedRect(rect, radius, radius)
            p.setClipPath(clip, Qt.ClipOperation.IntersectClip)
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            p.drawPixmap(rect, pix, QRectF(pix.rect()))
            p.restore()
            return
    _glyph(p, rect, glyph, bg, fg, size, radius=radius)


def _history_groups(active_filter: str):
    """按记录日期分组：今天 / 昨天 / 更早日期；筛选按真实日期与本周（周一起）判断。"""
    today = date.today()
    week_start = today - timedelta(days=today.weekday())
    buckets: dict[date, list] = {}
    for item in HISTORY_ENTRIES:
        d = item[4].date()
        if active_filter == "今日" and d != today:
            continue
        if active_filter == "本周" and not (week_start <= d <= today):
            continue
        buckets.setdefault(d, []).append(item)
    groups = []
    for d in sorted(buckets, reverse=True):
        if d == today:
            tag, heading = "今天", ""
        elif d == today - timedelta(days=1):
            tag, heading = "昨天", ""
        else:
            tag, heading = "", f"{d.month}月{d.day}日 · 周{_WEEKDAYS[d.weekday()]}"
        groups.append((tag, heading, buckets[d]))
    return groups


class WelfareMixin:
    """福利模块：由 Proto 混入，所有方法通过 self 访问页面状态与控件列表。"""

    def _load_welfare(self) -> None:
        """启动时从 config.json 恢复任务状态与完成记录；已过周期的任务不恢复（按新周期从零开始）。"""
        section = load_welfare()
        today = logical_today()
        saved_tasks = section.get("tasks")
        if isinstance(saved_tasks, dict):
            for platform in PLATFORMS:
                for task in platform["tasks"]:
                    entry = saved_tasks.get(task_key(platform["name"], task["title"]))
                    if not isinstance(entry, dict):
                        continue
                    if entry.get("period") != period_key(task["cycle"], today):
                        continue
                    if task["kind"] == "binary":
                        task["done"] = bool(entry.get("done"))
                    else:
                        try:
                            task["value"] = max(0, min(int(task["target"]), int(entry.get("value", 0))))
                        except (TypeError, ValueError):
                            task["value"] = 0
                    last = entry.get("last")
                    task["last"] = last if isinstance(last, str) and last else "尚未完成"
                    done_at = entry.get("done_at")
                    if isinstance(done_at, str) and done_at:
                        try:
                            datetime.fromisoformat(done_at)
                        except ValueError:
                            pass
                        else:
                            task["done_at"] = done_at
                    if "week_days" in task:
                        try:
                            task["week_days"] = max(0, int(entry.get("week_days", 0)))
                        except (TypeError, ValueError):
                            task["week_days"] = 0
        entries = []
        raw_history = section.get("history")
        if isinstance(raw_history, list):
            for row in raw_history:
                try:
                    if not isinstance(row, (list, tuple)) or len(row) not in (5, 6):
                        continue
                    glyph, title, desc, source, when = row[:5]
                    mode = row[5] if len(row) == 6 else "手动"  # 旧记录没有来源字段，按手动处理
                    when_dt = datetime.fromisoformat(str(when))
                    if not history_kept(when_dt):
                        continue  # 超过 31 天的完成记录自动丢弃
                    entries.append((
                        str(glyph), str(title), str(desc), str(source),
                        when_dt,
                        mode if mode in ("自动", "手动") else "手动",
                    ))
                except (TypeError, ValueError):
                    continue
        HISTORY_ENTRIES[:] = entries
        for platform in PLATFORMS:
            for task in platform["tasks"]:
                if task.get("done_at") or not _task_done(task):
                    continue
                for item in entries:
                    if item[1] == task["title"] and item[3] == platform["name"]:
                        task["done_at"] = item[4].isoformat()
                        break
        self.wechat_shortcut = load_wechat_shortcut()
        self._auto_enabled = load_automation_enabled()
        self._auto_platform = "leiting"
        self._auto_running = False
        self._auto_paused = False
        self._auto_failed = False
        self._auto_status = ""
        self._wechat_need_login = False
        self._auto_control: RunControl | None = None
        self._auto_events: deque = deque()
        self._auto_timer = QTimer(self)
        self._auto_timer.setInterval(150)
        self._auto_timer.timeout.connect(self._poll_automation)
        self._history_scroll_target = 0.0
        self._history_list_card = None
        self._history_del_buttons: list = []
        self._history_del_x = 0.0
        self._history_del_w = 0.0
        self._history_del_h = 0.0
        self._history_del_top = 0.0
        self._history_del_bottom = 0.0
        self._history_anim_timer = QTimer(self)
        self._history_anim_timer.setInterval(16)
        self._history_anim_timer.timeout.connect(self._history_anim_tick)
        codes_state = load_codes_state()
        self._codes_entries: list[dict] = codes_state["entries"]
        self._codes_latest_msgid: str = codes_state["latest_msgid"]
        self._codes_fetched_at: str = codes_state["fetched_at"]
        self._codes_selected: set[str] = set()
        self._codes_page = 0
        self._codes_filter = CODE_FILTERS[0]
        self._codes_list_card = None
        self._codes_row_checkboxes: list = []
        self._codes_anim_playing = False
        self._codes_anim_page = -1
        self._codes_anim_dir = 1
        self._codes_anim_progress = 1.0
        self._codes_anim_clock = QElapsedTimer()
        self._codes_anim_timer = QTimer(self)
        self._codes_anim_timer.setInterval(16)
        self._codes_anim_timer.timeout.connect(self._codes_anim_tick)
        self._codes_running = False
        self._codes_failed = False
        self._codes_status = ""
        self._codes_events: deque = deque()
        self._codes_timer = QTimer(self)
        self._codes_timer.setInterval(150)
        self._codes_timer.timeout.connect(self._poll_codes)
        self._codes_notice = ""
        self._codes_notice_danger = False
        self._codes_notice_timer = QTimer(self)
        self._codes_notice_timer.setSingleShot(True)
        self._codes_notice_timer.timeout.connect(self._clear_codes_notice)
        self._exchange_running = False
        self._exchange_control: RunControl | None = None
        self._exchange_events: deque = deque()
        self._exchange_timer = QTimer(self)
        self._exchange_timer.setInterval(150)
        self._exchange_timer.timeout.connect(self._poll_exchange)
        expiry_cleaned = False
        for entry in self._codes_entries:
            cleaned = wechat_codes.clean_expiry(entry.get("expiry", ""))
            if cleaned != entry.get("expiry", ""):
                entry["expiry"] = cleaned
                expiry_cleaned = True
        if expiry_cleaned or self._block_expired_codes():
            self._save_codes()

    def _save_welfare(self) -> None:
        today = logical_today()
        tasks = {}
        for platform in PLATFORMS:
            for task in platform["tasks"]:
                entry = {"period": period_key(task["cycle"], today), "last": task["last"]}
                if task["kind"] == "binary":
                    entry["done"] = bool(task["done"])
                else:
                    entry["value"] = int(task["value"])
                if "week_days" in task:
                    entry["week_days"] = int(task["week_days"])
                if task.get("done_at"):
                    entry["done_at"] = task["done_at"]
                tasks[task_key(platform["name"], task["title"])] = entry
        # 超过 31 天的完成记录自动清理，避免 config.json 无限增长
        HISTORY_ENTRIES[:] = [it for it in HISTORY_ENTRIES if history_kept(it[4])]
        history = [[g, t, d, s, dt.isoformat(), m] for g, t, d, s, dt, m in HISTORY_ENTRIES]
        save_welfare({"tasks": tasks, "history": history})

    def _reset_expired_tasks(self) -> None:
        """运行中跨天/跨周：把上一周期完成的任务清零并落盘（完成记录保留）。"""
        saved = load_welfare().get("tasks")
        if not isinstance(saved, dict):
            return
        today = logical_today()
        changed = False
        for platform in PLATFORMS:
            for task in platform["tasks"]:
                entry = saved.get(task_key(platform["name"], task["title"]))
                if not isinstance(entry, dict) or entry.get("period") == period_key(task["cycle"], today):
                    continue
                if task["kind"] == "binary":
                    if task["done"]:
                        task["done"] = False
                        changed = True
                elif int(task["value"]):
                    task["value"] = 0
                    changed = True
                if task["last"] != "尚未完成":
                    task["last"] = "尚未完成"
                    changed = True
                if "week_days" in task and int(task["week_days"]):
                    task["week_days"] = 0
                    changed = True
                task.pop("done_at", None)
        if changed:
            self._save_welfare()

    # ---------- 密令中心：抓取、过期自动拉黑、多选批量管理 ----------
    def _save_codes(self) -> None:
        save_codes_state({
            "entries": self._codes_entries,
            "latest_msgid": self._codes_latest_msgid,
            "fetched_at": self._codes_fetched_at,
        })

    def _block_expired_codes(self) -> int:
        """把截止日期已过的待兑换密令自动拉黑，返回本次拉黑的条数。"""
        today = date.today()
        blocked = 0
        for entry in self._codes_entries:
            if entry["status"] == "pending" and wechat_codes.is_expired(
                    entry["expiry"], entry["article_date"], today):
                entry["status"] = "blocked"
                blocked += 1
        return blocked

    def _codes_counts(self) -> dict[str, int]:
        counts = {key: 0 for key in CODE_STATUS_LABELS}
        for entry in self._codes_entries:
            counts[entry["status"]] = counts.get(entry["status"], 0) + 1
        return counts

    def fetch_codes(self) -> None:
        """获取密令：首次抓取相册全部文章，之后只检索新发布的文章。"""
        if self._codes_running or self._exchange_running:
            return
        self._codes_running = True
        self._codes_failed = False
        self._codes_status = "正在获取密令…"
        self._codes_events.clear()
        threading.Thread(target=self._codes_worker, args=(self._codes_latest_msgid,), daemon=True).start()
        self._codes_timer.start()
        self._rebuild()

    def _codes_worker(self, last_msgid: str) -> None:
        events = self._codes_events
        try:
            articles = wechat_codes.list_articles()
            picked = wechat_codes.newer_articles(articles, last_msgid)
            entries = wechat_codes.fetch_articles(picked)
            newest = articles[0]["msgid"] if articles else last_msgid
            events.append(("done", (True, entries, newest, len(picked), len(articles))))
        except Exception as exc:
            events.append(("done", (False, f"获取失败：{exc}", last_msgid, 0, 0)))

    def _poll_codes(self) -> None:
        while self._codes_events:
            kind, payload = self._codes_events.popleft()
            if kind != "done":
                continue
            self._codes_timer.stop()
            self._codes_running = False
            ok, data, newest, picked_n, total_n = payload
            if not ok:
                self._codes_failed = True
                self._codes_status = str(data)
                self._rebuild()
                return
            first_time = not self._codes_fetched_at
            existing = {entry["code"] for entry in self._codes_entries}
            added = 0
            new_rows: list[dict] = []
            for item in data:
                if item.code in existing:
                    continue
                existing.add(item.code)
                new_rows.append({
                    "code": item.code,
                    "reward": item.reward,
                    "expiry": item.expiry,
                    "new": bool(item.new),
                    "article_title": item.article_title,
                    "article_date": item.article_date,
                    "article_url": item.article_url,
                    "status": "pending",
                })
                added += 1
            self._codes_entries = new_rows + self._codes_entries
            self._codes_latest_msgid = newest
            self._codes_fetched_at = datetime.now().strftime("%Y-%m-%d %H:%M")
            auto_blocked = self._block_expired_codes()
            self._codes_entries = self._sort_codes(self._codes_entries)
            if first_time:
                msg = f"首次获取完成：{total_n} 篇文章，共 {len(self._codes_entries)} 条密令"
            elif picked_n == 0:
                msg = "没有新发布的密令文章"
            elif added == 0:
                msg = f"发现 {picked_n} 篇新文章，但没有新的密令"
            else:
                msg = f"发现 {picked_n} 篇新文章，新增 {added} 条密令"
            if auto_blocked:
                msg += f"；{auto_blocked} 条已过期，已自动标记"
            self._codes_status = msg
            self._codes_stop_anim()
            self._codes_page = 0
            self._save_codes()
            self._rebuild()
            return

    @staticmethod
    def _sort_codes(entries: list[dict]) -> list[dict]:
        """待兑换优先：有截止时间的按截止日期由近到远排最前，长期/无截止时间的排其后；
        其余状态最后；组内按文章日期由近到远。"""
        def expiry_ordinal(entry: dict) -> int:
            d = wechat_codes.expiry_date(entry.get("expiry", ""), entry.get("article_date", ""))
            return d.toordinal() if d else 0

        rows = [(entry, expiry_ordinal(entry)) for entry in entries]
        rows.sort(key=lambda r: (r[0].get("article_date", ""), r[1]), reverse=True)

        def rank(row: tuple[dict, int]) -> tuple[int, int]:
            entry, ordinal = row
            if entry["status"] != "pending":
                return (2, 0)
            return (0, ordinal) if ordinal > 0 else (1, 0)

        rows.sort(key=rank)
        return [row[0] for row in rows]

    def _filtered_codes(self) -> list[dict]:
        if self._codes_filter == "全部":
            return self._sort_codes(self._codes_entries)
        return self._sort_codes([e for e in self._codes_entries
                                 if CODE_STATUS_LABELS.get(e["status"], "") == self._codes_filter])

    def set_codes_filter(self, value: str) -> None:
        if value not in CODE_FILTERS or value == self._codes_filter:
            return
        self._codes_stop_anim()
        self._codes_filter = value
        self._codes_page = 0
        self._codes_selected.clear()
        self._rebuild()

    def set_codes_page(self, delta: int) -> None:
        total_pages = max(1, int(getattr(self, "_codes_page_count", 1)))
        page = min(max(0, self._codes_page + delta), total_pages - 1)
        if page != self._codes_page:
            self._codes_page = page
            self._codes_anim_page = page
            self._codes_anim_dir = 1 if delta > 0 else -1
            self._codes_anim_playing = True
            self._codes_anim_progress = 0.0
            self._rebuild()
            self._codes_anim_clock.restart()
            if not self._codes_anim_timer.isActive():
                self._codes_anim_timer.start()

    def set_code_selected(self, code: str, selected: bool) -> None:
        if selected:
            self._codes_selected.add(code)
        else:
            self._codes_selected.discard(code)
        self._codes_stop_anim()
        self._rebuild()

    def select_all_codes(self, selected: bool) -> None:
        visible = [entry["code"] for entry in self._filtered_codes()]
        if selected:
            self._codes_selected.update(visible)
        else:
            self._codes_selected.difference_update(visible)
        self._codes_stop_anim()
        self._rebuild()

    def _codes_stop_anim(self) -> None:
        timer = getattr(self, "_codes_anim_timer", None)
        if timer is not None:
            timer.stop()
        self._codes_anim_playing = False
        self._codes_anim_progress = 1.0

    def _codes_anim_tick(self) -> None:
        if not self._codes_anim_playing:
            self._codes_anim_timer.stop()
            return
        if (self.current_module != "welfare" or self.current_page != "codes"
                or self._codes_page != self._codes_anim_page):
            self._codes_stop_anim()
            return
        t = min(1.0, self._codes_anim_clock.elapsed() / 200.0)
        self._codes_anim_progress = 1.0 - (1.0 - t) * (1.0 - t)
        card = getattr(self, "_codes_list_card", None)
        if t >= 1.0:
            self._codes_anim_timer.stop()
            self._codes_anim_playing = False
            self._codes_anim_progress = 1.0
            for cb in getattr(self, "_codes_row_checkboxes", []):
                cb.visible = True
                cb.enabled = True
        if card is not None:
            card.front_version += 1
            card.wake()

    def batch_set_code_status(self, status: str) -> None:
        """把选中的密令批量设为 待兑换 / 已使用 / 已拉黑。"""
        if status not in CODE_STATUS_LABELS or not self._codes_selected:
            return
        changed = False
        for entry in self._codes_entries:
            if entry["code"] in self._codes_selected and entry["status"] != status:
                entry["status"] = status
                changed = True
        if changed:
            self._codes_stop_anim()
            self._save_codes()
            self._rebuild()

    def block_all_codes(self) -> None:
        if not self._codes_entries:
            return
        changed = False
        for entry in self._codes_entries:
            if entry["status"] != "blocked":
                entry["status"] = "blocked"
                changed = True
        if changed:
            self._codes_stop_anim()
            self._codes_selected.clear()
            self._save_codes()
            self._rebuild()

    def _show_codes_notice(self, text: str, danger: bool = False) -> None:
        self._codes_notice = text
        self._codes_notice_danger = danger
        self._codes_notice_timer.start(1800)
        self._rebuild()

    def _clear_codes_notice(self) -> None:
        if self._codes_notice:
            self._codes_notice = ""
            self._rebuild()

    def go_exchange_codes(self) -> None:
        """前往兑换：用 ADB 驱动模拟器中的一念逍遥，逐条兑换选中的待兑换密令。"""
        if self._exchange_running:
            return
        if self._codes_running:
            self._show_codes_notice("正在获取密令，请稍后再兑换", danger=True)
            return
        filtered = self._filtered_codes()
        codes = [e["code"] for e in filtered
                 if e["code"] in self._codes_selected and e["status"] == "pending"]
        if not codes:
            self._show_codes_notice("未选中待兑换的密令", danger=True)
            return
        profile = getattr(self, "profile", None) or {}
        if not profile.get("account") or not profile.get("password"):
            self._show_codes_notice("尚未配置雷霆账号或密码：请先在全局设置 → 用户配置中填写", danger=True)
            return
        device = dict(self.simulator or {})
        if not device:
            self._show_codes_notice("尚未选择模拟器：请先在全局设置中获取并选择当前设备", danger=True)
            return
        self._exchange_running = True
        self._codes_notice_timer.stop()
        self._codes_notice = f"准备兑换 {len(codes)} 条密令…"
        self._codes_notice_danger = False
        self._exchange_events.clear()
        control = RunControl()
        self._exchange_control = control
        threading.Thread(
            target=self._exchange_worker,
            args=(device, codes, str(profile.get("account", "")), str(profile.get("password", "")), control),
            daemon=True,
        ).start()
        self._exchange_timer.start()
        self._rebuild()

    def _exchange_worker(self, device: dict, codes: list[str], account: str, password: str, control: RunControl) -> None:
        events = self._exchange_events
        try:
            _ok, _lines = xian_codes.run(
                device, codes, account, password,
                on_log=lambda msg: events.append(("log", msg)),
                on_code=lambda code, redeemed: events.append(("code", (code, redeemed))),
                control=control,
            )
            events.append(("done", _ok))
        except Exception as exc:  # noqa: BLE001 - 后台线程兜底，异常转成结束事件
            events.append(("done", f"执行异常：{exc}"))

    def _poll_exchange(self) -> None:
        pending = []
        while self._exchange_events:
            pending.append(self._exchange_events.popleft())
        if not pending:
            return
        dirty = False
        for kind, payload in pending:
            if kind == "log":
                self._codes_notice = str(payload)
                self._codes_notice_danger = False
                dirty = True
            elif kind == "code":
                code, redeemed = payload
                # 无论是否捕捉到奖励横幅，处理过的密令都归入「已使用」
                for entry in self._codes_entries:
                    if entry["code"] == code and entry["status"] != "used":
                        entry["status"] = "used"
                        dirty = True
                self._codes_selected.discard(code)
                dirty = True
            elif kind == "done":
                ok = payload is True
                self._exchange_running = False
                self._exchange_control = None
                self._exchange_timer.stop()
                if isinstance(payload, str):
                    self._codes_notice = payload
                elif not self._codes_notice:
                    self._codes_notice = "兑换完成" if ok else "兑换失败"
                self._codes_notice_danger = not ok
                self._codes_notice_timer.start(4000)
                self._save_codes()
                dirty = True
        if dirty and self.current_module == "welfare" and self.current_page == "codes":
            self._rebuild()

    def _note_task_done(self, platform: dict, task: dict, mode: str = "手动") -> None:
        now = datetime.now()
        item = (platform["glyph"], task["title"], task["desc"], platform["name"], now, mode)
        HISTORY_ENTRIES.insert(0, item)
        task["last"] = f"今天 {now.strftime('%H:%M')}"
        task["done_at"] = now.isoformat()

    # ---------- 自动执行：后台线程按顺序跑各平台任务，主线程轮询刷新界面与记录 ----------
    def _enabled_platforms(self) -> list[str]:
        """按 PLANNED_MODULES 的顺序（雷霆 → 福利站）返回已接入且启用的模块 key。"""
        return [
            module["key"] for module in PLANNED_MODULES
            if module.get("connected") and self._auto_enabled.get(module["key"], True)
        ]

    def set_automation_module_enabled(self, key: str, enabled: bool) -> None:
        """启用或停用某个已接入模块：决定「自动执行」时是否参与执行，状态写入本地配置。"""
        if self._auto_running:
            return
        module = next((m for m in PLANNED_MODULES if m.get("key") == key), None)
        if module is None or not module.get("connected"):
            return
        enabled = bool(enabled)
        if self._auto_enabled.get(key, True) == enabled:
            return
        self._auto_enabled[key] = enabled
        save_automation_enabled(self._auto_enabled)
        self._rebuild()

    def run_automation(self, platform: str = "all") -> None:
        if self._auto_running:
            return
        if platform in ("all", ""):
            platforms = self._enabled_platforms()
        else:
            key = "wechat_mini" if platform == "wechat" else platform
            connected = any(m.get("key") == key and m.get("connected") for m in PLANNED_MODULES)
            platforms = [key] if connected else []
        if not platforms:
            self._auto_platform = "all"
            self._auto_failed = True
            self._auto_status = "未启用任何已接入的自动化模块，请先在自动化页启用"
            self._rebuild()
            return
        if "wechat_mini" in platforms:
            self._wechat_need_login = False
        self._auto_platform = platforms[0]
        self._auto_running = True
        self._auto_paused = False
        self._auto_failed = False
        self._auto_status = "正在启动自动化…"
        self._auto_events.clear()
        control = RunControl()
        self._auto_control = control
        device = dict(self.simulator or {})
        history_snapshot = list(HISTORY_ENTRIES)
        threading.Thread(
            target=self._automation_worker,
            args=(list(platforms), device, control, history_snapshot),
            daemon=True,
        ).start()
        self._auto_timer.start()
        self._rebuild()

    def toggle_automation_pause(self) -> None:
        control = self._auto_control
        if not self._auto_running or control is None:
            return
        if self._auto_paused:
            control.resume()
            self._auto_paused = False
        else:
            control.pause()
            self._auto_paused = True
        self._rebuild()

    def confirm_wechat_logged_in(self) -> None:
        """手动确认已登录微信：消除今日福利里的登录提示。"""
        if not self._wechat_need_login:
            return
        self._wechat_need_login = False
        self._rebuild()

    def stop_automation(self) -> None:
        control = self._auto_control
        if not self._auto_running or control is None:
            return
        control.stop()
        self._auto_paused = False
        self._auto_status = "正在停止…"
        self._rebuild()

    def _automation_worker(self, platforms: list[str], device: dict, control: RunControl,
                           history_snapshot: list) -> None:
        events = self._auto_events
        names = {module["key"]: module["name"] for module in PLANNED_MODULES}

        def emit(kind: str, payload) -> None:
            events.append((kind, payload))

        total = len(platforms)
        lines_out: list[str] = []
        ok_count = 0
        stopped = False
        for index, key in enumerate(platforms):
            if control.stopped:
                stopped = True
                break
            emit("phase", key)
            if total > 1:
                emit("log", f"({index + 1}/{total}) 开始：{names.get(key, key)}")
            on_task = lambda task, k=key: emit("task", (k, task))
            platform_name, pending_titles, done_keys = _automation_task_status(key, history_snapshot)
            try:
                if not pending_titles:
                    msg = f"{platform_name}：今日及本周任务均已有完成记录，跳过"
                    emit("log", msg)
                    ok, lines = True, [msg]
                elif key == "wechat_mini":
                    ok, lines = wechat_welfare.run(
                        getattr(self, "wechat_shortcut", ""),
                        on_log=lambda msg: emit("log", msg),
                        on_task=on_task,
                        on_week_days=lambda days, k=key: emit("week_days", (k, days)),
                        control=control,
                        skip_tasks=done_keys,
                    )
                elif key == "leiting":
                    profile = getattr(self, "profile", None) or {}
                    ok, lines = leiting_member.run(
                        device,
                        on_log=lambda msg: emit("log", msg),
                        on_task=on_task,
                        control=control,
                        account=str(profile.get("account", "")),
                        password=str(profile.get("password", "")),
                        skip_tasks=done_keys,
                    )
                else:
                    ok, lines = False, [f"未接入的模块：{names.get(key, key)}"]
            except Exception as exc:  # noqa: BLE001 - 后台线程兜底，单模块异常不阻断后续模块
                ok, lines = False, [f"执行异常：{exc}"]
            if key == "wechat_mini":
                emit("login_hint", any(wechat_welfare.WECHAT_LOGIN_MSG in line for line in lines))
            lines_out.extend(lines)
            if ok:
                ok_count += 1
            if control.stopped:
                stopped = True
                break
        if control.stopped:
            stopped = True
        if stopped:
            ok_all = False
            if not lines_out or lines_out[-1] != "已手动停止":
                lines_out.append("已手动停止")
        elif total > 1:
            ok_all = ok_count == total
            if ok_all:
                lines_out.append(f"自动执行完成：{total} 个平台全部成功")
            else:
                lines_out.append(f"自动执行完成：{ok_count} 个成功，{total - ok_count} 个失败")
        else:
            ok_all = ok_count == total
        emit("done", (ok_all, lines_out))

    def _poll_automation(self) -> None:
        pending = []
        while self._auto_events:
            pending.append(self._auto_events.popleft())
        if not pending:
            return
        dirty = False
        for kind, payload in pending:
            if kind == "log":
                self._auto_status = str(payload)
                dirty = True
            elif kind == "phase":
                self._auto_platform = str(payload)
                dirty = True
            elif kind == "login_hint":
                self._wechat_need_login = bool(payload)
                dirty = True
            elif kind == "task":
                platform_key, key = payload
                if self._apply_automation_task(str(platform_key), str(key)):
                    dirty = True
            elif kind == "week_days":
                platform_key, days = payload
                if self._apply_week_days(str(platform_key), int(days)):
                    dirty = True
            elif kind == "done":
                ok, lines = payload
                self._auto_running = False
                self._auto_paused = False
                stopped = self._auto_control is not None and self._auto_control.stopped
                self._auto_failed = (not ok) and not stopped
                self._auto_status = str(lines[-1]) if lines else ("执行完成" if ok else "执行失败")
                self._auto_timer.stop()
                self._save_welfare()
                dirty = True
        if (dirty and self.current_module == "welfare"
                and self.current_page in ("dashboard", "history", "automation")):
            self._rebuild()

    def _apply_automation_task(self, platform_key: str, key: str) -> bool:
        """把自动化确认完成的任务同步到「今日福利」，未完成的补上完成记录，已完成的只同步状态。"""
        if platform_key == "wechat_mini":
            titles = wechat_welfare.WELFARE_TASK_TITLES
            platform_name = wechat_welfare.PLATFORM_NAME
        elif platform_key == "leiting":
            titles = leiting_member.WELFARE_TASK_TITLES
            platform_name = leiting_member.PLATFORM_NAME
        else:
            return False
        title = titles.get(key)
        platform = next((p for p in PLATFORMS if p["name"] == platform_name), None)
        if not title or platform is None:
            return False
        for task in platform["tasks"]:
            if task["title"] != title:
                continue
            was_done = _task_done(task)
            if task["kind"] == "binary":
                task["done"] = True
            else:
                task["value"] = int(task["target"])
            if not was_done:
                self._note_task_done(platform, task, mode="自动")
            return True
        return False

    def _apply_week_days(self, platform_key: str, days: int) -> bool:
        """同步福利站本周累计签到天数到「周签到 3/5 日礼包」任务。"""
        if platform_key != "wechat_mini":
            return False
        platform = next((p for p in PLATFORMS if p["name"] == wechat_welfare.PLATFORM_NAME), None)
        if platform is None:
            return False
        days = max(0, int(days))
        changed = False
        for task in platform["tasks"]:
            if "week_days" in task and int(task["week_days"]) != days:
                task["week_days"] = days
                changed = True
        return changed

    def choose_wechat_shortcut(self) -> None:
        """为「一念逍遥手游福利站」手动选择桌面快捷方式（.lnk），路径保存到本地配置。"""
        auto = wechat_welfare.find_shortcut()
        start = str(Path(auto).parent) if auto else str(Path.home() / "Desktop")
        if not Path(start).is_dir():
            start = str(Path.home())
        path, _selected = QFileDialog.getOpenFileName(
            getattr(self, "window", None),
            "选择「一念逍遥手游福利站」快捷方式",
            start,
            "微信快捷方式 (*.lnk *.url);;所有文件 (*)",
        )
        if not path:
            return
        self.wechat_shortcut = path
        save_wechat_shortcut(path)
        if not self._auto_running and self._auto_platform == "wechat_mini":
            self._auto_status = ""
            self._auto_failed = False
        self._rebuild()

    def _reset_task(self, source: str, title: str) -> None:
        for platform in PLATFORMS:
            if platform["name"] != source:
                continue
            for task in platform["tasks"]:
                if task["title"] != title:
                    continue
                if task["kind"] == "binary":
                    task["done"] = False
                else:
                    task["value"] = 0
                task["last"] = "尚未完成"
                task.pop("done_at", None)
                return

    def _reset_all_tasks(self) -> None:
        for platform in PLATFORMS:
            for task in platform["tasks"]:
                if task["kind"] == "binary":
                    task["done"] = False
                else:
                    task["value"] = 0
                task["last"] = "尚未完成"
                task.pop("done_at", None)

    def delete_history_item(self, item) -> None:
        for ii, existing in enumerate(HISTORY_ENTRIES):
            if existing is item:
                del HISTORY_ENTRIES[ii]
                self._reset_task(item[3], item[1])
                break
        self._save_welfare()
        self._rebuild()

    def clear_history(self) -> None:
        HISTORY_ENTRIES.clear()
        self._reset_all_tasks()
        self._save_welfare()
        self._rebuild()

    def _stats(self) -> dict:
        tasks = [t for p in PLATFORMS for t in p["tasks"]]
        day = [t for t in tasks if t["cycle"] == "day"]
        week = [t for t in tasks if t["cycle"] == "week"]
        sign = [t for t in tasks if t.get("sign")]
        return {
            "sign_done": sum(1 for t in sign if t.get("done")),
            "day_done": sum(1 for t in day if _task_done(t)),
            "day_total": len(day),
            "week_done": sum(1 for t in week if _task_done(t)),
            "week_total": len(week),
        }

    def _compose_sidebar(self, rail_y, rail_h, controls, col, deep, tint, tint_amount, rail_w, side_w):
        side_x = LAYOUT_MARGIN + rail_w + RAIL_GAP
        side_y = rail_y

        def side_content(p: QPainter, inner: QRectF) -> None:
            _glyph(p, QRectF(inner.x(), inner.y(), 32, 32), "福", col["soft"], col["accent"], 15, radius=10)
            P.text(p, "福利", QRectF(inner.x() + 40, inner.y() - 1, max(40.0, inner.width() - 40), 20), 16,
                   col["text"], weight=QFont.Weight.Bold, align=LEFT_ALIGN)
            P.text(p, "工作台", QRectF(inner.x() + 2, inner.y() + 48, 100, 16), 11, col["muted"],
                   align=LEFT_ALIGN)
            ver_y = inner.bottom() - 31.0
            P.text(p, "数据仅保存在本机", QRectF(inner.x(), ver_y + 8, inner.width(), 15), 11, col["muted"],
                   align=Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter)

        side = SoftCard(QRectF(side_x, side_y, side_w, rail_h), radius=30, content=side_content,
                        tint=tint, tint_amount=tint_amount)
        controls.append(side)

        btn_x = side_x + 12
        btn_w = side_w - 24
        start_y = side_y + 18 + 72
        for i, (key, name) in enumerate(WELFARE_NAV):
            active = self.current_page == key and self.current_module == "welfare"
            btn = SoftButton(
                QRectF(btn_x, start_y + i * 46, btn_w, 38),
                name,
                tint=deep if active else QColor("#ffffff"),
                tint_amount=0.78 if active else 0.05,
                text_color=QColor("#ffffff") if active else col["text"],
                on_clicked=lambda k=key: self.show_page(k),
                font_size=13.0,
            )
            controls.append(btn)
        self._tour_mark("welfare_nav", QRectF(btn_x - 6, start_y - 6, btn_w + 12,
                                              len(WELFARE_NAV) * 46 - 8 + 12))

    def _compose_dashboard(self, cx, cw, H, controls, col, accent, deep, tint, tint_amount):
        title = PAGE_HEADERS["dashboard"][0]
        subtitle = _today_subtitle()
        self._badge = self._add_header(cx, cw, controls, col, tint, tint_amount, title, subtitle, None)
        # 标题栏右上角：未运行时「自动执行」；运行中换成「暂停/继续」+「停止」两个按钮
        if self._auto_running:
            controls.append(SoftButton(
                QRectF(cx + cw - 176.0, 45, 84.0, 34),
                "继续" if self._auto_paused else "暂停",
                tint=deep,
                tint_amount=0.85,
                text_color=QColor("#ffffff"),
                on_clicked=self.toggle_automation_pause,
                font_size=12.5,
            ))
            controls.append(SoftButton(
                QRectF(cx + cw - 84.0, 45, 84.0, 34),
                "停止",
                tint=QColor("#ffffff"),
                tint_amount=0.05,
                text_color=col["danger"],
                on_clicked=self.stop_automation,
                font_size=12.5,
            ))
            self._tour_mark("dashboard_auto", QRectF(cx + cw - 176.0, 45, 176.0, 34))
        else:
            controls.append(SoftButton(
                QRectF(cx + cw - 136.0, 45, 136.0, 34),
                "自动执行",
                tint=deep,
                tint_amount=0.85,
                text_color=QColor("#ffffff"),
                on_clicked=self.run_automation,
                font_size=12.5,
            ))
            self._tour_mark("dashboard_auto", QRectF(cx + cw - 136.0, 45, 136.0, 34))
        if self._wechat_need_login:
            # 自动执行因微信未登录失败时，在按钮下方提示并提供「已登录」手动消除
            controls.append(SoftButton(
                QRectF(cx + cw - 68.0, 84.0, 68.0, 27.0),
                "已登录",
                tint=QColor("#ffffff"),
                tint_amount=0.05,
                text_color=col["text"],
                on_clicked=self.confirm_wechat_logged_in,
                font_size=11.0,
            ))

        # Hero 卡：全屏唯一 L1 主角大数字（轻字重 + 基线对齐 + 等宽数字 + -2px 光学补偿）

        # Hero 卡：全屏唯一 L1 主角大数字（轻字重 + 基线对齐 + 等宽数字 + -2px 光学补偿）
        def hero_content(p: QPainter, inner: QRectF) -> None:
            st = self._stats()
            base = inner.y() + 45.0
            cap_font = P.font(11.5, QFont.Weight.Medium)
            _text_at(p, "今日任务", inner.x(), inner.y() + 9.0, cap_font, col["muted"])
            done, total = st["day_done"], st["day_total"]
            nx = inner.x() - 2.0
            nw = _text_at(p, str(done), nx, base, _num_font(42, QFont.Weight.Light), col["text"])
            sx = nx + nw + 8.0
            sx += _text_at(p, f"/ {total} 项已完成", sx, base, P.font(14, QFont.Weight.Medium),
                           col["muted"]) + 8.0
            sx += _text_at(p, "·", sx, base, P.font(13.5, QFont.Weight.Medium), col["muted"]) + 8.0
            if done >= total:
                _text_at(p, "今日已全部完成", sx, base, P.font(13.5, QFont.Weight.Medium), accent)
            else:
                _text_at(p, f"还差 {total - done} 项", sx, base, P.font(13.5, QFont.Weight.Medium),
                         col["muted"])
            if HISTORY_ENTRIES:
                dt = HISTORY_ENTRIES[0][4]
                today = date.today()
                if dt.date() == today:
                    last_val, last_suf = "今天", dt.strftime("%H:%M")
                elif dt.date() == today - timedelta(days=1):
                    last_val, last_suf = "昨天", dt.strftime("%H:%M")
                else:
                    last_val, last_suf = f"{dt.month}/{dt.day}", dt.strftime("%H:%M")
            else:
                last_val, last_suf = "—", ""
            cols = (
                ("本周任务", str(st["week_done"]), f"/ {st['week_total']}"),
                ("上次完成", last_val, last_suf),
            )
            w = 116
            val_font = _num_font(22, QFont.Weight.DemiBold)
            suf_font = _num_font(12, QFont.Weight.Medium)
            val_fm, suf_fm = QFontMetricsF(val_font), QFontMetricsF(suf_font)
            for i, (cap, val, suf) in enumerate(cols):
                rx = inner.right() - (len(cols) - 1 - i) * w
                _text_at(p, cap, rx, inner.y() + 9.0, cap_font, col["muted"], align_right=True)
                vw = float(val_fm.horizontalAdvance(val))
                sw = float(suf_fm.horizontalAdvance(suf)) if suf else 0.0
                gap = 5.0 if suf else 0.0
                start = rx - (vw + gap + sw)
                _text_at(p, val, start, base, val_font, col["text"])
                if suf:
                    _text_at(p, suf, start + vw + gap, base, suf_font, col["muted"])

        hero = SoftCard(QRectF(cx, CONTENT_TOP, cw, _DASH_HERO_H), radius=26, content=hero_content,
                         tint=tint, tint_amount=tint_amount)
        self._cards.append(hero)
        controls.append(hero)

        # 平台卡
        y = CONTENT_TOP + _DASH_HERO_H + _DASH_GAP
        for platform in PLATFORMS:
            tasks = platform["tasks"]

            def make_content(platform=platform):
                def content(p: QPainter, inner: QRectF) -> None:
                    gx, gy = inner.x(), inner.y()
                    inner_w = inner.width()
                    name_w = max(120.0, min(560.0, inner_w - 42.0 - 150.0))
                    title_w = max(120.0, min(560.0, inner_w - 4.0 - 120.0))
                    bar_w = max(120.0, min(320.0, inner_w - 188.0 - 16.0))
                    _platform_icon(p, QRectF(gx, gy + 3, 32, 32), platform["glyph"],
                                   QColor(accent.red(), accent.green(), accent.blue(), 56), accent, 16, radius=10)
                    P.text(p, platform["name"], QRectF(gx + 42, gy, name_w, _DASH_HEAD_H), 15, col["text"],
                           weight=QFont.Weight.DemiBold, align=Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
                    done_n = sum(1 for t in platform["tasks"] if _task_done(t))
                    done_s = f"{done_n} / {len(platform['tasks'])} 已完成"
                    done_font = _num_font(12, QFont.Weight.Medium)
                    _text_at(p, done_s, inner.right(), gy + 19.0, done_font, col["muted"], align_right=True)
                    for i, task in enumerate(platform["tasks"]):
                        ry = gy + _DASH_HEAD_H + i * _DASH_ROW_H
                        if i:
                            p.setPen(col["divider"])
                            p.drawLine(int(inner.x() + 2), int(ry), int(inner.right() - 2), int(ry))
                        P.text(p, task["title"], QRectF(inner.x() + 4, ry + 2, title_w, 20), 14, col["text"],
                               align=Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
                        last_text = _task_last_text(task)
                        if "week_days" in task and not _task_done(task):
                            last_text = f"本周已签到 {int(task['week_days'])} 天 · {last_text}"
                        P.text(p, last_text, QRectF(inner.x() + 4, ry + 19, title_w, 16),
                               11.5, col["muted"], align=Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
                        if task["kind"] == "counter":
                            frac = max(0.0, min(1.0, int(task["value"]) / max(int(task["target"]), 1)))
                            P.draw_track(p, inner.x() + 4, ry + 36, bar_w, 5, inner.x() + 4 + bar_w * frac,
                                         col["track"], accent)
                            val_color = accent if task["value"] >= task["target"] else col["text"]
                            _num_text(p, f"{task['value']} / {task['target']}",
                                      QRectF(inner.right() - 248, ry + 9, 104, 24), 14, val_color,
                                      weight=QFont.Weight.DemiBold)
                return content

            card_h = _DASH_HEAD_H + len(tasks) * _DASH_ROW_H + _DASH_PAD
            card_rect = QRectF(cx, y, cw, card_h)
            card = SoftCard(card_rect, radius=26, content=make_content(),
                             tint=tint, tint_amount=tint_amount)
            self._cards.append(card)
            controls.append(card)

            inner_right = card_rect.right() - 22
            for i, task in enumerate(tasks):
                row_y = card_rect.y() + 20 + _DASH_HEAD_H + i * _DASH_ROW_H
                if task["kind"] == "binary":
                    btn = SoftButton(QRectF(inner_right - 108, row_y + 4, 108, 34), "完成", font_size=13.5)

                    def binary_sync(task=task, btn=btn):
                        done = bool(task["done"])
                        btn.label = "已完成 ✓" if done else "完成"
                        btn.tint = QColor("#ffffff") if done else deep
                        btn.tint_amount = 0.05 if done else 0.85
                        btn.text_color = col["muted"] if done else QColor("#ffffff")
                        btn.set_enabled(not done)
                        btn.refresh()

                    def binary_click(task=task, platform=platform):
                        if task["done"]:
                            return  # 已完成不能在这里取消，只能在完成记录里删除
                        task["done"] = True
                        self._note_task_done(platform, task)
                        self._sync()

                    btn.on_clicked = binary_click
                    binary_sync()
                    self._syncers.append(binary_sync)
                    controls.append(btn)
                else:
                    minus = SoftButton(QRectF(inner_right - 48 - 8 - 34 - 8 - 34, row_y + 4, 34, 34), "−", font_size=15.0)
                    plus = SoftButton(QRectF(inner_right - 48 - 8 - 34, row_y + 4, 34, 34), "＋", font_size=15.0)
                    max_btn = SoftButton(QRectF(inner_right - 48, row_y + 4, 48, 34), "最大", font_size=12.0)

                    def make_step(task, platform, delta):
                        def step():
                            if delta < 0 and _task_done(task):
                                return  # 已达标后不能在这里回退，只能在完成记录里删除
                            was_done = _task_done(task)
                            task["value"] = max(0, min(int(task["target"]), int(task["value"]) + delta))
                            if _task_done(task) and not was_done:
                                self._note_task_done(platform, task)
                            self._sync()
                        return step

                    def make_max(task, platform):
                        def step_max():
                            was_done = _task_done(task)
                            task["value"] = int(task["target"])
                            if not was_done:
                                self._note_task_done(platform, task)
                            self._sync()
                        return step_max

                    def counter_sync(task=task, minus=minus, plus=plus, max_btn=max_btn):
                        for b in (minus, plus, max_btn):
                            b.tint = QColor("#ffffff")
                            b.tint_amount = 0.05
                            b.text_color = col["text"]
                        plus.set_enabled(int(task["value"]) < int(task["target"]))
                        max_btn.set_enabled(int(task["value"]) < int(task["target"]))
                        minus.set_enabled(0 < int(task["value"]) < int(task["target"]))
                        for b in (minus, plus, max_btn):
                            b.refresh()

                    minus.on_clicked = make_step(task, platform, -1)
                    plus.on_clicked = make_step(task, platform, 1)
                    max_btn.on_clicked = make_max(task, platform)
                    counter_sync()
                    self._syncers.append(counter_sync)
                    controls.extend((minus, plus, max_btn))

            y += card_h + _DASH_GAP

        header_w = min(560.0, max(cw - 152.0, 200.0))

        def extras(p: QPainter) -> None:
            # 提示文字划入标题卡玻璃边缘时用渐变淡出，形成逐渐被玻璃覆盖的效果
            glass_right = cx + header_w
            fade_w = 26.0

            def fade_pen(base: QColor) -> QPen:
                grad = QLinearGradient(glass_right, 0.0, glass_right + fade_w, 0.0)
                c0 = QColor(base)
                c0.setAlpha(0)
                c1 = QColor(base)
                c1.setAlpha(255)
                grad.setColorAt(0.0, c0)
                grad.setColorAt(1.0, c1)
                return QPen(QBrush(grad), 1.0)

            if self._wechat_need_login:
                hint_font = P.font(11.5, QFont.Weight.Medium)
                hint_fm = QFontMetricsF(hint_font)
                hint_text = "请先手动登录微信"
                hint_w = float(hint_fm.horizontalAdvance(hint_text))
                hint_right = cx + cw - 68.0 - 10.0
                baseline = 84.0 + 27.0 / 2.0 + float(hint_fm.capHeight()) / 2.0
                p.setFont(hint_font)
                p.setPen(fade_pen(col["danger"]))
                p.drawText(QPointF(hint_right - hint_w, baseline), hint_text)
            if not self._auto_status:
                return
            x0 = cx + header_w + 12.0
            x1 = cx + cw - (176.0 if self._auto_running else 136.0) - 14.0
            if self._auto_running:
                color = col["accent"] if self._auto_paused else col["muted"]
                status = ("已暂停 · " + self._auto_status) if self._auto_paused else self._auto_status
            else:
                color = col["danger"] if self._auto_failed else col["accent"]
                status = self._auto_status
            font = P.font(11.5, QFont.Weight.Medium)
            fm = QFontMetricsF(font)
            p.setFont(font)
            p.setPen(fade_pen(color))
            # 布局宽度不小于初始窗口下的可用宽度，变窄时整块文字左移并被玻璃渐变覆盖；
            # 但每行宽度收在玻璃及渐隐覆盖区右侧，长日志分成最多三行，避免字被玻璃盖住看不全
            avail_w = max(x1 - (glass_right + fade_w), 140.0)
            layout_w = min(max(x1 - x0, 210.0), avail_w)
            # 短前缀（「点击快捷方式：」等）单独占一行，正文从下一行起按整行宽度换行，最多三行
            colon = status.find("：")
            if 0 < colon <= 6:
                prefix, body = status[:colon + 1], status[colon + 1:]
            else:
                prefix, body = "", status
            body_w = max(20.0, layout_w)
            full_lines = 1 if prefix else 2
            body_rows: list[str] = []
            idx = 0
            while idx < len(body) and len(body_rows) < full_lines:
                row1 = ""
                while idx < len(body):
                    ch = body[idx]
                    if row1 and float(fm.horizontalAdvance(row1 + ch)) > body_w:
                        break
                    row1 += ch
                    idx += 1
                body_rows.append(row1)
            if idx < len(body):
                body_rows.append(str(fm.elidedText(body[idx:], Qt.TextElideMode.ElideRight, int(body_w))))
            rows = ([prefix] if prefix else []) + body_rows
            if not rows:
                rows.append("")
            line_h = float(fm.boundingRect(
                QRectF(0.0, 0.0, layout_w, 2000.0),
                int(Qt.AlignmentFlag.AlignLeft.value) | int(Qt.TextFlag.TextWordWrap.value),
                "测\n测").height()) / 2.0
            block_w = max(float(fm.horizontalAdvance(row)) for row in rows)
            block_x = x1 - block_w
            top = 62.0 - line_h * len(rows) / 2.0
            for i, row in enumerate(rows):
                p.drawText(QRectF(block_x, top + i * line_h, block_w + 2.0, line_h),
                           int(LEFT_ALIGN.value), row)

        return extras

    def _compose_history(self, cx, cw, H, controls, col, accent, deep, tint, tint_amount):
        total = len(HISTORY_ENTRIES)
        title, subtitle = PAGE_HEADERS["history"]
        self._add_header(cx, cw, controls, col, tint, tint_amount, title, subtitle, f"{total} 条有效记录")

        for i, label in enumerate(HISTORY_FILTERS):
            active = label == self.history_filter
            btn = SoftButton(
                QRectF(cx + i * 86, CONTENT_TOP, 78, 38),
                label,
                tint=deep if active else QColor("#ffffff"),
                tint_amount=0.85 if active else 0.05,
                text_color=QColor("#ffffff") if active else col["text"],
                on_clicked=lambda v=label: self.set_history_filter(v),
                font_size=13.0,
            )
            controls.append(btn)
        self._tour_mark("history_filters", QRectF(cx - 6, CONTENT_TOP - 6,
                                                   86 * (len(HISTORY_FILTERS) - 1) + 78 + 12, 38 + 12))

        clear_w = 98.0
        clear_btn = SoftButton(
            QRectF(cx + cw - clear_w, CONTENT_TOP, clear_w, 38),
            "全部删除",
            tint=QColor("#ffffff"),
            tint_amount=0.05,
            text_color=col["danger"],
            on_clicked=self.clear_history,
            font_size=12.5,
        )
        clear_btn.set_enabled(total > 0)
        controls.append(clear_btn)

        groups = _history_groups(self.history_filter)
        shown = sum(len(items) for _, _, items in groups)
        list_y = CONTENT_TOP + 38.0 + 12.0
        list_h = max(H - LAYOUT_MARGIN - list_y, 240.0)
        inner_h = list_h - 40.0
        del_w, del_h, del_gap = 54.0, 28.0, 10.0
        del_reserve = del_w + del_gap

        def row_positions():
            """(行顶 y, item)，与 list_content 绘制位置一致（相对卡片内容区顶部）。"""
            rows = []
            y = 0.0
            for gi, (tag, heading, items) in enumerate(groups):
                if gi:
                    y += 8.0
                y += 26.0
                for item in items:
                    rows.append((y, item))
                    y += 60.0
            return rows

        rows = row_positions()
        content_h = (rows[-1][0] + 60.0 + 6.0 + 16.0 + 4.0) if rows else 0.0
        max_scroll = max(0.0, content_h - inner_h)
        scroll = max(0.0, min(float(getattr(self, "_history_scroll", 0.0)), max_scroll))
        self._history_scroll = scroll
        self._history_scroll_max = max_scroll
        self._history_scroll_target = max(0.0, min(float(getattr(self, "_history_scroll_target", scroll)), max_scroll))
        self._history_list_rect = QRectF(cx, list_y, cw, list_h)
        bar_x = cx + cw - 10.0
        if max_scroll > 0.0 and content_h > 0.0:
            bar_thumb_h = max(30.0, inner_h * inner_h / content_h)
            bar_thumb_y = list_y + 20.0 + (inner_h - bar_thumb_h) * (scroll / max_scroll)
            self._history_bar_track = QRectF(bar_x - 4.0, list_y + 20.0, 12.0, inner_h)
            self._history_bar_thumb = QRectF(bar_x - 4.0, bar_thumb_y, 12.0, bar_thumb_h)
        else:
            bar_thumb_h, bar_thumb_y = 0.0, 0.0
            self._history_bar_track = None
            self._history_bar_thumb = None
        # 标签按固定列宽右对齐：来源列与模式列在所有记录条上位置一致
        source_slot = max(
            [_pill_w(platform["name"], 11, 10.0, QFont.Weight.DemiBold) for platform in PLATFORMS]
            + [_pill_w(source, 11, 10.0, QFont.Weight.DemiBold)
               for _tag, _heading, items in groups for _g, _t, _s, source, _dt, _m in items]
        )
        mode_slot = max(_pill_w("自动", 11, 8.0, QFont.Weight.DemiBold),
                        _pill_w("手动", 11, 8.0, QFont.Weight.DemiBold))

        def list_content(p: QPainter, inner: QRectF) -> None:
            w = inner.width()
            if not groups:
                cy = inner.y() + 70.0
                _glyph(p, QRectF(inner.x() + (w - 54) / 2.0, cy, 54, 54), "✓", col["soft"], col["accent"], 22, radius=27)
                heading = "这个范围内还没有完成记录" if total else "还没有完成记录"
                P.text(p, heading, QRectF(inner.x(), cy + 68, w, 26), 16, col["text"],
                       weight=QFont.Weight.DemiBold, align=CENTER_ALIGN)
                sub = "试试切换到其他时间范围。" if total else "在今日福利中标记任意一项完成，这里就会留下第一条记录。"
                P.text(p, sub, QRectF(inner.x(), cy + 98, w, 18), 11.5, col["muted"], align=CENTER_ALIGN)
                return
            sc = max(0.0, min(float(getattr(self, "_history_scroll", 0.0)), max_scroll))
            p.save()
            p.setClipRect(inner)
            y = inner.y() - sc
            for gi, (tag, heading, items) in enumerate(groups):
                if gi:
                    y += 8.0
                if tag:
                    P.text(p, tag, QRectF(inner.x(), y, 44, 22), 14, col["accent"],
                           weight=QFont.Weight.DemiBold, align=LEFT_ALIGN)
                    if heading:
                        P.text(p, heading, QRectF(inner.x() + 46, y, 260, 22), 11, col["muted"], align=LEFT_ALIGN)
                else:
                    P.text(p, heading, QRectF(inner.x(), y, 260, 22), 11.5, col["muted"], align=LEFT_ALIGN)
                P.text(p, f"{len(items)} 条", QRectF(inner.x() + w - 80, y, 80, 22), 11, col["muted"],
                       align=RIGHT_ALIGN)
                y += 26.0
                for glyph, task_title, task_sub, source, dt, mode in items:
                    if y + 52.0 >= inner.y() and y <= inner.y() + inner.height():
                        P.fill_round(p, QRectF(inner.x(), y, w, 52), 12, col["alt"])
                        _platform_icon(p, QRectF(inner.x() + 12, y + 10, 32, 32), glyph,
                                       col["soft"], col["accent"], 14, radius=10)
                        text_w = max(120.0, w - 54.0 - 240.0 - del_reserve)
                        P.text(p, task_title, QRectF(inner.x() + 54, y + 5, text_w, 20), 13.5, col["text"],
                               weight=QFont.Weight.DemiBold, align=LEFT_ALIGN)
                        P.text(p, task_sub, QRectF(inner.x() + 54, y + 25, text_w, 16), 11, col["muted"],
                               align=LEFT_ALIGN)
                        rx = inner.x() + w - 12.0 - del_reserve  # 删除按钮左侧留位
                        pw = _pill_w(source, 11, 10.0, QFont.Weight.DemiBold)
                        source_x = rx - source_slot + (source_slot - pw) / 2.0
                        _pill(p, source_x, y + 6, 22, source, col["gold_soft"], col["gold"],
                              size=11, pad=10.0, weight=QFont.Weight.DemiBold)
                        if mode == "自动":
                            m_bg, m_fg = col["soft"], col["accent"]
                            m_border = QColor(accent.red(), accent.green(), accent.blue(), 90)
                        else:
                            m_bg, m_fg = col["alt"], col["muted"]
                            m_border = None
                        mw = _pill_w(mode, 11, 8.0, QFont.Weight.DemiBold)
                        mode_x = rx - source_slot - 6.0 - mode_slot + (mode_slot - mw)
                        _pill(p, mode_x, y + 6, 22, mode, m_bg, m_fg,
                              size=11, pad=8.0, weight=QFont.Weight.DemiBold, border=m_border)
                        _text_at(p, dt.strftime("%H:%M"), rx, y + 41.0, _num_font(11, QFont.Weight.Medium),
                                 col["muted"], align_right=True)
                    y += 60.0
            P.text(p, "仅展示当前仍有效的完成记录 · 撤销完成会移除对应的本次记录",
                   QRectF(inner.x(), y + 6, w, 16), 11, col["muted"], align=CENTER_ALIGN)
            p.restore()
            if max_scroll > 0.0:
                muted = col["muted"]
                # 内容回调使用卡片画布坐标：滚动条画在列表内容右缘（inner 右侧 12px）
                bx = inner.x() + w + 12.0
                P.fill_round(p, QRectF(bx, inner.y(), 4.0, inner.height()), 2.0,
                             QColor(muted.red(), muted.green(), muted.blue(), 40))
                thumb_h = max(30.0, inner.height() * inner.height() / content_h)
                thumb_y = inner.y() + (inner.height() - thumb_h) * (sc / max_scroll)
                P.fill_round(p, QRectF(bx, thumb_y, 4.0, thumb_h), 2.0,
                             QColor(muted.red(), muted.green(), muted.blue(), 165))

        card = SoftCard(QRectF(cx, list_y, cw, list_h), radius=26, content=list_content,
                        tint=tint, tint_amount=tint_amount)
        controls.append(card)
        self._history_list_card = card

        inner_x, inner_w = cx + 22.0, cw - 44.0
        if not groups:
            bw = 132.0
            jump_btn = SoftButton(
                QRectF(inner_x + (inner_w - bw) / 2.0, list_y + 20.0 + 70.0 + 128.0, bw, 36),
                "查看全部记录" if total else "去完成一项",
                tint=deep,
                tint_amount=0.85,
                text_color=QColor("#ffffff"),
                on_clicked=(lambda: self.set_history_filter("全部")) if total
                else (lambda: self.show_page("dashboard")),
                font_size=12.5,
            )
            controls.append(jump_btn)

        inner_top = list_y + 20.0
        inner_bottom = list_y + list_h - 20.0
        self._history_del_x = inner_x + inner_w - 12.0 - del_w
        self._history_del_w = del_w
        self._history_del_h = del_h
        self._history_del_top = inner_top
        self._history_del_bottom = inner_bottom
        self._history_del_buttons = []
        for ry, item in rows:
            btn_y = inner_top + ry - scroll + (52.0 - del_h) / 2.0
            del_btn = SoftButton(
                QRectF(self._history_del_x, btn_y, del_w, del_h),
                "删除",
                tint=QColor("#ffffff"),
                tint_amount=0.05,
                text_color=col["danger"],
                on_clicked=lambda it=item: self.delete_history_item(it),
                font_size=11.5,
            )
            visible = inner_top <= btn_y and btn_y + del_h <= inner_bottom
            del_btn.visible = visible
            del_btn.enabled = visible
            controls.append(del_btn)
            self._history_del_buttons.append((del_btn, ry))

        def extras(p: QPainter) -> None:
            P.text(p, f"显示 {shown} 条", QRectF(cx + cw - clear_w - 10 - 120, CONTENT_TOP, 120, 38), 11.5,
                   col["muted"], align=RIGHT_ALIGN)

        return extras

    def _history_set_scroll(self, value: float, animate: bool) -> None:
        """更新完成记录滚动偏移；animate=True 用缓动动画逼近，否则直接到位。"""
        max_scroll = float(getattr(self, "_history_scroll_max", 0.0))
        if max_scroll <= 0.0:
            return
        target = max(0.0, min(max_scroll, float(value)))
        self._history_scroll_target = target
        if animate and abs(target - self._history_scroll) > 0.4:
            if not self._history_anim_timer.isActive():
                self._history_anim_timer.start()
            return
        self._history_anim_timer.stop()
        if abs(target - self._history_scroll) > 0.001:
            self._history_scroll = target
            self._apply_history_scroll()

    def _apply_history_scroll(self) -> None:
        """滚动偏移变化后的局部刷新：重绘列表卡片前层并同步删除按钮，不重建整页。"""
        max_scroll = float(getattr(self, "_history_scroll_max", 0.0))
        scroll = float(getattr(self, "_history_scroll", 0.0))
        track = getattr(self, "_history_bar_track", None)
        thumb = getattr(self, "_history_bar_thumb", None)
        if track is not None and thumb is not None and max_scroll > 0.0:
            th = thumb.height()
            y = track.y() + (track.height() - th) * (scroll / max_scroll)
            self._history_bar_thumb = QRectF(track.x(), y, track.width(), th)
        top = self._history_del_top
        bottom = self._history_del_bottom
        dh = self._history_del_h
        dx = self._history_del_x
        dw = self._history_del_w
        for btn, ry in self._history_del_buttons:
            btn_y = top + ry - scroll + (52.0 - dh) / 2.0
            visible = top <= btn_y and btn_y + dh <= bottom
            if visible != btn.visible:
                btn.visible = visible
                btn.enabled = visible
            if visible:
                btn.rect = QRectF(dx, btn_y, dw, dh)
        card = getattr(self, "_history_list_card", None)
        if card is not None:
            card.front_version += 1
            card.wake()

    def _history_anim_tick(self) -> None:
        if self.current_module != "welfare" or self.current_page != "history":
            self._history_anim_timer.stop()
            return
        diff = self._history_scroll_target - self._history_scroll
        if abs(diff) <= 0.4:
            self._history_scroll = self._history_scroll_target
            self._apply_history_scroll()
            self._history_anim_timer.stop()
            return
        self._history_scroll += diff * 0.3
        self._apply_history_scroll()

    def _history_scroll_by(self, pos, delta: int) -> bool:
        """完成记录列表滚轮滚动：向下滚查看更早记录，偏移夹在 [0, 最大偏移]。"""
        rect = getattr(self, "_history_list_rect", None)
        if rect is None or not rect.contains(pos):
            return False
        max_scroll = float(getattr(self, "_history_scroll_max", 0.0))
        if max_scroll <= 0.0:
            return False
        step = delta / 120.0 * 60.0  # 一格滚轮约一行（60px）
        self._history_set_scroll(self._history_scroll_target - step, animate=True)
        return True

    def _history_scrollbar_pointer(self, etype, pos) -> bool:
        """右侧滚动条：按住拖动或点击轨道跳转，与滚轮共用滚动偏移。"""
        if etype == QEvent.Type.MouseButtonPress:
            track = getattr(self, "_history_bar_track", None)
            thumb = getattr(self, "_history_bar_thumb", None)
            max_scroll = float(getattr(self, "_history_scroll_max", 0.0))
            if track is None or thumb is None or max_scroll <= 0.0 or not track.contains(pos):
                return False
            thumb_h = thumb.height()
            span = max(1.0, track.height() - thumb_h)
            if thumb.contains(pos):
                grab = pos.y() - thumb.y()
                self._history_anim_timer.stop()
                self._history_scroll_target = self._history_scroll
            else:
                grab = thumb_h / 2.0
                target = max(0.0, min(max_scroll, (pos.y() - grab - track.y()) / span * max_scroll))
                self._history_set_scroll(target, animate=True)
            self._history_bar_drag = float(grab)
            return True
        grab = getattr(self, "_history_bar_drag", None)
        if grab is None:
            return False
        if etype == QEvent.Type.MouseMove:
            track = getattr(self, "_history_bar_track", None)
            thumb = getattr(self, "_history_bar_thumb", None)
            max_scroll = float(getattr(self, "_history_scroll_max", 0.0))
            if track is None or thumb is None or max_scroll <= 0.0:
                return True
            span = max(1.0, track.height() - thumb.height())
            target = max(0.0, min(max_scroll, (pos.y() - grab - track.y()) / span * max_scroll))
            self._history_set_scroll(target, animate=False)
            return True
        if etype == QEvent.Type.MouseButtonRelease:
            self._history_bar_drag = None
            return True
        return False

    def _compose_automation(self, cx, cw, H, controls, col, accent, deep, tint, tint_amount):
        title, subtitle = PAGE_HEADERS["automation"]
        connected_count = sum(1 for m in PLANNED_MODULES if m.get("connected"))
        badge_text = (f"{connected_count} 个平台已接入" if connected_count == len(PLANNED_MODULES)
                      else f"{connected_count} 个平台已接入 · 其余待接入")
        self._add_header(cx, cw, controls, col, tint, tint_amount, title, subtitle, badge_text)

        intro_y = CONTENT_TOP

        def intro_content(p: QPainter, inner: QRectF) -> None:
            _glyph(p, QRectF(inner.x(), inner.y(), 44, 44), "自", col["soft"], col["accent"], 19, radius=13)
            text_w = max(140.0, inner.width() - 56.0 - 182.0)
            P.text(p, "手动记录与自动执行并存", QRectF(inner.x() + 56, inner.y() - 2, text_w, 24), 17,
                   col["text"], weight=QFont.Weight.DemiBold, align=LEFT_ALIGN)
            desc = "雷霆游戏会员与一念逍遥手游福利站已支持自动执行，完成后会自动同步进度、时间和记录。"
            _wrap(p, desc, QRectF(inner.x() + 56, inner.y() + 22, text_w, 34), 11, col["muted"])
            x = inner.x()
            py = inner.y() + 64
            for text in ("01  手动记录 · 随时可用", "02  雷霆 / 微信福利站 · 自动", "03  完成状态自动同步"):
                pw = _pill(p, x, py, 28, text, col["alt"], col["muted"], size=11, pad=11)
                x += pw + 8

        controls.append(SoftCard(QRectF(cx, intro_y, cw, AUTOMATION_INTRO_H), radius=26, content=intro_content,
                                 tint=tint, tint_amount=tint_amount))
        controls.append(SoftButton(
            QRectF(cx + cw - 22 - 166, intro_y + 20 + 4, 166, 36),
            "去今日福利  →",
            tint=deep,
            tint_amount=0.85,
            text_color=QColor("#ffffff"),
            on_clicked=lambda: self.show_page("dashboard"),
            font_size=12.5,
        ))

        sec_y = intro_y + AUTOMATION_INTRO_H + 10.0
        cards_y = sec_y + 22.0 + 8.0
        gold_border = QColor(col["gold"].red(), col["gold"].green(), col["gold"].blue(), 90)
        accent_border = QColor(accent.red(), accent.green(), accent.blue(), 90)
        any_running = self._auto_running
        for index, module in enumerate(PLANNED_MODULES):
            card_y = cards_y + index * (AUTOMATION_CARD_H + AUTOMATION_CARD_GAP)
            key = module.get("key", "")
            connected = bool(module.get("connected"))
            enabled = bool(self._auto_enabled.get(key, True)) if connected else False
            running_here = any_running and self._auto_platform == key
            saved_path = getattr(self, "wechat_shortcut", "")
            auto_path = wechat_welfare.find_shortcut()
            status = getattr(self, "_auto_status", "")
            device = dict(getattr(self, "simulator", None) or {})
            if connected:
                if running_here and status:
                    bottom = ("已暂停 · " if self._auto_paused else "") + status
                    bottom_color = col["accent"] if self._auto_paused else col["text"]
                elif not enabled:
                    bottom = "未启用 · 不参与自动执行"
                    bottom_color = col["muted"]
                elif status and self._auto_platform == key:
                    bottom = status
                    bottom_color = col["danger"] if self._auto_failed else col["accent"]
                elif key == "leiting":
                    host = device.get("adb_host") or "127.0.0.1"
                    port = device.get("adb_port") or ""
                    if port:
                        name = device.get("name") or device.get("kind") or "模拟器"
                        bottom = f"设备：{name} · ADB {host}:{port}"
                        bottom_color = col["muted"]
                    else:
                        bottom = "未保存模拟器设备 · 请在全局设置 → 用户配置中获取"
                        bottom_color = col["danger"]
                elif saved_path and Path(saved_path).is_file():
                    bottom = f"快捷方式：{Path(saved_path).name}（手动选择）"
                    bottom_color = col["muted"]
                elif auto_path:
                    bottom = f"快捷方式：{Path(auto_path).name}（桌面自动检测）"
                    bottom_color = col["muted"]
                elif saved_path:
                    bottom = "已选择的快捷方式不存在，请重新选择"
                    bottom_color = col["danger"]
                else:
                    bottom = "未检测到快捷方式 · 将使用微信链接打开"
                    bottom_color = col["muted"]
            else:
                bottom = ""
                bottom_color = col["muted"]
            switch_size = 22.0
            switch_w = 137.0 / 60.0 * switch_size

            def make_content(module=module, connected=connected, enabled=enabled, bottom=bottom,
                             bottom_color=bottom_color):
                def content(p: QPainter, inner: QRectF) -> None:
                    w = inner.width()
                    _platform_icon(p, QRectF(inner.x(), inner.y(), 34, 34), module["glyph"],
                                   col["soft"], col["accent"], 15, radius=11)
                    text_w = max(140.0, w - 46.0 - 190.0)
                    P.text(p, module["name"], QRectF(inner.x() + 46, inner.y() - 1, text_w, 20), 13.5,
                           col["text"], weight=QFont.Weight.DemiBold, align=LEFT_ALIGN)
                    P.text(p, f"接入渠道：{module['channel']}", QRectF(inner.x() + 46, inner.y() + 19, text_w, 16),
                           11, col["muted"], align=LEFT_ALIGN)
                    if connected:
                        P.text(p, "已启用" if enabled else "未启用",
                               QRectF(inner.x() + w - switch_w - 8 - 56, inner.y() + 1, 56, 18), 11,
                               col["accent"] if enabled else col["muted"],
                               weight=QFont.Weight.Medium, align=RIGHT_ALIGN)
                    else:
                        pill_text = "待接入"
                        pw = _pill_w(pill_text, 11, 10.0, QFont.Weight.DemiBold)
                        _pill(p, inner.x() + w - pw, inner.y(), 24, pill_text,
                              col["gold_soft"], col["gold"],
                              size=11, pad=10.0, weight=QFont.Weight.DemiBold,
                              border=gold_border)
                    if connected:
                        sub_right = ("已接入 · 通过模拟器自动执行" if module.get("key") == "leiting"
                                     else "已接入 · 需安装并登录微信")
                    else:
                        sub_right = "规划中 · 尚未启用"
                    P.text(p, sub_right, QRectF(inner.x() + w - 190, inner.y() + 24, 190, 16), 11,
                           col["muted"], align=RIGHT_ALIGN)
                    P.text(p, module["note"], QRectF(inner.x(), inner.y() + 42, w, 16), 11, col["muted"],
                           align=LEFT_ALIGN)
                    ly = inner.y() + 60
                    p.setPen(col["divider"])
                    right_reserve = 240.0 if connected else 160.0
                    p.drawLine(int(inner.x()), int(ly), int(inner.x() + w - right_reserve), int(ly))
                    if connected:
                        # 状态文案放不下时自动换行（卡片高度已预留换行空间）
                        _wrap(p, bottom, QRectF(inner.x(), inner.y() + 66, max(60.0, w - right_reserve - 12.0),
                                                inner.height() - 66.0),
                              11, bottom_color, weight=QFont.Weight.Medium)
                    else:
                        P.text(p, "仅展示规划范围，不会执行任何操作", QRectF(inner.x(), inner.y() + 66, w - 150, 16),
                               11, col["muted"], align=LEFT_ALIGN)
                return content

            controls.append(SoftCard(QRectF(cx, card_y, cw, AUTOMATION_CARD_H), radius=26, content=make_content(),
                                     tint=tint, tint_amount=tint_amount))
            if connected:
                switch = SoftSwitch(
                    QRectF(cx + cw - 20 - switch_w, card_y + 19, switch_w, switch_size),
                    on=enabled,
                    on_toggled=lambda value, k=key: self.set_automation_module_enabled(k, value),
                    color=accent,
                    size=switch_size,
                )
                switch.set_enabled(not any_running)
                controls.append(switch)
            btn_y = card_y + 20 + 62
            right = cx + cw - 22
            if connected:
                if running_here:
                    controls.append(SoftButton(
                        QRectF(right - 68, btn_y, 68, 27),
                        "停止",
                        tint=QColor("#ffffff"),
                        tint_amount=0.05,
                        text_color=col["danger"],
                        on_clicked=self.stop_automation,
                        font_size=11.0,
                    ))
                    controls.append(SoftButton(
                        QRectF(right - 68 - 8 - 72, btn_y, 72, 27),
                        "继续" if self._auto_paused else "暂停",
                        tint=deep,
                        tint_amount=0.85,
                        text_color=QColor("#ffffff"),
                        on_clicked=self.toggle_automation_pause,
                        font_size=11.0,
                    ))
                else:
                    run_btn = SoftButton(
                        QRectF(right - 96, btn_y, 96, 27),
                        "自动执行",
                        tint=deep,
                        tint_amount=0.85,
                        text_color=QColor("#ffffff"),
                        on_clicked=lambda k=key: self.run_automation(k),
                        font_size=11.0,
                    )
                    run_btn.set_enabled(not any_running and enabled)
                    controls.append(run_btn)
                    if key == "wechat_mini":
                        pick = SoftButton(
                            QRectF(right - 96 - 8 - 124, btn_y, 124, 27),
                            "选择快捷方式…",
                            tint=QColor("#ffffff"),
                            tint_amount=0.05,
                            text_color=col["text"],
                            on_clicked=self.choose_wechat_shortcut,
                            font_size=11.0,
                        )
                        pick.set_enabled(not any_running)
                        controls.append(pick)
            else:
                btn = SoftButton(QRectF(cx + cw - 22 - 150, btn_y, 150, 27), "配置入口 · 待接入",
                                 tint=QColor("#ffffff"), tint_amount=0.05, text_color=col["muted"], font_size=11.0)
                btn.set_enabled(False)
                controls.append(btn)

        cards_bottom = (
            cards_y + AUTOMATION_CARD_H * len(PLANNED_MODULES)
            + AUTOMATION_CARD_GAP * (len(PLANNED_MODULES) - 1)
        )
        self._tour_mark("automation_cards", QRectF(cx, cards_y, cw, cards_bottom - cards_y))
        note_y = cards_bottom + 8.0

        def extras(p: QPainter) -> None:
            P.text(p, "平台模块", QRectF(cx + 6, sec_y, 100, 22), 16, col["text"],
                   weight=QFont.Weight.DemiBold, align=LEFT_ALIGN)
            P.text(p, f"  {len(PLANNED_MODULES)} 个规划", QRectF(cx + 74, sec_y, 120, 22), 11,
                   col["muted"], align=LEFT_ALIGN)
            P.text(p, "独立接入 · 互不影响", QRectF(cx + cw - 200, sec_y, 200, 22), 11,
                   col["muted"], align=RIGHT_ALIGN)
            P.text(p, "执行顺序：雷霆游戏会员 → 一念逍遥手游福利站 · 仅执行已启用的模块",
                   QRectF(cx, note_y, cw, 16), 11, col["muted"], align=CENTER_ALIGN)

        return extras

    def _compose_codes(self, cx, cw, H, controls, col, accent, deep, tint, tint_amount):
        entries = self._codes_entries
        counts = self._codes_counts()
        total = len(entries)
        title, subtitle = PAGE_HEADERS["codes"]
        self._add_header(cx, cw, controls, col, tint, tint_amount, title, subtitle,
                         f"{total} 条密令 · {counts.get('pending', 0)} 条待兑换")

        gold_border = QColor(col["gold"].red(), col["gold"].green(), col["gold"].blue(), 90)
        accent_border = QColor(accent.red(), accent.green(), accent.blue(), 90)
        danger = col["danger"]
        danger_border = QColor(danger.red(), danger.green(), danger.blue(), 80)

        # ---------- 抓取卡片 ----------
        fetch_y = CONTENT_TOP
        fetch_w, block_w = 128.0, 104.0
        fetch_btn_x = cx + cw - 22.0 - fetch_w
        block_btn_x = fetch_btn_x - 8.0 - block_w

        fetch_status = self._codes_status
        if not fetch_status:
            if self._codes_fetched_at:
                fetch_status = (f"上次获取：{self._codes_fetched_at} · 之后只检索新发布的文章；"
                                "截止时间已过的密令会自动标记为已过期。")
            else:
                fetch_status = ("尚未获取密令：首次获取会读取相册全部历史文章，之后只检索新发布的文章；"
                                "截止时间已过的密令会自动标记为已过期。")
        if self._codes_running:
            desc_color = col["accent"]
        elif self._codes_failed:
            desc_color = danger
        else:
            desc_color = col["muted"]
        desc_text_w = max(120.0, cw - 44.0 - 276.0)
        desc_font = P.font(11.5, QFont.Weight.Medium)
        desc_bh = float(QFontMetricsF(desc_font).boundingRect(
            QRectF(0.0, 0.0, desc_text_w, 2000.0),
            int(Qt.AlignmentFlag.AlignLeft.value) | int(Qt.TextFlag.TextWordWrap.value), fetch_status).height())
        # 状态文案变长或窗口变窄时自动加高卡片，保证换行后的文字完整显示
        fetch_h = max(CODE_FETCH_H, 27.0 + desc_bh + 20.0 + 8.0)

        def fetch_content(p: QPainter, inner: QRectF) -> None:
            w = inner.width()
            P.text(p, "密令爬取", QRectF(inner.x(), inner.y(), 120, 24), 17, col["text"],
                   weight=QFont.Weight.DemiBold, align=LEFT_ALIGN)
            text_w = max(120.0, w - 276.0)
            _wrap(p, fetch_status, QRectF(inner.x(), inner.y() + 27, text_w, max(20.0, inner.height() - 27.0)),
                  11.5, desc_color)

        controls.append(SoftCard(QRectF(cx, fetch_y, cw, fetch_h), radius=26,
                                 content=fetch_content, tint=tint, tint_amount=tint_amount))
        self._tour_mark("codes_fetch", QRectF(cx, fetch_y, cw, fetch_h))
        fetch_btn_y = fetch_y + max(35.0, (fetch_h - 34.0) / 2.0)
        fetch_btn = SoftButton(
            QRectF(fetch_btn_x, fetch_btn_y, fetch_w, 34),
            "正在获取…" if self._codes_running else ("获取全部密令" if not self._codes_fetched_at else "获取新密令"),
            tint=deep, tint_amount=0.85, text_color=QColor("#ffffff"),
            on_clicked=self.fetch_codes, font_size=12.0,
        )
        fetch_btn.set_enabled(not self._codes_running and not self._exchange_running)
        controls.append(fetch_btn)
        block_btn = SoftButton(
            QRectF(block_btn_x, fetch_btn_y, block_w, 34), "全部标记过期",
            tint=danger, tint_amount=0.28, text_color=danger,
            on_clicked=self.block_all_codes, font_size=12.0,
        )
        block_btn.set_enabled(total > 0 and counts.get("blocked", 0) < total
                              and not self._codes_running and not self._exchange_running)
        controls.append(block_btn)

        # ---------- 列表卡片 ----------
        list_y = fetch_y + fetch_h + 12.0
        list_h = max(H - LAYOUT_MARGIN - list_y, 300.0)
        inner_x, inner_y = cx + 22.0, list_y + 20.0
        inner_w, inner_h = cw - 44.0, list_h - 40.0
        top_h, head_h, pager_h = 30.0, 26.0, 34.0
        rows_top = inner_y + top_h + 10.0 + head_h
        area_h = inner_h - (top_h + 10.0 + head_h) - pager_h - 4.0
        pager_y = inner_y + inner_h - pager_h

        chk_col, status_col, expiry_col = 34.0, 86.0, 104.0
        rest = max(240.0, inner_w - chk_col - status_col - expiry_col)
        code_col = max(150.0, rest * 0.38)
        reward_col = rest - code_col
        x_code = inner_x + chk_col
        x_reward = x_code + code_col
        x_expiry = x_reward + reward_col
        x_status = x_expiry + expiry_col

        root_font = P.font(11.5, QFont.Weight.Medium)
        code_font = P.font(12.5, QFont.Weight.DemiBold)
        root_fm = QFontMetricsF(root_font)
        code_fm = QFontMetricsF(code_font)
        wrap_flags = int(LEFT_ALIGN.value) | int(Qt.TextFlag.TextWordWrap.value)

        def row_metrics(entry: dict) -> dict:
            is_new = (bool(entry.get("new")) and entry["status"] == "pending"
                      and not wechat_codes.is_expired(
                          entry.get("expiry", ""), entry.get("article_date", "")))
            new_w = 24.0 if is_new else 0.0
            code_w = max(80.0, code_col - 8.0 - new_w - 4.0)
            code_h = float(code_fm.boundingRect(
                QRectF(0.0, 0.0, code_w, 4000.0), wrap_flags, entry["code"]).height())
            reward_h = float(root_fm.boundingRect(
                QRectF(0.0, 0.0, reward_col - 12.0, 4000.0), wrap_flags,
                entry.get("reward", "")).height())
            expiry_h = float(root_fm.boundingRect(
                QRectF(0.0, 0.0, expiry_col - 8.0, 4000.0), wrap_flags,
                entry.get("expiry", "") or "—").height())
            return {
                "is_new": is_new, "code_w": code_w,
                "code_h": code_h, "reward_h": reward_h, "expiry_h": expiry_h,
                "row_h": max(CODE_ROW_H, max(code_h, reward_h, expiry_h) + 16.0),
            }

        filtered = self._filtered_codes()
        # 按奖励等文字换行后的实际高度动态计算行高，再按可用高度分页
        pages: list = []
        cur: list = []
        cur_h = 0.0
        for entry in filtered:
            m = row_metrics(entry)
            need = m["row_h"] if not cur else cur_h + 4.0 + m["row_h"]
            if cur and (len(cur) >= 10 or need > area_h + 0.5):
                pages.append(cur)
                cur = []
                need = m["row_h"]
            cur.append((entry, m))
            cur_h = need
        if cur or not pages:
            pages.append(cur)
        page_count = max(1, len(pages))
        self._codes_page_count = page_count
        self._codes_page = min(max(0, self._codes_page), page_count - 1)
        page = self._codes_page
        anim_active = bool(self._codes_anim_playing and self._codes_anim_page == page)
        anim_dir = self._codes_anim_dir
        page_layout: list = []
        rel = 0.0
        for entry, m in pages[page]:
            page_layout.append((rel, m, entry))
            rel += m["row_h"] + 4.0

        batch_specs = (
            ("标记过期", "blocked", 72.0),
            ("恢复待兑换", "pending", 88.0),
            ("标记已使用", "used", 84.0),
            ("前往兑换", "exchange", 84.0),
        )
        batch_total = sum(b[2] for b in batch_specs) + 6.0 * (len(batch_specs) - 1)
        batch_x0 = inner_x + inner_w - batch_total
        can_batch = bool(self._codes_selected) and not self._codes_running and not self._exchange_running

        def list_content(p: QPainter, inner: QRectF) -> None:
            w = inner.width()
            lx_code = inner.x() + chk_col
            lx_reward = lx_code + code_col
            lx_expiry = lx_reward + reward_col
            lx_status = lx_expiry + expiry_col
            l_rows_top = inner.y() + top_h + 10.0 + head_h
            l_pager_y = inner.y() + inner_h - pager_h
            sel_text = f"已选 {len(self._codes_selected)} 项" if self._codes_selected else "未选择密令"
            sel_right = inner.x() + w - batch_total - 8.0
            P.text(p, sel_text, QRectF(sel_right - 112.0, inner.y(), 112.0, top_h), 11,
                   col["accent"] if self._codes_selected else col["muted"],
                   weight=QFont.Weight.Medium, align=RIGHT_ALIGN)
            hy = inner.y() + top_h + 10.0
            P.text(p, "全选", QRectF(lx_code + 4.0, hy, code_col - 8.0, head_h), 11, col["muted"],
                   align=LEFT_ALIGN)
            P.text(p, "奖励", QRectF(lx_reward, hy, reward_col - 12.0, head_h), 11, col["muted"],
                   align=LEFT_ALIGN)
            P.text(p, "截止时间", QRectF(lx_expiry, hy, expiry_col - 8.0, head_h), 11, col["muted"],
                   align=LEFT_ALIGN)
            P.text(p, "状态", QRectF(lx_status, hy, status_col, head_h), 11, col["muted"],
                   align=LEFT_ALIGN)

            if not page_layout:
                cy = l_rows_top + max(40.0, (area_h - 120.0) / 2.0)
                _glyph(p, QRectF(inner.x() + (w - 54) / 2.0, cy, 54, 54), "令", col["soft"],
                       col["accent"], 22, radius=27)
                if not total:
                    heading = "还没有密令"
                    sub = "点击上方「获取全部密令」，从微信公众号「密令合集」抓取密令。"
                else:
                    heading = "这个状态下没有密令"
                    sub = "切换到其他状态，或对密令做批量状态调整。"
                P.text(p, heading, QRectF(inner.x(), cy + 68, w, 26), 16, col["text"],
                       weight=QFont.Weight.DemiBold, align=CENTER_ALIGN)
                P.text(p, sub, QRectF(inner.x(), cy + 98, w, 18), 11.5, col["muted"], align=CENTER_ALIGN)
            else:
                draw_flags = (int(LEFT_ALIGN.value) | int(Qt.AlignmentFlag.AlignTop.value)
                              | int(Qt.TextFlag.TextWordWrap.value))
                # 动画进行中每帧由 front_version 触发重绘，这里读取实时进度
                live_anim = bool(self._codes_anim_playing and self._codes_anim_page == page
                                 and self._codes_page == page)
                progress = self._codes_anim_progress if live_anim else 1.0
                sliding = progress < 1.0
                if sliding:
                    p.save()
                    p.setOpacity(max(0.0, min(1.0, progress)))
                    p.translate((1.0 - progress) * 56.0 * anim_dir, 0.0)
                for rel_top, m, entry in page_layout:
                    ry = l_rows_top + rel_top
                    row_h = m["row_h"]
                    row = QRectF(inner.x(), ry, w, row_h)
                    P.fill_round(p, row, 11, col["alt"])
                    P.stroke_round(p, row, 11, col["divider"])
                    is_new = m["is_new"]
                    code_w = m["code_w"]
                    p.setFont(code_font)
                    p.setPen(col["text"])
                    p.drawText(QRectF(lx_code + 4.0, ry + (row_h - m["code_h"]) / 2.0,
                                      code_w, m["code_h"] + 2.0),
                               draw_flags, entry["code"])
                    if is_new:
                        _pill(p, lx_code + code_col - 6.0 - 24.0, ry + (row_h - 20.0) / 2.0, 20,
                              "新", col["gold_soft"], col["gold"], size=10, pad=5.0,
                              weight=QFont.Weight.DemiBold)
                    p.setFont(root_font)
                    p.setPen(col["muted"])
                    p.drawText(QRectF(lx_reward, ry + (row_h - m["reward_h"]) / 2.0,
                                      reward_col - 12.0, m["reward_h"] + 2.0),
                               draw_flags, entry.get("reward", ""))
                    p.setPen(col["text"])
                    p.drawText(QRectF(lx_expiry, ry + (row_h - m["expiry_h"]) / 2.0,
                                      expiry_col - 8.0, m["expiry_h"] + 2.0),
                               draw_flags, entry.get("expiry", "") or "—")
                    status = entry["status"]
                    label = CODE_STATUS_LABELS.get(status, status)
                    if status == "pending":
                        s_bg, s_fg, s_border = col["gold_soft"], col["gold"], gold_border
                    elif status == "used":
                        s_bg, s_fg, s_border = col["soft"], col["accent"], accent_border
                    else:
                        s_bg, s_fg, s_border = col["danger_soft"], danger, danger_border
                    _pill(p, lx_status, ry + (row_h - 22.0) / 2.0, 22, label, s_bg, s_fg,
                          size=11, pad=9.0, weight=QFont.Weight.DemiBold, border=s_border)
                if sliding:
                    p.restore()
            P.text(p, f"第 {page + 1} / {page_count} 页 · 共 {len(filtered)} 条",
                   QRectF(inner.x(), l_pager_y, 260.0, pager_h), 11.5, col["muted"], align=LEFT_ALIGN)
            if self._codes_notice:
                nw = _pill_w(self._codes_notice, 12, 16.0, QFont.Weight.DemiBold)
                if nw <= w - 8.0:
                    nx = inner.x() + (w - nw) / 2.0
                    ny = l_rows_top + (l_pager_y - l_rows_top - 34.0) / 2.0
                    _pill(p, nx, ny, 34, self._codes_notice,
                          danger if self._codes_notice_danger else deep,
                          QColor("#ffffff"), size=12, pad=16.0, weight=QFont.Weight.DemiBold)
                else:
                    # 提示文字超宽时限定宽度并自动换行
                    box_w = w - 8.0
                    n_font = P.font(12, QFont.Weight.DemiBold)
                    n_fm = QFontMetricsF(n_font)
                    n_flags = (int(Qt.AlignmentFlag.AlignHCenter.value)
                               | int(Qt.AlignmentFlag.AlignTop.value)
                               | int(Qt.TextFlag.TextWordWrap.value))
                    bh = float(n_fm.boundingRect(QRectF(0.0, 0.0, box_w - 32.0, 2000.0), n_flags,
                                                 self._codes_notice).height())
                    box_h = max(34.0, bh + 16.0)
                    by = l_rows_top + max(0.0, (l_pager_y - l_rows_top - box_h) / 2.0)
                    box = QRectF(inner.x() + 4.0, by, box_w, box_h)
                    P.fill_round(p, box, min(17.0, box_h / 2.0),
                                 danger if self._codes_notice_danger else deep)
                    p.setFont(n_font)
                    p.setPen(QColor("#ffffff"))
                    p.drawText(box.adjusted(16.0, 8.0, -16.0, -8.0), n_flags, self._codes_notice)

        list_card = SoftCard(QRectF(cx, list_y, cw, list_h), radius=26, content=list_content,
                             tint=tint, tint_amount=tint_amount)
        controls.append(list_card)
        self._codes_list_card = list_card

        # 顶部：状态筛选 + 批量操作
        fx = inner_x
        for label in CODE_FILTERS:
            active = label == self._codes_filter
            fw = 64.0 if len(label) <= 2 else 78.0
            fbtn = SoftButton(
                QRectF(fx, inner_y, fw, top_h), label,
                tint=deep if active else QColor("#ffffff"),
                tint_amount=0.85 if active else 0.05,
                text_color=QColor("#ffffff") if active else col["text"],
                on_clicked=lambda v=label: self.set_codes_filter(v),
                font_size=11.5,
            )
            controls.append(fbtn)
            fx += fw + 6.0

        bx = batch_x0
        for label, status, bw in batch_specs:
            if status == "exchange":
                b = SoftButton(
                    QRectF(bx, inner_y, bw, top_h), "兑换中…" if self._exchange_running else label,
                    tint=deep, tint_amount=0.85, text_color=QColor("#ffffff"),
                    on_clicked=self.go_exchange_codes, font_size=11.5,
                )
                b.set_enabled(not self._exchange_running)
            else:
                b = SoftButton(
                    QRectF(bx, inner_y, bw, top_h), label,
                    tint=QColor("#ffffff"), tint_amount=0.05,
                    text_color=danger if status == "blocked" else col["text"],
                    on_clicked=lambda s=status: self.batch_set_code_status(s),
                    font_size=11.5,
                )
                b.set_enabled(can_batch)
            controls.append(b)
            bx += bw + 6.0

        # 表头全选 + 每行勾选
        cb_x = inner_x + (chk_col - 18.0) / 2.0
        if filtered:
            all_selected = all(e["code"] in self._codes_selected for e in filtered)
            select_all = SoftCheckbox(
                QRectF(cb_x, inner_y + top_h + 10.0 + (head_h - 18.0) / 2.0, 18, 18),
                checked=all_selected,
                on_toggled=self.select_all_codes,
                color=deep, size=18.0,
            )
            controls.append(select_all)
        self._codes_row_checkboxes = []
        for rel_top, m, entry in page_layout:
            row_y = rows_top + rel_top
            cb = SoftCheckbox(
                QRectF(cb_x, row_y + (m["row_h"] - 18.0) / 2.0, 18, 18),
                checked=entry["code"] in self._codes_selected,
                on_toggled=lambda value, c=entry["code"]: self.set_code_selected(c, value),
                color=deep, size=18.0,
            )
            if anim_active:
                cb.visible = False
                cb.enabled = False
            controls.append(cb)
            self._codes_row_checkboxes.append(cb)

        # 翻页
        next_x = inner_x + inner_w - 64.0
        prev_x = next_x - 6.0 - 64.0
        prev_btn = SoftButton(
            QRectF(prev_x, pager_y, 64, 28), "上一页",
            tint=QColor("#ffffff"), tint_amount=0.05, text_color=col["text"],
            on_clicked=lambda: self.set_codes_page(-1), font_size=11.0,
        )
        prev_btn.set_enabled(page > 0)
        controls.append(prev_btn)
        next_btn = SoftButton(
            QRectF(next_x, pager_y, 64, 28), "下一页",
            tint=QColor("#ffffff"), tint_amount=0.05, text_color=col["text"],
            on_clicked=lambda: self.set_codes_page(1), font_size=11.0,
        )
        next_btn.set_enabled(page < page_count - 1)
        controls.append(next_btn)

        return None
