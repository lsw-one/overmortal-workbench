"""主题注册、三档材质质感、玻璃参数状态与 Soft* 玻璃控件。"""
from __future__ import annotations

import math
from dataclasses import replace

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen

from liquid_glass import (
    GlassBadge,
    GlassButton,
    GlassCard,
    GlassCheckbox,
    GlassInput,
    GlassOptics,
    GlassSwitch,
    extend_theme,
    painter as P,
    register_theme,
)

register_theme(
    "salt_air_light",
    extend_theme(
        "light",
        surface="#e4eefc",
        track="#b9cdea",
        accent="#2563EB",
        accent_deep="#1D4ED8",
        frost_center="#ffffff",
        frost_edge="#dfeafc",
        text="#14263F",
        text_muted="#4D6480",
        well="#0e14263f",
    ),
)
register_theme(
    "salt_air_dark",
    extend_theme(
        "dark",
        surface="#0f1d33",
        track="#31486a",
        accent="#78B0FF",
        accent_deep="#2C5181",
        frost_center="#2a3d5c",
        frost_edge="#17273f",
        text="#EEF5FF",
        text_muted="#A8BDD7",
        well="#14ffffff",
    ),
)

GLASS_THEME = {"light": "salt_air_light", "dark": "salt_air_dark"}
ACCENT = {"light": QColor("#2563EB"), "dark": QColor("#78B0FF")}
ACCENT_DEEP = {"light": QColor("#1D4ED8"), "dark": QColor("#2C5181")}
PAGE_SURFACE = QColor(0, 0, 0, 0)  # 页面透明：窗口背景由系统亚克力实时模糊壁纸提供
BACKDROP_TINT = {"light": QColor(248, 244, 240, 0x2C), "dark": QColor(10, 14, 24, 0x8C)}
CARD_TINT = {"light": (QColor("#ffffff"), 0.28), "dark": (QColor("#0f1d33"), 0.42)}

# 三档材质质感（设置页可切换）：液态玻璃 / 毛玻璃 / 纯亚克力
MATERIALS = (("liquid", "液态玻璃"), ("frosted", "毛玻璃"), ("acrylic", "亚克力"))
_MATERIAL = "acrylic"
GLASS_SLIDERS = (
    ("alpha", "玻璃透明度"),
    ("rim", "边缘高光"),
    ("frost", "玻璃雾感"),
    ("shadow", "卡片阴影"),
)

# 玻璃体不透明度（alpha）：液态参照滑块按住时的清澈玻璃（通透半透明 + 强棱边/折射/阴影），
# 毛玻璃偏实，纯亚克力居中且无高光
_GLASS_ALPHA = {
    "liquid": {
        # 液态玻璃 = 折射透镜：内部显示折射/模糊后的背景（不透明度 1.0 才不会被真实桌面稀释掉扭曲）
        "light": {"card": 1.0, "button": 1.0, "badge": 1.0},
        "dark": {"card": 1.0, "button": 1.0, "badge": 1.0},
    },
    "frosted": {
        # 毛玻璃内部是 16–24px 模糊后的背景＋10%–25% 霜层混合体，alpha<1 会让真实桌面清晰透出、产生重影
        "light": {"card": 1.0, "button": 1.0, "badge": 1.0},
        "dark": {"card": 1.0, "button": 1.0, "badge": 1.0},
    },
    "acrylic": {
        "light": {"card": 0.58, "button": 0.76, "badge": 0.66},
        "dark": {"card": 0.68, "button": 0.84, "badge": 0.76},
    },
}
_GLASS_BASE = {"light": QColor("#f7f9fd"), "dark": QColor("#0f1b2e")}
# 设置页玻璃参数滑块换算出的全局倍率（1.0 = 各材质默认值），在 _instance_values_translucent 里生效
_GLASS_TRANSPARENCY = 1.0  # 玻璃透明度：玻璃体 alpha 倍率（滑块 0 = ×2 → 不透明，100 = ×0 → 全透明）
_GLASS_FROST_SCALE = 1.0   # 玻璃雾感：白霜浓度倍率
_GLASS_RIM_SCALE = 1.0     # 边缘高光：棱边 + 顶部反光倍率
_GLASS_SHADOW_SCALE = 1.0  # 卡片阴影：投影不透明度倍率
_GLASS_MODE = "light"
_GLASS_ROLE_BY_KEY: dict[int, str] = {}
# 设置页「背景透明度」滑块（0 = 纯色不透明，100 = 全透明）：页面自绘背景覆盖层
_BACKDROP_TRANSPARENCY: float = 0.0


