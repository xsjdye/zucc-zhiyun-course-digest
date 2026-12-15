# 当前会话能力探测

在操作资料库前，回答并记录到当前会话，不写入公共仓库：

- 宿主：`workbuddy | codex | claude-code | doubao-work | dsh | other`
- 私有资料库路径是否由用户明确指定：
- 能读本地文件：`yes | no | unknown`
- 能写本地文件：`yes | no | unknown`
- 能运行共享 CLI：
- 能操作可见浏览器并复用已登录会话：`yes | no | unknown`
- 能确认 `.docx` 文件由 CLI 生成：

探测失败时选择 `adapters/README.md` 中更低一级的路径。不要把“命令可能成功”写成“已经成功”。

