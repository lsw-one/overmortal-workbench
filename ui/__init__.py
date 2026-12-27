"""共享 UI 层：字体/绘制辅助、布局常量、主题材质、GlassScene 补丁、窗口与 DWM 亚克力。"""
from __future__ import annotations

# 导入即安装全局补丁（字体加粗在前，玻璃着色器/运行时补丁在后）
from . import draw, glass, layout, theme, window  # noqa: F401
