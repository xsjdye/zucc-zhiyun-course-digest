from __future__ import annotations

import json
import re
import shutil
import tempfile
import unicodedata
from pathlib import Path
from typing import Dict, List

from . import SCHEMA_VERSION
from .audit import BLOCK_PATTERNS
from .library import (
    _filtered_markdown,
    iter_courses,
    iter_lessons,
    parse_exam_entries,
    require_library,
    resolve_profile,
)
from .util import (
    ATTENDANCE_LABELS,
    EVIDENCE_LABELS,
    CourseSystemError,
    atomic_write_text,
    format_sources,
    load_json,
    now_iso,
    remove_html_comments,
    safe_name,
    sha256_text,
    write_json,
)


GENERATED_COURSE_BLOCK = re.compile(
    r"<!-- generated:course:start -->.*?<!-- generated:course:end -->",
    re.DOTALL,
)
LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")


def _plain_links(text: str) -> str:
    return LINK_RE.sub(lambda match: match.group(1), text)


def _course_overview_for_cloud(markdown: str) -> str:
    text = GENERATED_COURSE_BLOCK.sub("", markdown)
    text = remove_html_comments(text)
    return _plain_links(text).strip()


def _render_exam_file(markdown: str) -> str:
    text = remove_html_comments(markdown)
    # Keep only human-readable records and headings. Local relative links are removed.
    text = _plain_links(text)
    return text.strip()


def _safety_errors(filename: str, text: str) -> List[str]:
    errors: List[str] = []
    lines = text.splitlines()
    if filename.endswith(".json"):
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            parsed = None
        if parsed is not None:
            flattened: List[str] = []

            def walk(value: object, key: str = "") -> None:
                if any(marker in key.lower() for marker in ("sha256", "checksum")):
                    return
                if isinstance(value, dict):
                    for child_key, child_value in value.items():
                        walk(child_value, str(child_key))
                elif isinstance(value, list):
                    for child_value in value:
                        walk(child_value, key)
                else:
                    flattened.append(f"{key}: {value}")

            walk(parsed)
            lines = flattened
    for line_number, line in enumerate(lines, 1):
        for label, pattern in BLOCK_PATTERNS:
            if pattern.search(line):
                errors.append(f"{filename}:{line_number} 命中“{label}”，拒绝生成云端包")
    return errors