def set_material(name: str) -> None:
    global _MATERIAL
    _MATERIAL = name


def set_theme_mode(mode: str) -> None:
    global _GLASS_MODE
    _GLASS_MODE = mode


def set_glass_param(key: str, value: float) -> None:
    global _GLASS_TRANSPARENCY, _GLASS_FROST_SCALE, _GLASS_RIM_SCALE, _GLASS_SHADOW_SCALE, _BACKDROP_TRANSPARENCY
    v = float(value)
    f = v / 50.0
    if key == "alpha":
        # 0 → ×2（各材质 base alpha 翻倍后夹到 1.0 = 不透明），50 → ×1，100 → ×0（全透明）
        _GLASS_TRANSPARENCY = max(0.0, (100.0 - v) / 50.0)
    elif key == "frost":
        _GLASS_FROST_SCALE = f
    elif key == "rim":
        _GLASS_RIM_SCALE = f
    elif key == "shadow":
        _GLASS_SHADOW_SCALE = f
    elif key == "backdrop":
        _BACKDROP_TRANSPARENCY = max(0.0, min(100.0, v))


def reset_glass_params() -> None:
    global _GLASS_TRANSPARENCY, _GLASS_FROST_SCALE, _GLASS_RIM_SCALE, _GLASS_SHADOW_SCALE, _BACKDROP_TRANSPARENCY
    _GLASS_TRANSPARENCY = 1.0
    _GLASS_FROST_SCALE = 1.0
    _GLASS_RIM_SCALE = 1.0
    _GLASS_SHADOW_SCALE = 1.0
    _BACKDROP_TRANSPARENCY = 0.0


# 窗口背景色纱：桌面捕获（uDesk）× 白/深色纱层，浅色主题蒙白、深色主题蒙深蓝黑；
# 不透明度由「背景透明度」滑块决定（0 = 纯色不透明，100 = 全透明直接露出桌面）。
# 整窗（玻璃内外）由着色器用同一份桌面纹理合成，玻璃内外不会出现帧时序错位导致的割裂。
_BACKDROP_VEIL = {"light": (1.0, 1.0, 1.0), "dark": (0.04, 0.055, 0.09)}


def backdrop_veil() -> tuple[float, float, float, float]:
    """当前主题的色纱颜色与不透明度 (r, g, b, a)，a = (100 - 背景透明度) / 100。"""
    r, g, b = _BACKDROP_VEIL.get(_GLASS_MODE, _BACKDROP_VEIL["light"])
    alpha = max(0.0, min(1.0, (100.0 - _BACKDROP_TRANSPARENCY) / 100.0))
    return r, g, b, alpha


def backdrop_tint(mode: str, strength: float) -> QColor:
    """自定义背景图上的主题色纱：浅色=白纱、深色=深蓝黑纱，strength 取 0..1。"""
    r, g, b = _BACKDROP_VEIL.get(mode, _BACKDROP_VEIL["light"])
    alpha = round(255 * max(0.0, min(1.0, float(strength))))
    return QColor(round(r * 255), round(g * 255), round(b * 255), alpha)


def paint_backdrop(p: QPainter, w: float, h: float, mode: str) -> None:
    """窗口背景已改由着色器按桌面纹理合成色纱（ui/glass.py 整窗背景 pass），页面画布不再自绘背景。"""


