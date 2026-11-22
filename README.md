# 魔兽钓鱼助手

适用于 macOS 上的《魔兽世界：无限》。通过游戏音效识别上钩，可用 Xbox 手柄震动提醒，也可用窗口图像定位浮漂后右键收杆。目标模式每 10 杆读取一次专业技能，达到目标时停止。

- [Skill](skills/wow-fishing/SKILL.md) 记录试跑、技能监控和停止流程。
- [运行手册](skills/wow-fishing/references/setup.md) 说明依赖安装、音效导出、浮漂校准和脚本命令。
- [源码](skills/wow-fishing/scripts/) 包含 Python 控制流程和 macOS 原生助手。

克隆后进入 `skills/wow-fishing`，按运行手册准备本机模板。使用支持 Agent Skills 的工具时，可按该工具的安装方式启用这一目录，再请求「用 wow-fishing 试跑一杆」。音效与画面模板由使用者在本机生成，默认存放在 `~/Library/Application Support/wow-fishing/`。