def create_cloud_bundle(
    root: Path, output_path: Path, *, acknowledge_cloud: bool
) -> Dict[str, object]:
    if not acknowledge_cloud:
        raise CourseSystemError(
            "生成云端资料包需要显式传 --acknowledge-cloud；工具不会自动上传任何内容"
        )
    root = require_library(root)
    output = output_path.expanduser().resolve()
    try:
        output.relative_to(root)
    except ValueError:
        pass
    else:
        raise CourseSystemError("云端资料包必须放在本地资料库之外，避免被再次当作原始库扫描")
    if output.exists() and (not output.is_dir() or any(output.iterdir())):
        raise CourseSystemError(f"输出目录不是空目录，拒绝覆盖：{output}")
    library_meta = load_json(root / "library.json")
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(
        tempfile.mkdtemp(prefix=f".{output.name}.", dir=str(output.parent))
    )

    used_names = {"readme.md", "bundle.json"}
    course_summaries: List[Dict[str, object]] = []
    generated_texts: Dict[str, str] = {}
    try:
        for course in iter_courses(root):
            meta = course["meta"]
            lessons = iter_lessons(course["path"])
            parts = [
                f"# {meta['name']} · 课程资料包",
                "",
                f"> 课程 ID：`{meta['course_id']}`　学期：{meta.get('term', '')}　"
                f"教师：{meta.get('teacher', '') or '未登记'}",
                "> 本包由本地私有资料库按明确授权生成，只含文本化课程内容；"
                "不含完整逐字稿、课本原件、历年试题原件、课堂图片或原始转写。",
                "",
                "## 课程概览",
                "",
                _course_overview_for_cloud(
                    (course["path"] / "课程概览.md").read_text(encoding="utf-8")
                ),
                "",
            ]
            lesson_count = 0
            for lesson in lessons:
                lesson_meta = lesson["meta"]
                markdown = (lesson["path"] / "复习资料.md").read_text(encoding="utf-8")
                profile = resolve_profile(library_meta, meta, lesson_meta)
                profile["transcript"] = False
                profile["sources"] = False
                _preamble, selected = _filtered_markdown(remove_html_comments(markdown), profile)
                attendance = lesson_meta.get("attendance", {})
                state = attendance.get("state", "unknown")
                basis = attendance.get("basis", "尚未取得材料")
                parts.extend(
                    [
                        "## "
                        + f"{lesson_meta.get('date', '')} · 第 "
                        + f"{int(lesson_meta.get('sequence', 0)):02d} 讲 · "
                        + f"{lesson_meta.get('title', '未命名')}",
                        "",
                    ]
                )
                if profile["attendance"]:
                    parts.extend([
                        f"> 课堂签到：{ATTENDANCE_LABELS.get(state, '无法判断')}。"
                        f"依据：{basis}。只表示课堂是否出现签到，不代表本人签到状态。",
                        "",
                    ])
                if selected:
                    # The selected Markdown has H2 headings; shift them under the lesson H2.
                    shifted = re.sub(r"^## ", "### ", selected, flags=re.MULTILINE)
                    parts.extend([shifted, ""])
                    lesson_count += 1
            exam_dir = course["path"] / "考试信息"
            points = parse_exam_entries(exam_dir / "考点.md")
            types = parse_exam_entries(exam_dir / "题型.md")
            if points:
                parts.extend(["## 考点", ""])
                for entry in points:
                    parts.extend(
                        [
                            f"### [{entry['id']}] {entry['title']}",
                            "",
                            f"- 证据级别：{EVIDENCE_LABELS.get(entry['evidence_level'], entry['evidence_level'])}",
                            f"- 出处：{entry['source_text']}",
                            f"- 内容：{entry['content']}",
                            "",
                        ]
                    )
            if types:
                parts.extend(["## 题型", ""])
                for entry in types:
                    parts.extend(
                        [
                            f"### [{entry['id']}] {entry['title']}",
                            "",
                            f"- 证据级别：{EVIDENCE_LABELS.get(entry['evidence_level'], entry['evidence_level'])}",
                            f"- 出处：{entry['source_text']}",
                            f"- 内容：{entry['content']}",
                            "",
                        ]
                    )
            text = "\n".join(parts).strip() + "\n"
            filename = safe_name(f"{meta['name']}-云端资料包", limit=90) + ".md"
            # 同名跨学期课程、文件名清洗和大小写折叠都可能造成冲突。
            stem = Path(filename).stem
            number = 1
            while unicodedata.normalize("NFC", filename).casefold() in used_names:
                number += 1
                filename = f"{stem}-{number}.md"
            used_names.add(unicodedata.normalize("NFC", filename).casefold())
            generated_texts[filename] = text
            course_summaries.append(
                {
                    "course_id": meta["course_id"],
                    "course": meta["name"],
                    "file": filename,
                    "lessons_with_content": lesson_count,
                    "lesson_count": len(lessons),
                    "exam_points": len(points),
                    "question_types": len(types),
                    "sha256": sha256_text(text),
                }
            )

        readme = (
            "# 云端宿主资料包\n\n"
            "> 这里只包含经用户明确批准、可交给无本地文件权限宿主的文本化学习内容。\n"
            "> 完整逐字稿、原始课堂资料、课本文件、历年试题原件和迁移原件均未复制。\n\n"
            "上传前仍需人工确认第三方姓名、教室信息和其他不希望交给云端的细节。\n"
            "本工具只在本机生成该目录，不会执行上传。\n"
        )
        manifest = {
            "schema_version": SCHEMA_VERSION,
            "kind": "approved-cloud-bundle",
            "generated_at": now_iso(),
            "excluded": [
                "完整逐字稿",
                "原始课堂材料",
                "课本原件",
                "历年试题原件",
                "迁移原件",
                "课堂图片与二进制 Word 成品",
            ],
            "courses": course_summaries,
        }
        generated_texts["README.md"] = readme
        generated_texts["bundle.json"] = (
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n"
        )
        safety_errors: List[str] = []
        for filename, text in generated_texts.items():
            safety_errors.extend(_safety_errors(filename, text))
        if safety_errors:
            raise CourseSystemError("\n".join(safety_errors))
        for filename, text in generated_texts.items():
            atomic_write_text(temporary / filename, text)
        if output.exists():
            output.rmdir()
        temporary.replace(output)
        return manifest
    except Exception:
        shutil.rmtree(temporary, ignore_errors=True)
        raise

