"""设置模块数据：二级菜单项、用户配置字段、页面标题。"""
from __future__ import annotations

SETTINGS_NAV = (
    ("profile", "用户配置"),
    ("appearance", "外观"),
)
PROFILE_FIELDS = (
    ("account", "用户账户", "请输入账号", False),
    ("password", "密码", "请输入密码", True),
)
PAGE_HEADERS = {
    "settings": ("外观", "给游戏日常换一身舒服的光线。外观偏好由所有模块共用，自动保存在本机。"),
    "profile": ("用户配置", None),
}
