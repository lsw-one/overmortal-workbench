"""福利模块本地持久化：任务状态与完成记录写入 config.json 的 welfare 段。"""
from __future__ import annotations

from datetime import date, datetime, timedelta

from ..config_store import read_config, write_config

# 业务日从 0:00 起算：每日任务每天 0:00 更新，每周任务周一 0:00 更新
RESET_HOUR = 0

# 完成记录最长保留天数（含今天），更早的记录在加载/保存时自动清理
HISTORY_MAX_DAYS = 31


def history_kept(when: datetime, today: date | None = None) -> bool:
    """完成记录是否在保留期内（最近 HISTORY_MAX_DAYS 天，含今天）。"""
    today = today or date.today()
    return (today - when.date()).days < HISTORY_MAX_DAYS


def task_key(platform_name: str, title: str) -> str:
    return f"{platform_name}|{title}"


def logical_today(now: datetime | None = None) -> date:
    """当前所属业务日的日期：每天 0:00 起算新的业务日。"""
    now = now or datetime.now()
    return (now - timedelta(hours=RESET_HOUR)).date()


def period_key(cycle: str, today: date) -> str:
    """任务所属周期标识：每日任务为当天日期，每周任务为本周一日期（today 为业务日）。"""
    if cycle == "week":
        return (today - timedelta(days=today.weekday())).isoformat()
    return today.isoformat()


def history_has_task(history: list, platform_name: str, title: str, cycle: str,
                     now: datetime | None = None) -> bool:
    """完成记录中当前周期是否已有该平台该任务的完成记录。"""
    current = period_key(cycle, logical_today(now))
    for item in history:
        try:
            source, task_title, when = item[3], item[1], item[4]
        except (IndexError, TypeError):
            continue
        if source != platform_name or task_title != title or not isinstance(when, datetime):
            continue
        if period_key(cycle, logical_today(when)) == current:
            return True
    return False


def load_welfare() -> dict:
    section = read_config().get("welfare")
    return section if isinstance(section, dict) else {}


def save_welfare(section: dict) -> None:
    data = read_config()
    data["welfare"] = section
    write_config(data)


DEFAULT_AUTOMATION_ENABLED = {"leiting": True, "wechat_mini": True}


def load_automation_enabled() -> dict[str, bool]:
    """各已接入自动化模块的启用状态（config.json 的 welfare_automation.enabled），默认全部启用。"""
    section = read_config().get("welfare_automation")
    raw = section.get("enabled") if isinstance(section, dict) else None
    enabled = dict(DEFAULT_AUTOMATION_ENABLED)
    if isinstance(raw, dict):
        for key in enabled:
            if isinstance(raw.get(key), bool):
                enabled[key] = raw[key]
    return enabled


def save_automation_enabled(enabled: dict) -> None:
    data = read_config()
    section = data.get("welfare_automation") if isinstance(data.get("welfare_automation"), dict) else {}
    section["enabled"] = {key: bool(enabled.get(key, True)) for key in DEFAULT_AUTOMATION_ENABLED}
    data["welfare_automation"] = section
    write_config(data)


def load_wechat_shortcut() -> str:
    """用户为「一念逍遥手游福利站」手动选择的桌面快捷方式路径（config.json 的 wechat_welfare 段）。"""
    section = read_config().get("wechat_welfare")
    raw = section.get("shortcut") if isinstance(section, dict) else None
    return raw if isinstance(raw, str) else ""


def save_wechat_shortcut(path: str) -> None:
    data = read_config()
    section = data.get("wechat_welfare") if isinstance(data.get("wechat_welfare"), dict) else {}
    if path:
        section["shortcut"] = str(path)
    else:
        section.pop("shortcut", None)
    data["wechat_welfare"] = section
    write_config(data)


CODE_STATUSES = ("pending", "used", "blocked")


def load_codes_state() -> dict:
    """密令列表与抓取进度（config.json 的 welfare_codes 段）。"""
    section = read_config().get("welfare_codes")
    state = {"entries": [], "latest_msgid": "", "fetched_at": ""}
    if not isinstance(section, dict):
        return state
    entries = []
    raw = section.get("entries")
    if isinstance(raw, list):
        for row in raw:
            if not isinstance(row, dict):
                continue
            code = row.get("code")
            if not isinstance(code, str) or not code.strip():
                continue
            status = row.get("status")
            entries.append({
                "code": code.strip(),
                "reward": str(row.get("reward", "") or ""),
                "expiry": str(row.get("expiry", "") or ""),
                "new": bool(row.get("new")),
                "article_title": str(row.get("article_title", "") or ""),
                "article_date": str(row.get("article_date", "") or ""),
                "article_url": str(row.get("article_url", "") or ""),
                "status": status if status in CODE_STATUSES else "pending",
            })
    state["entries"] = entries
    if isinstance(section.get("latest_msgid"), str):
        state["latest_msgid"] = section["latest_msgid"]
    if isinstance(section.get("fetched_at"), str):
        state["fetched_at"] = section["fetched_at"]
    return state


def save_codes_state(state: dict) -> None:
    data = read_config()
    data["welfare_codes"] = {
        "entries": state.get("entries", []),
        "latest_msgid": state.get("latest_msgid", ""),
        "fetched_at": state.get("fetched_at", ""),
    }
    write_config(data)