# 三档材质的光学参数：
#   liquid  液态玻璃 —— 凸透镜折射：中间几乎不变，越靠边缘扭曲越强；RGB 分通道采样（红往外偏、蓝往里偏）
#            的色散彩边取自背景色；细白棱边；内部约 1 逻辑像素模糊（LOD 在 glass.py 按 dpr 换算）；无阴影
#   frosted 毛玻璃   —— 雾面磨砂：背景模糊半径 16–24 逻辑像素（中心 16 / 边缘 24，见 _FROSTED_BLUR_*_PX）
#            + 10%–25% 霜层（浅色霜白 / 深色深蓝）；1–2 逻辑像素半透明白边（rim 有效强度 30%–50%，见 rim_intensity）；
#            圆角 16–30px 由各控件 radius 给出；大面积低浓度投影（blur 28px、实际 alpha ≤ 15%）
#   acrylic 纯亚克力 —— 零折射零顶部反光，平涂半透明色块 + 细白外框（rim_intensity，实际 rim ≈ 0.30–0.48）
# 透镜尺寸按逻辑像素换算（大卡片 unit 很大，直接套设计单位会整卡变成边缘区）
_LIQUID_EDGE_PX = 36.0        # 边缘折射/棱边作用带宽（折射只发生在外侧 35% ≈ 12.6px 内，越靠边越强）
_LIQUID_REFRACT_PX = 16.0     # 边缘最大折射位移
_LIQUID_SHADOW_SOFT_PX = 12.75  # shadow_softness 34 × 0.375（阴影已关闭，仅保留换算）
_LIQUID_SHADOW_OFFSET_PX = 8.25  # shadow_offset 22 × 0.375
_FROSTED_BLUR_CENTER_PX = 16.0   # 毛玻璃背景模糊半径（中心）
_FROSTED_BLUR_EDGE_PX = 24.0     # 毛玻璃背景模糊半径（边缘，越靠边越虚）
_FROSTED_SHADOW_BLUR_PX = 28.0   # 毛玻璃投影模糊半径（≥ 20px）
_FROSTED_SHADOW_OFFSET_PX = 8.0  # 毛玻璃投影向下偏移
_FROSTED_SHADOW_PAD_PX = 30.0    # 毛玻璃画布为投影外扩的边距，避免投影被画布裁断
_MATERIAL_OPTICS = {
    "liquid": {
        "card": dict(
            refraction=37.0, rest_refraction=16.0, dispersion=0.6,
            blur_center=0.0, blur_edge=0.0,
            rim_intensity=0.55, top_reflection=0.0, inner_shading=0.08, caustic_strength=0.06,
            shadow_opacity=0.0, shadow_softness=34.0, shadow_offset=22.0,
        ),
        "button": dict(
            refraction=37.0, rest_refraction=16.0, dispersion=0.6,
            blur_center=0.0, blur_edge=0.0,
            rim_intensity=0.55, top_reflection=0.0, inner_shading=0.08, caustic_strength=0.06,
            shadow_opacity=0.0, shadow_softness=34.0, shadow_offset=22.0,
        ),
        "badge": dict(
            refraction=37.0, rest_refraction=16.0, dispersion=0.6,
            blur_center=0.0, blur_edge=0.0,
            rim_intensity=0.55, top_reflection=0.0, inner_shading=0.08, caustic_strength=0.06,
            shadow_opacity=0.0, shadow_softness=34.0, shadow_offset=22.0,
        ),
    },
    "frosted": {
        # rim_intensity 折算实际 rim = rim_intensity × lerp(0.04, 1, 1-霜层) ≈ 0.39–0.43，即 alpha 30%–50% 白边；
        # shadow_opacity 折算实际投影像素变暗 ≈ opacity × 0.55 × (1-霜层) ≈ 9%–11%（≤ 15%）
        "card": dict(
            refraction=8.0, rest_refraction=1.0, dispersion=0.02,
            blur_center=2.2, blur_edge=3.6,
            rim_intensity=0.50, top_reflection=0.10, inner_shading=0.0, caustic_strength=0.0,
            shadow_opacity=0.24, shadow_softness=28.0, shadow_offset=8.0,
        ),
        "button": dict(
            refraction=10.0, rest_refraction=1.2, dispersion=0.03,
            rim_intensity=0.46, top_reflection=0.08, inner_shading=0.0, caustic_strength=0.0,
            shadow_opacity=0.20, shadow_softness=28.0, shadow_offset=8.0,
        ),
        "badge": dict(
            refraction=8.0, rest_refraction=1.0, dispersion=0.03,
            rim_intensity=0.42, top_reflection=0.08, inner_shading=0.0, caustic_strength=0.0,
            shadow_opacity=0.16, shadow_softness=28.0, shadow_offset=8.0,
        ),
    },
    "acrylic": {
        # 细白外框：rim 有效强度 = rim_intensity × lerp(0.04, 1, 1-霜层)
        "card": dict(
            refraction=0.0, rest_refraction=0.0, dispersion=0.0,
            rim_intensity=0.55, top_reflection=0.0, inner_shading=0.0, caustic_strength=0.0,
            shadow_opacity=0.04, shadow_softness=36.0, shadow_offset=5.0,
        ),
        "button": dict(
            refraction=0.0, rest_refraction=0.0, dispersion=0.0,
            rim_intensity=0.50, top_reflection=0.0, inner_shading=0.0, caustic_strength=0.0,
            shadow_opacity=0.05, shadow_softness=22.0, shadow_offset=4.0,
        ),
        "badge": dict(
            refraction=0.0, rest_refraction=0.0, dispersion=0.0,
            rim_intensity=0.45, top_reflection=0.0, inner_shading=0.0, caustic_strength=0.0,
            shadow_opacity=0.03, shadow_softness=20.0, shadow_offset=3.0,
        ),
    },
}
# 霜化浓度（tint_amount）：液态不加白霜（如滑块按住的清澈透镜）；毛玻璃在 _material_tint_amount 里换算成 10%–25% 霜层；纯亚克力保持原样
_MATERIAL_TINT_SCALE = {"liquid": {"card": 0.0, "button": 0.0, "badge": 0.0}}
# 强调色按钮（饱和蓝 tint）单独用高不透明度：白字叠在 0.36 半透明浅蓝上只剩 ~1.6:1 对比度，
# 抗锯齿边缘与底色混成一团显得发虚；中性玻璃按钮保持通透不受影响
_ACCENT_BUTTON_ALPHA = {
    "liquid": {"light": 1.0, "dark": 1.0},
    "frosted": {"light": 1.0, "dark": 1.0},
    "acrylic": {"light": 0.90, "dark": 0.90},
}


