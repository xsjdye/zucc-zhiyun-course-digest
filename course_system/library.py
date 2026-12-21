from __future__ import annotations

import hashlib
import json
import re
import shutil
from collections import defaultdict
from datetime import date
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from . import SCHEMA_VERSION, __version__
from .docx import DocBuilder, render_markdown
from .util import (
    ATTENDANCE_LABELS,
    DEFAULT_PROFILE,
    EVIDENCE_LABELS,
    PROFILE_KEYS,
    CourseSystemError,
    atomic_write_bytes,
    atomic_write_text,
    bool_from_text,
    format_sources,
    new_id,
    now_iso,
    load_json,
    relative_posix,
    remove_html_comments,
    render_template,
    safe_name,
    sha256_file,
    sha256_text,
    strip_frontmatter,
    template_text,
    unique_child,
    upsert_marked_block,
    validate_identifier,
    write_json,
)


COURSE_META = "course.json"
LESSON_META = "lesson.json"
LIBRARY_META = "library.json"

SECTION_SEQUENCE = (
    ("key_points", "重点速览"),
    ("course_content", "课程正文"),
    ("extensions", "延伸"),
    ("tasks", "待办"),
    ("gaps_corrections", "遗漏与勘误"),
    ("transcript", "逐字稿"),
    ("sources", "出处索引"),
)

SECTION_ALIASES = {
    "key_points": ("重点速览", "重点内容", "重点"),
    "course_content": ("课程正文", "分段内容", "课程内容", "骨架"),
    "extensions": ("延伸", "拓展", "专家视角"),
    "tasks": ("待办", "课后任务"),
    "gaps_corrections": ("遗漏与勘误", "遗漏", "转写勘误", "易混易错点"),
    "transcript": ("逐字稿", "课堂逐字稿", "录音稿", "转写原文"),
    "sources": ("出处索引", "证据索引", "来源索引", "依据索引"),
}


def _library_file(root: Path) -> Path:
    return root / LIBRARY_META


def is_library(path: Path) -> bool:
    return _library_file(path).is_file()


def require_library(path: Path) -> Path:
    root = path.expanduser().resolve()
    if not is_library(root):
        raise CourseSystemError(f"不是课程资料库（缺少 {LIBRARY_META}）：{root}")
    return root


def init_library(path: Path, name: str) -> Path:
    root = path.expanduser().resolve()
    if is_library(root):
        raise CourseSystemError(f"资料库已经存在：{root}")
    if root.exists() and any(root.iterdir()):
        raise CourseSystemError(f"目标目录不是空目录，拒绝覆盖：{root}")
    root.mkdir(parents=True, exist_ok=True)
    (root / "课程").mkdir()
    created = now_iso()
    data = {
        "schema_version": SCHEMA_VERSION,
        "kind": "zhiyun-course-library",
        "library_id": new_id("library"),
        "name": name.strip() or "我的课程资料库",
        "default_profile": dict(DEFAULT_PROFILE),
        "created_at": created,
        "updated_at": created,
    }
    write_json(_library_file(root), data)
    overview = render_template("library-overview.md", {"LIBRARY_NAME": data["name"]})
    atomic_write_text(root / "学习总览.md", overview)
    return root


def iter_json_files(base: Path, filename: str) -> Iterable[Path]:
    if not base.exists():
        return []
    return sorted(base.rglob(filename), key=lambda item: item.as_posix())


def iter_courses(root: Path) -> List[Dict[str, Any]]:
    root = require_library(root)
    courses: List[Dict[str, Any]] = []
    for metadata_path in iter_json_files(root / "课程", COURSE_META):
        data = load_json(metadata_path)
        courses.append(
            {
                "meta": data,
                "path": metadata_path.parent,
                "metadata_path": metadata_path,
            }
        )
    courses.sort(
        key=lambda item: (
            str(item["meta"].get("term", "")),
            str(item["meta"].get("name", "")),
            str(item["meta"].get("course_id", "")),
        )
    )
    return courses


def iter_lessons(course_dir: Path) -> List[Dict[str, Any]]:
    lessons: List[Dict[str, Any]] = []
    for metadata_path in iter_json_files(course_dir / "课时", LESSON_META):
        data = load_json(metadata_path)
        lessons.append(
            {
                "meta": data,
                "path": metadata_path.parent,
                "metadata_path": metadata_path,
            }
        )
    lessons.sort(
        key=lambda item: (
            str(item["meta"].get("date", "")),
            int(item["meta"].get("sequence", 0) or 0),
            str(item["meta"].get("lesson_id", "")),
        )
    )
    return lessons


