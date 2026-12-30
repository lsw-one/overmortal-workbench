"""Daily Qt Tier-3 原型：与官方画廊同款的 GlassScene 着色器画布。

用法：python proto2.py [--mode dark|light] [--shot out.png]

目录结构：
  proto2.py            入口：Proto 核心（窗口、导航、主题切换、控件汇总）与 main()
  ui/                  共享层：字体/绘制辅助、布局常量、主题材质、GlassScene 补丁、窗口
  modules/welfare/     福利模块：今日福利 / 完成记录 / 自动化 / 密令中心
  modules/settings/    设置模块：用户配置 / 外观
  modules/outer_road/  域外古路：占位模块（尚未接入）
"""
from __future__ import annotations

import os
import sys
import time
from datetime import date
from pathlib import Path

os.environ.setdefault("LIQUID_GLASS_QT_API", "pyside6")

from PySide6.QtCore import QElapsedTimer, QEvent, QRect, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QCursor, QFont, QIcon, QImage, QImageReader, QPainter, QSurfaceFormat
from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QMessageBox, QWidget

from liquid_glass import (
    GLASS_TOKENS,
    GlassBadge,
    GlassCard,
    GlassScene,
    painter as P,
    request_glass_surface_format,
)

# 导入 ui 包即安装字体加粗补丁、半透明玻璃着色器与运行时补丁
from ui import glass as _glass
from ui.desk import DeskCapture, covering_rects
from ui.desk_dxgi import DxgiCapture
from ui import theme as T
from ui.draw import LEFT_ALIGN, _pill_w, _text_w
from ui.layout import (
    CONTENT_COMPACT_W,
    LAYOUT_MARGIN,
    RAIL_GAP,
    RAIL_W,
    SIDEBAR_GAP,
    column_widths,
    min_window_width,
)
from ui.theme import (
    ACCENT,
    ACCENT_DEEP,
    CARD_TINT,
    GLASS_SLIDERS,
    GLASS_THEME,
    MATERIALS,
    PAGE_SURFACE,
    SoftBadge,
    SoftButton,
    SoftCard,
)
from ui.window import (
    GlassWindow,
    _HitTestFilter,
    allow_capture,
    clear_window_acrylic,
    exclude_from_capture,
)
from modules.config_store import (
    BACKDROP_IMAGE_REL,
    backdrop_abs_path,
    clear_custom_backdrop,
    load_allow_capture,
    load_backdrop,
    load_backdrop_image,
    load_backdrop_restore,
    load_backdrop_veil,
    load_glass_params,
    load_material,
    load_onboarding_done,
    load_theme,
    save_allow_capture,
    save_backdrop,
    save_backdrop_veil,
    save_custom_backdrop,
    save_glass_params,
    save_material,
    save_theme,
)
from modules.outer_road import MODULE_ENABLED as OUTER_ROAD_ENABLED, MODULE_NAME as OUTER_ROAD_NAME
from modules.outer_road.pages import OuterRoadMixin
from modules.settings.backdrop_crop import BackdropCropDialog
from modules.settings.data import PROFILE_FIELDS
from modules.settings.pages import SettingsMixin
from modules.settings.simulators import acquire_device as acquire_simulator_info, launch_device as launch_simulator
from modules.settings.storage import load_profile, load_simulator, save_profile, save_simulator
from modules.tour import TourMixin
from modules.welfare.pages import WelfareMixin
from modules.welfare.storage import logical_today

# 窗口初始尺寸与最小高度：初始高度刚好容纳今日福利的标题卡 + 两张平台卡
INITIAL_W, INITIAL_H = 1440, 720
MIN_WINDOW_H = 200.0
ICON_PATH = Path(__file__).resolve().parent / "assets" / "icon.ico"
APP_VERSION = "1.8"


