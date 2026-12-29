"""ADB 驱动的 UI 自动化底层：截图、uiautomator 节点树、点击/滑动/返回与等待。

所有动作都通过 ADB 完成（uiautomator dump 读界面、input 点击滑动、screencap 截图），
不注入进程、不读写游戏内存。界面文字优先从节点树读取，节点树拿不到时用截图 OCR 兜底。
"""
from __future__ import annotations

import io
import re
import struct
import subprocess
import threading
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass

import numpy as np
from PIL import Image

from . import adb as adb_ops
from .ocr import run_ocr
from modules.settings import simulators


class DeviceError(RuntimeError):
    """设备不可用：未保存设备、找不到 adb、模拟器启动失败等。"""


class AutomationStopped(RuntimeError):
    """用户手动停止了自动化。"""


class RunControl:
    """自动化运行控制：暂停 / 继续 / 停止。暂停会挂起操作，停止会抛出 AutomationStopped。"""

    def __init__(self) -> None:
        self._running = threading.Event()
        self._running.set()
        self._stop = False
        self._pause_start = 0.0
        self.paused_total = 0.0  # 累计暂停时长，用于超时计算扣除暂停时间

    @property
    def paused(self) -> bool:
        return not self._running.is_set()

    @property
    def stopped(self) -> bool:
        return self._stop

    def pause(self) -> None:
        if self._running.is_set() and not self._stop:
            self._pause_start = time.monotonic()
            self._running.clear()

    def resume(self) -> None:
        if not self._running.is_set():
            self.paused_total += time.monotonic() - self._pause_start
            self._running.set()

    def stop(self) -> None:
        self._stop = True
        if not self._running.is_set():
            self.paused_total += time.monotonic() - self._pause_start
            self._running.set()

    def checkpoint(self) -> None:
        """在操作前调用：暂停时阻塞直到继续，已停止则抛异常。"""
        if not self._running.is_set():
            while not self._running.wait(0.2):
                pass
        if self._stop:
            raise AutomationStopped("已手动停止")


_BOUNDS_RE = re.compile(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]")


@dataclass
class UiNode:
    text: str
    desc: str
    cls: str
    rect: tuple[int, int, int, int]
    clickable: bool

    @property
    def label(self) -> str:
        return self.text or self.desc

    @property
    def center(self) -> tuple[int, int]:
        return ((self.rect[0] + self.rect[2]) // 2, (self.rect[1] + self.rect[3]) // 2)

    @property
    def height(self) -> int:
        return self.rect[3] - self.rect[1]


def parse_nodes(xml_bytes: bytes) -> list[UiNode]:
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError:
        return []
    nodes: list[UiNode] = []
    for el in root.iter("node"):
        m = _BOUNDS_RE.fullmatch(el.get("bounds", ""))
        if not m:
            continue
        nodes.append(UiNode(
            text=el.get("text") or "",
            desc=el.get("content-desc") or "",
            cls=el.get("class") or "",
            rect=tuple(int(g) for g in m.groups()),
            clickable=el.get("clickable") == "true",
        ))
    return nodes


def filter_nodes(
    nodes: list[UiNode], *, text: str | None = None, desc: str | None = None,
    contains: str | None = None, clickable: bool | None = None, cls: str | None = None,
) -> list[UiNode]:
    out: list[UiNode] = []
    for n in nodes:
        if text is not None and n.text != text:
            continue
        if desc is not None and n.desc != desc:
            continue
        if contains is not None and contains not in n.text and contains not in n.desc:
            continue
        if clickable is not None and n.clickable != clickable:
            continue
        if cls is not None and cls not in n.cls:
            continue
        out.append(n)
    return out


def _run_command(cmd: list[str], timeout: float, control: RunControl | None) -> tuple[int | None, bytes, bytes]:
    """运行外部命令；control 请求停止时立即结束子进程并抛出 AutomationStopped。"""
    if control is not None:
        control.checkpoint()
    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=getattr(simulators, "_CREATE_NO_WINDOW", 0),
        )
    except OSError:
        return None, b"", b""
    deadline = time.monotonic() + max(0.1, float(timeout))
    try:
        while True:
            try:
                out, err = proc.communicate(timeout=0.1)
                return proc.returncode, out or b"", err or b""
            except subprocess.TimeoutExpired:
                if control is not None and control.stopped:
                    raise AutomationStopped("已手动停止")
                if time.monotonic() >= deadline:
                    return None, b"", b""
    finally:
        if proc.poll() is None:
            proc.kill()
            try:
                proc.communicate(timeout=1.0)
            except (OSError, subprocess.SubprocessError):
                pass


