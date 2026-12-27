"""后台线程桌面截屏：GDI BitBlt 抓整窗物理像素区域，抽样签名去重后交给 GL 线程。"""
from __future__ import annotations

import ctypes
import os
import threading

_SRCCOPY = 0x00CC0020
_CAPTUREBLT = 0x40000000
_SIG_COLS, _SIG_ROWS = 24, 15


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", ctypes.c_uint32), ("biWidth", ctypes.c_int32), ("biHeight", ctypes.c_int32),
        ("biPlanes", ctypes.c_uint16), ("biBitCount", ctypes.c_uint16), ("biCompression", ctypes.c_uint32),
        ("biSizeImage", ctypes.c_uint32), ("biXPelsPerMeter", ctypes.c_int32),
        ("biYPelsPerMeter", ctypes.c_int32), ("biClrUsed", ctypes.c_uint32), ("biClrImportant", ctypes.c_uint32),
    ]


def _grab_bgra(x: int, y: int, w: int, h: int) -> bytes | None:
    """GDI BitBlt 截取屏幕区域，返回自上而下 BGRA 字节串（可在线程中调用）。"""
    try:
        user32 = ctypes.windll.user32
        gdi32 = ctypes.windll.gdi32
        user32.GetDC.restype = ctypes.c_void_p
        user32.GetDC.argtypes = [ctypes.c_void_p]
        gdi32.CreateCompatibleDC.restype = ctypes.c_void_p
        gdi32.CreateCompatibleDC.argtypes = [ctypes.c_void_p]
        gdi32.CreateCompatibleBitmap.restype = ctypes.c_void_p
        gdi32.CreateCompatibleBitmap.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
        gdi32.SelectObject.restype = ctypes.c_void_p
        gdi32.SelectObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        gdi32.BitBlt.argtypes = [
            ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_uint32,
        ]
        gdi32.GetDIBits.argtypes = [
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint,
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint,
        ]
        gdi32.DeleteObject.argtypes = [ctypes.c_void_p]
        gdi32.DeleteDC.argtypes = [ctypes.c_void_p]
        user32.ReleaseDC.argtypes = [ctypes.c_void_p, ctypes.c_void_p]

        sdc = user32.GetDC(None)
        if not sdc:
            return None
        mdc = gdi32.CreateCompatibleDC(sdc)
        bmp = gdi32.CreateCompatibleBitmap(sdc, w, h)
        old = gdi32.SelectObject(mdc, bmp)
        buf = (ctypes.c_ubyte * (w * h * 4))()
        ok = False
        try:
            bih = _BITMAPINFOHEADER()
            bih.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
            bih.biWidth = w
            bih.biHeight = -h  # 自上而下
            bih.biPlanes = 1
            bih.biBitCount = 32
            if gdi32.BitBlt(mdc, 0, 0, w, h, sdc, x, y, _SRCCOPY | _CAPTUREBLT):
                gdi32.GetDIBits(mdc, bmp, 0, h, buf, ctypes.byref(bih), 0)
                ok = True
        finally:
            gdi32.SelectObject(mdc, old)
            gdi32.DeleteObject(bmp)
            gdi32.DeleteDC(mdc)
            user32.ReleaseDC(None, sdc)
        return bytes(buf) if ok else None
    except Exception:  # noqa: BLE001 - 非 Windows 或 GDI 失败时退化为无桌面折射
        return None