class Proto(WelfareMixin, SettingsMixin, OuterRoadMixin, TourMixin, QApplication):
    """整个页面 = 一张 QPainter 壁纸 + 若干个 GlassControl 透镜控件。"""

    def __init__(self, argv: list[str], *, mode: str = "dark") -> None:
        super().__init__(argv)
        if ICON_PATH.is_file():
            icon = QIcon(str(ICON_PATH))
            self.setWindowIcon(icon)
        self.mode = mode if mode in ("light", "dark") else "dark"
        self.material = load_material()
        self.glass_params = {key: 50.0 for key, _label in GLASS_SLIDERS}
        self.glass_params.update(load_glass_params())
        self.glass_params["backdrop_veil"] = load_backdrop_veil()
        T.set_theme_mode(self.mode)
        T.set_material(self.material)
        T.reset_glass_params()
        for key, _label in GLASS_SLIDERS:
            T.set_glass_param(key, self.glass_params[key])
        # 自选背景图：存在时强制背景透明度 0，并停用桌面捕获（玻璃只折射软件背景）
        self.backdrop_image: QImage | None = None
        self.backdrop_image_rel: str | None = None
        self._backdrop_restore = load_backdrop_restore()
        # 允许窗口被截图/录屏：窗口取消截屏隐身，玻璃背景冻结为最后一帧干净桌面
        self.capture_allowed = load_allow_capture()
        self._desk_frozen = False
        self._desk_seq = 0
        self._freeze_seq0 = 0
        self._freeze_deadline = 0.0
        rel = load_backdrop_image()
        if rel is not None:
            img = QImage(str(backdrop_abs_path(rel)))
            if not img.isNull():
                self.backdrop_image = img
                self.backdrop_image_rel = rel
        if self.backdrop_image is not None:
            self.glass_params["backdrop"] = 0.0
            T.set_glass_param("backdrop", 0.0)
            _glass.set_desk_enabled(False)
        else:
            self.glass_params["backdrop"] = load_backdrop()
            T.set_glass_param("backdrop", self.glass_params["backdrop"])
        self.scene: GlassScene | None = None
        self._cards: list[GlassCard] = []
        self._syncers: list = []
        self._badge: GlassBadge | None = None
        self.current_module = "welfare"
        self.current_page = "dashboard"
        self.settings_page = "profile"
        self.profile = load_profile()
        self.simulator = load_simulator()
        self.simulator_status = ""
        self._init_tour()
        self._load_welfare()
        self._load_outer_road()
        self.history_filter = "全部"
        self._history_scroll = 0.0
        self._history_scroll_max = 0.0
        self._history_list_rect = None
        self._history_bar_track = None
        self._history_bar_thumb = None
        self._history_bar_drag = None
        self._extras = None
        self._nav_dissolve: dict | None = None
        self._layout_size: tuple[float, float] = (float(INITIAL_W), float(INITIAL_H))
        self._layout_timer = QTimer(self)
        self._layout_timer.setSingleShot(True)
        self._layout_timer.setInterval(16)
        self._layout_timer.timeout.connect(self._relayout)
        # 跨天自动刷新（业务日 0:00 起算：每日任务 0:00 更新、每周任务周一 0:00 更新；标题日期按自然日零点刷新）
        self._today = logical_today()
        self._real_today = date.today()
        self._day_timer = QTimer(self)
        self._day_timer.setInterval(30000)
        self._day_timer.timeout.connect(self._check_day_rollover)
        self._day_timer.start()
        self._backdrop_save_timer = QTimer(self)
        self._backdrop_save_timer.setSingleShot(True)
        self._backdrop_save_timer.setInterval(300)
        self._backdrop_save_timer.timeout.connect(self._save_backdrop)
        self.aboutToQuit.connect(self._flush_backdrop)
        # 真实桌面折射素材：DXGI Desktop Duplication（GPU 帧，随屏幕刷新事件驱动）经 WGL interop
        # 直接给 GL 采样；不可用时回退后台 BitBlt 截屏（ui.desk.DeskCapture）
        self._dxgi = DxgiCapture()
        self._dxgi.frame_ready.connect(self._on_desk_frame)
        self._dxgi.failed.connect(self._on_dxgi_failed)
        _glass.set_desk_draw_lock(self._dxgi.draw_lock)
        self._dxgi_fallback = False
        self._occl_time = 0.0
        self._desk_geom_sig: object = "unset"
        self._desk = DeskCapture()
        self._desk_timer = QTimer(self)
        self._desk_timer.setInterval(80)
        self._desk_timer.timeout.connect(self._poll_desk)
        self._capture_freeze_timer = QTimer(self)
        self._capture_freeze_timer.setSingleShot(True)
        self._capture_freeze_timer.timeout.connect(self._try_freeze_for_capture)
        self.aboutToQuit.connect(self._stop_desk)

        paint, controls = self._compose()
        self.scene = GlassScene(paint, controls, theme=self.glass, surface=PAGE_SURFACE)
        self.scene.setFormat(QSurfaceFormat.defaultFormat())
        self.scene.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.window = GlassWindow(
            title="Aether",
            theme=self.mode,
            backdrop="none",  # DWM 系统 backdrop 对 Qt 自绘客户区无效，窗口亚克力由 apply_acrylic 提供
            overlay_title_bar=True,
            title_bar_style="invisible",
            show_title=False,
        )
        self.window.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.window.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.window.setAutoFillBackground(False)
        self.window.setStyleSheet("QMainWindow { background: transparent; }")
        self.window.setCentralWidget(self.scene)
        self.window.setMinimumSize(*self._min_window_size())
        self.window.resize(INITIAL_W, INITIAL_H)
        # 标题栏盖在场景之上：打开鼠标跟踪，让 eventFilter 能收到覆盖层上的移动并转发给场景
        # （否则光标移到标题栏/覆盖其上的玻璃时悬停追光会熄灭）
        bar = getattr(self.window, "title_bar", None)
        if bar is not None:
            bar.setMouseTracking(True)
            for child in bar.findChildren(QWidget):
                child.setMouseTracking(True)
        # 应用级事件过滤器：覆盖标题栏按钮等所有子控件，避免光标状态残留在父子控件间继承
        self.installEventFilter(self)
        self._resize_start: tuple | None = None
        self._hwnd = 0
        self._hit_filter = _HitTestFilter(self)
        self.installNativeEventFilter(self._hit_filter)

    def apply_acrylic(self) -> None:
        # 不再叠加系统亚克力模糊：窗口按逐像素 alpha 直接透出后方，透明=像玻璃窗一样清晰可见
        self._hwnd = int(self.window.winId())
        clear_window_acrylic(self._hwnd)
        if self.backdrop_image is not None:
            # 自选背景图不抓桌面，窗口无需对截屏隐身：直接允许被截图
            allow_capture(self._hwnd)
            _glass.set_desk_enabled(False)
            self._sync_desk_rect()
            return
        # 窗口对截屏 API 隐身（WDA_EXCLUDEFROMCAPTURE）：截取桌面做透镜折射素材时不会截到本窗口；
        # 开启「允许被截图」时先隐身抓干净帧，再冻结为折射素材并放开隐身
        if exclude_from_capture(self._hwnd):
            self._start_desk_capture()
            if self.capture_allowed:
                self._schedule_capture_freeze()

    def _schedule_capture_freeze(self) -> None:
        """隐身状态下先让桌面抓取刷新出干净帧，稍后再冻结快照并取消隐身。"""
        self._freeze_seq0 = self._desk_seq
        self._freeze_deadline = time.monotonic() + 2.0
        self._capture_freeze_timer.start(500)

    def _try_freeze_for_capture(self) -> None:
        if self._hwnd == 0 or self.backdrop_image is not None or not self.capture_allowed:
            return
        if self._desk_seq <= self._freeze_seq0 and time.monotonic() < self._freeze_deadline:
            self._capture_freeze_timer.start(150)
            return
        self._desk_frozen = True
        self._dxgi.set_paused(True)
        if self._dxgi_fallback:
            self._desk.set_active(False)
        allow_capture(self._hwnd)
        if self.scene is not None:
            self.scene.update()

    def set_capture_allowed(self, allow: bool) -> None:
        """外观页「允许被截图」开关：开启后窗口可被截图/录屏工具捕获，
        玻璃背景冻结为最后一帧干净桌面；关闭恢复实时折射与截屏隐身。"""
        allow = bool(allow)
        if allow == self.capture_allowed:
            return
        self.capture_allowed = allow
        save_allow_capture(allow)
        self._rebuild()
        if self._hwnd == 0 or self.backdrop_image is not None:
            return
        self._capture_freeze_timer.stop()
        self._desk_frozen = False
        # 先隐身再恢复/继续桌面抓取：保证接下来拷入的是不含本窗口的干净帧
        exclude_from_capture(self._hwnd)
        self._dxgi.set_paused(False)
        if self._dxgi_fallback:
            self._desk.set_active(True)
        self._sync_desk_rect()
        if allow:
            self._schedule_capture_freeze()
        elif self.scene is not None:
            self.scene.update()

    def _start_desk_capture(self) -> None:
        if self._hwnd == 0 or self.backdrop_image is not None:
            return
        _glass.set_desk_enabled(True)
        self._desk_geom_sig = "unset"
        self._sync_desk_rect()
        if self._dxgi_fallback:
            self._desk.start()
        else:
            self._dxgi.set_paused(False)
            self._dxgi.start()
        if not self._desk_timer.isActive():
            self._desk_timer.start()

    def _stop_desk_capture(self) -> None:
        if self._desk_timer.isActive():
            self._desk_timer.stop()
        self._dxgi.stop()
        self._desk.stop()
        _glass.set_desk_enabled(False)
        _glass.set_desk_geometry(0, 0, 0, 0)
        _glass.set_desk_occlusion(())
        if self._dxgi_fallback:
            self._desk.set_active(False)
        self._desk_geom_sig = "unset"

    def _stop_desk(self) -> None:
        self._dxgi.stop()
        self._desk.stop()

    # ---------- 真实桌面折射素材（DXGI 主路径 / BitBlt 回退，ui.glass 采样为 GL 纹理） ----------
    def _desk_rect(self) -> tuple[int, int, int, int] | None:
        win, scene = self.window, self.scene
        if win is None or scene is None or not win.isVisible() or win.isMinimized():
            return None
        g = win.frameGeometry()
        if g.width() < 8 or g.height() < 8:
            return None
        screen = win.screen()
        dpr = float(screen.devicePixelRatio() or 1.0) if screen is not None else 1.0
        return (
            round(g.x() * dpr), round(g.y() * dpr),
            max(2, round(g.width() * dpr)), max(2, round(g.height() * dpr)),
        )

    def _sync_desk_rect(self) -> None:
        if self.backdrop_image is not None:
            if self._dxgi_fallback:
                self._desk.set_active(False)
            _glass.set_desk_geometry(0, 0, 0, 0)
            _glass.set_desk_occlusion(())
            return
        rect = self._desk_rect()
        if rect is None:
            if self._dxgi_fallback:
                self._desk.set_active(False)
            _glass.set_desk_geometry(0, 0, 0, 0)
            _glass.set_desk_occlusion(())
            sig = None
            if sig != self._desk_geom_sig:
                self._desk_geom_sig = sig
                if self.scene is not None:
                    self.scene.update()
            return
        x, y, w, h = rect
        self._dxgi.set_window_rect(x, y, w, h)
        _glass.set_desk_geometry(x, y, w, h)
        # 叠在本窗口之上的可见窗口：着色器里这些区域不采样桌面，改回页面自绘底色
        occl = covering_rects(self._hwnd, x, y, w, h) if self._hwnd else ()
        _glass.set_desk_occlusion(occl)
        if self._dxgi_fallback:
            self._desk.set_rect(x, y, w, h)
            self._desk.set_active(not self._desk_frozen)
        # 本窗口对截屏隐身：拖动/缩放时桌面捕获画面不变，DXGI 不会出新帧；几何或遮挡变了
        # 必须主动重绘，否则窗口搬着旧画面走（玻璃停留在上一位置的图像）
        sig = (x, y, w, h, tuple(occl))
        if sig != self._desk_geom_sig:
            self._desk_geom_sig = sig
            if self.scene is not None:
                self.scene.update()

    def _on_desk_frame(self) -> None:
        if self.backdrop_image is not None or self._dxgi_fallback or self.scene is None:
            return
        if _glass.desk_d3d_failed():
            self._on_dxgi_failed()
            return
        win = self.window
        if win is None or not win.isVisible() or win.isMinimized():
            return
        device, tex, w, h, mon, _seq = self._dxgi.snapshot()
        if not device or not tex or w < 2 or h < 2:
            return
        self._desk_seq = _seq
        _glass.set_desk_d3d(device, tex, mon[0], mon[1], w, h, _seq)
        now = time.monotonic()
        if now - self._occl_time >= 0.08:
            self._occl_time = now
            self._sync_desk_rect()
        self.scene.update()

    def _on_dxgi_failed(self) -> None:
        if self.backdrop_image is not None or self._dxgi_fallback:
            return
        self._dxgi_fallback = True
        self._dxgi.stop()
        _glass.clear_desk_d3d()
        if self._hwnd:
            self._desk.start()
            if self.capture_allowed and self._desk_frozen:
                # 冻结快照期间 DXGI 失效：临时恢复隐身抓一帧干净桌面，再重新冻结
                self._capture_freeze_timer.stop()
                self._desk_frozen = False
                exclude_from_capture(self._hwnd)
                self._sync_desk_rect()
                self._schedule_capture_freeze()
            else:
                self._sync_desk_rect()
            if self.scene is not None:
                self.scene.wake()

    def _poll_desk(self) -> None:
        if self.backdrop_image is not None:
            return
        if not self._dxgi_fallback and _glass.desk_d3d_failed():
            self._on_dxgi_failed()
        self._sync_desk_rect()
        if not self._dxgi_fallback:
            return
        frame = self._desk.take_frame()
        if frame is None or self.scene is None:
            return
        data, w, h, _seq = frame
        self._desk_seq = _seq
        if self._desk_frozen:
            return
        _glass.set_desk_frame(data, w, h)
        self.scene.wake()

    def _min_window_size(self) -> tuple[int, int]:
        return int(min_window_width() + 0.5), int(MIN_WINDOW_H)

    # ---------- 背景：系统亚克力 ----------
    def _refresh_backdrop(self, force: bool = False) -> None:
        """半透明方案不再截屏/演算折射素材；保留空方法供旧调试脚本调用。"""

    def pause_backdrop(self, duration_ms: int = 400) -> None:
        """同上：无后台截屏可暂停，保留空方法供旧调试脚本调用。"""

    def _relayout(self) -> None:
        if self.scene is None:
            return
        w, h = self.scene.width(), self.scene.height()
        if w < 16 or h < 16:
            return
        size = (float(w), float(h))
        if size == self._layout_size:
            return
        self._layout_size = size
        paint, controls = self._compose()
        self.scene.set_content(paint, controls)
        self.scene.wake()
        self._refresh_tour()

    # ---------- 导航：一级模块栏 / 二级侧栏 / 三级页内菜单 ----------
    def _stop_nav_dissolve(self) -> None:
        state = self._nav_dissolve
        if state is None:
            return
        self._nav_dissolve = None
        state["timer"].stop()
        state["timer"].deleteLater()

    def _start_dissolve(self, swap, duration_ms: int = 240) -> bool:
        """切换瞬间 GPU 拷贝当前帧为旧帧，进入即时反馈帧；下一帧正常渲染新页后
        每帧只画双帧混合 quad。"""
        scene = getattr(self, "scene", None)
        if scene is None or not scene.isVisible():
            swap()
            return False
        self._stop_nav_dissolve()
        if not _glass.capture_nav_old(scene):
            swap()
            scene.update()
            return False
        swap()
        state: dict = {"duration": max(1.0, float(duration_ms)), "started": False, "timer": None,
                       "prep_req": False, "clock": QElapsedTimer()}
        timer = QTimer(self)
        timer.setTimerType(Qt.TimerType.PreciseTimer)
        timer.setInterval(8)
        state["timer"] = timer

        def tick() -> None:
            if self._nav_dissolve is not state:
                timer.stop()
                return
            mode = _glass.nav_mode()
            if not state["started"]:
                if mode == "blend":
                    state["started"] = True
                    state["clock"].start()
                elif mode == "idle":
                    # prepare 帧降级为直接切换：结束过渡状态即可
                    self._stop_nav_dissolve()
                    return
                elif mode == "prepare" and not state["prep_req"]:
                    # 反馈帧（压暗旧帧）已上屏，触发新页渲染帧
                    state["prep_req"] = True
                    scene.update()
                return
            t = min(1.0, state["clock"].elapsed() / state["duration"])
            u = 1.0 - t
            ease = 1.0 - u * u  # easeOutQuad：起步快，点击后立刻看到明显变化
            _glass.set_nav_progress(1.0 - ease)
            scene.update()
            if t >= 1.0:
                self._stop_nav_dissolve()
                _glass.clear_nav_frames()
                scene.update()

        timer.timeout.connect(tick)
        self._nav_dissolve = state
        _glass.set_nav_progress(1.0)
        timer.start()
        scene.update()
        return True

    def _start_nav_transition(self, swap) -> None:
        """菜单切换过渡；引导进行中直接切换，避免引导卡指向旧页面目标。"""
        if self._tour_active():
            swap()
            return
        self._start_dissolve(swap, 240)

    def show_module(self, name: str) -> None:
        if name == self.current_module:
            return
        self.current_module = name
        self._start_nav_transition(self._rebuild)

    def show_page(self, page: str) -> None:
        if self.current_module == "welfare" and self.current_page == page:
            return
        self._history_bar_drag = None
        if self._history_anim_timer.isActive():
            self._history_anim_timer.stop()
            self._history_scroll_target = self._history_scroll
        self.current_module = "welfare"
        self.current_page = page
        self._start_nav_transition(self._rebuild)

    def show_settings_page(self, page: str) -> None:
        if self.current_module == "settings" and self.settings_page == page:
            return
        self.current_module = "settings"
        self.settings_page = page
        self._start_nav_transition(self._rebuild)

    def set_profile_field(self, key: str, value: str) -> None:
        self.profile[key] = value
        save_profile(self.profile)

    def acquire_simulator_device(self) -> None:
        """获取当前手动打开的模拟器设备信息并保存；失败时保留已保存的信息不变。"""
        device, message = acquire_simulator_info(self.simulator, self.simulator.get("adb_port", ""))
        if device is not None:
            self.simulator = device
            save_simulator(device)
            self.simulator_status = ""  # 「已保存」行已展示设备信息，不再重复提示
        else:
            self.simulator_status = message
        self._rebuild()

    def launch_simulator_device(self) -> None:
        _ok, message = launch_simulator(self.simulator)
        self.simulator_status = message
        self._rebuild()

    def set_history_filter(self, value: str) -> None:
        if self.history_filter == value:
            return
        self.history_filter = value
        self._history_scroll = 0.0
        self._history_scroll_target = 0.0
        self._history_anim_timer.stop()
        self._history_bar_drag = None
        self._rebuild()

    def set_theme_mode(self, mode: str) -> None:
        target = "light" if mode == "light" else "dark"
        if target == self.mode:
            return
        self.toggle_theme()

    def set_material(self, material: str) -> None:
        if material == self.material or material not in dict(MATERIALS):
            return
        self.material = material
        save_material(material)
        T.set_material(material)
        self._rebuild()

    def set_glass_param(self, key: str, value: float) -> None:
        """设置页外观滑块：0..100。不重建控件（否则拖拽会断），只改全局倍率/窗口亚克力
        并让下一帧全量重绘。"""
        if key == "backdrop" and self.backdrop_image is not None:
            return
        v = float(value)
        self.glass_params[key] = v
        if key == "backdrop_veil":
            save_backdrop_veil(v)
        else:
            T.set_glass_param(key, v)
            if key == "backdrop":
                self._backdrop_save_timer.start()
            else:
                save_glass_params(self.glass_params)
        if self.scene is None:
            return
        if key in ("backdrop", "backdrop_veil"):
            # 页面覆盖层在 paint 回调里绘制：标脏 Page 让运行时重新光栅化（不重建控件，拖拽不断）
            page = getattr(self.scene, "_page", None)
            if page is not None:
                page.image = None
                page.version += 1
        runtime = getattr(self.scene, "_runtime", None)
        if runtime is not None:
            runtime.invalidate()
        self.scene.wake()

    def _save_backdrop(self) -> None:
        if self.backdrop_image is not None:
            return
        save_backdrop(self.glass_params.get("backdrop", 0.0))

    def _flush_backdrop(self) -> None:
        if self._backdrop_save_timer.isActive():
            self._backdrop_save_timer.stop()
            self._save_backdrop()

    # ---------- 自选背景图 ----------
    def _invalidate_scene(self) -> None:
        if self.scene is None:
            return
        runtime = getattr(self.scene, "_runtime", None)
        if runtime is not None:
            runtime.invalidate()
        self.scene.wake()

    def _paint_custom_backdrop(self, p: QPainter, w: float, h: float) -> None:
        img = self.backdrop_image
        if img is None or img.isNull() or w < 2 or h < 2:
            return
        iw, ih = img.width(), img.height()
        if iw < 1 or ih < 1:
            return
        scale = max(w / iw, h / ih)
        sw, sh = w / scale, h / scale
        sx, sy = (iw - sw) * 0.5, (ih - sh) * 0.5
        p.drawImage(QRectF(0.0, 0.0, w, h), img, QRectF(sx, sy, sw, sh))
        # 主题色纱：浅色蒙白、深色蒙深蓝黑，压平背景局部明暗让文字始终清晰（强度可在外观页调）
        strength = self.glass_params.get("backdrop_veil", 50.0) / 100.0
        if strength > 0.0:
            p.fillRect(QRectF(0.0, 0.0, w, h), T.backdrop_tint(self.mode, strength))

    def _store_backdrop_image(self, image: QImage) -> QImage | None:
        path = backdrop_abs_path(BACKDROP_IMAGE_REL)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            flat = QImage(image.size(), QImage.Format.Format_RGB32)
            flat.fill(QColor("#ffffff") if self.mode == "light" else QColor("#0f1b2e"))
            p = QPainter(flat)
            p.drawImage(0, 0, image)
            p.end()
            if not flat.save(str(path), "JPG", 92):
                return None
            return flat
        except OSError:
            return None

    def _apply_custom_backdrop(self, image: QImage, rel: str) -> None:
        prev = self._backdrop_restore if self.backdrop_image is not None else self.glass_params.get("backdrop", 0.0)
        self._backdrop_restore = max(0.0, min(100.0, float(prev)))
        if self._backdrop_save_timer.isActive():
            self._backdrop_save_timer.stop()
        self.backdrop_image = image
        self.backdrop_image_rel = rel
        self.glass_params["backdrop"] = 0.0
        T.set_glass_param("backdrop", 0.0)
        save_custom_backdrop(rel, self._backdrop_restore)
        self._capture_freeze_timer.stop()
        self._desk_frozen = False
        self._stop_desk_capture()
        if self._hwnd:
            allow_capture(self._hwnd)  # 自选背景图不抓桌面：窗口可被截图
        self._rebuild()
        self._invalidate_scene()

    def _clear_custom_backdrop(self) -> None:
        if self.backdrop_image is None:
            return
        restore = max(0.0, min(100.0, float(self._backdrop_restore)))
        old_rel = self.backdrop_image_rel
        self.backdrop_image = None
        self.backdrop_image_rel = None
        self.glass_params["backdrop"] = restore
        T.set_glass_param("backdrop", restore)
        clear_custom_backdrop(restore)
        if old_rel:
            try:
                backdrop_abs_path(old_rel).unlink(missing_ok=True)
            except OSError:
                pass
        _glass.set_desk_enabled(True)
        if self._hwnd:
            self._desk_frozen = False
            exclude_from_capture(self._hwnd)
            self._start_desk_capture()
            if self.capture_allowed:
                self._schedule_capture_freeze()

    def choose_backdrop_image(self) -> None:
        if self.window is None:
            return
        start = str(Path.home() / "Pictures")
        path, _ = QFileDialog.getOpenFileName(
            self.window, "选择背景图", start, "图片文件 (*.jpg *.jpeg *.png *.bmp *.webp)")
        if not path:
            return
        reader = QImageReader(path)
        reader.setAutoTransform(True)
        image = reader.read()
        if image.isNull():
            QMessageBox.warning(self.window, "无法读取图片", "所选文件不是有效的图片。")
            return
        aspect = INITIAL_W / INITIAL_H
        if self.scene is not None and self.scene.width() > 0 and self.scene.height() > 0:
            aspect = self.scene.width() / self.scene.height()
        dialog = BackdropCropDialog(image, aspect, parent=self.window, theme=self.mode)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        cropped = dialog.result_image()
        if cropped.isNull():
            return
        flat = self._store_backdrop_image(cropped)
        if flat is None:
            QMessageBox.warning(self.window, "保存失败", "无法保存背景图，请检查程序目录的写入权限。")
            return
        self._apply_custom_backdrop(flat, BACKDROP_IMAGE_REL)

    def reset_backdrop_image(self) -> None:
        if self.backdrop_image is None:
            return
        self._clear_custom_backdrop()
        self._rebuild()
        self._invalidate_scene()

    def _rebuild(self) -> None:
        if self.scene is None:
            return
        paint, controls = self._compose()
        self.scene.set_content(paint, controls)
        self.scene.wake()
        self._refresh_tour()

    def eventFilter(self, watched, event) -> bool:
        if watched is getattr(self, "_tour_overlay", None):
            return False
        window = getattr(self, "window", None)
        if window is None or event is None:
            return super().eventFilter(watched, event)
        etype = event.type()
        if watched is window:
            if etype == QEvent.Type.Resize:
                self._sync_desk_rect()

                def resize_done() -> None:
                    self._layout_timer.start()

                QTimer.singleShot(0, resize_done)
            elif etype == QEvent.Type.Move:
                self._sync_desk_rect()
        elif self.scene is not None and watched is self.scene and etype == QEvent.Type.Resize:
            def scene_resized() -> None:
                self._layout_timer.start()

            QTimer.singleShot(0, scene_resized)
        if watched is self.scene and etype == QEvent.Type.Wheel:
            delta = event.angleDelta().y()
            if delta and self._scene_wheel(event.position(), delta):
                event.accept()
                return True
        if watched is self.scene and etype in (
            QEvent.Type.MouseButtonPress, QEvent.Type.MouseMove, QEvent.Type.MouseButtonRelease,
        ):
            # 页面自绘的交互区域（如策略页板块拖动排序）优先于场景控件命中
            is_left = etype == QEvent.Type.MouseMove or event.button() == Qt.MouseButton.LeftButton
            if is_left and self._scene_scrollbar_pointer(etype, event.position()):
                return True
            handler = getattr(self, "_outer_scene_pointer", None)
            if is_left and handler is not None and handler(etype, event.position()):
                return True
        if isinstance(watched, QWidget) and watched.window() is window:
            if etype == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
                if not window.isMaximized():
                    edges = window._resize_edges(watched.mapTo(window, event.position().toPoint()))
                    if edges:
                        handle = window.windowHandle()
                        started = False
                        if handle is not None:
                            try:
                                started = bool(handle.startSystemResize(edges))
                            except (RuntimeError, AttributeError, TypeError):
                                started = False
                        if not started:
                            self._resize_start = (event.globalPosition().toPoint(), window.geometry(), edges)
                        return True
            elif etype == QEvent.Type.MouseMove:
                if self._resize_start is not None:
                    start, geom0, edges = self._resize_start
                    delta = event.globalPosition().toPoint() - start
                    geom = QRect(geom0)
                    if edges & Qt.Edge.RightEdge:
                        geom.setRight(geom0.right() + delta.x())
                    if edges & Qt.Edge.BottomEdge:
                        geom.setBottom(geom0.bottom() + delta.y())
                    if edges & Qt.Edge.LeftEdge:
                        geom.setLeft(geom0.left() + delta.x())
                    if edges & Qt.Edge.TopEdge:
                        geom.setTop(geom0.top() + delta.y())
                    if geom.width() >= window.minimumWidth() and geom.height() >= window.minimumHeight():
                        window.setGeometry(geom)
                    return True
                if not (event.buttons() & Qt.MouseButton.LeftButton):
                    pos = watched.mapTo(window, event.position().toPoint())
                    watched.setCursor(window._cursor_for_edges(window._resize_edges(pos)))
            elif etype == QEvent.Type.HoverMove:
                pos = watched.mapTo(window, event.position().toPoint())
                watched.setCursor(window._cursor_for_edges(window._resize_edges(pos)))
            elif etype == QEvent.Type.MouseButtonRelease:
                self._resize_start = None
            # 覆盖层（标题栏及其子控件）上的移动转发给场景：拖动窗口时鼠标停在标题栏，
            # 场景收不到移动，转发后其下方玻璃的悬停/追光保持不灭
            if etype in (QEvent.Type.MouseMove, QEvent.Type.HoverMove) and watched is not self.scene:
                in_window = watched.mapTo(window, event.position().toPoint())
                _glass.feed_pointer_from_overlay(self.scene, self.scene.mapFrom(window, in_window))
            elif etype == QEvent.Type.Leave and watched is not self.scene:
                if not window.frameGeometry().contains(QCursor.pos()):
                    _glass.clear_scene_pointer(self.scene)
        return super().eventFilter(watched, event)

    def _scene_wheel(self, pos, delta: int) -> bool:
        """场景滚轮分流：完成记录列表与域外古路操作日志支持上下滚动。"""
        if self.current_module == "welfare" and self.current_page == "history":
            return self._history_scroll_by(pos, delta)
        if self.current_module == "outer_road" and self.outer_page == "run":
            return self._outer_log_scroll_by(pos, delta)
        return False

    def _scene_scrollbar_pointer(self, etype, pos) -> bool:
        """场景鼠标分流：完成记录与域外古路日志右侧滚动条的拖动/点击跳转。"""
        if self.current_module == "welfare" and self.current_page == "history":
            return self._history_scrollbar_pointer(etype, pos)
        if self.current_module == "outer_road" and self.outer_page == "run":
            return self._outer_log_scrollbar_pointer(etype, pos)
        return False

    # ---------- 主题 ----------
    @property
    def glass(self) -> str:
        return GLASS_THEME[self.mode]

    def _colors(self) -> dict[str, QColor]:
        tok = GLASS_TOKENS[self.glass]
        light = self.mode == "light"
        accent = QColor(tok.accent)
        gold = QColor("#B45309") if light else QColor("#FBBF24")
        danger = QColor("#DC2626") if light else QColor("#F87171")
        return {
            "text": QColor(tok.text),
            "muted": QColor(tok.text_muted),
            "accent": accent,
            "track": QColor(tok.track),
            "divider": QColor(255, 255, 255, 26) if not light else QColor(20, 38, 63, 24),
            "alt": QColor(255, 255, 255, 90) if light else QColor(255, 255, 255, 20),
            "soft": QColor(accent.red(), accent.green(), accent.blue(), 30 if light else 42),
            "gold": gold,
            "gold_soft": QColor(gold.red(), gold.green(), gold.blue(), 30 if light else 26),
            "danger": danger,
            "danger_soft": QColor(danger.red(), danger.green(), danger.blue(), 28 if light else 26),
        }

    def toggle_theme(self) -> None:
        if self._nav_dissolve is not None:
            return
        target = "light" if self.mode == "dark" else "dark"

        def swap() -> None:
            self.mode = target
            T.set_theme_mode(target)
            save_theme(target)
            self.window.set_theme(self.mode)
            paint, controls = self._compose()
            self.scene.set_theme(self.glass, surface=PAGE_SURFACE)
            self.scene.set_content(paint, controls)
            self.apply_acrylic()
            self.scene.wake()
            self._refresh_tour()

        self._start_dissolve(swap, 380)

    def _check_day_rollover(self) -> None:
        real = date.today()
        logical = logical_today()
        if logical == self._today and real == self._real_today:
            return
        if logical != self._today:
            self._today = logical
            self._reset_expired_tasks()
        self._real_today = real
        self._rebuild()

    def _sync(self) -> None:
        for syncer in self._syncers:
            syncer()
        for card in self._cards:
            card.refresh()
        self._save_welfare()
        if self._badge is not None and self.current_module == "welfare" and self.current_page == "dashboard":
            self._badge.label = f"今日双签 {self._stats()['sign_done']} / 2"
            self._badge.refresh()

    # ---------- 壁纸 ----------
    def _make_paint(self):
        def paint(p: QPainter) -> None:
            # 页面保持透明：壁纸由系统亚克力实时模糊透出，玻璃折射素材由 sharp/refr 双纹理提供
            pass

        return paint

    # ---------- 控件组装 ----------
    def _compose(self):
        self._cards = []
        self._syncers = []
        self._badge = None
        self._tour_targets.clear()
        col = self._colors()
        accent = ACCENT[self.mode]
        deep = ACCENT_DEEP[self.mode]
        tint, tint_amount = CARD_TINT[self.mode]
        controls: list = []
        W, H = self._layout_size
        margin = LAYOUT_MARGIN
        rail_x, rail_y = margin, margin
        rail_h = max(H - margin * 2.0, 400.0)
        # 窗口变窄时一二级菜单先收缩，压到最小后三级内容才被窗口右边界裁剪
        rail_w, side_w = column_widths(W)

        # 一级模块栏
        nav_pad = 22.0 * rail_w / RAIL_W
        nav_x, nav_w, nav_h = rail_x + nav_pad, rail_w - nav_pad * 2, 42
        nav_top = rail_y + 20 + 62
        rail_bottom_btn_top = rail_y + rail_h - 20 - 3 * nav_h - 16

        def rail_content(p: QPainter, inner: QRectF) -> None:
            P.text(p, "日常", QRectF(inner.x(), inner.y(), 60, 32), 22, col["text"],
                   weight=QFont.Weight.Bold, align=LEFT_ALIGN)
            P.text(p, "Aether", QRectF(inner.x() + 54, inner.y() + 10, 60, 22), 12, col["muted"],
                   align=LEFT_ALIGN)
            ver_x = inner.x() + 54 + _text_w("Aether", 12) + 5
            P.text(p, f"v{APP_VERSION}", QRectF(ver_x, inner.y() + 10, 40, 22), 10, col["muted"],
                   align=LEFT_ALIGN)
            P.text(p, "游戏日常工作台", QRectF(inner.x(), inner.y() + 34, 160, 18), 11, col["muted"],
                   align=LEFT_ALIGN)
            card_y = rail_bottom_btn_top - 20.0 - 44.0
            if card_y >= nav_top + 3 * 50 + 10.0:  # 窗口过矮时让位给按钮，不重叠
                rect = QRectF(inner.x(), card_y, inner.width(), 44.0)
                P.fill_round(p, rect, 14, col["alt"])
                P.text(p, "当前外观", QRectF(inner.x() + 12, card_y + 4, inner.width() - 24, 16), 11,
                       col["muted"], align=LEFT_ALIGN)
                P.text(p, ("浅色" if self.mode == "light" else "深色") + " · " + dict(MATERIALS)[self.material],
                       QRectF(inner.x() + 10, card_y + 20, inner.width() - 20, 20), 12, col["text"],
                       weight=QFont.Weight.DemiBold, align=LEFT_ALIGN)

        rail = SoftCard(QRectF(rail_x, rail_y, rail_w, rail_h), radius=30, content=rail_content,
                         tint=tint, tint_amount=tint_amount)
        controls.append(rail)

        for i, (name, active, enabled, on_click) in enumerate((
            ("福利", self.current_module == "welfare", True, lambda: self.show_module("welfare")),
            (OUTER_ROAD_NAME, self.current_module == "outer_road", OUTER_ROAD_ENABLED,
             lambda: self.show_module("outer_road") if OUTER_ROAD_ENABLED else None),
            # 占位：后续新模块接在这里
            ("更多模块…", False, False, None),
        )):
            btn = SoftButton(
                QRectF(nav_x, nav_top + i * 50, nav_w, nav_h),
                name,
                tint=deep if active else QColor("#ffffff"),
                tint_amount=0.78 if active else 0.05,
                text_color=QColor("#ffffff") if active else (col["text"] if enabled else col["muted"]),
                on_clicked=on_click,
                font_size=14.0,
            )
            btn.set_enabled(enabled)
            controls.append(btn)
        self._tour_mark("rail_modules", QRectF(nav_x - 6, nav_top - 6, nav_w + 12, 3 * 50 - 8 + 12))

        bottom = rail_y + rail_h - 20 - nav_h
        settings_active = self.current_module == "settings"
        bottom_items = (
            ("使用说明", lambda: self.start_tour(), False),
            ("切换深色" if self.mode == "light" else "切换浅色", self.toggle_theme, False),
            ("全局设置", lambda: self.show_module("settings"), settings_active),
        )
        for i, (text, cb, active) in enumerate(bottom_items):
            rect = QRectF(nav_x, bottom - (len(bottom_items) - 1 - i) * (nav_h + 8), nav_w, nav_h)
            btn = SoftButton(
                rect,
                text,
                tint=deep if active else QColor("#ffffff"),
                tint_amount=0.78 if active else 0.05,
                text_color=QColor("#ffffff") if active else col["text"],
                on_clicked=cb,
                font_size=13.5,
            )
            controls.append(btn)
            if text == "使用说明":
                self._tour_mark("tour_entry", rect)

        sidebar = self.current_module in ("welfare", "outer_road", "settings")
        if sidebar:
            if self.current_module == "welfare":
                self._compose_sidebar(rail_y, rail_h, controls, col, deep, tint, tint_amount, rail_w, side_w)
                page = self.current_page
            elif self.current_module == "outer_road":
                self._compose_outer_road_sidebar(rail_y, rail_h, controls, col, deep, tint, tint_amount, rail_w, side_w)
                page = self.outer_page
            else:
                self._compose_settings_sidebar(rail_y, rail_h, controls, col, deep, tint, tint_amount, rail_w, side_w)
                page = self.settings_page
            cx = rail_x + rail_w + RAIL_GAP + side_w + SIDEBAR_GAP
        else:
            cx = rail_x + rail_w + RAIL_GAP
            page = ""
        cw = max(W - cx - margin, CONTENT_COMPACT_W)

        if self.current_module == "outer_road":
            if page == "strategy":
                extras = self._compose_outer_road_strategy(cx, cw, H, controls, col, accent, deep, tint, tint_amount)
            else:
                extras = self._compose_outer_road_run(cx, cw, H, controls, col, accent, deep, tint, tint_amount)
        elif page == "history":
            extras = self._compose_history(cx, cw, H, controls, col, accent, deep, tint, tint_amount)
        elif page == "automation":
            extras = self._compose_automation(cx, cw, H, controls, col, accent, deep, tint, tint_amount)
        elif page == "codes":
            extras = self._compose_codes(cx, cw, H, controls, col, accent, deep, tint, tint_amount)
        elif page == "profile":
            extras = self._compose_settings_profile(cx, cw, H, controls, col, accent, deep, tint, tint_amount)
        elif page == "appearance" or self.current_module == "settings":
            extras = self._compose_settings(cx, cw, H, controls, col, accent, deep, tint, tint_amount)
        else:
            extras = self._compose_dashboard(cx, cw, H, controls, col, accent, deep, tint, tint_amount)
        self._extras = extras

        def paint(p: QPainter) -> None:
            # 自选背景图铺满页面，背景 pass 与透镜直接采样这份页面纹理（不抓桌面）
            if self.backdrop_image is not None:
                self._paint_custom_backdrop(p, W, H)
            # 自绘静态主题背景：透镜折射/色散/轻模糊的采样源，其余区域按透明度透出桌面
            T.paint_backdrop(p, W, H, self.mode)
            if extras is not None:
                extras(p)

        return paint, controls

    def _add_header(self, cx, cw, controls, col, tint, tint_amount, title, subtitle, badge_text, badge_w=None):
        header_w = min(560.0, max(cw - 152.0, 200.0))
        header_h = 80 if subtitle else 60

        def header_content(p: QPainter, inner: QRectF) -> None:
            ty = inner.y() - 6
            P.text(p, title, QRectF(inner.x() + 2, ty, 300, 32), 22, col["text"],
                   weight=QFont.Weight.Bold, align=LEFT_ALIGN)
            if subtitle:
                P.text(p, subtitle, QRectF(inner.x() + 2, inner.y() + 26, max(120.0, inner.width() - 4), 18),
                       11.5, col["muted"], align=LEFT_ALIGN)

        controls.append(SoftCard(QRectF(cx, 26, header_w, header_h), radius=22, content=header_content,
                                 tint=tint, tint_amount=tint_amount))
        badge = None
        if badge_text:
            bw = badge_w if badge_w is not None else max(96.0, _pill_w(badge_text, 11.5, 16.0, QFont.Weight.DemiBold))
            badge = SoftBadge(QRectF(cx + cw - bw, 45, bw, 34), badge_text)
            controls.append(badge)
        return badge


