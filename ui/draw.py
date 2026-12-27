"""全局字体加粗补丁与 QPainter 绘制辅助。"""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter

from liquid_glass import painter as P

# 100% 开源字体链：Inter（拉丁/数字）+ 思源黑体（中文），不带任何闭源系统字体回退
P.set_font_families(["Inter", "Noto Sans SC", "Source Han Sans SC"])

# 全局字体加粗一档：Light→Regular、Regular→Medium、Medium/DemiBold→Bold（Bold 封顶）。
# 不能映射到 DemiBold(600)：Noto Sans SC 是可变字体，Qt 对 w600 会错配到极细实例
# （实测墨量 8.8，比 w300 还细、远细于 w500 的 16.1），正文小字会全部"发虚变细"。
_WEIGHT_UP = {
    QFont.Weight.Thin: QFont.Weight.Light,
    QFont.Weight.ExtraLight: QFont.Weight.Light,
    QFont.Weight.Light: QFont.Weight.Normal,
    QFont.Weight.Normal: QFont.Weight.Medium,
    QFont.Weight.Medium: QFont.Weight.Bold,
    QFont.Weight.DemiBold: QFont.Weight.Bold,
}
_orig_pfont = P.font


def _pfont_bolder(size, weight=QFont.Weight.Medium, family="Inter"):
    return _orig_pfont(size, _WEIGHT_UP.get(weight, weight), family)


P.font = _pfont_bolder

LEFT_ALIGN = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
RIGHT_ALIGN = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
CENTER_ALIGN = Qt.AlignmentFlag.AlignCenter
WRAP_FLAGS = (
    int(Qt.AlignmentFlag.AlignLeft.value)
    | int(Qt.AlignmentFlag.AlignTop.value)
    | int(Qt.TextFlag.TextWordWrap.value)
)


def _text_w(text: str, size: float, weight: QFont.Weight = QFont.Weight.Medium) -> float:
    return float(QFontMetricsF(P.font(size, weight)).horizontalAdvance(text))


_NUM_FONTS: dict = {}


def _num_font(size: float, weight: QFont.Weight = QFont.Weight.DemiBold) -> QFont:
    key = (round(float(size), 2), weight)
    f = _NUM_FONTS.get(key)
    if f is None:
        f = QFont(P.font(size, weight))
        f.setFeature(QFont.Tag("tnum"), 1)
        _NUM_FONTS[key] = f
    return f


def _text_at(p: QPainter, s: str, x: float, baseline: float, font: QFont, color: QColor,
             align_right: bool = False) -> float:
    w = float(QFontMetricsF(font).horizontalAdvance(s))
    p.setFont(font)
    p.setPen(color)
    p.drawText(QPointF(x - w if align_right else x, baseline), s)
    return w


def _num_text(p: QPainter, s: str, rect: QRectF, size: float, color: QColor,
              weight: QFont.Weight = QFont.Weight.DemiBold, align_right: bool = True) -> float:
    """等宽数字按视觉中线垂直居中（以 capHeight 而非行框对齐）。"""
    font = _num_font(size, weight)
    fm = QFontMetricsF(font)
    w = float(fm.horizontalAdvance(s))
    x = rect.x() + rect.width() - w if align_right else rect.x()
    baseline = rect.y() + rect.height() / 2.0 + float(fm.capHeight()) / 2.0
    p.setFont(font)
    p.setPen(color)
    p.drawText(QPointF(x, baseline), s)
    return w


def _pill_w(label: str, size: float, pad: float = 10.0, weight: QFont.Weight = QFont.Weight.Medium) -> float:
    return _text_w(label, size, weight) + pad * 2.0


def _pill(p: QPainter, x: float, y: float, h: float, label: str, bg: QColor, fg: QColor,
          size: float = 11.0, pad: float = 10.0, weight: QFont.Weight = QFont.Weight.Medium,
          border: QColor | None = None) -> float:
    w = _pill_w(label, size, pad, weight)
    rect = QRectF(x, y, w, h)
    P.fill_round(p, rect, h / 2.0, bg)
    if border is not None:
        P.stroke_round(p, rect, h / 2.0, border)
    P.text(p, label, rect, size, fg, weight=weight)
    return w


def _glyph(p: QPainter, rect: QRectF, glyph: str, bg: QColor, fg: QColor, size: float,
           radius: float = 10.0, weight: QFont.Weight = QFont.Weight.Bold) -> None:
    P.fill_round(p, rect, radius, bg)
    P.text(p, glyph, rect, size, fg, weight=weight)


def _wrap(p: QPainter, s: str, rect: QRectF, size: float, c: QColor,
          weight: QFont.Weight = QFont.Weight.Medium) -> None:
    p.setFont(P.font(size, weight))
    p.setPen(c)
    p.drawText(rect, WRAP_FLAGS, s)
