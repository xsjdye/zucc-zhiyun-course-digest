# Codex 入口

1. 用 Codex 支持的 Skill 安装方式加载共享目录 `skills/zucc-course-system/`；不要在仓库里复制第二份规则。
2. 先运行 `adapters/capability-probe.md` 的检查。确认 shell 后执行 `python3 scripts/course-system.py --help`，再操作资料库。
3. 本地文件与命令可用时使用共享 CLI 完成建库、导出、审计、模拟卷和迁移。浏览器能力未实际提供时，不声称能自动访问智云课堂。
4. 浏览器可用时仍只处理用户选定的一节课、顺序取数；凭据由用户在可见页面亲自输入。
5. Codex 若没有某个插件或权限，就使用宿主的文件/命令能力走降级路径，不假设该能力已经启用。

公共仓库路径和私有资料库路径分开传递；不要把资料库写进当前 Git 工作树。

