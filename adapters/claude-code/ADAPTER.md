# Claude Code 入口

1. 通过 Claude Code 当前支持的 Skill/指令加载机制引用 `skills/zucc-course-system/`，保持共享规则为唯一来源。
2. 在当前会话按 `adapters/capability-probe.md` 检查文件、命令和浏览器能力；不要从安装名称推断权限。
3. 有 shell 时用共享 CLI 生成索引、有效 `.docx`、模拟卷和审计结果；没有 shell 时只完成 Markdown 与结构化记录，并明确待导出的步骤。
4. 浏览器由宿主实际提供且用户亲自登录时，只处理用户确认的一节课；不让用户把密码贴进对话。
5. 云端入口或只读入口只使用明确批准的文本资料包，不把本地资料路径或原始课本、真题文件交给模型。

共享工具故意保持 Python 标准库实现，不依赖 Claude Code 专属的脚本层。

