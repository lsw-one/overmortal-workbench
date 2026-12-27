"""模拟器设备信息获取与启动（MuMu / 雷电 / 夜神 / 逍遥 / BlueStacks）。

获取：用户手动打开一次模拟器设备后，自动定位各模拟器的管理器（已保存路径 → 正在运行的
模拟器进程 → 注册表卸载项 → 常见安装位置），列出其中正在运行的实例并保存
类型 / 管理器路径 / 实例索引 / 名称 / ADB 地址端口。下次启动直接用保存的信息调用对应
模拟器的启动命令。换电脑时重新手动打开一次并点获取即可覆盖旧路径。
"""
from __future__ import annotations

import ctypes
import json
import os
import re
import socket
import subprocess
import sys
from pathlib import Path

_CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0
KIND_LABELS = {"mumu": "MuMu", "ld": "雷电", "nox": "夜神", "memu": "逍遥", "bluestacks": "BlueStacks"}


def _run(manager: str, *args: str, timeout: float = 15.0) -> subprocess.CompletedProcess | None:
    try:
        return subprocess.run(
            [manager, *args], capture_output=True, timeout=timeout, creationflags=_CREATE_NO_WINDOW
        )
    except (OSError, subprocess.SubprocessError):
        return None


def _decode(raw: bytes) -> str:
    for enc in ("utf-8", "mbcs", "gbk"):
        try:
            return raw.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", "replace")


def _json_of(proc: subprocess.CompletedProcess | None) -> dict | None:
    if proc is None:
        return None
    try:
        data = json.loads(_decode(proc.stdout))
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _tcp_open(port: int, host: str = "127.0.0.1", timeout: float = 0.15) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _index_num(index: str) -> int:
    return int(index) if index.isdigit() else 10**6


# ---------------- 进程与注册表发现 ----------------
class _PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", ctypes.c_uint),
        ("cntUsage", ctypes.c_uint),
        ("th32ProcessID", ctypes.c_uint),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", ctypes.c_uint),
        ("cntThreads", ctypes.c_uint),
        ("th32ParentProcessID", ctypes.c_uint),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", ctypes.c_uint),
        ("szExeFile", ctypes.c_wchar * 260),
    ]


def _exe_path(k32, pid: int) -> str | None:
    k32.OpenProcess.argtypes = [ctypes.c_uint, ctypes.c_int, ctypes.c_uint]
    k32.OpenProcess.restype = ctypes.c_void_p
    handle = k32.OpenProcess(0x1000, 0, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        k32.QueryFullProcessImageNameW.argtypes = [
            ctypes.c_void_p, ctypes.c_uint, ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_uint),
        ]
        k32.QueryFullProcessImageNameW.restype = ctypes.c_int
        buf = ctypes.create_unicode_buffer(1024)
        size = ctypes.c_uint(1024)
        if k32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return buf.value
    finally:
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        k32.CloseHandle.restype = ctypes.c_int
        k32.CloseHandle(handle)
    return None


def _simulator_process_paths(keywords: tuple[str, ...]) -> list[str]:
    """正在运行的模拟器相关进程可执行文件路径。"""
    if sys.platform != "win32":
        return []
    try:
        k32 = ctypes.windll.kernel32
        k32.CreateToolhelp32Snapshot.argtypes = [ctypes.c_uint, ctypes.c_uint]
        k32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
        k32.Process32FirstW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_PROCESSENTRY32W)]
        k32.Process32FirstW.restype = ctypes.c_int
        k32.Process32NextW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_PROCESSENTRY32W)]
        k32.Process32NextW.restype = ctypes.c_int
        snap = k32.CreateToolhelp32Snapshot(0x00000002, 0)  # TH32CS_SNAPPROCESS
        if not snap or snap == ctypes.c_void_p(-1).value:
            return []
        paths: list[str] = []
        try:
            entry = _PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
            ok = k32.Process32FirstW(snap, ctypes.byref(entry))
            while ok:
                name = entry.szExeFile.lower()
                if any(k in name for k in keywords):
                    path = _exe_path(k32, entry.th32ProcessID)
                    if path and path not in paths:
                        paths.append(path)
                ok = k32.Process32NextW(snap, ctypes.byref(entry))
        finally:
            k32.CloseHandle.argtypes = [ctypes.c_void_p]
            k32.CloseHandle(snap)
        return paths
    except Exception:  # noqa: BLE001 - 进程枚举失败时回退其它发现方式
        return []


