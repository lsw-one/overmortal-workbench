"""模拟器设备 ADB 操作：定位各模拟器自带的 adb、等待设备就绪、在设备内启动 App。

自动化执行时的「自动打开」：设备没运行先调对应模拟器管理器启动并等 ADB 就绪，
再通过 adb shell am start 打开目标包名。MuMu / 雷电 / 夜神 / 逍遥 / BlueStacks
都提供标准 ADB，区别只是自带 adb.exe 的位置。
"""
from __future__ import annotations

import shutil
import time
from pathlib import Path

from modules.settings.simulators import _decode, _run, launch_device, shutdown_device as _shutdown_simulator

APP_PACKAGES = {
    "一念逍遥": "com.leiting.xian",
    "雷霆游戏会员": "com.gbits.rastar",
}
APP_LABELS = {package: name for name, package in APP_PACKAGES.items()}

_ADB_NAMES = ("adb.exe", "HD-Adb.exe", "adb")
_ADB_SUBDIRS = ("", "shell", "bin", "sdk/platform-tools", "adb")


def adb_serial(device: dict) -> str:
    port = str(device.get("adb_port") or "")
    host = str(device.get("adb_host") or "127.0.0.1")
    return f"{host}:{port}" if port else ""


def find_adb(device: dict) -> str | None:
    manager = str(device.get("manager") or "")
    if manager:
        base = Path(manager).resolve()
        for directory in (base.parent, base.parent.parent, base.parent.parent.parent):
            for sub in _ADB_SUBDIRS:
                d = directory / sub if sub else directory
                for name in _ADB_NAMES:
                    cand = d / name
                    try:
                        if cand.is_file():
                            return str(cand)
                    except OSError:
                        pass
    return shutil.which("adb")


def _state(adb: str, serial: str, timeout: float = 6.0) -> str:
    proc = _run(adb, "-s", serial, "get-state", timeout=timeout)
    if proc is None or proc.returncode != 0:
        return ""
    return _decode(proc.stdout).strip()


def _connect(adb: str, serial: str) -> bool:
    _run(adb, "connect", serial, timeout=8.0)
    return _state(adb, serial) == "device"


def _shell(adb: str, serial: str, *cmd: str, timeout: float = 10.0):
    return _run(adb, "-s", serial, "shell", *cmd, timeout=timeout)


def _checkpoint(control) -> None:
    if control is not None:
        control.checkpoint()


def _wait(seconds: float, control) -> None:
    """可被停止请求打断的短等待。"""
    deadline = time.monotonic() + max(0.0, float(seconds))
    while True:
        _checkpoint(control)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        time.sleep(min(0.1, remaining))


def _ready(adb: str, serial: str, control=None) -> bool:
    """ADB 在线、系统启动完成且包管理器可用。"""
    _checkpoint(control)
    if _state(adb, serial) != "device" and not _connect(adb, serial):
        return False
    _checkpoint(control)
    boot = _shell(adb, serial, "getprop", "sys.boot_completed", timeout=5.0)
    if boot is None or _decode(boot.stdout).strip() != "1":
        return False
    _checkpoint(control)
    pm = _shell(adb, serial, "pm", "path", "android", timeout=8.0)
    return pm is not None and pm.returncode == 0 and "package:" in _decode(pm.stdout)


def device_online(device: dict, control=None) -> bool:
    """模拟器当前是否已经在运行且 ADB 可用（只检查，不会触发启动）。"""
    serial = adb_serial(device)
    adb = find_adb(device)
    if not serial or not adb:
        return False
    return _ready(adb, serial, control)


def close_app(device: dict, package: str) -> bool:
    """强制停止设备内正在运行的 App。"""
    serial = adb_serial(device)
    adb = find_adb(device)
    if not serial or not adb:
        return False
    proc = _shell(adb, serial, "am", "force-stop", package, timeout=6.0)
    return proc is not None and proc.returncode == 0


def shutdown_device(device: dict, timeout: float = 12.0) -> tuple[bool, str]:
    """关闭模拟器并等待 ADB 离线，让模拟器回到自动化开始前的状态。"""
    ok, msg = _shutdown_simulator(device)
    if not ok:
        return False, msg
    serial = adb_serial(device)
    adb = find_adb(device)
    if serial and adb:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline and _state(adb, serial, timeout=3.0) == "device":
            time.sleep(0.5)
    return True, msg


def ensure_device(device: dict, timeout: float = 60.0, control=None) -> tuple[str | None, str]:
    """确保设备在线可用；未运行时先自动启动模拟器并等待就绪。返回 (adb 路径, 错误消息)。"""
    device = device if isinstance(device, dict) else {}
    _checkpoint(control)
    serial = adb_serial(device)
    if not serial:
        return None, "尚未保存模拟器设备信息：请先在全局设置 → 用户配置里获取当前设备"
    adb = find_adb(device)
    if not adb:
        return None, "未找到可用的 adb：模拟器目录和系统 PATH 中都没有 adb"
    if _ready(adb, serial, control):
        return adb, ""
    _checkpoint(control)
    ok, message = launch_device(device)
    if not ok:
        return None, message
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _ready(adb, serial, control):
            return adb, ""
        _wait(0.4, control)
    return None, "模拟器启动超时：未在预期时间内就绪"


def open_app(device: dict, package: str, *, timeout: float = 60.0, control=None) -> tuple[bool, str]:
    """在设备内打开指定包名的 App；设备未运行时先自动启动模拟器并等就绪。"""
    adb, err = ensure_device(device, timeout=timeout, control=control)
    if adb is None:
        return False, err
    serial = adb_serial(device)
    label = APP_LABELS.get(package, package)
    installed = _shell(adb, serial, "pm", "path", package, timeout=10.0)
    if installed is None or installed.returncode != 0 or "package:" not in _decode(installed.stdout):
        return False, f"模拟器内未安装应用：{label}"
    resolved = _shell(adb, serial, "cmd", "package", "resolve-activity", "--brief", package, timeout=10.0)
    lines = [ln.strip() for ln in _decode(resolved.stdout).splitlines() if ln.strip()] if resolved else []
    component = lines[-1] if lines else ""
    if "/" not in component:
        return False, f"无法解析应用启动入口：{label}"
    # 与桌面点击图标同样的 MAIN + LAUNCHER Intent，避免显式组件启动成为额外特征
    started = _shell(
        adb, serial, "am", "start",
        "-a", "android.intent.action.MAIN",
        "-c", "android.intent.category.LAUNCHER",
        "-n", component,
        timeout=15.0,
    )
    out = _decode((started.stdout or b"") + (started.stderr or b"")).strip() if started else ""
    if started is not None and started.returncode == 0 and "Error" not in out and (
        "Status: ok" in out or "Starting:" in out
    ):
        return True, f"已在模拟器中打开：{label}"
    tail = out.splitlines()[-1] if out else "请确认应用可正常启动"
    return False, f"打开 {label} 失败：{tail}"