def find_course(root: Path, selector: str) -> Dict[str, Any]:
    courses = iter_courses(root)
    matches = [
        item
        for item in courses
        if selector in {item["meta"].get("course_id"), item["meta"].get("name")}
    ]
    if not matches:
        raise CourseSystemError(f"找不到课程：{selector}")
    if len(matches) > 1:
        raise CourseSystemError(f"课程名称不唯一，请改用 course_id：{selector}")
    return matches[0]


def find_lesson(course: Dict[str, Any], selector: str) -> Dict[str, Any]:
    matches = [
        item
        for item in iter_lessons(course["path"])
        if selector
        in {
            item["meta"].get("lesson_id"),
            item["meta"].get("title"),
            str(item["meta"].get("sequence", "")),
        }
    ]
    if not matches:
        raise CourseSystemError(f"找不到课时：{selector}")
    if len(matches) > 1:
        raise CourseSystemError(f"课时选择不唯一，请改用 lesson_id：{selector}")
    return matches[0]


def add_course(
    root: Path,
    name: str,
    term: str,
    teacher: str = "",
    persona: str = "",
    course_id: Optional[str] = None,
) -> Dict[str, Any]:
    root = require_library(root)
    name = name.strip()
    term = term.strip()
    if not name or not term:
        raise CourseSystemError("课程名和学期不能为空")
    existing = iter_courses(root)
    if course_id is not None:
        course_id = validate_identifier(course_id, "course_id")
    for item in existing:
        if item["meta"].get("course_id") == course_id:
            raise CourseSystemError(f"course_id 已存在：{course_id}")
        if item["meta"].get("name") == name and item["meta"].get("term") == term:
            raise CourseSystemError(
                f"该学期已存在同名课程：{name}（{term}），请直接使用课程 ID "
                f"{item['meta']['course_id']}"
            )
    created = now_iso()
    data: Dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "kind": "course",
        "course_id": course_id or new_id("course"),
        "name": name,
        "term": term,
        "teacher": teacher.strip(),
        "persona": persona.strip(),
        "export_profile": {},
        "created_at": created,
        "updated_at": created,
    }
    folder = unique_child(root / "课程", safe_name(name), data["course_id"].split("-")[-1])
    folder.mkdir(parents=True)
    write_json(folder / COURSE_META, data)
    values = {
        "COURSE_NAME": name,
        "COURSE_ID": data["course_id"],
        "TERM": term,
        "TEACHER": teacher.strip() or "未登记",
    }
    atomic_write_text(
        folder / "课程概览.md", render_template("course-overview.md", values)
    )
    exam_dir = folder / "考试信息"
    exam_dir.mkdir()
    atomic_write_text(
        exam_dir / "考点.md",
        render_template("exam-points.md", {"COURSE_NAME": name}),
    )
    atomic_write_text(
        exam_dir / "题型.md",
        render_template("question-types.md", {"COURSE_NAME": name}),
    )
    past_dir = exam_dir / "历年试题"
    textbook_dir = exam_dir / "课本"
    mock_dir = exam_dir / "模拟卷"
    past_dir.mkdir()
    textbook_dir.mkdir()
    mock_dir.mkdir()
    atomic_write_text(
        past_dir / "索引.md", template_text("past-paper-index.md")
    )
    atomic_write_text(
        textbook_dir / "索引.md", template_text("textbook-index.md")
    )
    atomic_write_text(mock_dir / "README.md", template_text("mock-readme.md"))
    write_json(
        exam_dir / "材料索引.json",
        {"schema_version": SCHEMA_VERSION, "past_papers": [], "textbooks": []},
    )
    return {"meta": data, "path": folder, "metadata_path": folder / COURSE_META}


def validate_attendance(state: str, basis: str) -> Dict[str, str]:
    state = state.strip()
    basis = basis.strip()
    if state not in ATTENDANCE_LABELS:
        raise CourseSystemError(
            "签到状态只能是 detected、not_detected 或 unknown"
        )
    if not basis:
        raise CourseSystemError("签到判断必须写明依据；无法判断时写缺少哪些材料")
    personal_claim = re.search(r"(?:本人|我)(?:已|未|是|没有)?签到", basis)
    if personal_claim:
        raise CourseSystemError(
            "考勤字段只记录课堂是否出现签到，不记录或推断本人是否签到；"
            "请写入课堂材料依据"
        )
    return {"state": state, "basis": basis}


