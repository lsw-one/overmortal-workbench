"""新手引导步骤：每步自动跳转到对应页面并框定目标控件（target 由各页面组装时登记）。"""
from __future__ import annotations

TOUR_STEPS = (
    {
        "key": "welcome",
        "title": "欢迎使用 Aether",
        "body": "Aether 把一念逍遥的日常福利与托管集中到一个窗口里。左侧是三个模块：福利、域外古路、全局设置。"
                "接下来用十几步带你完成配置并开始使用。",
        "target": "rail_modules",
        "nav": ("welfare_page", "dashboard"),
    },
    {
        "key": "account",
        "title": "填写雷霆账号",
        "body": "在「账号与连接」里输入雷霆用户账户和密码，输入后会自动保存。游戏未登录时的自动登录、密令兑换和域外古路托管都会用到。",
        "target": "settings_account",
        "nav": ("settings_page", "profile"),
    },
    {
        "key": "simulator",
        "title": "准备模拟器",
        "body": "在模拟器里安装「一念逍遥」和「雷霆游戏会员」，并把分辨率设为 1600×2560 竖屏（DPI 保持默认）；"
                "设为 2560×1600 并打开「随应用自动旋转」也可以。",
        "target": "settings_simulator",
        "nav": ("settings_page", "profile"),
    },
    {
        "key": "device",
        "title": "获取当前设备",
        "body": "先手动打开要用的模拟器并进入桌面，再点这里「获取当前设备」。程序会自动识别模拟器类型、实例号和 ADB 地址并保存。",
        "target": "settings_get_device",
        "nav": ("settings_page", "profile"),
    },
    {
        "key": "dashboard",
        "title": "今日福利",
        "body": "今日福利里按平台列出每日 / 每周任务：可以手动点「完成」或加减计数，也可以点右上角「自动执行」，"
                "按顺序跑完已启用的平台并自动同步进度。",
        "target": "dashboard_auto",
        "nav": ("welfare_page", "dashboard"),
    },
    {
        "key": "history",
        "title": "完成记录",
        "body": "每一次有效完成都会记下时间和来源，可切换「全部 / 今日 / 本周」筛选；记录右侧可单独删除来撤销完成状态。",
        "target": "history_filters",
        "nav": ("welfare_page", "history"),
    },
    {
        "key": "codes",
        "title": "密令中心",
        "body": "点「获取全部密令」从微信公众号「密令合集」抓取密令；勾选待兑换密令后点「前往兑换」，"
                "程序会自动进入游戏逐条兑换。",
        "target": "codes_fetch",
        "nav": ("welfare_page", "codes"),
    },
    {
        "key": "automation",
        "title": "自动化",
        "body": "两个自动化平台：雷霆游戏会员通过模拟器 ADB 执行，一念逍遥手游福利站通过电脑版微信执行。"
                "卡片右上角开关决定是否参与自动执行。",
        "target": "automation_cards",
        "nav": ("welfare_page", "automation"),
    },
    {
        "key": "outer_run",
        "title": "域外古路 · 托管",
        "body": "点「开始托管」会从零自动启动模拟器、进入游戏并托管挑战、领奖、司命道碑选残纹与道宝升级；运行中可暂停或停止。",
        "target": "outer_run_button",
        "nav": ("outer_page", "run"),
    },
    {
        "key": "outer_strategy",
        "title": "域外古路 · 策略",
        "body": "按住板块上下拖动即可调整司命道碑残纹的检查优先级，靠前的优先选择；右侧可选择道宝优先培养对象。修改立即保存。",
        "target": "outer_priority",
        "nav": ("outer_page", "strategy"),
    },
    {
        "key": "appearance",
        "title": "外观",
        "body": "显示模式、材质质感（液态玻璃 / 毛玻璃 / 亚克力）和玻璃参数滑块都在这里调整，修改立即生效并保存。",
        "target": "settings_appearance",
        "nav": ("settings_page", "appearance"),
    },
    {
        "key": "finish",
        "title": "引导完成",
        "body": "之后可随时点击左侧栏底部的「使用说明」重新查看引导，或阅读程序目录里的《README.md》了解全部细节。",
        "target": "tour_entry",
        "nav": ("welfare_page", "dashboard"),
        "next_label": "完成",
    },
)
