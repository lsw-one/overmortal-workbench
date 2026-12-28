"""设置模块页面组装：用户配置 / 外观（含二级侧栏）。"""
from __future__ import annotations

from PySide6.QtCore import QRectF, Qt, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QFont, QPainter

from liquid_glass import GlassSlider, painter as P

from ui.draw import LEFT_ALIGN, _glyph
from ui.layout import LAYOUT_MARGIN, RAIL_GAP
from ui.theme import GLASS_SLIDERS, MATERIALS, SoftButton, SoftCard, SoftInput

from .data import PAGE_HEADERS, PROFILE_FIELDS, SETTINGS_NAV
from .simulators import KIND_LABELS


class SettingsMixin:
    """设置模块：由 Proto 混入，所有方法通过 self 访问页面状态与控件列表。"""

    def _compose_settings_sidebar(self, rail_y, rail_h, controls, col, deep, tint, tint_amount, rail_w, side_w):
        side_x = LAYOUT_MARGIN + rail_w + RAIL_GAP
        side_y = rail_y

        def side_content(p: QPainter, inner: QRectF) -> None:
            _glyph(p, QRectF(inner.x(), inner.y(), 32, 32), "全", col["soft"], col["accent"], 15, radius=10)
            P.text(p, "全局设置", QRectF(inner.x() + 40, inner.y() - 1, max(40.0, inner.width() - 40), 20), 16,
                   col["text"], weight=QFont.Weight.Bold, align=LEFT_ALIGN)
            P.text(p, "全局配置", QRectF(inner.x() + 2, inner.y() + 48, 100, 16), 11, col["muted"],
                   align=LEFT_ALIGN)
            ver_y = inner.bottom() - 31.0
            P.text(p, "数据仅保存在本机", QRectF(inner.x(), ver_y + 8, inner.width(), 15), 11, col["muted"],
                   align=Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter)

        side = SoftCard(QRectF(side_x, side_y, side_w, rail_h), radius=30, content=side_content,
                        tint=tint, tint_amount=tint_amount)
        controls.append(side)

        btn_x = side_x + 12
        btn_w = side_w - 24
        start_y = side_y + 18 + 72
        for i, (key, name) in enumerate(SETTINGS_NAV):
            active = self.current_module == "settings" and self.settings_page == key
            btn = SoftButton(
                QRectF(btn_x, start_y + i * 46, btn_w, 38),
                name,
                tint=deep if active else QColor("#ffffff"),
                tint_amount=0.78 if active else 0.05,
                text_color=QColor("#ffffff") if active else col["text"],
                on_clicked=lambda k=key: self.show_settings_page(k),
                font_size=13.0,
            )
            controls.append(btn)

    def _compose_settings_profile(self, cx, cw, H, controls, col, accent, deep, tint, tint_amount):
        title, subtitle = PAGE_HEADERS["profile"]
        self._add_header(cx, cw, controls, col, tint, tint_amount, title, subtitle, None)

        card_y = 98.0
        field_top = 64.0
        field_pitch = 82.0
        input_h = 44.0
        card_h = field_top + field_pitch * (len(PROFILE_FIELDS) - 1) + 24.0 + input_h + 20.0

        def profile_content(p: QPainter, inner: QRectF) -> None:
            P.text(p, "账号与连接", QRectF(inner.x(), inner.y() + 8, 200, 24), 17, col["text"],
                   weight=QFont.Weight.DemiBold, align=LEFT_ALIGN)
            for i, (key, label, _ph, _pw) in enumerate(PROFILE_FIELDS):
                ly = inner.y() + (field_top - 20.0) + i * field_pitch
                P.text(p, label, QRectF(inner.x() + 2, ly, 240, 18), 12.5,
                       col["text"], weight=QFont.Weight.Medium, align=LEFT_ALIGN)

        controls.append(SoftCard(QRectF(cx, card_y, cw, card_h), radius=26, content=profile_content,
                                 tint=tint, tint_amount=tint_amount))
        self._tour_mark("settings_account", QRectF(cx, card_y, cw, card_h))
        input_w = min(460.0, cw - 44.0)
        for i, (key, _label, placeholder, is_password) in enumerate(PROFILE_FIELDS):
            iy = card_y + field_top + i * field_pitch + 24.0
            controls.append(SoftInput(
                QRectF(cx + 22, iy, input_w, input_h),
                text=self.profile[key],
                placeholder=placeholder,
                clearable=True,
                password=is_password,
                font_size=13.0,
                on_text_changed=lambda v, k=key: self.set_profile_field(k, v),
                tint=QColor("#ffffff"),
                tint_amount=0.05,
            ))

        # 模拟器设备：手动打开设备后点「获取当前设备」保存信息，下次直接「启动设备」
        mumu_y = card_y + card_h + 12.0
        mumu_h = 162.0
        saved = getattr(self, "simulator", {}) or {}
        status = getattr(self, "simulator_status", "")
        if saved:
            kind_label = KIND_LABELS.get(saved.get("kind", "mumu"), saved.get("kind", ""))
            device_name = saved.get("name") or f"实例 {saved.get('index', '')}"
            device_line = (f"已保存：{device_name}（{kind_label} · 实例 {saved.get('index', '')}） · "
                           f"ADB {saved.get('adb_host', '127.0.0.1')}:{saved.get('adb_port', '')}")
            path_line = saved.get("manager", "")
        else:
            device_line = "尚未获取：请先手动打开要启动的模拟器设备，再点击「获取当前设备」"
            path_line = ""

        def mumu_content(p: QPainter, inner: QRectF) -> None:
            P.text(p, "模拟器设备", QRectF(inner.x(), inner.y() + 8, 200, 24), 17, col["text"],
                   weight=QFont.Weight.DemiBold, align=LEFT_ALIGN)
            P.text(p, device_line, QRectF(inner.x() + 2, inner.y() + 50, inner.width() - 4, 18), 12.5,
                   col["text"] if saved else col["muted"], weight=QFont.Weight.Medium, align=LEFT_ALIGN)
            if path_line:
                P.text(p, path_line, QRectF(inner.x() + 2, inner.y() + 72, inner.width() - 4, 16), 11,
                       col["muted"], align=LEFT_ALIGN)
            if status:
                P.text(p, status, QRectF(inner.x() + 2, inner.y() + 96, inner.width() - 4, 18), 11.5,
                       col["accent"], weight=QFont.Weight.Medium, align=LEFT_ALIGN)

        controls.append(SoftCard(QRectF(cx, mumu_y, cw, mumu_h), radius=26, content=mumu_content,
                                 tint=tint, tint_amount=tint_amount))
        self._tour_mark("settings_simulator", QRectF(cx, mumu_y, cw, mumu_h))
        launch_btn = SoftButton(
            QRectF(cx + cw - 22 - 96, mumu_y + 18, 96, 34),
            "启动设备",
            tint=QColor("#ffffff"),
            tint_amount=0.05,
            text_color=col["text"],
            on_clicked=self.launch_simulator_device,
            font_size=12.5,
        )
        launch_btn.set_enabled(bool(saved))
        controls.append(launch_btn)
        get_device_rect = QRectF(cx + cw - 22 - 96 - 10 - 124, mumu_y + 18, 124, 34)
        controls.append(SoftButton(
            get_device_rect,
            "获取当前设备",
            tint=deep,
            tint_amount=0.85,
            text_color=QColor("#ffffff"),
            on_clicked=self.acquire_simulator_device,
            font_size=12.5,
        ))
        self._tour_mark("settings_get_device", get_device_rect)

        info_y = mumu_y + mumu_h + 12.0
        info_h = 166.0
        repo_url = "https://github.com/lsw-one/overmortal-workbench"

        def info_content(p: QPainter, inner: QRectF) -> None:
            center = Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter
            P.text(p, "关于", QRectF(inner.x(), inner.y() + 4, inner.width(), 22), 17, col["text"],
                   weight=QFont.Weight.DemiBold, align=center)
            P.text(p, "作者：lsw-one", QRectF(inner.x(), inner.y() + 34, inner.width(), 18), 12.5,
                   col["text"], weight=QFont.Weight.Medium, align=center)
            P.text(p, f"地址：{repo_url}", QRectF(inner.x(), inner.y() + 54, inner.width(), 18),
                   12.5, col["accent"], weight=QFont.Weight.Medium, align=center)
            P.text(p, "声明：本软件仅供学习交流与个人护肝使用，严禁商业盈利。",
                   QRectF(inner.x(), inner.y() + 80, inner.width(), 16), 11.5, col["muted"], align=center)
            P.text(p, "使用本软件产生的一切后果由使用者自行承担。",
                   QRectF(inner.x(), inner.y() + 99, inner.width(), 16), 11.5, col["muted"], align=center)

        controls.append(SoftCard(QRectF(cx, info_y, cw, info_h), radius=26, content=info_content,
                                 tint=tint, tint_amount=tint_amount))
        controls.append(SoftButton(
            QRectF(cx + cw - 22 - 112, info_y + 18, 112, 34),
            "打开 GitHub",
            tint=QColor("#ffffff"),
            tint_amount=0.05,
            text_color=col["text"],
            on_clicked=lambda: QDesktopServices.openUrl(QUrl(repo_url)),
            font_size=12.0,
        ))

        return None

    def _compose_settings(self, cx, cw, H, controls, col, accent, deep, tint, tint_amount):
        title, _subtitle = PAGE_HEADERS["settings"]
        self._add_header(cx, cw, controls, col, tint, tint_amount, title, None, None)

        mode_y = 98.0

        def mode_content(p: QPainter, inner: QRectF) -> None:
            P.text(p, "显示模式", QRectF(inner.x(), inner.y() + 8, 160, 24), 17, col["text"],
                   weight=QFont.Weight.DemiBold, align=LEFT_ALIGN)

        controls.append(SoftCard(QRectF(cx, mode_y, cw, 80), radius=26, content=mode_content,
                                 tint=tint, tint_amount=tint_amount))
        for i, (mode_key, label) in enumerate((("light", "浅色模式"), ("dark", "深色模式"))):
            active = self.mode == mode_key
            btn = SoftButton(
                QRectF(cx + cw - 22 - 256 + i * 132, mode_y + 20, 124, 40),
                f"{label}  ✓" if active else label,
                tint=deep if active else QColor("#ffffff"),
                tint_amount=0.85 if active else 0.05,
                text_color=QColor("#ffffff") if active else col["text"],
                on_clicked=lambda m=mode_key: self.set_theme_mode(m),
                font_size=12.5,
            )
            controls.append(btn)

        mat_y = mode_y + 80 + 12.0

        slider_rows = (len(GLASS_SLIDERS) + 1) // 2
        mat_card_h = 76.0 + 52.0 * (slider_rows + 1) + 8.0  # 背景透明度占一整行 + 下方 2×2 滑块
        col_gap = 32.0
        col_w = (cw - 44.0 - col_gap) / 2.0

        def slider_pos(i: int) -> tuple[float, float]:
            col_idx, row_idx = i % 2, i // 2
            return cx + 22 + col_idx * (col_w + col_gap), mat_y + 76 + 52 + row_idx * 52

        custom_bg = getattr(self, "backdrop_image", None) is not None

        def mat_content(p: QPainter, inner: QRectF) -> None:
            P.text(p, "材质质感", QRectF(inner.x(), inner.y() + 8, 160, 24), 17, col["text"],
                   weight=QFont.Weight.DemiBold, align=LEFT_ALIGN)
            if custom_bg:
                P.text(p, "背景色纱", QRectF(inner.x() + 2, inner.y() + 56.0, 200, 18), 12.5,
                       col["text"], weight=QFont.Weight.Medium, align=LEFT_ALIGN)
                P.text(p, "自定义背景图 · 背景透明度已锁定为 0", QRectF(inner.x() + 82, inner.y() + 56.0, 360, 18), 11,
                       col["muted"], align=LEFT_ALIGN)
            else:
                P.text(p, "背景透明度", QRectF(inner.x() + 2, inner.y() + 56.0, 200, 18), 12.5,
                       col["text"], weight=QFont.Weight.Medium, align=LEFT_ALIGN)
            for i, (key, label) in enumerate(GLASS_SLIDERS):
                col_idx, row_idx = i % 2, i // 2
                lx = inner.x() + col_idx * (col_w + col_gap) + 2
                ly = inner.y() + 56.0 + (row_idx + 1) * 52
                P.text(p, label, QRectF(lx, ly, 200, 18), 12.5,
                       col["text"], weight=QFont.Weight.Medium, align=LEFT_ALIGN)

        controls.append(SoftCard(QRectF(cx, mat_y, cw, mat_card_h), radius=26, content=mat_content,
                                 tint=tint, tint_amount=tint_amount))
        self._tour_mark("settings_appearance", QRectF(cx, mat_y, cw, mat_card_h))
        for i, (mat_key, label) in enumerate(MATERIALS):
            active = self.material == mat_key
            btn = SoftButton(
                QRectF(cx + cw - 22 - 370 + i * 126, mat_y + 20, 118, 40),
                f"{label}  ✓" if active else label,
                tint=deep if active else QColor("#ffffff"),
                tint_amount=0.85 if active else 0.05,
                text_color=QColor("#ffffff") if active else col["text"],
                on_clicked=lambda m=mat_key: self.set_material(m),
                font_size=12.5,
            )
            controls.append(btn)
        if custom_bg:
            controls.append(GlassSlider(
                QRectF(cx + 22, mat_y + 76 + 26, cw - 44.0, 12),
                value=self.glass_params.get("backdrop_veil", 50.0),
                minimum=0.0,
                maximum=100.0,
                step=1.0,
                track_h=10.0,
                color=accent,
                on_value_changed=lambda v: self.set_glass_param("backdrop_veil", v),
            ))
        else:
            controls.append(GlassSlider(
                QRectF(cx + 22, mat_y + 76 + 26, cw - 44.0, 12),
                value=self.glass_params["backdrop"],
                minimum=0.0,
                maximum=100.0,
                step=1.0,
                track_h=10.0,
                color=accent,
                on_value_changed=lambda v: self.set_glass_param("backdrop", v),
            ))
        for i, (key, label) in enumerate(GLASS_SLIDERS):
            sx, sy = slider_pos(i)
            controls.append(GlassSlider(
                QRectF(sx, sy + 26, col_w, 12),
                value=self.glass_params[key],
                minimum=0.0,
                maximum=100.0,
                step=1.0,
                track_h=10.0,
                color=accent,
                on_value_changed=lambda v, k=key: self.set_glass_param(k, v),
            ))

        bg_y = mat_y + mat_card_h + 12.0
        bg_card_h = 132.0

        def bg_content(p: QPainter, inner: QRectF) -> None:
            P.text(p, "背景图", QRectF(inner.x(), inner.y() + 8, 160, 24), 17, col["text"],
                   weight=QFont.Weight.DemiBold, align=LEFT_ALIGN)
            if custom_bg:
                status = "当前：自定义背景图（背景透明度已锁定为 0）"
                hint = "上方「背景色纱」可调节纱层浓度改善文字清晰度；恢复内置背景后背景透明度可自由调节"
            else:
                status = f"当前：内置{'浅色' if self.mode == 'light' else '深色'}背景"
                hint = "选择图片后可拖动、缩放裁剪预览；使用自定义背景图时背景透明度固定为 0"
            P.text(p, status, QRectF(inner.x() + 2, inner.y() + 48, max(120.0, inner.width() - 290), 18), 12.5,
                   col["text"], weight=QFont.Weight.Medium, align=LEFT_ALIGN)
            P.text(p, hint, QRectF(inner.x() + 2, inner.y() + 72, inner.width() - 4, 16), 11,
                   col["muted"], align=LEFT_ALIGN)

        controls.append(SoftCard(QRectF(cx, bg_y, cw, bg_card_h), radius=26, content=bg_content,
                                 tint=tint, tint_amount=tint_amount))
        choose_w, reset_w = 112.0, 132.0
        choose_x = cx + cw - 22 - choose_w
        reset_x = choose_x - 10 - reset_w
        choose_btn = SoftButton(
            QRectF(choose_x, bg_y + 20, choose_w, 38),
            "选择图片…",
            tint=deep,
            tint_amount=0.85,
            text_color=QColor("#ffffff"),
            on_clicked=self.choose_backdrop_image,
            font_size=12.5,
        )
        reset_btn = SoftButton(
            QRectF(reset_x, bg_y + 20, reset_w, 38),
            "恢复内置背景",
            tint=QColor("#ffffff"),
            tint_amount=0.05,
            text_color=col["text"],
            on_clicked=self.reset_backdrop_image,
            font_size=12.5,
        )
        reset_btn.set_enabled(custom_bg)
        controls.append(reset_btn)
        controls.append(choose_btn)

        shot_y = bg_y + bg_card_h + 12.0
        shot_card_h = 108.0
        allow_shot = bool(getattr(self, "capture_allowed", False))

        def shot_content(p: QPainter, inner: QRectF) -> None:
            P.text(p, "窗口截图", QRectF(inner.x(), inner.y() + 4, 160, 24), 17, col["text"],
                   weight=QFont.Weight.DemiBold, align=LEFT_ALIGN)
            if allow_shot:
                line1 = "已允许窗口被截图/录屏：玻璃背景冻结为最后一帧干净桌面画面"
                line2 = "桌面后方内容变化不会刷新，重新切换开关可重抓背景"
            else:
                line1 = "当前窗口对截屏隐身（玻璃实时折射桌面）；开启后截图/录屏"
                line2 = "工具可正常捕获本窗口，但玻璃背景不再随桌面实时刷新"
            P.text(p, line1, QRectF(inner.x() + 2, inner.y() + 32, max(120.0, inner.width() - 290), 16), 11.5,
                   col["text"], weight=QFont.Weight.Medium, align=LEFT_ALIGN)
            P.text(p, line2, QRectF(inner.x() + 2, inner.y() + 52, inner.width() - 4, 16), 11.5,
                   col["text"], weight=QFont.Weight.Medium, align=LEFT_ALIGN)

        controls.append(SoftCard(QRectF(cx, shot_y, cw, shot_card_h), radius=26, content=shot_content,
                                 tint=tint, tint_amount=tint_amount))
        for i, (flag, label) in enumerate(((False, "对截屏隐身"), (True, "允许被截图"))):
            active = allow_shot == flag
            btn = SoftButton(
                QRectF(cx + cw - 22 - 256 + i * 132, shot_y + 20, 124, 40),
                f"{label}  ✓" if active else label,
                tint=deep if active else QColor("#ffffff"),
                tint_amount=0.85 if active else 0.05,
                text_color=QColor("#ffffff") if active else col["text"],
                on_clicked=lambda a=flag: self.set_capture_allowed(a),
                font_size=12.5,
            )
            controls.append(btn)

        return None