def _signature(data: bytes, w: int, h: int) -> bytes:
    stride = w * 4
    cols, rows = _SIG_COLS, _SIG_ROWS
    out = bytearray(cols * rows * 3)
    k = 0
    for j in range(rows):
        row = (h * j // rows) * stride
        for i in range(cols):
            off = row + (w * i // cols) * 4
            out[k] = data[off]
            out[k + 1] = data[off + 1]
            out[k + 2] = data[off + 2]
            k += 3
    return bytes(out)


_GW_HWNDPREV = 3
_GWL_EXSTYLE = -20
_WS_EX_TRANSPARENT = 0x20  # 鼠标穿透的合成宿主/浮层（如拖动时 Win11 的吸附条 XamlExplorerHostIslandWindow）
_DWMWA_EXTENDED_FRAME_BOUNDS = 9
_DWMWA_CLOAKED = 14


class _RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


def covering_rects(our_hwnd: int, wx: int, wy: int, ww: int, wh: int,
                   limit: int = 8) -> list[tuple[float, float, float, float]]:
    """枚举 z-order 位于本窗口之上的可见顶层窗口，返回与窗口物理矩形相交的遮挡区域
    （画布归一化 x0,y0,x1,y1，左上原点），按遮挡面积降序最多 limit 个。"""
    if not our_hwnd or ww < 2 or wh < 2:
        return []
    try:
        user32 = ctypes.windll.user32
        dwmapi = ctypes.windll.dwmapi
        user32.GetWindow.restype = ctypes.c_void_p
        user32.GetWindow.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        user32.IsWindowVisible.restype = ctypes.c_int
        user32.IsWindowVisible.argtypes = [ctypes.c_void_p]
        user32.IsIconic.restype = ctypes.c_int
        user32.IsIconic.argtypes = [ctypes.c_void_p]
        user32.GetWindowRect.restype = ctypes.c_int
        user32.GetWindowRect.argtypes = [ctypes.c_void_p, ctypes.POINTER(_RECT)]
        user32.GetWindowThreadProcessId.restype = ctypes.c_uint
        user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
        user32.GetWindowLongW.restype = ctypes.c_long
        user32.GetWindowLongW.argtypes = [ctypes.c_void_p, ctypes.c_int]
        dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long
        dwmapi.DwmGetWindowAttribute.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint]
    except Exception:  # noqa: BLE001
        return []
    my_pid = os.getpid()
    x_lo, y_lo, x_hi, y_hi = wx, wy, wx + ww, wy + wh
    hits: list[tuple[int, int, int, int, int]] = []
    try:
        hw = user32.GetWindow(ctypes.c_void_p(our_hwnd), _GW_HWNDPREV)
        while hw:
            if user32.IsWindowVisible(hw) and not user32.IsIconic(hw):
                pid = ctypes.c_ulong(0)
                user32.GetWindowThreadProcessId(hw, ctypes.byref(pid))
                if pid.value != my_pid and not (user32.GetWindowLongW(hw, _GWL_EXSTYLE) & _WS_EX_TRANSPARENT):
                    cloaked = ctypes.c_int(0)
                    hr = dwmapi.DwmGetWindowAttribute(
                        hw, _DWMWA_CLOAKED, ctypes.byref(cloaked), ctypes.sizeof(cloaked))
                    if not (hr == 0 and cloaked.value != 0):
                        r = _RECT()
                        hr = dwmapi.DwmGetWindowAttribute(
                            hw, _DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(r), ctypes.sizeof(r))
                        if hr != 0:
                            r = _RECT()
                            user32.GetWindowRect(hw, ctypes.byref(r))
                        x0, y0 = max(r.left, x_lo), max(r.top, y_lo)
                        x1, y1 = min(r.right, x_hi), min(r.bottom, y_hi)
                        if x1 > x0 and y1 > y0:
                            hits.append(((x1 - x0) * (y1 - y0), x0, y0, x1, y1))
            hw = user32.GetWindow(hw, _GW_HWNDPREV)
    except Exception:  # noqa: BLE001
        return []
    hits.sort(reverse=True)
    return [
        (max(0.0, min(1.0, (x0 - wx) / ww)), max(0.0, min(1.0, (y0 - wy) / wh)),
         max(0.0, min(1.0, (x1 - wx) / ww)), max(0.0, min(1.0, (y1 - wy) / wh)))
        for _area, x0, y0, x1, y1 in hits[:limit]
    ]


class DeskCapture:
    """后台线程定时截取桌面（物理像素矩形），内容变化才把最新帧放进待取槽位。"""

    def __init__(self, interval: float = 0.18) -> None:
        self._interval = interval
        self._lock = threading.Lock()
        self._rect = (0, 0, 0, 0)
        self._active = False
        self._frame: tuple[bytes, int, int, int] | None = None
        self._seq = 0
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    def set_rect(self, x: int, y: int, w: int, h: int) -> None:
        with self._lock:
            self._rect = (int(x), int(y), int(w), int(h))

    def set_active(self, active: bool) -> None:
        with self._lock:
            self._active = bool(active)

    def take_frame(self) -> tuple[bytes, int, int, int] | None:
        with self._lock:
            frame, self._frame = self._frame, None
        return frame

    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="desk-capture", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        th = self._thread
        if th is not None:
            th.join(timeout=0.5)
        self._thread = None

    def _run(self) -> None:
        sig: bytes | None = None
        while not self._stop.is_set():
            with self._lock:
                active = self._active
                x, y, w, h = self._rect
            if active and w >= 8 and h >= 8:
                data = _grab_bgra(x, y, w, h)
                if data is not None:
                    cur = _signature(data, w, h)
                    if cur != sig:
                        sig = cur
                        self._seq += 1
                        with self._lock:
                            self._frame = (data, w, h, self._seq)
            else:
                sig = None
            self._stop.wait(self._interval)