def is_accent_tint(tint: QColor | None) -> bool:
    if tint is None or tint.alpha() == 0:
        return False
    return tint.hsvSaturationF() >= 0.35 and tint.valueF() >= 0.30


def is_accent_tint_argb(argb: int | None) -> bool:
    if argb is None:
        return False
    return is_accent_tint(QColor.fromRgba(argb))


def _material_tint_amount(role: str, amount: float, tint: QColor | None = None) -> float:
    if _MATERIAL == "liquid":
        if role == "button" and is_accent_tint(tint):
            return amount  # 强调色不被通透倍率冲淡，白字才有足够对比度
        if _GLASS_MODE == "dark" and role == "button" and amount < 0.2:
            # 深色下未选中按钮只有 ~4% 白霜，玻璃底 #0f1b2e 叠出来比卡片还黑；抬高白霜让按钮明显亮于卡底
            amount += 0.20
        return amount * _MATERIAL_TINT_SCALE["liquid"][role]
    if _MATERIAL == "frosted":
        # 卡片透明度 10%–25%：霜层（模糊背景上的主题色覆盖层）只占 10%–25%
        if role == "button" and is_accent_tint(tint):
            return max(0.72, min(0.92, amount))  # 强调/选中按钮保持较高不透明，白字才有对比度
        if role == "card":
            return max(0.10, min(0.25, amount * 0.52))
        return max(0.10, min(0.25, 0.08 + amount * 0.8))
    return amount


# 悬停追光（库 specular_follow）半径：库按控件长边一半取径，宽卡片上半径 500px+，几乎铺满整块玻璃；
# 改为较短边一半的 2.6 倍并限幅在 28–240px，同时把峰值强度压到 0.6 倍：范围更大、衰减更缓、存在感更弱
_HOVER_GLOW_RATIO = 2.6
_HOVER_GLOW_MIN_PX = 28.0
_HOVER_GLOW_MAX_PX = 240.0
_HOVER_GLOW_STRENGTH_SCALE = 0.6


