"""自动化模块：基于 ADB 的界面操作（截图 / 节点树 / 点击 / 滑动）。"""
from __future__ import annotations

from . import leiting_member, wechat_welfare, xian_codes
from .ui import AutomationStopped, DeviceError, DeviceUI, RunControl, UiNode, filter_nodes, parse_nodes

__all__ = [
    "AutomationStopped", "DeviceError", "DeviceUI", "RunControl", "UiNode", "filter_nodes", "parse_nodes",
    "leiting_member", "wechat_welfare", "xian_codes",
]