def _registry_entries() -> list[tuple[str, str]]:
    """(小写 DisplayName, InstallLocation) 列表，用于按名称找模拟器安装目录。"""
    if sys.platform != "win32":
        return []
    import winreg

    found: list[tuple[str, str]] = []
    for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                key = winreg.OpenKey(
                    root, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall", 0, winreg.KEY_READ | view
                )
            except OSError:
                continue
            with key:
                i = 0
                while True:
                    try:
                        sub_name = winreg.EnumKey(key, i)
                    except OSError:
                        break
                    i += 1
                    try:
                        with winreg.OpenKey(key, sub_name) as sub:
                            try:
                                name, _ = winreg.QueryValueEx(sub, "DisplayName")
                            except OSError:
                                continue
                            try:
                                loc, _ = winreg.QueryValueEx(sub, "InstallLocation")
                            except OSError:
                                loc = ""
                            if loc:
                                found.append((str(name).lower(), str(loc)))
                    except OSError:
                        continue
    return found


# ---------------- 各模拟器实例列表（仅返回正在运行的实例） ----------------
def _mumu_port_from_config(manager: str, index: str) -> str:
    """运行中的 info 缺少 adb_port 时，从实例 vm_config.json 读取静态端口。"""
    base = Path(manager).resolve().parent.parent
    cfg = base / "vms" / f"MuMuPlayer-12.0-{index}" / "configs" / "vm_config.json"
    try:
        data = json.loads(cfg.read_text(encoding="utf-8", errors="replace"))
        return str(data["vm"]["nat"]["port_forward"]["adb"]["host_port"])
    except (OSError, ValueError, KeyError, TypeError):
        return ""


def _list_mumu(manager: str) -> list[dict]:
    data = _json_of(_run(manager, "info", "-v", "all"))
    if not data:
        return []
    out = []
    for key, info in data.items():
        if not isinstance(info, dict) or not info.get("is_android_started"):
            continue
        index = str(info.get("index", key))
        port = str(info.get("adb_port") or _mumu_port_from_config(manager, index) or "")
        out.append({
            "index": index,
            "name": str(info.get("name") or ""),
            "adb_host": str(info.get("adb_host_ip") or "127.0.0.1"),
            "adb_port": port,
        })
    return out


def _list_ld(manager: str) -> list[dict]:
    """雷电 ldconsole list2：index,title,topWnd,android_started,...（第 4 列为运行标记）。"""
    proc = _run(manager, "list2")
    if proc is None or proc.returncode != 0:
        return []
    out = []
    for line in _decode(proc.stdout).splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 4 or not parts[0].isdigit():
            continue
        if parts[3] not in ("1", "true", "True"):
            continue
        out.append({
            "index": parts[0],
            "name": parts[1],
            "adb_host": "127.0.0.1",
            "adb_port": str(5555 + 2 * int(parts[0])),  # 雷电默认 adb 端口：5555、5557、5559…
        })
    return out


def _nox_port(index: str) -> int:
    n = int(index) if index.isdigit() else 0
    return 62001 if n == 0 else 62024 + n  # 夜神默认 adb 端口：首台 62001，后续 62025、62026…


def _list_nox(manager: str) -> list[dict]:
    """夜神 NoxConsole list 只列实例（index,title）不给运行状态，用 adb 端口探测判断。"""
    proc = _run(manager, "list")
    if proc is None or proc.returncode != 0:
        return []
    out = []
    for line in _decode(proc.stdout).splitlines():
        if "," not in line:
            continue
        index, title = line.strip().split(",", 1)
        index = index.strip()
        if not index.isdigit():
            continue
        port = _nox_port(index)
        if not _tcp_open(port):
            continue
        out.append({"index": index, "name": title.strip(), "adb_host": "127.0.0.1", "adb_port": str(port)})
    return out


