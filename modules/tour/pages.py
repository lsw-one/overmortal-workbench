"""聚光灯式新手引导：遮罩压暗其余区域、框定目标控件、提示卡随目标平滑移动。"""
from __future__ import annotations

import math

from PySide6.QtCore import QEasingCurve, QRectF, Qt, QVariantAnimation
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QFontMetricsF,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QRadialGradient,
)
from PySide6.QtWidgets import QWidget

from liquid_glass import painter as P

from modules.config_store import save_onboarding_done
from ui.draw import LEFT_ALIGN, RIGHT_ALIGN, WRAP_FLAGS, _text_w, _wrap
from ui.theme import ACCENT, ACCENT_DEEP

from .data import TOUR_STEPS

_BASE = {
    "dark": {
        "dim": QColor(4, 8, 18, 176),
        "text": QColor("#F4F8FF"),
        "body": QColor("#CBD6EA"),
        "muted": QColor("#93A4C0"),
        "skip": QColor("#9FB0CB"),
        "skip_hover": QColor("#DCE6F6"),
    },
    "light": {
        "dim": QColor(15, 24, 42, 128),
        "text": QColor("#0F1B2E"),
        "body": QColor("#34455F"),
        "muted": QColor("#64758F"),
        "skip": QColor("#64758F"),
        "skip_hover": QColor("#1F2D45"),
    },
}

_PREV_STYLE = {
    # (fill, border, text) per material × theme
    ("liquid", "dark"): (QColor(255, 255, 255, 20), QColor(255, 255, 255, 96), QColor("#E9F0FC")),
    ("liquid", "light"): (QColor(255, 255, 255, 130), QColor(20, 38, 63, 52), QColor("#1F2D45")),
    ("frosted", "dark"): (QColor(255, 255, 255, 44), QColor(255, 255, 255, 84), QColor("#E9F0FC")),
    ("frosted", "light"): (QColor(244, 248, 255, 210), QColor(20, 38, 63, 38), QColor("#1F2D45")),
    ("acrylic", "dark"): (QColor(255, 255, 255, 22), QColor(255, 255, 255, 30), QColor("#E6EDF9")),
    ("acrylic", "light"): (QColor(20, 38, 63, 16), QColor(20, 38, 63, 26), QColor("#1F2D45")),
}

_RECT_KEYS = ("card", "title", "progress", "body", "next", "prev", "skip")


def _blend_rect(a: QRectF | None, b: QRectF | None, t: float) -> QRectF | None:
    if a is None and b is None:
        return None
    if a is None:
        a = QRectF(b.center().x(), b.center().y(), 0.0, 0.0)
    if b is None:
        b = QRectF(a.center().x(), a.center().y(), 0.0, 0.0)
    return QRectF(
        a.x() + (b.x() - a.x()) * t,
        a.y() + (b.y() - a.y()) * t,
        max(0.0, a.width() + (b.width() - a.width()) * t),
        max(0.0, a.height() + (b.height() - a.height()) * t),
    )


def _same_geom(a: dict | None, b: dict | None) -> bool:
    if a is None or b is None:
        return False
    for key in ("hole", *_RECT_KEYS):
        if a.get(key) != b.get(key):
            return False
    return True


