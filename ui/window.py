"""窗口层：DWM 亚克力、无边框玻璃窗口、边缘缩放过滤器。"""
from __future__ import annotations

import ctypes

from PySide6.QtCore import QAbstractNativeEventFilter
from PySide6.QtGui import QColor, QPalette

from liquid_glass import LiquidFramelessWindow
from liquid_glass.style import glass_palette
from liquid_glass.tokens import resolve_theme_name


# ---------------- DWM 亚克力（SetWindowCompositionAttribute） ----------------
class _AccentPolicy(ctypes.Structure):
    _fields_ = [("AccentState", ctypes.c_int), ("AccentFlags", ctypes.c_int),
                ("GradientColor", ctypes.c_uint), ("AnimationId", ctypes.c_int)]


class _WindowCompositionAttribData(ctypes.Structure):
    _fields_ = [("Attribute", ctypes.c_int), ("Data", ctypes.c_void_p), ("SizeOfData", ctypes.c_size_t)]


def _set_accent(hwnd: int, state: int, flags: int, argb: int) -> bool:
    accent = _AccentPolicy(state, flags, argb, 0)
    data = _WindowCompositionAttribData(19, ctypes.addressof(accent), ctypes.sizeof(accent))
    try:
        fn = ctypes.windll.user32.SetWindowCompositionAttribute
        fn.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        return bool(fn(ctypes.c_void_p(hwnd), ctypes.byref(data)))
    except Exception:  # noqa: BLE001 - 非 Windows 或旧系统静默失败
        return False


def apply_window_acrylic(hwnd: int, tint: QColor) -> bool:
    """ACCENT_ENABLE_ACRYLICBLURBEHIND：实时模糊窗口后方（桌面/其它窗口），tint 为叠加色调。"""
    argb = (tint.alpha() << 24) | (tint.blue() << 16) | (tint.green() << 8) | tint.red()
    return _set_accent(hwnd, 4, 2, argb)


def clear_window_acrylic(hwnd: int) -> bool:
    """ACCENT_DISABLED：去掉亚克力模糊与色调，窗口透明处直接清晰透出后方（像玻璃窗一样）。"""
    return _set_accent(hwnd, 0, 0, 0)


def _set_display_affinity(hwnd: int, flag: int) -> bool:
    try:
        fn = ctypes.windll.user32.SetWindowDisplayAffinity
        fn.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        fn.restype = ctypes.c_int
        return bool(fn(ctypes.c_void_p(int(hwnd)), flag))
    except Exception:  # noqa: BLE001 - 非 Windows 或旧系统静默失败
        return False


def exclude_from_capture(hwnd: int) -> bool:
    """WDA_EXCLUDEFROMCAPTURE：窗口从截屏 API（BitBlt/PrintWindow 等）中隐身，
    后台截取桌面做透镜折射素材时不会把本窗口自己截进去。"""
    return _set_display_affinity(hwnd, 0x11)


def allow_capture(hwnd: int) -> bool:
    """WDA_NONE：取消隐身，窗口可被截图/录屏工具正常捕获。"""
    return _set_display_affinity(hwnd, 0x0)


class GlassWindow(LiquidFramelessWindow):
    """无边框窗口，palette 的 Window 角色透明，避免盖住系统亚克力。"""

    def _apply_palette(self) -> None:
        pal = glass_palette(resolve_theme_name(self._requested_theme))
        pal.setColor(QPalette.ColorRole.Window, QColor(0, 0, 0, 0))
        self.setPalette(pal)

    def showEvent(self, e) -> None:
        super().showEvent(e)
        restore_window_animation(int(self.winId()))

    def nativeEvent(self, event_type, message):
        # 库的 WM_NCHITTEST 命中码会让系统走 WM_NCLBUTTONDOWN 而 Qt 吞掉该消息，导致边缘拖拽无效；
        # 缩放与最大化边框改由应用级过滤器 + Qt 鼠标事件处理。
        return False, 0


_DWMWA_TRANSITIONS_FORCEDISABLED = 3
_WS_CAPTION = 0x00C00000
_WS_THICKFRAME = 0x00040000
_GWL_STYLE = -16
_SWP_FLAGS = 0x0001 | 0x0002 | 0x0004 | 0x0010 | 0x0020  # NOSIZE|NOMOVE|NOZORDER|NOACTIVATE|FRAMECHANGED


def restore_window_animation(hwnd: int) -> bool:
    """无边框窗口默认是 WS_POPUP，缺少 WS_CAPTION/WS_THICKFRAME，Windows 因此不播放
    最小化/任务栏还原的过渡动画；补回这两个样式位（Qt 的无边框 WM_NCCALCSIZE 仍让
    客户区铺满整窗，不出现系统标题栏），并确保 DWM 过渡未被禁用。"""
    try:
        user32 = ctypes.windll.user32
        user32.GetWindowLongW.argtypes = [ctypes.c_void_p, ctypes.c_int]
        user32.GetWindowLongW.restype = ctypes.c_long
        user32.SetWindowLongW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_long]
        user32.SetWindowLongW.restype = ctypes.c_long
        style = user32.GetWindowLongW(hwnd, _GWL_STYLE) & 0xFFFFFFFF
        new_style = style | _WS_CAPTION | _WS_THICKFRAME
        if new_style != style:
            if new_style >= 0x80000000:
                new_style -= 0x100000000
            user32.SetWindowLongW(hwnd, _GWL_STYLE, new_style)
            user32.SetWindowPos(ctypes.c_void_p(hwnd), None, 0, 0, 0, 0, _SWP_FLAGS)
        disabled = ctypes.c_int(0)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(
            ctypes.c_void_p(hwnd), _DWMWA_TRANSITIONS_FORCEDISABLED,
            ctypes.byref(disabled), ctypes.sizeof(disabled))
        return True
    except Exception:  # noqa: BLE001 - 非 Windows 或调用失败时保持默认行为
        return False


class _HitTestFilter(QAbstractNativeEventFilter):
    """库的 QWidget.nativeEvent 收不到 WM_NCHITTEST（Qt 6.12），只保留最大化时的
    WM_NCCALCSIZE 修正；边缘缩放改走 Qt 鼠标事件 + startSystemResize。"""

    def __init__(self, proto: "Proto") -> None:
        super().__init__()
        self._proto = proto

    def nativeEventFilter(self, event_type, message):  # noqa: N802
        proto = self._proto
        win = getattr(proto, "window", None)
        hwnd = getattr(proto, "_hwnd", None)
        if win is None or not hwnd or message is None:
            return False, 0
        try:
            if bytes(event_type) != b"windows_generic_MSG":
                return False, 0
            msg_ptr = int(message)
            if not msg_ptr:
                return False, 0
            if ctypes.cast(msg_ptr, ctypes.POINTER(ctypes.c_void_p)).contents.value != hwnd:
                return False, 0
            msg_id = ctypes.cast(msg_ptr + 8, ctypes.POINTER(ctypes.c_uint)).contents.value
            lparam = ctypes.cast(msg_ptr + 24, ctypes.POINTER(ctypes.c_void_p)).contents.value or 0
            if msg_id == 0x0083 and win.isMaximized() and lparam:  # WM_NCCALCSIZE
                return win._win_nc_calc_size(lparam)
        except Exception:  # noqa: BLE001 - 原生消息回调里绝不抛异常
            pass
        return False, 0