def main() -> int:
    mode = load_theme()
    if "--mode" in sys.argv:
        mode = sys.argv[sys.argv.index("--mode") + 1]
    shot = None
    if "--shot" in sys.argv:
        shot = sys.argv[sys.argv.index("--shot") + 1]
    request_glass_surface_format()
    fmt = QSurfaceFormat.defaultFormat()
    fmt.setAlphaBufferSize(8)
    QSurfaceFormat.setDefaultFormat(fmt)
    app = Proto([sys.argv[0]], mode=mode)
    # 初始窗口按屏幕可用区域收敛并居中：小屏上也不会把底部板块挤出屏幕
    screen = app.primaryScreen()
    if screen is not None:
        avail = screen.availableGeometry()
        w = min(INITIAL_W, avail.width())
        h = min(INITIAL_H, avail.height())
        app.window.resize(w, h)
        app.window.move(avail.x() + (avail.width() - w) // 2, avail.y() + (avail.height() - h) // 2)
    app.window.show()
    QTimer.singleShot(0, app.apply_acrylic)
    if not load_onboarding_done():
        QTimer.singleShot(600, app.start_tour)
    if shot:
        def grab() -> None:
            img = app.scene.grabFramebuffer()
            img.save(shot)
            print("saved", shot)
            app.quit()

        QTimer.singleShot(1600, grab)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
