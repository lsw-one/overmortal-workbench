"""福利模块数据：平台任务、完成记录、自动化规划、密令中心。"""
from __future__ import annotations

WELFARE_NAV = (
    ("dashboard", "今日福利"),
    ("history", "完成记录"),
    ("codes", "密令中心"),
    ("automation", "自动化"),
)

PAGE_HEADERS = {
    "dashboard": ("今日福利", "2026年12月26日 · 星期六"),
    "history": ("完成记录", "每一次有效完成都会记下时间，最新的记录排在最前面，最多保留最近 31 天。"),
    "automation": ("自动化", "按平台独立规划、逐步接入。已接入的平台可在卡片右上角启用或停用，自动执行按顺序进行。"),
    "codes": ("密令中心", "从微信公众号「密令合集」获取密令；过期的自动标记为已过期，可多选批量管理。"),
}

PLATFORMS = [
    {
        "glyph": "雷",
        "name": "雷霆游戏会员",
        "tasks": [
            {"title": "每日签到", "desc": "雷霆游戏会员每日签到", "kind": "binary", "done": False,
             "cycle": "day", "sign": True, "last": "尚未完成"},
            {"title": "每日点赞 1 篇帖子", "desc": "每日福利 · 点赞帖子", "kind": "binary", "done": False,
             "cycle": "day", "last": "尚未完成"},
            {"title": "每日浏览 3 篇帖子", "desc": "每日福利 · 浏览帖子", "kind": "counter", "value": 0, "target": 3,
             "cycle": "day", "last": "尚未完成"},
            {"title": "每周累计分享 10 篇帖子", "desc": "每日福利 · 分享帖子", "kind": "counter", "value": 0, "target": 10,
             "cycle": "week", "last": "尚未完成"},
        ],
    },
    {
        "glyph": "逍",
        "name": "一念逍遥手游福利站",
        "tasks": [
            {"title": "每日签到", "desc": "一念逍遥手游福利站每日签到", "kind": "binary", "done": False,
             "cycle": "day", "sign": True, "last": "尚未完成"},
            {"title": "每周首签礼包", "desc": "一念逍遥手游福利站每周首签礼包", "kind": "binary", "done": False,
             "cycle": "week", "last": "尚未完成"},
            {"title": "周签到 3 日礼包", "desc": "一念逍遥手游福利站周签到 3 日礼包", "kind": "binary", "done": False,
             "cycle": "week", "week_days": 0, "last": "尚未完成"},
            {"title": "周签到 5 日礼包", "desc": "一念逍遥手游福利站周签到 5 日礼包", "kind": "binary", "done": False,
             "cycle": "week", "week_days": 0, "last": "尚未完成"},
        ],
    },
]

# 完成记录：最新在前，每条为 (glyph, 标题, 副标, 来源, datetime)
HISTORY_ENTRIES: list = []
HISTORY_FILTERS = ("全部", "今日", "本周")

AUTOMATION_INTRO_H = 136.0
AUTOMATION_CARD_H = 156.0
AUTOMATION_CARD_GAP = 8.0
# 顺序即自动执行顺序：雷霆游戏会员 → 一念逍遥手游福利站
PLANNED_MODULES = (
    {"key": "leiting", "glyph": "雷", "name": "雷霆游戏会员", "channel": "App",
     "connected": True,
     "note": "通过全局设置中保存的模拟器设备自动执行，需先获取当前设备。"},
    {"key": "wechat_mini", "glyph": "逍", "name": "一念逍遥手游福利站", "channel": "微信小程序",
     "connected": True,
     "note": "自动化需要电脑下载微信；快捷方式位置可手动选择。"},
)

CODE_FETCH_H = 104.0
CODE_FILTERS = ("待兑换", "已使用", "已过期", "全部")
CODE_STATUS_LABELS = {"pending": "待兑换", "used": "已使用", "blocked": "已过期"}
CODE_ROW_H = 46.0