class _SoftGlassMixin:
    def margins(self):
        # 毛玻璃投影大而软（28px），画布外扩边距按逻辑像素固定，避免投影被画布边缘裁断
        side, top, _side_r, bottom = super().margins()
        if _MATERIAL != "frosted":
            return side, top, side, bottom
        pad = _FROSTED_SHADOW_PAD_PX
        return max(side, pad), max(top, pad), max(side, pad), max(bottom, pad * 1.8)

    def _shape_lens(self, st):
        # 液态：滑块 pressed 透镜的 bevel/折射/阴影按逻辑像素等比缩放，避免大卡片上 unit 放大成整卡边缘区
        unit = self.unit()
        if _MATERIAL == "liquid":
            st.bevel = max(2.0, _LIQUID_EDGE_PX / unit)
            st.refract = _LIQUID_REFRACT_PX / unit
            st.shadow_softness = _LIQUID_SHADOW_SOFT_PX / unit
            st.shadow_offset = _LIQUID_SHADOW_OFFSET_PX / unit
            st.uvals = None
        elif _MATERIAL == "frosted":
            # 投影按逻辑像素固定：blur 28px 大而软，不随控件高度放大缩小
            st.shadow_softness = _FROSTED_SHADOW_BLUR_PX / unit
            st.shadow_offset = _FROSTED_SHADOW_OFFSET_PX / unit
            st.uvals = None
        return st

    def lens(self, ctx):
        return self._shape_lens(super().lens(ctx))

    def build_view(self, ctx):
        view = super().build_view(ctx)
        if self.specular_follow and self._cursor_alpha > 0.001:
            lx, ly, _span, strength = view.light
            unit = self.unit()
            half_short = min(view.lens.hx, view.lens.hy) * unit
            radius = min(max(half_short * _HOVER_GLOW_RATIO, _HOVER_GLOW_MIN_PX), _HOVER_GLOW_MAX_PX)
            view.light = (lx, ly, radius / unit, strength * _HOVER_GLOW_STRENGTH_SCALE)
        return view


class SoftCard(_SoftGlassMixin, GlassCard):
    def __init__(self, *args, **kwargs) -> None:
        if kwargs.get("tint_amount"):
            kwargs["tint_amount"] = _material_tint_amount("card", kwargs["tint_amount"])
        super().__init__(*args, **kwargs)
        self._glass_role = "card"
        o = replace(self.optics, **_MATERIAL_OPTICS[_MATERIAL]["card"])
        self.optics = o
        self.spec.optics = o

    def lens(self, ctx):
        st = self._shape_lens(super().lens(ctx))
        if self.tint is not None:
            st.frost_edge = st.frost_center
        return st


class SoftButton(_SoftGlassMixin, GlassButton):
    def __init__(self, *args, **kwargs) -> None:
        kwargs["tint_amount"] = _material_tint_amount("button", kwargs.get("tint_amount", 0.0), kwargs.get("tint"))
        kwargs.setdefault("optics", GlassOptics(**_MATERIAL_OPTICS[_MATERIAL]["button"]))
        super().__init__(*args, **kwargs)
        self._glass_role = "button"


def _soft_toggle_lens(st, ctx, u: float):
    """开关 / 勾选框共用：霜色取主题，按三档材质调整透镜光学。"""
    st.frost_center = int(QColor(ctx.tokens.frost_center).rgba())
    st.frost_edge = int(QColor(ctx.tokens.frost_edge).rgba())
    if _MATERIAL == "frosted":
        st.refract *= 0.2
        st.disp *= 0.2
        st.frost = max(st.frost, 0.6)
        st.shadow_opacity = max(st.shadow_opacity, 0.18)
        st.shadow_softness = _FROSTED_SHADOW_BLUR_PX / u
        st.shadow_offset = _FROSTED_SHADOW_OFFSET_PX / u
    elif _MATERIAL == "acrylic":
        st.refract = 0.0
        st.disp = 0.0
        st.caustic = 0.0
        st.top_refl = 0.0
        st.inner = 0.0
        st.rim *= 0.85
        st.shadow_opacity = 0.05
        st.shadow_softness = 22.0 / u
        st.shadow_offset = 4.0 / u
    return st


class SoftSwitch(GlassSwitch):
    """跟随主题与三档材质的开关：启用态为强调色轨道，滑块霜色取主题并按材质调整光学。"""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._glass_role = "button"

    def lens(self, ctx):
        return _soft_toggle_lens(super().lens(ctx), ctx, self.unit())


