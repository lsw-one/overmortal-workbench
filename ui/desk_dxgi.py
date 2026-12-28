"""DXGI Desktop Duplication 后台截屏：GPU 纹理随桌面刷新更新，经 WGL_NV_DX_interop2 给 OpenGL 采样。"""
from __future__ import annotations

import ctypes
import threading
import time
import uuid

from PySide6.QtCore import QObject, Signal


class _GUID(ctypes.Structure):
    _fields_ = [("Data1", ctypes.c_uint32), ("Data2", ctypes.c_uint16),
                ("Data3", ctypes.c_uint16), ("Data4", ctypes.c_ubyte * 8)]


def _guid(text: str) -> _GUID:
    return _GUID.from_buffer_copy(uuid.UUID(text).bytes_le)


_IID_IDXGIDevice = _guid("54ec77fa-1377-44e6-8c32-88fd5f44c84c")
_IID_IDXGIOutput1 = _guid("00cddea8-939b-4b83-a340-a685226666cc")
_IID_IDXGIOutput5 = _guid("80a07424-ab52-42eb-833c-0c42fd282d98")
_IID_ID3D11Texture2D = _guid("6f15aaf2-d208-4e89-9ab4-489535d34f9c")

_HR = ctypes.c_long
_WAIT_TIMEOUT = 0x887A0027
_ACCESS_LOST = 0x887A0026
_NOT_FOUND = 0x887A0002
_FMT_BGRA8 = 87  # DXGI_FORMAT_B8G8R8A8_UNORM（DuplicateOutput 源纹理格式，CopyResource 要求一致）
_BIND_SHADER_RESOURCE = 0x8
# 显示器拓扑变化（虚拟显示适配器被启用/禁用等）会让 Desktop Duplication 报 ACCESS_LOST，
# 且随后几秒内重建可能持续失败；在这段时间内重试，成功后恢复 DXGI 路径而不是永久回退 BitBlt
_RECOVER_SECONDS = 8.0
_RECOVER_INTERVAL = 0.25
# 重建后短暂窗口内过滤近黑帧：显示拓扑变化瞬间复制流可能给出空白黑帧，直接显示会让整个窗口闪黑
_VERIFY_SECONDS = 2.5
_BLACK_LUMA = 8.0
_BLACK_GRID = ((0.1, 0.15), (0.5, 0.15), (0.9, 0.15),
               (0.1, 0.5), (0.5, 0.5), (0.9, 0.5),
               (0.1, 0.85), (0.5, 0.85), (0.9, 0.85))
_USAGE_STAGING = 3
_CPU_ACCESS_READ = 0x20000


class _RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


class _OUTPUT_DESC(ctypes.Structure):
    _fields_ = [("DeviceName", ctypes.c_wchar * 32), ("DesktopCoordinates", _RECT),
                ("AttachedToDesktop", ctypes.c_int), ("Rotation", ctypes.c_int),
                ("Monitor", ctypes.c_void_p)]


class _TEX2D_DESC(ctypes.Structure):
    _fields_ = [("Width", ctypes.c_uint), ("Height", ctypes.c_uint), ("MipLevels", ctypes.c_uint),
                ("ArraySize", ctypes.c_uint), ("Format", ctypes.c_uint), ("SampleCount", ctypes.c_uint),
                ("SampleQuality", ctypes.c_uint), ("Usage", ctypes.c_uint), ("BindFlags", ctypes.c_uint),
                ("CPUAccessFlags", ctypes.c_uint), ("MiscFlags", ctypes.c_uint)]


class _BOX(ctypes.Structure):
    _fields_ = [("left", ctypes.c_uint), ("top", ctypes.c_uint), ("front", ctypes.c_uint),
                ("right", ctypes.c_uint), ("bottom", ctypes.c_uint), ("back", ctypes.c_uint)]


class _MAPPED(ctypes.Structure):
    _fields_ = [("pData", ctypes.c_void_p), ("RowPitch", ctypes.c_uint), ("DepthPitch", ctypes.c_uint)]


def _vt(ptr, idx, restype, *argtypes):
    vtbl = ctypes.cast(ctypes.c_void_p(ptr), ctypes.POINTER(ctypes.c_void_p))[0]
    fn = ctypes.cast(ctypes.c_void_p(vtbl), ctypes.POINTER(ctypes.c_void_p))[idx]
    return ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(fn)


def _qi(ptr, iid):
    out = ctypes.c_void_p(0)
    hr = _vt(ptr, 0, _HR, ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p))(
        ptr, ctypes.byref(iid), ctypes.byref(out))
    return out.value if hr == 0 else 0


def _release(ptr) -> None:
    if ptr:
        _vt(ptr, 2, ctypes.c_ulong)(ptr)