def _list_memu(manager: str) -> list[dict]:
    """逍遥 memuc listvms 列出实例名（逗号/空白分隔），用 adb 端口探测判断运行状态。"""
    proc = _run(manager, "listvms")
    if proc is None or proc.returncode != 0:
        return []
    names = [tok.strip('"') for tok in re.split(r"[,\s]+", _decode(proc.stdout).strip()) if tok.strip('"')]
    out = []
    for i, name in enumerate(names):
        port = 21503 + 10 * i  # 逍遥默认 adb 端口：首台 21503，后续每台 +10
        if not _tcp_open(port):
            continue
        out.append({"index": name, "name": name, "adb_host": "127.0.0.1", "adb_port": str(port)})
    return out


_BSTACKS_CONF_RE = re.compile(r'^bst\.instance\.([^.=]+)\.adb_port\s*=\s*"?(\d+)"?')


def _bluestacks_instances() -> list[tuple[str, str]]:
    program_data = os.environ.get("ProgramData", r"C:\ProgramData")
    for folder in ("BlueStacks_nxt", "BlueStacks"):
        conf = Path(program_data) / folder / "bluestacks.conf"
        try:
            text = conf.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        out = []
        for line in text.splitlines():
            m = _BSTACKS_CONF_RE.match(line.strip())
            if m:
                out.append((m.group(1), m.group(2)))
        if out:
            return out
    return []


def _list_bluestacks(_manager: str) -> list[dict]:
    """BlueStacks 从 bluestacks.conf 读取实例与 adb 端口，用端口探测判断运行状态。"""
    out = []
    for name, port in _bluestacks_instances():
        if not _tcp_open(int(port)):
            continue
        out.append({"index": name, "name": name, "adb_host": "127.0.0.1", "adb_port": port})
    return out


# ---------------- 模拟器发现规格表 ----------------
# proc: 进程名小写子串；reg: 注册表 DisplayName 小写子串；dirs: 相对各盘符根目录的常见安装目录
_KINDS: dict[str, dict] = {
    "mumu": {
        "label": "MuMu",
        "managers": ("MuMuManager.exe",),
        "subdirs": ("", "nx_main", "shell"),
        "proc": ("mumu", "nemu"),
        "reg": ("mumu",),
        "dirs": (
            "Program Files/Netease/MuMuPlayer-12.0",
            "Program Files (x86)/Netease/MuMuPlayer-12.0",
            "Program Files/Netease/MuMuPlayerGlobal-12.0",
            "Netease/MuMuPlayer-12.0",
        ),
        "list": _list_mumu,
    },
    "ld": {
        "label": "雷电",
        "managers": ("ldconsole.exe", "dnconsole.exe"),
        "subdirs": ("",),
        "proc": ("dnplayer", "dnmultiplayer", "ldconsole", "dnconsole", "ldplayer"),
        "reg": ("ldplayer", "雷电"),
        "dirs": (
            "LDPlayer/LDPlayer9",
            "LDPlayer/LDPlayer4.0",
            "Program Files/LDPlayer/LDPlayer9",
            "Program Files (x86)/LDPlayer/LDPlayer9",
            "leidian/LDPlayer9",
        ),
        "list": _list_ld,
    },
    "nox": {
        "label": "夜神",
        "managers": ("NoxConsole.exe",),
        "subdirs": ("", "bin"),
        "proc": ("nox",),
        "reg": ("nox", "夜神"),
        "dirs": (
            "Program Files/Nox/bin",
            "Program Files (x86)/Nox/bin",
            "Nox/bin",
        ),
        "list": _list_nox,
    },
    "memu": {
        "label": "逍遥",
        "managers": ("memuc.exe",),
        "subdirs": ("",),
        "proc": ("memu",),
        "reg": ("memu", "逍遥"),
        "dirs": (
            "Program Files/Microvirt/MEmu",
            "Program Files (x86)/Microvirt/MEmu",
            "Microvirt/MEmu",
            "MEmu",
        ),
        "list": _list_memu,
    },
    "bluestacks": {
        "label": "BlueStacks",
        "managers": ("HD-Player.exe",),
        "subdirs": ("",),
        "proc": ("hd-player", "bluestacks"),
        "reg": ("bluestacks",),
        "dirs": (
            "Program Files/BlueStacks_nxt",
            "Program Files (x86)/BlueStacks_nxt",
            "BlueStacks_nxt",
            "Program Files/BlueStacks",
            "BlueStacks",
        ),
        "list": _list_bluestacks,
    },
}
_ALL_PROC_KEYWORDS = tuple({k for spec in _KINDS.values() for k in spec["proc"]})