def add_lesson(
    root: Path,
    course_selector: str,
    lesson_date: str,
    sequence: int,
    title: str,
    *,
    sub_id: str = "",
    attendance_state: str = "unknown",
    attendance_basis: str = "尚未取得可判断课堂是否签到的材料",
    lesson_id: Optional[str] = None,
) -> Dict[str, Any]:
    root = require_library(root)
    course = find_course(root, course_selector)
    try:
        date.fromisoformat(lesson_date)
    except ValueError as exc:
        raise CourseSystemError("日期必须是 YYYY-MM-DD") from exc
    if sequence < 1:
        raise CourseSystemError("讲次序号必须是正整数")
    title = title.strip()
    if not title:
        raise CourseSystemError("课时主题不能为空")
    attendance = validate_attendance(attendance_state, attendance_basis)
    existing = iter_lessons(course["path"])
    chosen_id = lesson_id or new_id("lesson")
    chosen_id = validate_identifier(chosen_id, "lesson_id")
    if any(item["meta"].get("lesson_id") == chosen_id for item in existing):
        raise CourseSystemError(f"lesson_id 已存在：{chosen_id}")
    folder_name = safe_name(f"{lesson_date}-第{sequence:02d}讲-{title}", limit=80)
    lessons_root = course["path"] / "课时"
    lessons_root.mkdir(exist_ok=True)
    folder = unique_child(
        lessons_root, folder_name, chosen_id.split("-")[-1]
    )
    folder.mkdir(parents=True)
    created = now_iso()
    data: Dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "kind": "lesson",
        "lesson_id": chosen_id,
        "course_id": course["meta"]["course_id"],
        "date": lesson_date,
        "sequence": sequence,
        "title": title,
        "sub_id": sub_id.strip(),
        "status": "draft",
        "attendance": attendance,
        "export_profile": {},
        "source_type": "manual",
        "created_at": created,
        "updated_at": created,
    }
    write_json(folder / LESSON_META, data)
    values = {
        "COURSE_NAME": course["meta"]["name"],
        "SEQUENCE_LABEL": f"{sequence:02d}",
        "TITLE": title,
    }
    atomic_write_text(
        folder / "复习资料.md", render_template("lesson-review.md", values)
    )
    return {"meta": data, "path": folder, "metadata_path": folder / LESSON_META}


def set_profile(
    root: Path,
    changes: Dict[str, bool],
    *,
    course_selector: Optional[str] = None,
    lesson_selector: Optional[str] = None,
) -> Dict[str, bool]:
    root = require_library(root)
    unknown = sorted(set(changes) - set(PROFILE_KEYS))
    if unknown:
        raise CourseSystemError(f"未知导出选项：{', '.join(unknown)}")
    if lesson_selector and not course_selector:
        raise CourseSystemError("设置单节选项时必须同时指定课程")
    if not course_selector:
        data = load_json(_library_file(root))
        profile = dict(DEFAULT_PROFILE)
        profile.update(data.get("default_profile", {}))
        profile.update(changes)
        data["default_profile"] = profile
        data["updated_at"] = now_iso()
        write_json(_library_file(root), data)
        return profile
    course = find_course(root, course_selector)
    if not lesson_selector:
        profile = dict(course["meta"].get("export_profile", {}))
        profile.update(changes)
        course["meta"]["export_profile"] = profile
        course["meta"]["updated_at"] = now_iso()
        write_json(course["metadata_path"], course["meta"])
        return profile
    lesson = find_lesson(course, lesson_selector)
    profile = dict(lesson["meta"].get("export_profile", {}))
    profile.update(changes)
    lesson["meta"]["export_profile"] = profile
    lesson["meta"]["updated_at"] = now_iso()
    write_json(lesson["metadata_path"], lesson["meta"])
    return profile


def resolve_profile(
    library_meta: Dict[str, Any],
    course_meta: Dict[str, Any],
    lesson_meta: Optional[Dict[str, Any]] = None,
) -> Dict[str, bool]:
    profile = dict(DEFAULT_PROFILE)
    profile.update(library_meta.get("default_profile", {}))
    profile.update(course_meta.get("export_profile", {}))
    if lesson_meta:
        profile.update(lesson_meta.get("export_profile", {}))
    return {key: bool(profile.get(key, DEFAULT_PROFILE[key])) for key in PROFILE_KEYS}


