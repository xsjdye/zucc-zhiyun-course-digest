# 本地课程复习系统

这套工具把原来的单节整理升级为持续维护的私有课程资料库，同时保留单节入口。它支持 Python 3.9+，只使用标准库，不需要安装 Pandoc、`python-docx` 或 Office 才能生成 `.docx`。

## 快速使用

```bash
# 1. 在仓库外建资料库
python3 scripts/course-system.py init-library ~/Documents/学习资料库 --name "我的课程资料库"

# 2. 加课程和单节入口
python3 scripts/course-system.py add-course ~/Documents/学习资料库 \
  --name "数字媒体基础" --term "2026 秋季" --teacher "示例教师"

python3 scripts/course-system.py add-lesson ~/Documents/学习资料库 \
  --course "数字媒体基础" --date 2026-10-15 --sequence 1 --title "媒介环境"

# 3. 编辑工具生成的 复习资料.md，再导出 Markdown 索引与 Word
python3 scripts/course-system.py export ~/Documents/学习资料库
```

Windows 把 `python3` 换成 `python`，路径分隔符换成反斜杠。所有命令都支持 `--version`；带 `--json` 时输出结构化结果，方便宿主适配器调用。

## 目录

```text
学习资料库/
  library.json
  学习总览.md
  课程/<课程>/
    course.json
    课程概览.md、课程概览.docx
    课时/<日期-讲次-主题>/
      lesson.json
      复习资料.md、复习资料.docx、复习资料.docx.json
    考试信息/
      考点.md
      题型.md
      材料索引.json
      历年试题/
      课本/
      模拟卷/
```

`course.json` 和 `lesson.json` 保存稳定 ID。生成索引时扫描这些记录，不靠文件夹名关联，所以课程或课时目录改名后仍能更新链接。文件路径始终保存为资料库内相对路径，整个目录可以移动。

`课程概览.md` 与 `学习总览.md` 分为人工区和生成区。只在 `generated:*` 标记之外写课程综述；`export` 只替换标记内部。

## 章节选择

`profile` 可设置八个开关：

| 开关 | Word 内容 |
|---|---|
| `attendance` | 课堂是否出现签到及依据 |
| `key_points` | 重点速览，始终排在正文前 |
| `course_content` | 课程正文，兼容旧的骨架与第 N 段 |
| `extensions` | 标为【延】或明确写为模型补充的内容 |
| `tasks` | 作业、预习与课后任务 |
| `gaps_corrections` | 遗漏、转写疑点、待核词与易错点 |
| `transcript` | 去标识后的课堂逐字稿 |
| `sources` | 结构化出处索引 |

优先级是：资料库默认值 → 课程覆盖值 → 课时覆盖值。命令示例：

```bash
python3 scripts/course-system.py profile ~/Documents/学习资料库 \
  --course "数字媒体基础" --lesson 1 --set transcript=false --set extensions=true
```

考勤只有 `detected`、`not_detected`、`unknown` 三态。工具拒绝在依据中写本人签到状态；它只判断课堂材料是否显示签到环节。

## 考试库与模拟卷

考点和题型必须带三类证据之一与出处：

```bash
python3 scripts/course-system.py add-exam-entry ~/Documents/学习资料库 \
  --course "数字媒体基础" --kind point \
  --title "媒介改变信息呈现" --evidence-level teacher_explicit \
  --source "teacher=第3讲 00:10-00:40" \
  --content "老师用三个例子说明媒介不是中性管道。"
```

真实考题和课本通过 `ingest-material` 复制到本地并登记 SHA-256。支持 `--ocr-file` 登记本地识别文本。工具不做云端 OCR，也不把原件放进云端资料包。

模拟卷要由 Agent 按 `skills/zucc-course-system/SKILL.md` 写出一份 JSON 规格，再由工具校验和渲染。校验会检查：

- 蓝图题型数量、单题分值与总分；
- 题目 ID、答案和解析是否完整；
- 声明的考点是否都被覆盖；
- 引用考点与题型是否存在；
- `teacher_explicit` 是否只使用相应证据，是否把模型建议升级成材料归纳。

只有用户明确请求时才执行完整 `mock`；资料更新不会自动出卷。

## 检查、迁移与云端交接

`audit` 检查重复 ID、跨课程引用、考勤额外字段、证据字段、材料校验值、模拟卷蓝图、过期 Word、Markdown 生成区和隐私风险。退出码 `0` 表示无错误，`1` 表示有错误或使用了 `--strict` 且存在提示，`2` 表示参数或环境错误。

`migrate` 不修改旧目录。它把安全的旧 Markdown/文本快照到新库的 `迁移原件/<快照 ID>/`，导入带 `format: v2`、课程与日期的课时，并保留全部自定义章节。相同旧笔记再次迁移只报告跳过，不重复建课。

`bundle --acknowledge-cloud` 只在本机生成文本化云端资料包，不执行上传。完整逐字稿、课本原件、历年试题原件、迁移原件与 Word 二进制都不会被复制；生成前还会拦截手机号、身份证、疑似 token 和课件帧凭证链接。第三方姓名仍需人工复核。

## 测试

```bash
python3 -m unittest discover -s tests -v
python3 scripts/check-template-sync.py
python3 scripts/privacy-scan.py --selftest
python3 scripts/privacy-scan.py
```

