"""自选背景图裁剪预览：按窗口比例 WYSIWYG 预览，拖动平移、滚轮/滑块缩放，确定后输出裁剪图。"""
from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPen
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSlider,
    QVBoxLayout,
    QWidget,
)


def _preview_size(aspect: float) -> tuple[int, int]:
    aspect = max(0.35, min(2.8, float(aspect or 1.6)))
    max_w, max_h = 760.0, 480.0
    w = max_w
    h = w / aspect
    if h > max_h:
        h = max_h
        w = h * aspect
    return max(180, int(round(w))), max(140, int(round(h)))


class _CropView(QWidget):
    """把原图按 cover 铺满预览区；预览区即最终画面，拖动/缩放调整取景。"""

    MAX_ZOOM = 4.0

    def __init__(self, image: QImage, aspect: float, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._img = image
        self._zoom = 1.0
        self._base = 1.0
        self._scale = 1.0
        self._ox = 0.0
        self._oy = 0.0
        self._drag: tuple[QPointF, QPointF] | None = None
        self.on_zoom = None
        w, h = _preview_size(aspect)
        self.setFixedSize(w, h)
        self._reset_scale()
        self.setCursor(Qt.CursorShape.OpenHandCursor)

    def _reset_scale(self) -> None:
        pw, ph = float(self.width()), float(self.height())
        iw, ih = max(1, self._img.width()), max(1, self._img.height())
        self._base = max(pw / iw, ph / ih)
        self._scale = self._base * self._zoom
        self._ox = (pw - iw * self._scale) * 0.5
        self._oy = (ph - ih * self._scale) * 0.5
        self._clamp()

    def _clamp(self) -> None:
        pw, ph = float(self.width()), float(self.height())
        sw = self._img.width() * self._scale
        sh = self._img.height() * self._scale
        self._ox = (pw - sw) * 0.5 if sw <= pw else min(0.0, max(pw - sw, self._ox))
        self._oy = (ph - sh) * 0.5 if sh <= ph else min(0.0, max(ph - sh, self._oy))

    def zoom(self) -> float:
        return self._zoom

    def set_zoom(self, zoom: float, anchor: QPointF | None = None) -> None:
        zoom = max(1.0, min(self.MAX_ZOOM, float(zoom)))
        if abs(zoom - self._zoom) < 1e-4:
            return
        pw, ph = float(self.width()), float(self.height())
        if anchor is None:
            anchor = QPointF(pw * 0.5, ph * 0.5)
        old = self._scale
        ix = (anchor.x() - self._ox) / old
        iy = (anchor.y() - self._oy) / old
        self._zoom = zoom
        self._scale = self._base * zoom
        self._ox = anchor.x() - ix * self._scale
        self._oy = anchor.y() - iy * self._scale
        self._clamp()
        self.update()
        if self.on_zoom is not None:
            self.on_zoom(self._zoom)

    def source_rect(self) -> QRectF:
        iw, ih = float(self._img.width()), float(self._img.height())
        x0 = max(0.0, -self._ox / self._scale)
        y0 = max(0.0, -self._oy / self._scale)
        x1 = min(iw, (self.width() - self._ox) / self._scale)
        y1 = min(ih, (self.height() - self._oy) / self._scale)
        return QRectF(x0, y0, max(1.0, x1 - x0), max(1.0, y1 - y0))

    def result_image(self) -> QImage:
        r = self.source_rect()
        x0 = max(0, min(self._img.width() - 1, int(round(r.left()))))
        y0 = max(0, min(self._img.height() - 1, int(round(r.top()))))
        x1 = max(x0 + 1, min(self._img.width(), int(round(r.right()))))
        y1 = max(y0 + 1, min(self._img.height(), int(round(r.bottom()))))
        img = self._img.copy(QRect(x0, y0, x1 - x0, y1 - y0))
        w, h = img.width(), img.height()
        scale = min(1.0, 2560.0 / max(1, w), 1600.0 / max(1, h))
        if scale < 1.0:
            img = img.scaled(
                max(1, round(w * scale)),
                max(1, round(h * scale)),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        return img

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(16, 20, 26))
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        sw = self._img.width() * self._scale
        sh = self._img.height() * self._scale
        p.drawImage(QRectF(self._ox, self._oy, sw, sh), self._img)
        p.setPen(QPen(QColor(255, 255, 255, 46), 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRect(QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0))
        p.end()

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag = (event.position(), QPointF(self._ox, self._oy))
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._drag is not None:
            start, base = self._drag
            delta = event.position() - start
            self._ox = base.x() + delta.x()
            self._oy = base.y() + delta.y()
            self._clamp()
            self.update()
            event.accept()
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._drag is not None:
            self._drag = None
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            event.accept()
        else:
            super().mouseReleaseEvent(event)

    def wheelEvent(self, event) -> None:
        dy = event.angleDelta().y()
        if dy:
            factor = math.pow(1.0015, dy)
            self.set_zoom(self._zoom * factor, event.position())
        event.accept()


class BackdropCropDialog(QDialog):
    """裁剪预览对话框：exec() 返回 Accepted 后调用 result_image() 取裁剪结果。"""

    def __init__(self, image: QImage, aspect: float, *, parent: QWidget | None = None, theme: str = "light") -> None:
        super().__init__(parent)
        self.setWindowTitle("裁剪背景图")
        self.setModal(True)
        dark = theme != "light"
        bg = "#121a28" if dark else "#f5f8fd"
        fg = "#eef5ff" if dark else "#14263f"
        muted = "#a8bdd7" if dark else "#4d6480"
        border = "#2c3f5c" if dark else "#c9d8ee"
        btn_bg = "#1b2a42" if dark else "#ffffff"
        accent = "#3b82f6" if dark else "#2563eb"
        self.setStyleSheet(
            f"QDialog {{ background: {bg}; }}"
            f"QLabel {{ color: {fg}; font-size: 12px; }}"
            f"QLabel#hint {{ color: {muted}; }}"
            f"QPushButton {{ background: {btn_bg}; color: {fg}; border: 1px solid {border}; "
            "border-radius: 8px; padding: 7px 20px; font-size: 13px; }"
            f"QPushButton#ok {{ background: {accent}; color: #ffffff; border: 1px solid {accent}; }}"
            f"QSlider::groove:horizontal {{ height: 4px; background: {border}; border-radius: 2px; }}"
            f"QSlider::handle:horizontal {{ width: 14px; margin: -5px 0; border-radius: 7px; background: {accent}; }}"
        )
        self._view = _CropView(image, aspect, self)

        hint = QLabel("拖动图片调整位置，滚轮或滑块缩放；预览比例与当前窗口一致", self)
        hint.setObjectName("hint")

        zoom_label = QLabel("缩放", self)
        self._slider = QSlider(Qt.Orientation.Horizontal, self)
        self._slider.setRange(100, int(_CropView.MAX_ZOOM * 100))
        self._slider.setSingleStep(5)
        self._slider.setValue(100)
        self._slider.setMinimumWidth(260)
        self._slider.valueChanged.connect(lambda v: self._view.set_zoom(v / 100.0))

        def sync_zoom(zoom: float) -> None:
            value = int(round(zoom * 100))
            if self._slider.value() != value:
                self._slider.blockSignals(True)
                self._slider.setValue(value)
                self._slider.blockSignals(False)

        self._view.on_zoom = sync_zoom

        cancel_btn = QPushButton("取消", self)
        ok_btn = QPushButton("确定", self)
        ok_btn.setObjectName("ok")
        ok_btn.setDefault(True)
        cancel_btn.clicked.connect(self.reject)
        ok_btn.clicked.connect(self.accept)

        top = QHBoxLayout()
        top.addStretch(1)
        top.addWidget(self._view)
        top.addStretch(1)

        zoom_row = QHBoxLayout()
        zoom_row.addWidget(zoom_label)
        zoom_row.addWidget(self._slider, 1)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        btn_row.addWidget(cancel_btn)
        btn_row.addWidget(ok_btn)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)
        layout.addWidget(hint)
        layout.addLayout(top)
        layout.addLayout(zoom_row)
        layout.addLayout(btn_row)

    def result_image(self) -> QImage:
        return self._view.result_image()