def _section_key(heading: str) -> str:
    normalized = remove_html_comments(heading).strip()
    for key in ("transcript", "sources"):
        if any(alias in normalized for alias in SECTION_ALIASES[key]):
            return key
    if re.match(r"^第\s*\d+\s*段", normalized):
        return "course_content"
    for key, aliases in SECTION_ALIASES.items():
        if any(alias in normalized for alias in aliases):
            return key
    return "course_content"


def parse_sections(markdown: str) -> Tuple[str, str, List[Tuple[str, str, int]]]:
    _, body = strip_frontmatter(markdown)
    lines = body.replace("\r\n", "\n").split("\n")
    title = ""
    preamble: List[str] = []
    sections: List[Tuple[str, str, int]] = []
    current_heading: Optional[str] = None
    current_lines: List[str] = []
    fence = ""
    for line in lines:
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})", line)
        if fence or marker:
            (preamble if current_heading is None else current_lines).append(line)
            if not fence:
                fence = marker.group(1)
            elif re.fullmatch(r" {0,3}" + fence[0] + "{" + str(len(fence)) + r",}\s*", line):
                fence = ""
            continue
        h1 = re.match(r"^#\s+(.+?)\s*$", line)
        h2 = re.match(r"^##\s+(.+?)\s*$", line)
        if h1 and not title:
            title = h1.group(1).strip()
            continue
        if h2:
            if current_heading is not None:
                sections.append(
                    (current_heading, "\n".join(current_lines).strip(), len(sections))
                )
            current_heading = h2.group(1).strip()
            current_lines = []
            continue
        if current_heading is None:
            preamble.append(line)
        else:
            current_lines.append(line)
    if current_heading is not None:
        sections.append(
            (current_heading, "\n".join(current_lines).strip(), len(sections))
        )
    return title, "\n".join(preamble).strip(), sections


def _without_extensions(content: str) -> str:
    """Remove marked v2 paragraphs, including wrapped continuation lines."""
    retained = []
    skipping = False
    for line in content.splitlines():
        if re.match(r"^\s*(?:[-*+]\s+)?(?:\*\*)?【延】", line):
            skipping = True
        elif not line.strip() or re.match(r"^\s*(?:#+\s|(?:\*\*)?【课】|[-*+]\s)", line):
            skipping = False
        if not skipping:
            retained.append(line)
    return "\n".join(retained).strip()


def _filtered_markdown(markdown: str, profile: Dict[str, bool]) -> Tuple[str, str]:
    _, preamble, sections = parse_sections(markdown)
    grouped: Dict[str, List[Tuple[str, str, int]]] = defaultdict(list)
    for heading, content, order in sections:
        key = _section_key(heading)
        if key == "course_content" and not profile.get("extensions", True):
            content = _without_extensions(content)
        grouped[key].append((heading, content, order))
    rendered: List[str] = []
    for key, _ in SECTION_SEQUENCE:
        if not profile.get(key, True):
            continue
        for heading, content, _ in grouped.get(key, []):
            rendered.append(f"## {heading}\n\n{content}".rstrip())
    return preamble, "\n\n".join(rendered)


def _metadata_table(rows: Sequence[Sequence[str]]) -> List[List[str]]:
    return [[str(cell) for cell in row] for row in rows]