class DxgiCapture(QObject):
    """后台线程持有 D3D11 设备 + Desktop Duplication；把新桌面帧 CopyResource 到持久纹理后通知主线程。

    device/texture 指针通过 snapshot() 给 GL 线程做 WGL_NV_DX_interop2 注册；draw_lock 在
    CopyResource 与 GL 采样之间互斥（GL 线程在 _flush_batch 期间持有）。
    """

    frame_ready = Signal()
    failed = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.draw_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._rect = (0, 0, 0, 0)
        self._paused = False
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.device = 0
        self.texture = 0
        self.width = 0
        self.height = 0
        self.mon = (0, 0, 0, 0)
        self.seq = 0
        self._ctx = 0
        self._adapter = 0
        self._out1 = 0
        self._dup1 = False
        self._dupl = 0
        self._mon = (0, 0, 0, 0)
        self._tex_size = (0, 0)
        self._retired: list[tuple[float, int]] = []
        self._verify_until = 0.0
        self._stg = 0
        self._stg_dev = 0

    # ---- 主线程接口 ----
    def set_window_rect(self, x: int, y: int, w: int, h: int) -> None:
        with self._state_lock:
            self._rect = (int(x), int(y), int(w), int(h))

    def snapshot(self):
        with self._state_lock:
            if self.width < 2 or self.height < 2:
                return (0, 0, 0, 0, self.mon, self.seq)
            return (self.device, self.texture, self.width, self.height, self.mon, self.seq)

    def set_paused(self, paused: bool) -> None:
        """暂停把新桌面帧拷入持久纹理（纹理保留最后一帧），仍持续取帧并释放。"""
        with self._state_lock:
            self._paused = bool(paused)

    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="desk-dxgi", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        th = self._thread
        if th is not None:
            th.join(timeout=0.6)
        self._thread = None
        with self.draw_lock:
            for _t, ptr in self._retired:
                _release(ptr)
            self._retired.clear()

    def _retire(self, ptr: int) -> None:
        # 延迟释放：GL 线程可能刚拿到 snapshot 指针、还没做完 interop 注册
        if ptr:
            self._retired.append((time.monotonic(), ptr))

    def _reap(self) -> None:
        now = time.monotonic()
        keep: list[tuple[float, int]] = []
        with self.draw_lock:
            for t, ptr in self._retired:
                if now - t >= 1.0:
                    _release(ptr)
                else:
                    keep.append((t, ptr))
            self._retired = keep

    # ---- 后台线程 ----
    def _win_rect(self) -> tuple[int, int, int, int]:
        with self._state_lock:
            return self._rect

    def _ensure_staging(self) -> int:
        if self._stg and self._stg_dev == self.device:
            return self._stg
        if self._stg:
            _release(self._stg)
        self._stg = self._stg_dev = 0
        if not self.device:
            return 0
        desc = _TEX2D_DESC()
        desc.Width = 12
        desc.Height = 12
        desc.MipLevels = 1
        desc.ArraySize = 1
        desc.Format = _FMT_BGRA8
        desc.SampleCount = 1
        desc.Usage = _USAGE_STAGING
        desc.CPUAccessFlags = _CPU_ACCESS_READ
        tex = ctypes.c_void_p(0)
        hr = _vt(self.device, 5, _HR, ctypes.POINTER(_TEX2D_DESC), ctypes.c_void_p,
                 ctypes.POINTER(ctypes.c_void_p))(self.device, ctypes.byref(desc), None, ctypes.byref(tex))
        if hr != 0 or not tex.value:
            return 0
        self._stg = tex.value
        self._stg_dev = self.device
        return self._stg

    def _is_black_frame(self, src: int) -> bool:
        """采样当前帧的 9 个小块判断是否近全黑（仅恢复后的短暂窗口内调用，只在后台线程用 D3D 上下文）。"""
        try:
            stg = self._ensure_staging()
            mw, mh = self.width, self.height
            ctx = self._ctx
            if not stg or not ctx or mw < 8 or mh < 8:
                return False
            copy_region = _vt(ctx, 46, None, ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint,
                              ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint,
                              ctypes.POINTER(_BOX))
            for i, (fx, fy) in enumerate(_BLACK_GRID):
                left = min(max(int(mw * fx) - 2, 0), mw - 4)
                top = min(max(int(mh * fy) - 2, 0), mh - 4)
                box = _BOX(left, top, 0, left + 4, top + 4, 1)
                copy_region(ctx, stg, 0, (i % 3) * 4, (i // 3) * 4, 0, src, 0, ctypes.byref(box))
            mapped = _MAPPED()
            hr = _vt(ctx, 14, _HR, ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint, ctypes.c_uint,
                     ctypes.POINTER(_MAPPED))(ctx, stg, 0, 1, 0, ctypes.byref(mapped))
            if hr != 0 or not mapped.pData:
                return False
            try:
                raw = ctypes.string_at(mapped.pData, mapped.RowPitch * 12)
            finally:
                _vt(ctx, 15, None, ctypes.c_void_p, ctypes.c_uint)(ctx, stg, 0)
            rs = gs = bs = 0
            for row in range(12):
                off = row * mapped.RowPitch
                for col in range(12):
                    p = off + col * 4
                    bs += raw[p]
                    gs += raw[p + 1]
                    rs += raw[p + 2]
            luma = (0.299 * rs + 0.587 * gs + 0.114 * bs) / 144.0
            return luma < _BLACK_LUMA
        except Exception:  # noqa: BLE001
            return False

    def _run(self) -> None:
        try:
            if not self._setup() and not self._recover():
                self.failed.emit()
                return
            self._verify_until = time.monotonic() + _VERIFY_SECONDS
            frame_info = (ctypes.c_ubyte * 256)()
            while not self._stop.is_set():
                self._reap()
                res = ctypes.c_void_p(0)
                # IDXGIOutputDuplication: GetDesc=7, AcquireNextFrame=8, ReleaseFrame=14
                hr = _vt(self._dupl, 8, _HR, ctypes.c_uint, ctypes.c_void_p,
                         ctypes.POINTER(ctypes.c_void_p))(self._dupl, 100, frame_info, ctypes.byref(res))
                u = hr & 0xFFFFFFFF
                if u == 0 and res.value:
                    src = _qi(res.value, _IID_ID3D11Texture2D)
                    copied = False
                    if src:
                        with self.draw_lock:
                            with self._state_lock:
                                paused = self._paused
                            black = (not paused and time.monotonic() < self._verify_until
                                     and self._is_black_frame(src))
                            if not black and not paused and self.texture:
                                _vt(self._ctx, 47, None, ctypes.c_void_p, ctypes.c_void_p)(
                                    self._ctx, self.texture, src)
                                with self._state_lock:
                                    self.seq += 1
                                copied = True
                        _release(src)
                    _release(res.value)
                    _vt(self._dupl, 14, _HR)(self._dupl)
                    if copied:
                        self.frame_ready.emit()
                elif u == _ACCESS_LOST:
                    self._release_stream()
                    if not self._recover():
                        self.failed.emit()
                        return
                    self._verify_until = time.monotonic() + _VERIFY_SECONDS
                elif u == _WAIT_TIMEOUT:
                    continue
                else:
                    if not self._recover():
                        self.failed.emit()
                        return
                    self._verify_until = time.monotonic() + _VERIFY_SECONDS
        except Exception:  # noqa: BLE001 - COM 调用异常/崩溃时通知主线程回退 BitBlt
            self.failed.emit()
        finally:
            self._teardown()

    def _recover(self) -> bool:
        """重建 duplication；拓扑变化期间持续重试，成功返回 True，stop 或超时返回 False。"""
        deadline = time.monotonic() + _RECOVER_SECONDS
        first = bool(self._out1)
        time.sleep(_RECOVER_INTERVAL)
        while not self._stop.is_set():
            if first:
                first = False
                if self._setup_stream():
                    return True
            self._teardown()
            if self._setup():
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(_RECOVER_INTERVAL)
        return False

    def _setup(self) -> bool:
        try:
            d3d11 = ctypes.windll.d3d11
            d3d11.D3D11CreateDevice.restype = _HR
            d3d11.D3D11CreateDevice.argtypes = [
                ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p,
                ctypes.c_uint, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p),
                ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(ctypes.c_void_p),
            ]
            device = ctypes.c_void_p(0)
            ctx = ctypes.c_void_p(0)
            fl = ctypes.c_uint(0)
            hr = d3d11.D3D11CreateDevice(None, 1, None, 0x20, None, 0, 7,
                                         ctypes.byref(device), ctypes.byref(fl), ctypes.byref(ctx))
        except Exception:  # noqa: BLE001
            return False
        if hr != 0 or not device.value or not ctx.value:
            return False
        self.device = device.value
        self._ctx = ctx.value
        xgidev = _qi(self.device, _IID_IDXGIDevice)
        if not xgidev:
            return False
        adapter = ctypes.c_void_p(0)
        # IDXGIDevice::GetAdapter（IUnknown 0-2, IDXGIObject 3-6, GetAdapter=7）
        hr = _vt(xgidev, 7, _HR, ctypes.POINTER(ctypes.c_void_p))(xgidev, ctypes.byref(adapter))
        _release(xgidev)
        if hr != 0 or not adapter.value:
            return False
        self._adapter = adapter.value
        wx, wy, ww, wh = self._win_rect()
        cx, cy = wx + ww // 2, wy + wh // 2
        outs = []
        i = 0
        while True:
            out = ctypes.c_void_p(0)
            # IDXGIAdapter::EnumOutputs=7
            hr = _vt(self._adapter, 7, _HR, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p))(
                self._adapter, i, ctypes.byref(out))
            if (hr & 0xFFFFFFFF) == _NOT_FOUND or hr != 0 or not out.value:
                break
            desc = _OUTPUT_DESC()
            # IDXGIOutput::GetDesc=7
            hr2 = _vt(out.value, 7, _HR, ctypes.POINTER(_OUTPUT_DESC))(out.value, ctypes.byref(desc))
            r = desc.DesktopCoordinates
            outs.append((out.value, (r.left, r.top, r.right - r.left, r.bottom - r.top), hr2 == 0))
            i += 1
        if not outs:
            return False
        pick = next((o for o in outs if o[2] and o[1][0] <= cx < o[1][0] + o[1][2]
                     and o[1][1] <= cy < o[1][1] + o[1][3]), outs[0])
        for o in outs:
            if o[0] != pick[0]:
                _release(o[0])
        out1 = _qi(pick[0], _IID_IDXGIOutput1)
        _release(pick[0])
        if not out1:
            return False
        out5 = _qi(out1, _IID_IDXGIOutput5)
        if out5:
            _release(out1)
            self._out1 = out5
            self._dup1 = True
        else:
            self._out1 = out1
            self._dup1 = False
        return self._setup_stream(pick[1])

    def _setup_stream(self, mon: tuple[int, int, int, int] | None = None) -> bool:
        if mon is not None:
            self._mon = mon
        dupl = ctypes.c_void_p(0)
        # 优先 IDXGIOutput5::DuplicateOutput1=26（旧 DuplicateOutput 在本机返回全空帧）
        if self._dup1:
            formats = (ctypes.c_uint * 1)(_FMT_BGRA8)
            hr = _vt(self._out1, 26, _HR, ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint,
                     ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(ctypes.c_void_p))(
                self._out1, ctypes.c_void_p(self.device), 0, 1, formats, ctypes.byref(dupl))
            if hr != 0:
                dupl = ctypes.c_void_p(0)
        if not dupl.value:
            # 回退 IDXGIOutput1::DuplicateOutput=22（IUnknown 0-2, IDXGIObject 3-6, IDXGIOutput 7-18,
            # GetDisplayModeList1/FindClosestMatchingMode1/GetDisplaySurfaceData1=19-21）
            hr = _vt(self._out1, 22, _HR, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(
                self._out1, ctypes.c_void_p(self.device), ctypes.byref(dupl))
        if hr != 0 or not dupl.value:
            return False
        self._dupl = dupl.value
        mx, my, mw, mh = self._mon
        if mw < 2 or mh < 2:
            return False
        if self.texture and self._tex_size != (mw, mh):
            self._retire(self.texture)
            self.texture = 0
        if not self.texture:
            desc = _TEX2D_DESC()
            desc.Width = mw
            desc.Height = mh
            desc.MipLevels = 1
            desc.ArraySize = 1
            desc.Format = _FMT_BGRA8
            desc.SampleCount = 1
            desc.SampleQuality = 0
            desc.Usage = 0
            desc.BindFlags = _BIND_SHADER_RESOURCE
            desc.CPUAccessFlags = 0
            desc.MiscFlags = 0
            tex = ctypes.c_void_p(0)
            hr = _vt(self.device, 5, _HR, ctypes.POINTER(_TEX2D_DESC), ctypes.c_void_p,
                     ctypes.POINTER(ctypes.c_void_p))(self.device, ctypes.byref(desc), None, ctypes.byref(tex))
            if hr != 0 or not tex.value:
                return False
            self.texture = tex.value
            self._tex_size = (mw, mh)
        with self._state_lock:
            self.width, self.height = mw, mh
            self.mon = self._mon
        return True

    def _release_stream(self) -> None:
        if self._dupl:
            _release(self._dupl)
            self._dupl = 0

    def _teardown(self) -> None:
        if self._stg:
            _release(self._stg)
            self._stg = self._stg_dev = 0
        self._release_stream()
        if self._out1:
            _release(self._out1)
            self._out1 = 0
        if self._adapter:
            _release(self._adapter)
            self._adapter = 0
        if self.texture:
            self._retire(self.texture)
            self.texture = 0
            self._tex_size = (0, 0)
        if self._ctx:
            self._retire(self._ctx)
            self._ctx = 0
        if self.device:
            self._retire(self.device)
            self.device = 0
        with self._state_lock:
            self.width = self.height = 0