class SoftCheckbox(GlassCheckbox):
    """跟随主题与三档材质的勾选框：保留玻璃透镜，方块与白勾改由前景层自绘保持清晰。"""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._glass_role = "button"
        # 玻璃透镜会折射扭曲 18px 勾选框里的填充与勾线，改为不画背层，全部由前景层绘制在透镜之上
        self.paints_back = False
        self._front_press = 0.0

    def lens(self, ctx):
        return _soft_toggle_lens(super().lens(ctx), ctx, self.unit())

    def layer_bounds(self):
        back, _ = super().layer_bounds()
        box = self.box()
        canvas = QRectF(0, 0, self.canvas_rect().width(), self.canvas_rect().height())
        return back, box.adjusted(-4, -4, 4, 4).intersected(canvas)

    def step_extra(self, dt: float, reduced: bool) -> bool:
        moving = super().step_extra(dt, reduced)
        if moving or abs(self.press.x - self._front_press) > 1e-4:
            self._front_press = self.press.x
            self.front_version += 1
        return moving

    def pointer_move(self, point: QPointF, pressed: bool) -> None:
        was = self.hovered
        super().pointer_move(point, pressed)
        if self.hovered != was:
            self.front_version += 1

    def pointer_leave(self) -> None:
        was = self.hovered
        super().pointer_leave()
        if self.hovered != was:
            self.front_version += 1

    def paint_front(self, p: QPainter, box: QRectF, ctx) -> None:
        t = ctx.tokens
        prog = min(1.0, max(0.0, self.fill.x))
        press = min(1.0, max(0.0, self.press.x))
        # 前景层是独立纹理，小数坐标重采样会让 1–2px 细边发虚：按设备像素网格对齐绘制区域
        tr = p.transform()
        dpr = tr.m11() or 1.0
        side_dev = round(self.box_size * dpr * (1.0 - 0.10 * press))
        cxd = box.center().x() * dpr + tr.dx()
        cyd = box.center().y() * dpr + tr.dy()
        rect = QRectF(
            (round(cxd - side_dev / 2.0) - tr.dx()) / dpr,
            (round(cyd - side_dev / 2.0) - tr.dy()) / dpr,
            side_dev / dpr,
            side_dev / dpr,
        )
        r = rect.width() / 2.0 if self.circle else rect.width() * 0.30
        fill = QColor(self.color)
        hovered = self.hovered and self.enabled
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        # 未选中：柔和凹陷底 + 细边，悬停时细边转为强调色
        P.fill_round(p, rect, r, QColor(t.well))
        if prog < 0.999:
            dark = "dark" in ctx.theme
            edge = QColor(t.accent) if hovered else QColor(t.text_muted)
            edge.setAlpha(round((160 if hovered else (120 if dark else 96)) * (1.0 - prog)))
            P.stroke_round(p, rect, r, edge, 1.4)
        # 选中：强调色轻微渐变填充 + 白色圆头勾，随 fill 弹簧进度描出
        if prog > 0.001:
            p.save()
            p.setOpacity(prog)
            grad = QLinearGradient(rect.topLeft(), rect.bottomLeft())
            top = QColor(fill).lighter(118 if "dark" not in ctx.theme else 132)
            grad.setColorAt(0.0, top)
            grad.setColorAt(1.0, fill)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(grad)
            p.drawRoundedRect(rect, r, r)
            p.restore()
            self._paint_check(p, rect, prog, QColor("#ffffff"))
        p.restore()
        super().paint_front(p, box, ctx)

    @staticmethod
    def _paint_check(p: QPainter, rect: QRectF, prog: float, color: QColor) -> None:
        cp = min(1.0, max(0.0, (prog - 0.15) / 0.85))
        if cp <= 0.02:
            return
        cx, cy = rect.center().x(), rect.center().y()
        b = rect.width()
        pts = [QPointF(cx + px * b, cy + py * b) for px, py in ((-0.265, 0.03), (-0.08, 0.215), (0.285, -0.22))]
        l1 = math.hypot(pts[1].x() - pts[0].x(), pts[1].y() - pts[0].y())
        l2 = math.hypot(pts[2].x() - pts[1].x(), pts[2].y() - pts[1].y())
        want = (l1 + l2) * cp
        path = QPainterPath(pts[0])
        if want <= l1:
            k = want / l1 if l1 else 0.0
            path.lineTo(QPointF(pts[0].x() + (pts[1].x() - pts[0].x()) * k, pts[0].y() + (pts[1].y() - pts[0].y()) * k))
        else:
            path.lineTo(pts[1])
            k = min(1.0, (want - l1) / l2) if l2 else 1.0
            path.lineTo(QPointF(pts[1].x() + (pts[2].x() - pts[1].x()) * k, pts[1].y() + (pts[2].y() - pts[1].y()) * k))
        pen = QPen(color, max(b * 0.15, 1.6))
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)


