"""Daily 根目录 config.json 的合并读写：各模块只更新自己的段落，保留其它数据（如 profile）。"""
from __future__ import annotations

import json
import sys
from pathlib import Path


def _app_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[1]


CONFIG_PATH = _app_root() / "config.json"


def read_config() -> dict:
    try:
        data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write_config(data: dict) -> None:
    tmp = CONFIG_PATH.with_name(CONFIG_PATH.name + ".tmp")
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(CONFIG_PATH)
    except OSError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def load_theme() -> str:
    """上次选择的深浅色模式，缺省为深色。"""
    ui = read_config().get("ui")
    theme = ui.get("theme") if isinstance(ui, dict) else None
    return theme if theme in ("light", "dark") else "dark"


def save_theme(theme: str) -> None:
    data = read_config()
    ui = data.get("ui") if isinstance(data.get("ui"), dict) else {}
    ui["theme"] = "light" if theme == "light" else "dark"
    data["ui"] = ui
    write_config(data)


MATERIAL_DEFAULT = "liquid"


def load_material() -> str:
    """上次选择的材质质感（liquid / frosted / acrylic），缺省为液态玻璃。"""
    ui = read_config().get("ui")
    material = ui.get("material") if isinstance(ui, dict) else None
    return material if material in ("liquid", "frosted", "acrylic") else MATERIAL_DEFAULT


def save_material(material: str) -> None:
    data = read_config()
    ui = data.get("ui") if isinstance(data.get("ui"), dict) else {}
    ui["material"] = material if material in ("liquid", "frosted", "acrylic") else MATERIAL_DEFAULT
    data["ui"] = ui
    write_config(data)


def load_allow_capture() -> bool:
    """是否允许窗口被截图/录屏（开启时玻璃背景冻结为最后一帧干净桌面画面）。"""
    ui = read_config().get("ui")
    return bool(ui.get("allow_capture")) if isinstance(ui, dict) else False


def save_allow_capture(allow: bool) -> None:
    data = read_config()
    ui = data.get("ui") if isinstance(data.get("ui"), dict) else {}
    ui["allow_capture"] = bool(allow)
    data["ui"] = ui
    write_config(data)


GLASS_DEFAULT = 50.0
GLASS_PARAM_KEYS = ("alpha", "rim", "frost", "shadow")


def _glass_value(raw: object) -> float:
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return GLASS_DEFAULT
    return max(0.0, min(100.0, value))


def load_glass_params() -> dict[str, float]:
    """外观页四个玻璃滑块（0..100，50 为默认），缺省全部 50。"""
    ui = read_config().get("ui")
    raw = ui.get("glass") if isinstance(ui, dict) else None
    stored = raw if isinstance(raw, dict) else {}
    return {key: _glass_value(stored.get(key)) for key in GLASS_PARAM_KEYS}


def save_glass_params(params: dict) -> None:
    data = read_config()
    ui = data.get("ui") if isinstance(data.get("ui"), dict) else {}
    ui["glass"] = {key: round(_glass_value(params.get(key)), 1) for key in GLASS_PARAM_KEYS}
    data["ui"] = ui
    write_config(data)


BACKDROP_DEFAULT = 0.0


def load_backdrop() -> float:
    """外观页「背景透明度」滑块（0 = 纯色不透明，100 = 全透明），缺省 0。"""
    ui = read_config().get("ui")
    raw = ui.get("backdrop_transparency") if isinstance(ui, dict) else None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return BACKDROP_DEFAULT
    return max(0.0, min(100.0, value))


def save_backdrop(value: float) -> None:
    data = read_config()
    ui = data.get("ui") if isinstance(data.get("ui"), dict) else {}
    ui["backdrop_transparency"] = round(max(0.0, min(100.0, float(value))), 1)
    data["ui"] = ui
    write_config(data)


BACKDROP_VEIL_DEFAULT = 50.0


def load_backdrop_veil() -> float:
    """自定义背景图上的主题色纱强度（0 = 不叠加，100 = 完全盖住背景图），缺省 50。"""
    ui = read_config().get("ui")
    raw = ui.get("backdrop_veil") if isinstance(ui, dict) else None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return BACKDROP_VEIL_DEFAULT
    return max(0.0, min(100.0, value))


def save_backdrop_veil(value: float) -> None:
    data = read_config()
    ui = data.get("ui") if isinstance(data.get("ui"), dict) else {}
    ui["backdrop_veil"] = round(max(0.0, min(100.0, float(value))), 1)
    data["ui"] = ui
    write_config(data)


BACKDROP_IMAGE_REL = "assets/backdrop.jpg"


def backdrop_abs_path(rel: str) -> Path:
    return CONFIG_PATH.parent / rel


def load_backdrop_image() -> str | None:
    """自选背景图的相对路径（相对 Daily 根目录）；文件不存在或非法时返回 None。"""
    ui = read_config().get("ui")
    rel = ui.get("backdrop_image") if isinstance(ui, dict) else None
    if not isinstance(rel, str) or not rel.strip():
        return None
    root = CONFIG_PATH.parent.resolve()
    path = backdrop_abs_path(rel)
    try:
        resolved = path.resolve()
        if not resolved.is_relative_to(root) or not resolved.is_file():
            return None
    except OSError:
        return None
    return rel


def load_backdrop_restore() -> float:
    """应用自选背景图之前的「背景透明度」值，用于恢复内置背景时还原。"""
    ui = read_config().get("ui")
    raw = ui.get("backdrop_transparency_restore") if isinstance(ui, dict) else None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return BACKDROP_DEFAULT
    return max(0.0, min(100.0, value))


def save_custom_backdrop(rel: str, prev_transparency: float) -> None:
    """保存自选背景图配置：背景透明度强制写为 0，并记住恢复值。"""
    data = read_config()
    ui = data.get("ui") if isinstance(data.get("ui"), dict) else {}
    ui["backdrop_image"] = rel
    ui["backdrop_transparency"] = 0.0
    ui["backdrop_transparency_restore"] = round(max(0.0, min(100.0, float(prev_transparency))), 1)
    data["ui"] = ui
    write_config(data)


def clear_custom_backdrop(restore: float) -> None:
    """清除自选背景图配置并还原应用前的背景透明度。"""
    data = read_config()
    ui = data.get("ui") if isinstance(data.get("ui"), dict) else {}
    ui.pop("backdrop_image", None)
    ui.pop("backdrop_transparency_restore", None)
    ui["backdrop_transparency"] = round(max(0.0, min(100.0, float(restore))), 1)
    data["ui"] = ui
    write_config(data)


def load_onboarding_done() -> bool:
    """首次启动的新手引导是否已看过（完成或跳过都会记为已看过）。"""
    ui = read_config().get("ui")
    return bool(ui.get("onboarding_done")) if isinstance(ui, dict) else False


def save_onboarding_done() -> None:
    data = read_config()
    ui = data.get("ui") if isinstance(data.get("ui"), dict) else {}
    ui["onboarding_done"] = True
    data["ui"] = ui
    write_config(data)
