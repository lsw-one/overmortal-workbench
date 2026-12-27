"""用户配置本地持久化：读写 Daily 根目录 config.json 的 profile 段。"""
from __future__ import annotations

from ..config_store import CONFIG_PATH, read_config, write_config
from .data import PROFILE_FIELDS


def load_profile() -> dict[str, str]:
    values = {key: "" for key, *_rest in PROFILE_FIELDS}
    profile = read_config().get("profile")
    if isinstance(profile, dict):
        for key in values:
            raw = profile.get(key, "")
            values[key] = raw if isinstance(raw, str) else str(raw)
    return values


def save_profile(profile: dict[str, str]) -> None:
    data = read_config()
    data["profile"] = {key: str(profile.get(key, "")) for key, *_rest in PROFILE_FIELDS}
    write_config(data)


SIMULATOR_FIELDS = ("kind", "manager", "index", "name", "adb_host", "adb_port")


def load_simulator() -> dict[str, str]:
    """已保存的模拟器设备信息（配置的 simulator 段，兼容早期只支持 MuMu 时的 mumu 段）。"""
    data = read_config()
    section = data.get("simulator")
    legacy = not isinstance(section, dict)
    if legacy:
        section = data.get("mumu")
    if not isinstance(section, dict):
        return {}
    device = {key: str(section[key]) for key in SIMULATOR_FIELDS if section.get(key) not in (None, "")}
    if legacy and "kind" not in device:
        device["kind"] = "mumu"
    return device


def save_simulator(device: dict[str, str]) -> None:
    data = read_config()
    data["simulator"] = {key: str(device.get(key, "")) for key in SIMULATOR_FIELDS}
    data.pop("mumu", None)
    write_config(data)