class SoftBadge(_SoftGlassMixin, GlassBadge):
    def __init__(self, rect, label: str) -> None:
        super().__init__(rect, label)
        self._glass_role = "badge"
        # 徽章高度小，液态透镜的折射带覆盖整块玻璃：文字若画在背层会被折射重影，改画在前层保持清晰
        self.paints_back = False
        o = replace(self.optics, **_MATERIAL_OPTICS[_MATERIAL]["badge"])
        self.optics = o
        self.spec.optics = o

    def paint_front(self, p: QPainter, box: QRectF, ctx) -> None:
        P.text(p, self.label, box, 11.5, QColor(ctx.tokens.text), weight=QFont.Weight.DemiBold)
        super().paint_front(p, box, ctx)


class SoftInput(_SoftGlassMixin, GlassInput):
    def __init__(self, rect, *args, tint: QColor | None = None, tint_amount: float = 0.0, **kwargs) -> None:
        super().__init__(rect, *args, **kwargs)
        self._glass_role = "button"
        self.tint = tint
        self.tint_amount = _material_tint_amount("button", tint_amount, tint)
        o = replace(self.optics, **_MATERIAL_OPTICS[_MATERIAL]["button"])
        self.optics = o
        self.spec.optics = o
        self._reveal = False

    def _eye_rect(self) -> QRectF:
        # 眼睛固定在清空 × 左侧 10px，清空按钮位置保持库默认
        c = super()._clear_rect()
        return QRectF(c.left() - 10.0 - c.width(), c.y(), c.width(), c.height())

    def pointer_press(self, point: QPointF, button_id: int = 0) -> bool:
        if self.password and self.text and self.contains(point) and self._eye_rect().contains(point):
            self._reveal = not self._reveal
            self.front_version += 1
            self.wake()
            return True
        return super().pointer_press(point, button_id)

    def paint_front(self, p: QPainter, box: QRectF, ctx) -> None:
        hidden = self.password
        if hidden and self._reveal:
            # 临时切到明文绘制；显示/隐藏只影响这一次 paint，不改变 password 语义
            self.password = False
            try:
                super().paint_front(p, box, ctx)
            finally:
                self.password = True
        else:
            super().paint_front(p, box, ctx)
        if hidden and self.text:
            self._paint_eye(p, ctx)
        elif not self.text:
            # 清空后下次输入恢复掩码
            self._reveal = False

    def _paint_eye(self, p: QPainter, ctx) -> None:
        t = ctx.tokens
        r = self._eye_rect()
        cv = self.canvas_rect()
        local = QRectF(r.x() - cv.x(), r.y() - cv.y(), r.width(), r.height())
        cx, cy = local.center().x(), local.center().y()
        color = QColor(t.accent) if self._reveal else QColor(t.text_muted)
        w = local.width() * 0.46
        h = local.height() * 0.30
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        pen = QPen(color, 1.3)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        if self._reveal:
            p.drawEllipse(QPointF(cx, cy), w, h)
            pr = local.width() * 0.14
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(color)
            p.drawEllipse(QPointF(cx, cy), pr, pr)
        else:
            # 闭眼：下垂弧线 + 三根睫毛
            path = QPainterPath(QPointF(cx - w, cy - h * 0.25))
            path.quadTo(cx, cy + h * 1.75, cx + w, cy - h * 0.25)
            p.drawPath(path)
            for u in (-1.0, 0.0, 1.0):
                lx = cx + w * 0.5 * u
                ly = cy + h * (0.75 - 0.25 * u * u)
                p.drawLine(QPointF(lx, ly), QPointF(lx + w * 0.14 * u, ly + h * 0.6))
        p.restore()
