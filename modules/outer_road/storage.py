"""域外古路模块本地持久化：策略设置写入 config.json 的 outer_road 段。"""
from __future__ import annotations

from ..config_store import read_config, write_config
from .data import DEFAULT_DAOBAO, DEFAULT_PRIORITY


def normalize_priority(raw) -> list[int]:
    """司命优先级必须是 1..9 的一个完整排列，否则回退默认顺序。"""
    if isinstance(raw, list) and len(raw) == len(DEFAULT_PRIORITY):
        try:
            nums = [int(v) for v in raw]
        except (TypeError, ValueError):
            return list(DEFAULT_PRIORITY)
        if sorted(nums) == list(range(1, 10)):
            return nums
    return list(DEFAULT_PRIORITY)


def _normalize_daobao(raw) -> str:
    return raw if raw in ("pangu", "zaohua") else DEFAULT_DAOBAO


def load_outer_road() -> dict:
    section = read_config().get("outer_road")
    section = section if isinstance(section, dict) else {}
    return {
        "priority": normalize_priority(section.get("priority")),
        "daobao": _normalize_daobao(section.get("daobao")),
    }


def save_outer_road(priority: list[int], daobao: str) -> None:
    data = read_config()
    data["outer_road"] = {
        "priority": normalize_priority(list(priority)),
        "daobao": _normalize_daobao(daobao),
    }
    write_config(data)