def export_lesson_docx(
    root: Path,
    course: Dict[str, Any],
    lesson: Dict[str, Any],
    *,
    library_meta: Optional[Dict[str, Any]] = None,
) -> Path:
    library_meta = library_meta or load_json(_library_file(root))
    source_path = lesson["path"] / "复习资料.md"
    markdown = source_path.read_text(encoding="utf-8")
    profile = resolve_profile(library_meta, course["meta"], lesson["meta"])
    preamble, selected = _filtered_markdown(markdown, profile)
    meta = lesson["meta"]
    attendance = meta.get("attendance", {})
    state = attendance.get("state", "unknown")
    basis = attendance.get("basis", "尚未取得可判断材料")
    title = (
        f"{course['meta']['name']} · 第 {int(meta.get('sequence', 0)):02d} 讲 · "
        f"{meta.get('title', '未命名')}"
    )
    builder = DocBuilder()
    builder.paragraph(title, "Title")
    builder.table(
        _metadata_table(
            [
                ["课程", course["meta"]["name"]],
                ["学期", course["meta"].get("term", "")],
                ["教师", course["meta"].get("teacher", "") or "未登记"],
                ["日期", f"{meta.get('date', '')}（第 {int(meta.get('sequence', 0)):02d} 讲）"],
                ["课程 ID", course["meta"]["course_id"]],
                ["课时 ID", meta["lesson_id"]],
            ]
        )
    )
    if profile["attendance"]:
        fill = {
            "detected": "FFF2CC",
            "not_detected": "E2F0D9",
            "unknown": "E7E6E6",
        }.get(state, "E7E6E6")
        builder.callout(
            "课堂考勤",
            f"{ATTENDANCE_LABELS.get(state, '无法判断')}｜依据：{basis}。"
            "此项只表示课堂是否出现签到，不代表本人签到状态。",
            fill,
        )
    if meta.get("source_type") == "legacy-v2" or meta.get("migration"):
        builder.callout(
            "迁移提示",
            "本稿由旧版 v2 笔记迁入，原有【课】/【延】标记已保留；"
            "结构化证据未重新分级时不进入考试库或模拟卷。",
            "E7E6E6",
        )
    if preamble:
        render_markdown(builder, preamble, include_title=False)
    if selected:
        render_markdown(builder, selected, include_title=False)
    else:
        builder.paragraph("当前导出选项没有包含任何内容。请调整导出选项后重新生成。")
    target = lesson["path"] / "复习资料.docx"
    atomic_write_bytes(target, builder.to_bytes(title, "课程复习资料"))
    source_sha = sha256_text(
        markdown
        + json.dumps(meta, ensure_ascii=False, sort_keys=True)
        + json.dumps(profile, ensure_ascii=False, sort_keys=True)
    )
    write_json(
        lesson["path"] / "复习资料.docx.json",
        {
            "schema_version": SCHEMA_VERSION,
            "source_file": "复习资料.md",
            "source_sha256": source_sha,
            "metadata_file": LESSON_META,
            "profile": profile,
            "renderer": f"stdlib-docx/{__version__}",
            "generated_at": now_iso(),
        },
    )
    return target


def export_course_overview_docx(
    root: Path, course: Dict[str, Any]
) -> Path:
    source_path = course["path"] / "课程概览.md"
    markdown = source_path.read_text(encoding="utf-8")
    title = f"{course['meta']['name']} · 课程概览"
    builder = DocBuilder()
    builder.paragraph(title, "Title")
    builder.table(
        _metadata_table(
            [
                ["课程 ID", course["meta"]["course_id"]],
                ["学期", course["meta"].get("term", "")],
                ["教师", course["meta"].get("teacher", "") or "未登记"],
                ["定位", course["meta"].get("persona", "") or "未登记"],
            ]
        )
    )
    render_markdown(builder, markdown, include_title=False)
    target = course["path"] / "课程概览.docx"
    atomic_write_bytes(target, builder.to_bytes(title, "课程概览"))
    write_json(
        course["path"] / "课程概览.docx.json",
        {
            "schema_version": SCHEMA_VERSION,
            "source_file": "课程概览.md",
            "source_sha256": sha256_text(markdown),
            "metadata_file": COURSE_META,
            "renderer": f"stdlib-docx/{__version__}",
            "generated_at": now_iso(),
        },
    )
    return target


def _md_cell(value: Any) -> str:
    return str(value or "").replace("|", "\\|").replace("\n", " ").strip()


def _course_generated(course: Dict[str, Any]) -> str:
    lessons = iter_lessons(course["path"])
    lines = ["## 课时索引", ""]
    if lessons:
        lines.extend(
            [
                "| 日期 | 讲次 | 主题 | 状态 | 源稿 | Word |",
                "|---|---:|---|---|---|---|",
            ]
        )
        for item in lessons:
            meta = item["meta"]
            md_rel = relative_posix(
                item["path"] / "复习资料.md", course["path"]
            )
            docx_rel = relative_posix(
                item["path"] / "复习资料.docx", course["path"]
            )
            lines.append(
                "| "
                + " | ".join(
                    [
                        _md_cell(meta.get("date")),
                        f"{int(meta.get('sequence', 0)):02d}",
                        _md_cell(meta.get("title")),
                        _md_cell(meta.get("status", "draft")),
                        f"[Markdown]({md_rel})",
                        f"[Word]({docx_rel})（导出后生成）",
                    ]
                )
                + " |"
            )
    else:
        lines.append("尚未添加课时。")
    lines.extend(["", "## 考试信息", ""])
    exam_dir = course["path"] / "考试信息"
    point_count = len(parse_exam_entries(exam_dir / "考点.md"))
    type_count = len(parse_exam_entries(exam_dir / "题型.md"))
    lines.extend(
        [
            "| 资料 | 数量 / 入口 |",
            "|---|---|",
            f"| 考点 | {point_count} 条，[考点.md](考试信息/考点.md) |",
            f"| 题型 | {type_count} 条，[题型.md](考试信息/题型.md) |",
            "| 历年试题 | [索引](考试信息/历年试题/索引.md) |",
            "| 课本 | [索引](考试信息/课本/索引.md) |",
            "| 模拟卷 | [目录说明](考试信息/模拟卷/README.md) |",
        ]
    )
    return "\n".join(lines)


