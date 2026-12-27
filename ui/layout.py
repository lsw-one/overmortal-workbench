"""窗口布局常量（所有模块共用）。"""
from __future__ import annotations

HEAD_H, ROW_H = 42.0, 50.0
LAYOUT_MARGIN = 24.0
RAIL_W = 212.0
RAIL_GAP = 28.0
SIDEBAR_W = 196.0
SIDEBAR_GAP = 24.0
CONTENT_MIN_W = 720.0
CONTENT_TOP = 118.0  # 标题卡（26..106，含副标题时高 80）+ 12px 间距

# 横向压缩：窗口变窄时先把一级/二级菜单压到各自最小值，再变窄则三级内容被窗口右边界裁剪；
# 窗口最小宽度保证三级内容仍留下 CONTENT_VISIBLE_MIN 的可见区域
RAIL_MIN_W = 150.0
SIDEBAR_MIN_W = 140.0
CONTENT_VISIBLE_MIN = 240.0
CONTENT_COMPACT_W = 560.0  # 三级内容自适应变窄的下限，再窄就按这个宽度布局并被窗口裁剪


def column_widths(window_w: float) -> tuple[float, float]:
    """返回 (一级栏宽, 二级栏宽)：窗口宽从完整布局压到两级最小值之间时线性收缩，之后保持最小值。"""
    full = LAYOUT_MARGIN * 2 + RAIL_W + RAIL_GAP + SIDEBAR_W + SIDEBAR_GAP + CONTENT_MIN_W
    compact = LAYOUT_MARGIN * 2 + RAIL_MIN_W + RAIL_GAP + SIDEBAR_MIN_W + SIDEBAR_GAP + CONTENT_MIN_W
    if window_w >= full:
        return RAIL_W, SIDEBAR_W
    if window_w <= compact:
        return RAIL_MIN_W, SIDEBAR_MIN_W
    t = (window_w - compact) / (full - compact)
    return RAIL_MIN_W + (RAIL_W - RAIL_MIN_W) * t, SIDEBAR_MIN_W + (SIDEBAR_W - SIDEBAR_MIN_W) * t


def min_window_width() -> float:
    """窗口最窄宽度：一二级已压到最小，三级内容仍保留 CONTENT_VISIBLE_MIN 可见。"""
    return LAYOUT_MARGIN * 2 + RAIL_MIN_W + RAIL_GAP + SIDEBAR_MIN_W + SIDEBAR_GAP + CONTENT_VISIBLE_MIN