def _kind_managers(
    kind: str, spec: dict, saved: dict, proc_paths: list[str], reg_entries: list[tuple[str, str]]
) -> list[str]:
    out: list[str] = []

    def add_dir(directory: Path) -> None:
        for sub in spec["subdirs"]:
            base = directory / sub if sub else directory
            for fname in spec["managers"]:
                cand = base / fname
                try:
                    if cand.is_file() and str(cand) not in out:
                        out.append(str(cand))
                except OSError:
                    pass

    if saved.get("kind", "mumu") == kind and saved.get("manager"):
        saved_path = str(saved["manager"])
        if os.path.isfile(saved_path) and saved_path not in out:
            out.append(saved_path)
    for exe in proc_paths:
        p = Path(exe)
        for directory in (p.parent, p.parent.parent, p.parent.parent.parent):
            add_dir(directory)
    for name, loc in reg_entries:
        if any(k in name for k in spec["reg"]):
            add_dir(Path(loc))
    for drive in "CDEFGHIJ":
        root = f"{drive}:\\"
        if not os.path.isdir(root):
            continue
        for rel in spec["dirs"]:
            add_dir(Path(root) / rel)
    return out


def _launch_args(kind: str, device: dict) -> list[str] | None:
    index = str(device.get("index") or "")
    name = str(device.get("name") or "")
    if kind == "mumu":
        return ["control", "-v", index, "launch"] if index else None
    if kind == "ld":
        return ["launch", "--index", index] if index else None
    if kind == "nox":
        return ["launch", f"-name:{name}"] if name else None
    if kind == "memu":
        return ["start", "-n", index or name] if (index or name) else None
    if kind == "bluestacks":
        return ["--instance", index] if index else None
    return None


def _shutdown_args(kind: str, device: dict) -> list[str] | None:
    index = str(device.get("index") or "")
    name = str(device.get("name") or "")
    if kind == "mumu":
        return ["control", "-v", index, "shutdown"] if index else None
    if kind == "ld":
        return ["quit", "--index", index] if index else None
    if kind == "nox":
        return ["quit", f"-name:{name}"] if name else None
    if kind == "memu":
        return ["stop", "-n", index or name] if (index or name) else None
    if kind == "bluestacks":
        return ["--instance", index, "--stop"] if index else None
    return None