def update_course_overview(course: Dict[str, Any]) -> Path:
    path = course["path"] / "课程概览.md"
    if not path.exists():
        values = {
            "COURSE_NAME": course["meta"]["name"],
            "COURSE_ID": course["meta"]["course_id"],
            "TERM": course["meta"].get("term", ""),
            "TEACHER": course["meta"].get("teacher", "") or "未登记",
        }
        atomic_write_text(path, render_template("course-overview.md", values))
    text = path.read_text(encoding="utf-8")
    text = upsert_marked_block(text, "course", _course_generated(course))
    atomic_write_text(path, text)
    return path


def update_library_overview(root: Path) -> Path:
    root = require_library(root)
    data = load_json(_library_file(root))
    path = root / "学习总览.md"
    if not path.exists():
        atomic_write_text(
            path,
            render_template("library-overview.md", {"LIBRARY_NAME": data["name"]}),
        )
    courses = iter_courses(root)
    lines = ["## 课程", ""]
    if courses:
        grouped: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        for course in courses:
            grouped[str(course["meta"].get("term", "未分期"))].append(course)
        for term in sorted(grouped):
            lines.extend(
                [
                    f"### {term}",
                    "",
                    "| 课程 | 教师 | 课时 | 考点 / 题型 | 入口 |",
                    "|---|---|---:|---:|---|",
                ]
            )
            for course in grouped[term]:
                lessons = iter_lessons(course["path"])
                exam_dir = course["path"] / "考试信息"
                point_count = len(parse_exam_entries(exam_dir / "考点.md"))
                type_count = len(parse_exam_entries(exam_dir / "题型.md"))
                rel = relative_posix(course["path"] / "课程概览.md", root)
                lines.append(
                    "| "
                    + " | ".join(
                        [
                            _md_cell(course["meta"]["name"]),
                            _md_cell(course["meta"].get("teacher") or "未登记"),
                            str(len(lessons)),
                            f"{point_count} / {type_count}",
                            f"[课程概览]({rel})",
                        ]
                    )
                    + " |"
                )
            lines.append("")
    else:
        lines.append("尚未添加课程。")
    text = path.read_text(encoding="utf-8")
    text = upsert_marked_block(text, "courses", "\n".join(lines))
    atomic_write_text(path, text)
    return path


def build_library(
    root: Path, *, course_selector: Optional[str] = None, word: bool = True
) -> List[Path]:
    root = require_library(root)
    library_meta = load_json(_library_file(root))
    selected = (
        [find_course(root, course_selector)] if course_selector else iter_courses(root)
    )
    outputs: List[Path] = []
    for course in selected:
        outputs.append(update_course_overview(course))
        if word:
            outputs.append(export_course_overview_docx(root, course))
            for lesson in iter_lessons(course["path"]):
                outputs.append(
                    export_lesson_docx(
                        root, course, lesson, library_meta=library_meta
                    )
                )
    outputs.append(update_library_overview(root))
    return outputs