class DeviceUI:
    """一台已保存模拟器设备上的 ADB 界面操作器。"""

    def __init__(self, device: dict, control: RunControl | None = None) -> None:
        adb, err = adb_ops.ensure_device(device, control=control)
        if adb is None:
            raise DeviceError(err)
        self.device = device if isinstance(device, dict) else {}
        self.adb = adb
        self.control = control
        self.serial = adb_ops.adb_serial(self.device)
        self.width, self.height = self._screen_size()
        self._last_frame_bytes: bytes | None = None

    # ---------- 暂停 / 停止 ----------
    def checkpoint(self) -> None:
        if self.control is not None:
            self.control.checkpoint()

    def now(self) -> float:
        """扣除暂停时长后的单调时钟，用于超时判断。"""
        paused = self.control.paused_total if self.control is not None else 0.0
        return time.monotonic() - paused

    def sleep(self, seconds: float) -> None:
        """可暂停 / 可停止的等待。"""
        deadline = self.now() + max(0.0, float(seconds))
        while True:
            self.checkpoint()
            remaining = deadline - self.now()
            if remaining <= 0:
                return
            time.sleep(min(0.1, remaining))

    def _screen_size(self) -> tuple[int, int]:
        m = re.search(r"(\d+)x(\d+)", self.shell("wm", "size"))
        return (int(m.group(1)), int(m.group(2))) if m else (1600, 2560)

    # ---------- 基础命令 ----------
    def shell(self, *args: str, timeout: float = 20.0) -> str:
        code, out, err = _run_command([self.adb, "-s", self.serial, "shell", *args], timeout, self.control)
        if code is None:
            return ""
        return simulators._decode(out + err)

    def tap(self, x: int, y: int, wait: float = 0.8) -> None:
        self.shell("input", "tap", str(int(x)), str(int(y)))
        self.sleep(wait)

    def tap_node(self, node: UiNode, wait: float = 0.8) -> None:
        x, y = node.center
        self.tap(x, y, wait)

    def swipe(self, x1: int, y1: int, x2: int, y2: int, duration: int = 450, wait: float = 0.8) -> None:
        self.shell("input", "swipe", str(int(x1)), str(int(y1)), str(int(x2)), str(int(y2)), str(int(duration)))
        self.sleep(wait)

    def scroll_up(self, wait: float = 0.8) -> None:
        """内容向上滚（看下方更多内容）。"""
        self.swipe(self.width // 2, int(self.height * 0.72), self.width // 2, int(self.height * 0.32), 450, wait)

    def scroll_down(self, wait: float = 0.8) -> None:
        """内容向下滚（回上方）。"""
        self.swipe(self.width // 2, int(self.height * 0.32), self.width // 2, int(self.height * 0.72), 450, wait)

    def back(self, wait: float = 0.8) -> None:
        self.shell("input", "keyevent", "4")
        self.sleep(wait)

    # ---------- 截图与 OCR ----------
    @staticmethod
    def _decode_raw_screencap(data: bytes) -> Image.Image | None:
        """解析 `screencap`（无 -p）的原始 RGBA 帧；格式不符返回 None 由调用方回退 PNG。"""
        if len(data) < 12:
            return None
        w, h, fmt = struct.unpack_from("<III", data, 0)
        if fmt != 1 or not (0 < w <= 10000 and 0 < h <= 10000):
            return None
        size = w * h * 4
        offset = len(data) - size
        if offset < 12 or offset > 16:
            return None
        try:
            return Image.frombuffer("RGBA", (w, h), memoryview(data)[offset:], "raw", "RGBA", 0, 1).convert("RGB")
        except (ValueError, OSError):
            return None

    def screenshot(self) -> Image.Image | None:
        """截取当前画面（RGB）。记录原始帧字节供静态帧短路比较；优先原始格式省去 PNG 解码。"""
        self._last_frame_bytes = None
        code, out, _err = _run_command(
            [self.adb, "-s", self.serial, "exec-out", "screencap"], 20.0, self.control
        )
        if code == 0 and out:
            img = self._decode_raw_screencap(out)
            if img is not None:
                self._last_frame_bytes = out
                return img
        code, out, _err = _run_command(
            [self.adb, "-s", self.serial, "exec-out", "screencap", "-p"], 20.0, self.control
        )
        if code == 0 and out:
            try:
                img = Image.open(io.BytesIO(out)).convert("RGB")
            except (OSError, ValueError):
                return None
            self._last_frame_bytes = out
            return img
        return None

    def ocr_locate(self, key: str) -> tuple[int, int] | None:
        """OCR 兜底：截图识别文字，返回完全匹配 key 的第一处文字中心坐标。"""
        img = self.screenshot()
        if img is None:
            return None
        try:
            result = run_ocr(np.asarray(img)[:, :, ::-1])
        except Exception:  # noqa: BLE001 - OCR 不可用时视为没找到
            return None
        self.checkpoint()
        for box, text, _score in result or []:
            if str(text).strip() == key:
                xs = [float(p[0]) for p in box]
                ys = [float(p[1]) for p in box]
                return (int((min(xs) + max(xs)) / 2), int((min(ys) + max(ys)) / 2))
        return None

    # ---------- UI 节点树 ----------
    def dump(self, retries: int = 3) -> list[UiNode]:
        """uiautomator dump 当前界面（页面动画中可能失败，自动重试）。"""
        for _ in range(retries):
            out = self.shell("uiautomator", "dump", "/sdcard/daily_ui.xml", timeout=25)
            if "dumped" in out:
                break
            self.sleep(0.5)
        proc = _run_command(
            [self.adb, "-s", self.serial, "exec-out", "cat", "/sdcard/daily_ui.xml"], 15.0, self.control
        )
        return parse_nodes(proc[1]) if proc[0] is not None else []

    def wait_nodes(self, predicate, timeout: float = 15.0, interval: float = 0.8) -> list[UiNode] | None:
        """轮询节点树直到 predicate(nodes) 为真，超时返回 None（暂停时间不计入超时）。"""
        deadline = self.now() + timeout
        while True:
            nodes = self.dump()
            if predicate(nodes):
                return nodes
            if self.now() >= deadline:
                return None
            self.sleep(interval)