# ---------------- 对外接口 ----------------
def acquire_device(saved: dict, preferred_port: str = "") -> tuple[dict | None, str]:
    saved = saved if isinstance(saved, dict) else {}
    proc_paths = _simulator_process_paths(_ALL_PROC_KEYWORDS)
    reg_entries = _registry_entries()
    devices: list[dict] = []
    any_manager = False
    for kind, spec in _KINDS.items():
        kind_procs = [p for p in proc_paths if any(k in Path(p).name.lower() for k in spec["proc"])]
        for manager in _kind_managers(kind, spec, saved, kind_procs, reg_entries):
            any_manager = True
            items = []
            try:
                items = spec["list"](manager)
            except Exception:  # noqa: BLE001 - 单个模拟器解析失败不影响其它模拟器
                items = []
            items.sort(key=lambda item: _index_num(str(item.get("index", ""))))
            for item in items:
                if not isinstance(item, dict) or not item.get("index"):
                    continue
                devices.append({
                    "kind": kind,
                    "manager": manager,
                    "index": str(item.get("index", "")),
                    "name": str(item.get("name") or ""),
                    "adb_host": str(item.get("adb_host") or "127.0.0.1"),
                    "adb_port": str(item.get("adb_port") or ""),
                })
    if not devices:
        if not any_manager:
            return None, "未找到模拟器管理器：请先手动打开一次模拟器设备再点获取"
        return None, "当前没有已启动的模拟器设备：请先手动打开模拟器设备再点获取"
    if len(devices) > 1 and preferred_port:
        # 多台同时运行：优先当前配置的 ADB 端口对应的设备
        for d in devices:
            if d["adb_port"] == str(preferred_port):
                devices = [d]
                break
    if len(devices) > 1 and saved.get("kind") and saved.get("index"):
        for d in devices:
            if d["kind"] == saved.get("kind") and d["index"] == str(saved.get("index")):
                devices = [d]
                break
    device = devices[0]
    kind_label = KIND_LABELS.get(device["kind"], device["kind"])
    label = device["name"] or f"实例 {device['index']}"
    tail = f" · ADB {device['adb_host']}:{device['adb_port']}" if device["adb_port"] else ""
    return device, f"已获取并保存：{label}（{kind_label} · 实例 {device['index']}）{tail}"


def launch_device(device: dict) -> tuple[bool, str]:
    device = device if isinstance(device, dict) else {}
    kind = str(device.get("kind") or "mumu")
    spec = _KINDS.get(kind)
    manager = str(device.get("manager") or "")
    index = str(device.get("index") or "")
    if spec is None or not manager or not index or not os.path.isfile(manager):
        return False, "保存的模拟器启动器路径不存在：请手动打开模拟器后重新获取设备"
    args = _launch_args(kind, device)
    if args is None:
        return False, "保存的设备信息不完整：请重新获取设备"
    proc = _run(manager, *args)
    if proc is None:
        return False, f"启动 {spec['label']} 失败：无法运行模拟器管理器"
    data = _json_of(proc)
    label = str(device.get("name") or f"实例 {index}")
    if proc.returncode == 0 and (not isinstance(data, dict) or data.get("errcode", 0) == 0):
        return True, f"已发起启动：{label}（{spec['label']} · 实例 {index}），模拟器就绪约需十几秒"
    msg = str(data.get("errmsg") or "") if isinstance(data, dict) else ""
    if not msg:
        raw = _decode((proc.stderr or b"") + b" " + (proc.stdout or b"")).strip()
        msg = raw.splitlines()[0] if raw else ""
    return False, f"启动失败：{msg or '请确认模拟器可用'}"


def shutdown_device(device: dict) -> tuple[bool, str]:
    """关闭正在运行的模拟器实例（与 launch_device 对称）。返回 (是否成功, 消息)。"""
    device = device if isinstance(device, dict) else {}
    kind = str(device.get("kind") or "mumu")
    spec = _KINDS.get(kind)
    manager = str(device.get("manager") or "")
    index = str(device.get("index") or "")
    if spec is None or not manager or not index or not os.path.isfile(manager):
        return False, "保存的模拟器启动器路径不存在：无法关闭模拟器"
    args = _shutdown_args(kind, device)
    if args is None:
        return False, "保存的设备信息不完整：无法关闭模拟器"
    proc = _run(manager, *args, timeout=30.0)
    if proc is None:
        return False, f"关闭 {spec['label']} 失败：无法运行模拟器管理器"
    data = _json_of(proc)
    label = str(device.get("name") or f"实例 {index}")
    if proc.returncode == 0 and (not isinstance(data, dict) or data.get("errcode", 0) == 0):
        return True, f"已关闭模拟器：{label}"
    msg = str(data.get("errmsg") or "") if isinstance(data, dict) else ""
    if not msg:
        raw = _decode((proc.stderr or b"") + b" " + (proc.stdout or b"")).strip()
        msg = raw.splitlines()[0] if raw else ""
    return False, f"关闭模拟器失败：{msg or '请确认模拟器状态'}"