def append_exam_entry(
    root: Path,
    course_selector: str,
    kind: str,
    title: str,
    evidence_level: str,
    sources: Sequence[Dict[str, str]],
    content: str,
    *,
    entry_id: Optional[str] = None,
) -> str:
    if kind not in {"point", "question-type"}:
        raise CourseSystemError("考试条目类型只能是 point 或 question-type")
    prefix = "EP" if kind == "point" else "QT"
    filename = "考点.md" if kind == "point" else "题型.md"
    marker = "exam-points" if kind == "point" else "question-types"
    title = title.strip()
    content = content.strip()
    if not title or not content:
        raise CourseSystemError("标题和内容不能为空")
    normalized_sources = _validate_evidence(evidence_level, list(sources))
    root = require_library(root)
    course = find_course(root, course_selector)
    path = course["path"] / "考试信息" / filename
    text = path.read_text(encoding="utf-8")
    chosen_id = entry_id or new_id(prefix.lower()).upper().replace("EP-", "EP-").replace("QT-", "QT-")
    chosen_id = validate_identifier(chosen_id, "考试条目 ID", max_length=40).upper()
    if not re.fullmatch(rf"{prefix}-[A-Z0-9][A-Z0-9-]*", chosen_id):
        raise CourseSystemError(f"{prefix} 类条目 ID 必须以 {prefix}- 开头")
    existing = parse_exam_entries(path)
    if any(entry["id"] == chosen_id for entry in existing):
        raise CourseSystemError(f"条目 ID 已存在：{chosen_id}")
    record = (
        f"\n### [{chosen_id}] {title}\n\n"
        f"- 证据级别：{EVIDENCE_LABELS[evidence_level]}（`{evidence_level}`）\n"
        f"- 出处：{format_sources(normalized_sources)}\n"
        f"- 内容：{content}\n"
    )
    end_marker = f"<!-- generated:{marker}:end -->"
    if end_marker not in text:
        raise CourseSystemError(f"{filename} 缺少生成区结束标记")
    text = text.replace(end_marker, record.rstrip() + "\n\n" + end_marker, 1)
    atomic_write_text(path, text)
    update_course_overview(course)
    return chosen_id


def _validate_evidence(
    evidence_level: str, sources: List[Dict[str, str]]
) -> List[Dict[str, str]]:
    if evidence_level not in EVIDENCE_LABELS or evidence_level == "legacy_unclassified":
        raise CourseSystemError(
            "证据级别只能是 teacher_explicit、material_inference 或 model_suggestion"
        )
    cleaned: List[Dict[str, str]] = []
    for source in sources:
        if not isinstance(source, dict):
            raise CourseSystemError("每条出处必须是对象")
        source_kind = str(source.get("kind", "")).strip()
        locator = str(source.get("locator") or "").strip()
        if source_kind not in {"teacher", "lesson", "past_paper", "textbook", "model"}:
            raise CourseSystemError(f"未知出处类型：{source_kind}")
        if not locator:
            raise CourseSystemError("每条出处都必须有 locator")
        cleaned.append({"kind": source_kind, "locator": locator})
    if evidence_level == "teacher_explicit":
        if not any(item["kind"] == "teacher" for item in cleaned):
            raise CourseSystemError("“老师明确说明”必须包含 teacher 类型出处")
    elif evidence_level == "material_inference":
        if not any(item["kind"] != "model" for item in cleaned):
            raise CourseSystemError("“材料归纳”必须引用课堂、真题或教材材料")
    elif evidence_level == "model_suggestion":
        if not cleaned:
            cleaned = [{"kind": "model", "locator": "用户请求生成时提出的建议"}]
    return cleaned


def parse_exam_entries(path: Path) -> List[Dict[str, Any]]:
    if not path.exists():
        return []
    text = path.read_text(encoding="utf-8")
    pattern = re.compile(
        r"^###\s+\[([A-Z0-9-]+)\]\s+(.+?)\s*$", re.MULTILINE
    )
    matches = list(pattern.finditer(text))
    entries: List[Dict[str, Any]] = []
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        block = text[match.end() : end]
        evidence_match = re.search(
            r"^- 证据级别：.*?（`([^`]+)`）\s*$", block, re.MULTILINE
        )
        source_match = re.search(r"^- 出处：(.+?)\s*$", block, re.MULTILINE)
        content_match = re.search(r"^- 内容：(.+?)\s*$", block, re.MULTILINE)
        entries.append(
            {
                "id": match.group(1),
                "title": match.group(2).strip(),
                "evidence_level": evidence_match.group(1) if evidence_match else "",
                "source_text": source_match.group(1).strip() if source_match else "",
                "content": content_match.group(1).strip() if content_match else "",
            }
        )
    return entries