class TourOverlay(QWidget):
    """盖在场景之上的引导层：自绘遮罩 + 目标高亮框 + 提示卡，并接管点击/键盘。"""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)
        self._index = 0
        self._total = 1
        self._title = ""
        self._body = ""
        self._next_label = "下一步"
        self._theme = "dark"
        self._material = "acrylic"
        self._accent = QColor("#78B0FF")
        self._deep = QColor("#2C5181")
        self._target: QRectF | None = None
        self._can_prev = False
        self._on_prev = None
        self._on_next = None
        self._on_skip = None
        self._hover = ""
        self._target_geom: dict | None = None
        self._shown: dict | None = None
        self._from_geom: dict | None = None
        self._anim: QVariantAnimation | None = None
        self._appear = 1.0
        self._appear_anim: QVariantAnimation | None = None
        self._appeared = False
        self.hide()

    def set_step(self, *, index: int, total: int, title: str, body: str, target: QRectF | None,
                 theme: str, material: str, accent: QColor, deep: QColor, can_prev: bool,
                 next_label: str, on_prev, on_next, on_skip) -> None:
        self._index = int(index)
        self._total = max(1, int(total))
        self._title = title
        self._body = body
        self._target = QRectF(target) if target is not None else None
        self._theme = "light" if theme == "light" else "dark"
        self._material = material if material in ("liquid", "frosted", "acrylic") else "acrylic"
        self._accent = QColor(accent)
        self._deep = QColor(deep)
        self._can_prev = bool(can_prev)
        self._next_label = next_label
        self._on_prev = on_prev
        self._on_next = on_next
        self._on_skip = on_skip
        geom = self._compute_geom()
        self._target_geom = geom
        if self._shown is None or not self.isVisible():
            self._shown = geom
            self.update()
        elif not _same_geom(self._shown, geom):
            self._animate_to(geom)
        else:
            self.update()

    # ---------- 布局 ----------
    def _compute_geom(self) -> dict:
        W, H = float(self.width()), float(self.height())
        full = QRectF(0.0, 0.0, W, H)
        area = full.adjusted(6.0, 6.0, -6.0, -6.0)
        hole = None
        if self._target is not None and not self._target.isEmpty():
            clipped = self._target.adjusted(-12.0, -12.0, 12.0, 12.0).intersected(area)
            if clipped.width() >= 12.0 and clipped.height() >= 12.0 and clipped.width() * clipped.height() < W * H * 0.82:
                hole = clipped
        pad = 22.0
        card_w = min(408.0, max(280.0, W - 32.0))
        text_w = max(80.0, card_w - pad * 2.0)
        title_h = 26.0
        body_font = P.font(12.5, QFont.Weight.Normal)
        fm = QFontMetricsF(body_font)
        measured = fm.boundingRect(QRectF(0.0, 0.0, text_w, 4000.0), WRAP_FLAGS, self._body or " ")
        body_h = max(18.0, float(math.ceil(float(measured.height()))) + 2.0)
        btn_h = 36.0
        card_h = pad + title_h + 8.0 + body_h + 16.0 + btn_h + pad
        if hole is not None:
            gap = 16.0
            below = hole.bottom() + gap
            above = hole.top() - gap - card_h
            if below + card_h <= H - 12.0:
                cy = below
            elif above >= 12.0:
                cy = above
            else:
                cy = (H - card_h) / 2.0
            cx = hole.center().x() - card_w / 2.0
        else:
            cy = (H - card_h) / 2.0
            cx = (W - card_w) / 2.0
        cx = max(12.0, min(max(12.0, W - 12.0 - card_w), cx))
        cy = max(12.0, min(max(12.0, H - 12.0 - card_h), cy))
        card = QRectF(cx, cy, card_w, card_h)
        btn_y = card.bottom() - pad - btn_h
        next_w = max(96.0, _text_w(self._next_label, 13.0, QFont.Weight.DemiBold) + 44.0)
        next_rect = QRectF(card.right() - pad - next_w, btn_y, next_w, btn_h)
        prev_rect = QRectF(next_rect.left() - 10.0 - 92.0, btn_y, 92.0, btn_h) if self._can_prev else None
        skip_rect = QRectF(card.left() + pad, btn_y, 96.0, btn_h)
        return {
            "full": full,
            "hole": hole,
            "card": card,
            "title": QRectF(card.left() + pad, card.top() + pad, text_w - 56.0, title_h),
            "progress": QRectF(card.right() - pad - 72.0, card.top() + pad, 72.0, title_h),
            "body": QRectF(card.left() + pad, card.top() + pad + title_h + 8.0, text_w, body_h),
            "next": next_rect,
            "prev": prev_rect,
            "skip": skip_rect,
        }

    def _layout(self) -> dict:
        return self._shown if self._shown is not None else self._compute_geom()

    def _blend_geom(self, a: dict, b: dict, t: float) -> dict:
        out = {"full": b["full"]}
        hole_a, hole_b = a.get("hole"), b.get("hole")
        if hole_a is None and hole_b is not None:
            hole_a = QRectF(hole_b.center().x(), hole_b.center().y(), 0.0, 0.0)
        if hole_b is None and hole_a is not None:
            hole_b = QRectF(hole_a.center().x(), hole_a.center().y(), 0.0, 0.0)
        out["hole"] = _blend_rect(hole_a, hole_b, t)
        for key in _RECT_KEYS:
            out[key] = _blend_rect(a.get(key), b.get(key), t)
        return out

    def _animate_to(self, geom: dict) -> None:
        if self._anim is None:
            anim = QVariantAnimation(self)
            anim.setStartValue(0.0)
            anim.setEndValue(1.0)
            anim.setDuration(300)
            anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            anim.valueChanged.connect(self._on_anim_value)
            self._anim = anim
        self._anim.stop()
        self._from_geom = self._shown
        self._anim.start()

    def _on_anim_value(self, value) -> None:
        t = float(value)
        if self._from_geom is None or self._target_geom is None:
            return
        if t >= 1.0:
            self._shown = self._target_geom
        else:
            self._shown = self._blend_geom(self._from_geom, self._target_geom, t)
        self.update()

    def _animate_appear(self) -> None:
        if self._appear_anim is None:
            anim = QVariantAnimation(self)
            anim.setStartValue(0.0)
            anim.setEndValue(1.0)
            anim.setDuration(200)
            anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            anim.valueChanged.connect(self._on_appear_value)
            self._appear_anim = anim
        self._appear = 0.0
        self._appear_anim.stop()
        self._appear_anim.start()

    def _on_appear_value(self, value) -> None:
        self._appear = float(value)
        self.update()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._anim is not None:
            self._anim.stop()
        geom = self._compute_geom()
        self._target_geom = geom
        self._shown = geom
        self.update()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._shown = self._target_geom = self._compute_geom()
        if not self._appeared:
            self._appeared = True
            self._animate_appear()
        self.setFocus(Qt.FocusReason.OtherFocusReason)

    # ---------- 绘制 ----------
    def _paint_card(self, p: QPainter, card: QRectF) -> None:
        theme, material = self._theme, self._material
        dark = theme == "dark"
        radius = 20.0
        if material == "liquid":
            grad = QLinearGradient(card.topLeft(), card.bottomRight())
            if dark:
                grad.setColorAt(0.0, QColor(52, 78, 122, 170))
                grad.setColorAt(0.5, QColor(24, 36, 60, 150))
                grad.setColorAt(1.0, QColor(14, 22, 38, 158))
            else:
                grad.setColorAt(0.0, QColor(255, 255, 255, 198))
                grad.setColorAt(0.55, QColor(240, 247, 255, 180))
                grad.setColorAt(1.0, QColor(224, 237, 255, 188))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(grad)
            p.drawRoundedRect(card, radius, radius)
            clip = QPainterPath()
            clip.addRoundedRect(card, radius, radius)
            p.save()
            p.setClipPath(clip)
            rad = QRadialGradient(card.left() + 48.0, card.top() + 6.0, card.width() * 0.9)
            rad.setColorAt(0.0, QColor(255, 255, 255, 66 if dark else 150))
            rad.setColorAt(1.0, QColor(255, 255, 255, 0))
            p.fillRect(card, rad)
            band_h = min(card.height(), 48.0)
            band = QLinearGradient(0.0, card.bottom() - band_h, 0.0, card.bottom())
            a = self._accent
            band.setColorAt(0.0, QColor(a.red(), a.green(), a.blue(), 0))
            band.setColorAt(1.0, QColor(a.red(), a.green(), a.blue(), 58 if dark else 46))
            p.fillRect(QRectF(card.left(), card.bottom() - band_h, card.width(), band_h), band)
            p.restore()
            rim = QLinearGradient(card.topLeft(), card.bottomRight())
            if dark:
                rim.setColorAt(0.0, QColor(255, 255, 255, 196))
                rim.setColorAt(0.45, QColor(255, 255, 255, 54))
                rim.setColorAt(1.0, QColor(a.red(), a.green(), a.blue(), 138))
            else:
                rim.setColorAt(0.0, QColor(255, 255, 255, 245))
                rim.setColorAt(0.5, QColor(255, 255, 255, 130))
                rim.setColorAt(1.0, QColor(a.red(), a.green(), a.blue(), 160))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QBrush(rim), 1.6))
            p.drawRoundedRect(card.adjusted(0.8, 0.8, -0.8, -0.8), radius - 0.8, radius - 0.8)
            return
        if material == "frosted":
            shadow_rgb = (0, 0, 0) if dark else (20, 38, 63)
            for spread, dy, alpha in ((10.0, 9.0, 22), (6.0, 6.0, 34), (2.0, 3.0, 46)):
                sc = QColor(shadow_rgb[0], shadow_rgb[1], shadow_rgb[2], alpha)
                P.fill_round(p, card.adjusted(-spread, -spread + dy, spread, spread + dy),
                             radius + spread * 0.5, sc)
            grad = QLinearGradient(card.topLeft(), card.bottomLeft())
            if dark:
                grad.setColorAt(0.0, QColor(70, 90, 122, 238))
                grad.setColorAt(1.0, QColor(36, 50, 74, 230))
            else:
                grad.setColorAt(0.0, QColor(255, 255, 255, 244))
                grad.setColorAt(1.0, QColor(236, 243, 252, 236))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(grad)
            p.drawRoundedRect(card, radius, radius)
            clip = QPainterPath()
            clip.addRoundedRect(card, radius, radius)
            p.save()
            p.setClipPath(clip)
            band_h = min(card.height(), 66.0)
            refl = QLinearGradient(0.0, card.top(), 0.0, card.top() + band_h)
            refl.setColorAt(0.0, QColor(255, 255, 255, 48 if dark else 170))
            refl.setColorAt(1.0, QColor(255, 255, 255, 0))
            p.fillRect(QRectF(card.left(), card.top(), card.width(), band_h), refl)
            p.restore()
            P.stroke_round(p, card, radius, QColor(255, 255, 255, 72 if dark else 240), 1.2)
            return
        # acrylic：不透明亚克力面板 + 细外框
        fill = QColor(20, 27, 42, 250) if dark else QColor(255, 255, 255, 252)
        border = QColor(255, 255, 255, 36) if dark else QColor(20, 38, 63, 26)
        P.fill_round(p, card, radius, fill)
        P.stroke_round(p, card, radius, border, 1.0)

    def paintEvent(self, event) -> None:
        g = self._layout()
        base = _BASE[self._theme]
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        if self._appear < 1.0:
            p.setOpacity(max(0.0, self._appear))
        full: QRectF = g["full"]
        hole: QRectF | None = g.get("hole")
        if hole is not None and hole.width() >= 4.0 and hole.height() >= 4.0:
            path = QPainterPath()
            path.setFillRule(Qt.FillRule.OddEvenFill)
            path.addRect(full)
            path.addRoundedRect(hole, 16.0, 16.0)
            p.fillPath(path, base["dim"])
            glow = QColor(self._accent)
            glow.setAlpha(90)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(glow, 8.0))
            p.drawRoundedRect(hole, 16.0, 16.0)
            ring = QColor(self._accent)
            ring.setAlpha(235)
            p.setPen(QPen(ring, 2.0))
            p.drawRoundedRect(hole, 16.0, 16.0)
        else:
            p.fillRect(full, base["dim"])

        card: QRectF = g["card"]
        if card.width() >= 40.0 and card.height() >= 30.0:
            self._paint_card(p, card)
            if g["title"].width() > 10.0 and g["card"].width() >= 200.0:
                P.text(p, self._title, g["title"], 16.0, base["text"],
                       weight=QFont.Weight.Bold, align=LEFT_ALIGN)
                P.text(p, f"{self._index + 1} / {self._total}", g["progress"], 11.5, base["muted"],
                       weight=QFont.Weight.DemiBold, align=RIGHT_ALIGN)
            body_rect: QRectF | None = g.get("body")
            if body_rect is not None and body_rect.width() >= 40.0 and body_rect.height() >= 12.0:
                _wrap(p, self._body, body_rect, 12.5, base["body"], weight=QFont.Weight.Normal)

            next_rect: QRectF = g["next"]
            if next_rect.width() >= 8.0 and next_rect.height() >= 8.0:
                next_bg = QColor(self._deep)
                if self._hover == "next":
                    next_bg = next_bg.lighter(116)
                P.fill_round(p, next_rect, 12.0, next_bg)
                if next_rect.width() >= 48.0:
                    P.text(p, self._next_label, next_rect, 13.0, QColor("#FFFFFF"),
                           weight=QFont.Weight.DemiBold)

            prev_rect: QRectF | None = g.get("prev")
            if prev_rect is not None and prev_rect.width() >= 8.0 and prev_rect.height() >= 8.0:
                pfill, pborder, ptext = _PREV_STYLE[(self._material, self._theme)]
                fill = QColor(pborder) if self._hover == "prev" else QColor(pfill)
                P.fill_round(p, prev_rect, 12.0, fill)
                P.stroke_round(p, prev_rect, 12.0, pborder)
                if prev_rect.width() >= 48.0:
                    P.text(p, "上一步", prev_rect, 13.0, ptext, weight=QFont.Weight.Medium)

            skip_rect: QRectF = g["skip"]
            if skip_rect.width() >= 48.0 and skip_rect.height() >= 8.0:
                skip_color = base["skip_hover"] if self._hover == "skip" else base["skip"]
                P.text(p, "跳过引导", skip_rect, 12.0, skip_color, weight=QFont.Weight.Medium)
        p.end()

    # ---------- 交互 ----------
    def _hit(self, pos) -> str:
        g = self._layout()
        for name in ("next", "prev", "skip"):
            rect = g.get(name)
            if rect is not None and rect.width() >= 8.0 and rect.contains(pos):
                return name
        return ""

    def mouseMoveEvent(self, event) -> None:
        hit = self._hit(event.position())
        if hit != self._hover:
            self._hover = hit
            self.setCursor(Qt.CursorShape.PointingHandCursor if hit else Qt.CursorShape.ArrowCursor)
            self.update()
        event.accept()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            hit = self._hit(event.position())
            if hit == "next" and self._on_next is not None:
                self._on_next()
            elif hit == "prev" and self._on_prev is not None:
                self._on_prev()
            elif hit == "skip" and self._on_skip is not None:
                self._on_skip()
        event.accept()

    def mouseReleaseEvent(self, event) -> None:
        event.accept()

    def wheelEvent(self, event) -> None:
        event.accept()

    def keyPressEvent(self, event) -> None:
        key = event.key()
        if key in (Qt.Key.Key_Right, Qt.Key.Key_Space, Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if self._on_next is not None:
                self._on_next()
        elif key == Qt.Key.Key_Left:
            if self._can_prev and self._on_prev is not None:
                self._on_prev()
        elif key == Qt.Key.Key_Escape:
            if self._on_skip is not None:
                self._on_skip()
        else:
            super().keyPressEvent(event)
            return
        event.accept()


class TourMixin:
    """引导流程控制：由 Proto 混入，登记每步目标矩形并驱动遮罩层。"""

    def _init_tour(self) -> None:
        self._tour_step = -1
        self._tour_overlay: TourOverlay | None = None
        self._tour_targets: dict[str, QRectF] = {}

    def _tour_mark(self, key: str, rect) -> None:
        self._tour_targets[key] = QRectF(rect)

    def _tour_active(self) -> bool:
        return 0 <= getattr(self, "_tour_step", -1) < len(TOUR_STEPS)

    def start_tour(self) -> None:
        if self.scene is None:
            return
        self._tour_step = 0
        self._tour_apply_nav(TOUR_STEPS[0])
        self._refresh_tour()

    def _tour_apply_nav(self, step: dict) -> None:
        nav = step.get("nav")
        if not nav:
            return
        kind, target = nav
        if kind == "welfare_page":
            self.show_page(target)
        elif kind == "settings_page":
            self.show_settings_page(target)
        elif kind == "outer_page":
            self.show_outer_road_page(target)

    def _goto_tour_step(self, index: int) -> None:
        index = max(0, min(len(TOUR_STEPS) - 1, int(index)))
        self._tour_step = index
        self._tour_apply_nav(TOUR_STEPS[index])
        self._refresh_tour()

    def _next_tour(self) -> None:
        if not self._tour_active():
            return
        if self._tour_step >= len(TOUR_STEPS) - 1:
            self._end_tour()
            return
        self._goto_tour_step(self._tour_step + 1)

    def _prev_tour(self) -> None:
        if self._tour_active() and self._tour_step > 0:
            self._goto_tour_step(self._tour_step - 1)

    def _end_tour(self) -> None:
        was_active = self._tour_active()
        self._tour_step = -1
        overlay = getattr(self, "_tour_overlay", None)
        self._tour_overlay = None
        if overlay is not None:
            overlay.hide()
            overlay.deleteLater()
        if was_active:
            save_onboarding_done()

    def _refresh_tour(self) -> None:
        if self.scene is None:
            return
        if not self._tour_active():
            overlay = getattr(self, "_tour_overlay", None)
            if overlay is not None:
                self._tour_overlay = None
                overlay.hide()
                overlay.deleteLater()
            return
        step = TOUR_STEPS[self._tour_step]
        overlay = getattr(self, "_tour_overlay", None)
        if overlay is None:
            overlay = TourOverlay(self.scene)
            self._tour_overlay = overlay
        overlay.setGeometry(self.scene.rect())
        overlay.set_step(
            index=self._tour_step,
            total=len(TOUR_STEPS),
            title=step["title"],
            body=step["body"],
            target=self._tour_targets.get(step.get("target", "")),
            theme=self.mode,
            material=getattr(self, "material", "acrylic"),
            accent=ACCENT[self.mode],
            deep=ACCENT_DEEP[self.mode],
            can_prev=self._tour_step > 0,
            next_label=step.get("next_label", "下一步"),
            on_prev=self._prev_tour,
            on_next=self._next_tour,
            on_skip=self._end_tour,
        )
        overlay.show()
        overlay.raise_()
        overlay.setFocus(Qt.FocusReason.OtherFocusReason)