def _update_material_indexes(course: Dict[str, Any]) -> None:
    exam_dir = course["path"] / "考试信息"
    data = load_json(exam_dir / "材料索引.json")
    past_lines = [
        "# 历年试题索引",
        "",
        "| ID | 年份 | 名称 | 文件 | 校验值 |",
        "|---|---:|---|---|---|",
    ]
    for item in data.get("past_papers", []):
        past_lines.append(
            f"| {item['id']} | {item.get('year', '')} | {_md_cell(item['title'])} | "
            f"[打开]({item['file']}) | `{item['sha256'][:12]}` |"
        )
    if not data.get("past_papers"):
        past_lines.append("尚未收录历年试题。")
    past_index = exam_dir / "历年试题" / "索引.md"
    text = past_index.read_text(encoding="utf-8") if past_index.exists() else template_text("past-paper-index.md")
    atomic_write_text(
        past_index, upsert_marked_block(text, "past-papers", "\n".join(past_lines))
    )
    textbook_lines = [
        "# 课本索引",
        "",
        "| ID | 名称 | 章节 / 页码 | 文件 | OCR | 校验值 |",
        "|---|---|---|---|---|---|",
    ]
    for item in data.get("textbooks", []):
        details = " / ".join(
            value for value in [item.get("chapter", ""), item.get("pages", "")] if value
        )
        ocr = "已登记" if item.get("ocr_file") else "未登记"
        textbook_lines.append(
            f"| {item['id']} | {_md_cell(item['title'])} | {_md_cell(details)} | "
            f"[打开]({item['file']}) | {ocr} | `{item['sha256'][:12]}` |"
        )
    if not data.get("textbooks"):
        textbook_lines.append("尚未收录课本材料。")
    textbook_index = exam_dir / "课本" / "索引.md"
    text = (
        textbook_index.read_text(encoding="utf-8")
        if textbook_index.exists()
        else template_text("textbook-index.md")
    )
    atomic_write_text(
        textbook_index,
        upsert_marked_block(text, "textbooks", "\n".join(textbook_lines)),
    )


def ingest_material(
    root: Path,
    course_selector: str,
    kind: str,
    title: str,
    source_file: Path,
    *,
    year: Optional[str] = None,
    chapter: str = "",
    pages: str = "",
    ocr_file: Optional[Path] = None,
) -> Dict[str, Any]:
    if kind not in {"past-paper", "textbook"}:
        raise CourseSystemError("材料类型只能是 past-paper 或 textbook")
    root = require_library(root)
    course = find_course(root, course_selector)
    source_file = source_file.expanduser().resolve()
    if not source_file.is_file():
        raise CourseSystemError(f"找不到材料文件：{source_file}")
    folder_name = "历年试题" if kind == "past-paper" else "课本"
    target_dir = course["path"] / "考试信息" / folder_name
    digest = sha256_file(source_file)
    data = load_json(course["path"] / "考试信息" / "材料索引.json")
    collection = "past_papers" if kind == "past-paper" else "textbooks"
    if any(item.get("sha256") == digest for item in data.get(collection, [])):
        raise CourseSystemError("相同材料已经登记过，未重复加入")
    ocr_source = None
    if kind == "textbook" and ocr_file:
        ocr_source = ocr_file.expanduser().resolve()
        if not ocr_source.is_file():
            raise CourseSystemError(f"找不到 OCR 文件：{ocr_source}")

    target = target_dir / safe_name(source_file.name, limit=140)
    if target.is_symlink() or (target.exists() and sha256_file(target) != digest):
        target = unique_child(target_dir, f"{target.stem}-{digest[:6]}{target.suffix}")
    if not target.exists():
        shutil.copy2(source_file, target)
    prefix = "PP" if kind == "past-paper" else "TB"
    entry: Dict[str, Any] = {
        "id": new_id(prefix.lower()).upper(),
        "title": title.strip() or target.stem,
        "file": relative_posix(target, target_dir),
        "sha256": digest,
        "imported_at": now_iso(),
    }
    if kind == "past-paper":
        entry["year"] = (year or "").strip()
    else:
        entry["chapter"] = chapter.strip()
        entry["pages"] = pages.strip()
        if ocr_source:
            ocr_target = target_dir / f"{target.stem}.ocr.md"
            if ocr_target.exists() or ocr_target.is_symlink():
                ocr_target = unique_child(target_dir, f"{target.stem}-{digest[:8]}.ocr.md")
            shutil.copy2(ocr_source, ocr_target)
            entry["ocr_file"] = ocr_target.name
    data.setdefault(collection, []).append(entry)
    write_json(course["path"] / "考试信息" / "材料索引.json", data)
    _update_material_indexes(course)
    update_course_overview(course)
    return entry

