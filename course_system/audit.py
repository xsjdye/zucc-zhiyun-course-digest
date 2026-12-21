from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List

from .library import (
    COURSE_META,
    LESSON_META,
    SECTION_ALIASES,
    iter_courses,
    iter_lessons,
    parse_exam_entries,
    parse_sections,
    require_library,
    resolve_profile,
    validate_attendance,
)
from .mock import validate_mock_spec
from .util import (
    DEFAULT_PROFILE,
    EVIDENCE_LABELS,
    PROFILE_KEYS,
    CourseSystemError,
    load_json,
    remove_html_comments,
    sha256_file,
    sha256_text,
)


SENSITIVE_SUFFIXES = {
    ".md",
    ".txt",
    ".json",
    ".yaml",
    ".yml",
    ".toml",
    ".log",
    ".ini",
    ".cfg",
    ".csv",
}

SENSITIVE_NAMES = (
    ".env",
    "cookies.json",
    "privacy-keywords.txt",
    "credentials.json",
)

BLOCK_PATTERNS = [
    (
        "课件帧凭证链接",
        re.compile(r"https?://video\.hzcu\.edu\.cn/ai3/ppt/", re.I),
    ),
    ("中国大陆手机号", re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")),
    ("身份证号", re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)")),
    (
        "疑似 token/密钥",
        re.compile(
            r"(?i)\b(?:[a-f0-9]{32,}|eyJ[A-Za-z0-9_\-]{20,}\.[A-Za-z0-9_\-]{10,})\b"
        ),
    ),
]


def _issue(
    issues: List[Dict[str, str]],
    severity: str,
    code: str,
    path: str,
    message: str,
) -> None:
    issues.append(
        {
            "severity": severity,
            "code": code,
            "path": path,
            "message": message,
        }
    )


def _check_profile(
    issues: List[Dict[str, str]], path: str, value: Any
) -> None:
    if not isinstance(value, dict):
        _issue(issues, "error", "profile-type", path, "导出选项必须是对象")
        return
    unknown = sorted(set(value) - set(PROFILE_KEYS))
    if unknown:
        _issue(
            issues,
            "error",
            "profile-key",
            path,
            f"出现未知导出选项：{', '.join(unknown)}",
        )
    for key, item in value.items():
        if key in PROFILE_KEYS and not isinstance(item, bool):
            _issue(
                issues,
                "error",
                "profile-value",
                path,
                f"导出选项 {key} 必须是 true/false",
            )


def _scan_private_text(path: Path, rel: str, issues: List[Dict[str, str]]) -> None:
    if path.suffix.lower() not in SENSITIVE_SUFFIXES or path.stat().st_size > 4 * 1024 * 1024:
        return
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return
    scan_lines = text.splitlines()
    if path.suffix.lower() == ".json":
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            parsed = None

        def flatten(value: object, key: str = "") -> None:
            lowered = key.lower()
            if any(
                marker in lowered
                for marker in ("sha256", "checksum", "source_identity")
            ):
                return
            if isinstance(value, dict):
                for child_key, child_value in value.items():
                    flatten(child_value, str(child_key))
            elif isinstance(value, list):
                for child_value in value:
                    flatten(child_value, key)
            else:
                scan_lines_for_json.append(f"{key}: {value}")

        scan_lines_for_json: List[str] = []
        if parsed is not None:
            flatten(parsed)
            scan_lines = scan_lines_for_json
    for line_number, line in enumerate(scan_lines, 1):
        for label, pattern in BLOCK_PATTERNS:
            if pattern.search(line):
                _issue(
                    issues,
                    "error",
                    "private-sensitive",
                    f"{rel}:{line_number}",
                    f"发现{label}；私有资料库与导出包也不应保存这类值",
                )


def _audit_lesson_evidence(
    source: Path, rel_path: str, issues: List[Dict[str, str]]
) -> None:
    text = remove_html_comments(source.read_text(encoding="utf-8"))
    _title, _preamble, sections = parse_sections(text)
    for heading, content, _order in sections:
        if "重点" not in heading:
            continue
        visible_lines = [
            line.strip()
            for line in content.splitlines()
            if line.strip()
            and not line.strip().startswith(">")
            and not line.strip().startswith("<!--")
        ]
        if not visible_lines or all(
            line.startswith("尚未整理") for line in visible_lines
        ):
            continue
        blocks = list(
            re.finditer(
                r"^###\s+(.+?)\s*$", content, flags=re.MULTILINE
            )
        )
        if not blocks:
            _issue(
                issues,
                "error",
                "keypoint-evidence-structure",
                rel_path,
                "重点速览已有内容，但每条重点没有使用三级标题和证据行；"
                "请按模板逐项写“证据级别 / 出处 / 说明”",
            )
            continue
        for index, match in enumerate(blocks):
            end = blocks[index + 1].start() if index + 1 < len(blocks) else len(content)
            block = content[match.end() : end]
            if not re.search(
                r"证据级别：\s*(老师明确说明|材料归纳|模型建议)", block
            ) or not re.search(r"出处：\s*\S+", block):
                _issue(
                    issues,
                    "error",
                    "keypoint-evidence-missing",
                    rel_path,
                    f"重点“{match.group(1).strip()}”缺少有效的证据级别或出处",
                )


def audit_library(root: Path, *, cloud: bool = False) -> List[Dict[str, str]]:
    root = require_library(root)
    issues: List[Dict[str, str]] = []
    try:
        library = load_json(root / "library.json")
    except CourseSystemError as exc:
        return [
            {
                "severity": "error",
                "code": "library-meta",
                "path": "library.json",
                "message": str(exc),
            }
        ]
    _check_profile(issues, "library.json#default_profile", library.get("default_profile", {}))
    if not (root / "学习总览.md").exists():
        _issue(issues, "error", "missing-overview", "学习总览.md", "缺少资料库总览")
    else:
        overview_text = (root / "学习总览.md").read_text(encoding="utf-8")
        if "<!-- generated:courses:start -->" not in overview_text:
            _issue(
                issues,
                "error",
                "overview-marker",
                "学习总览.md",
                "总览缺少自动生成区标记",
            )

    courses = iter_courses(root)
    course_ids = [str(item["meta"].get("course_id", "")) for item in courses]
    for value, count in Counter(course_ids).items():
        if not value or count > 1:
            _issue(
                issues,
                "error",
                "course-id",
                "课程",
                f"课程 ID 为空或重复：{value or '<空>'}",
            )
    course_pairs = [
        (item["meta"].get("name"), item["meta"].get("term")) for item in courses
    ]
    for pair, count in Counter(course_pairs).items():
        if count > 1:
            _issue(
                issues,
                "error",
                "course-duplicate",
                "课程",
                f"同一学期出现重复课程：{pair[0]}（{pair[1]}）",
            )

    all_lesson_ids: List[str] = []
    all_exam_ids: List[str] = []
    for course in courses:
        meta = course["meta"]
        rel_course = course["path"].relative_to(root).as_posix()
        for field in ("course_id", "name", "term"):
            if not str(meta.get(field, "")).strip():
                _issue(
                    issues,
                    "error",
                    "course-field",
                    f"{rel_course}/{COURSE_META}",
                    f"课程缺少字段：{field}",
                )
        _check_profile(
            issues,
            f"{rel_course}/{COURSE_META}#export_profile",
            meta.get("export_profile", {}),
        )
        overview = course["path"] / "课程概览.md"
        if not overview.exists():
            _issue(
                issues,
                "error",
                "course-overview",
                rel_course,
                "缺少课程概览.md",
            )
        elif "<!-- generated:course:start -->" not in overview.read_text(encoding="utf-8"):
            _issue(
                issues,
                "error",
                "course-overview-marker",
                f"{rel_course}/课程概览.md",
                "课程概览缺少自动生成区标记",
            )

        lessons = iter_lessons(course["path"])
        for lesson in lessons:
            lesson_meta = lesson["meta"]
            lesson_id = str(lesson_meta.get("lesson_id", ""))
            all_lesson_ids.append(lesson_id)
            rel_lesson = lesson["path"].relative_to(root).as_posix()
            if lesson_meta.get("course_id") != meta.get("course_id"):
                _issue(
                    issues,
                    "error",
                    "lesson-course",
                    f"{rel_lesson}/{LESSON_META}",
                    "课时 course_id 与所在课程不一致",
                )
            source = lesson["path"] / "复习资料.md"
            if not source.exists():
                _issue(
                    issues,
                    "error",
                    "lesson-source",
                    rel_lesson,
                    "缺少复习资料.md",
                )
            else:
                if lesson_meta.get("source_type") == "legacy-v2":
                    _issue(
                        issues,
                        "warning",
                        "legacy-evidence-review",
                        f"{rel_lesson}/复习资料.md",
                        "旧版笔记已保留原文；新增考试条目和模拟题前需重新核对证据级别",
                    )
                else:
                    _audit_lesson_evidence(
                        source, f"{rel_lesson}/复习资料.md", issues
                    )
            _check_profile(
                issues,
                f"{rel_lesson}/{LESSON_META}#export_profile",
                lesson_meta.get("export_profile", {}),
            )
            attendance = lesson_meta.get("attendance", {})
            if not isinstance(attendance, dict):
                _issue(
                    issues,
                    "error",
                    "attendance-type",
                    f"{rel_lesson}/{LESSON_META}",
                    "attendance 必须是对象",
                )
            else:
                extras = set(attendance) - {"state", "basis"}
                if extras:
                    _issue(
                        issues,
                        "error",
                        "attendance-extra",
                        f"{rel_lesson}/{LESSON_META}",
                        "考勤字段只允许 state 和 basis，不能记录本人状态："
                        + ", ".join(sorted(extras)),
                    )
                try:
                    validate_attendance(
                        str(attendance.get("state", "")),
                        str(attendance.get("basis", "")),
                    )
                except CourseSystemError as exc:
                    _issue(
                        issues,
                        "error",
                        "attendance-value",
                        f"{rel_lesson}/{LESSON_META}",
                        str(exc),
                    )
            sidecar_path = lesson["path"] / "复习资料.docx.json"
            if source.exists() and sidecar_path.is_file() and (lesson["path"] / "复习资料.docx").is_file():
                sidecar = load_json(sidecar_path)
                profile = resolve_profile(library, meta, lesson_meta)
                expected = sha256_text(
                    source.read_text(encoding="utf-8")
                    + json.dumps(lesson_meta, ensure_ascii=False, sort_keys=True)
                    + json.dumps(profile, ensure_ascii=False, sort_keys=True)
                )
                if sidecar.get("source_sha256") != expected:
                    _issue(
                        issues,
                        "warning",
                        "stale-word",
                        f"{rel_lesson}/复习资料.docx",
                        "Word 成品落后于源稿或导出选项，请重新导出",
                    )
            elif source.exists():
                _issue(
                    issues,
                    "warning",
                    "missing-word",
                    rel_lesson,
                    "尚未导出 Word；运行 export 可生成",
                )

        exam_dir = course["path"] / "考试信息"
        for filename in ("考点.md", "题型.md"):
            entries = parse_exam_entries(exam_dir / filename)
            for entry in entries:
                all_exam_ids.append(entry["id"])
                rel = f"{rel_course}/考试信息/{filename}"
                if entry["evidence_level"] not in EVIDENCE_LABELS or entry[
                    "evidence_level"
                ] == "legacy_unclassified":
                    _issue(
                        issues,
                        "error",
                        "exam-evidence",
                        rel,
                        f"{entry['id']} 的证据级别无效：{entry['evidence_level'] or '<空>'}",
                    )
                if not entry["source_text"] or not entry["content"]:
                    _issue(
                        issues,
                        "error",
                        "exam-fields",
                        rel,
                        f"{entry['id']} 缺少出处或内容",
                    )
                elif entry["evidence_level"] == "teacher_explicit" and not entry[
                    "source_text"
                ].startswith("教师："):
                    _issue(
                        issues,
                        "error",
                        "exam-source-level",
                        rel,
                        f"{entry['id']} 标为老师明确说明，但出处不是教师来源",
                    )
                elif entry[
                    "evidence_level"
                ] == "material_inference" and not re.search(
                    r"(教师|课堂|历年试题|教材)：", entry["source_text"]
                ):
                    _issue(
                        issues,
                        "error",
                        "exam-source-level",
                        rel,
                        f"{entry['id']} 标为材料归纳，但没有课堂、真题或教材来源",
                    )
        material_path = exam_dir / "材料索引.json"
        if material_path.exists():
            materials = load_json(material_path)
            for collection, folder in (
                ("past_papers", "历年试题"),
                ("textbooks", "课本"),
            ):
                for entry in materials.get(collection, []):
                    target = exam_dir / folder / str(entry.get("file", ""))
                    if not target.is_file():
                        _issue(
                            issues,
                            "error",
                            "material-missing",
                            f"{rel_course}/考试信息/{folder}",
                            f"{entry.get('id')} 指向的文件不存在：{entry.get('file')}",
                        )
                    elif entry.get("sha256") and sha256_file(target) != entry["sha256"]:
                        _issue(
                            issues,
                            "error",
                            "material-changed",
                            f"{rel_course}/考试信息/{folder}/{entry.get('file')}",
                            f"{entry.get('id')} 校验值与登记时不一致",
                        )

        for spec_path in sorted((exam_dir / "模拟卷").glob("*/试卷规格.json")):
            spec = load_json(spec_path)
            errors, _warnings, _summary = validate_mock_spec(spec, course["path"])
            for message in errors:
                _issue(
                    issues,
                    "error",
                    "mock-invalid",
                    spec_path.relative_to(root).as_posix(),
                    message,
                )

    for value, count in Counter(all_lesson_ids).items():
        if not value or count > 1:
            _issue(
                issues,
                "error",
                "lesson-id",
                "课时",
                f"lesson_id 为空或重复：{value or '<空>'}",
            )
    for value, count in Counter(all_exam_ids).items():
        if not value or count > 1:
            _issue(
                issues,
                "error",
                "exam-id",
                "考试信息",
                f"考点/题型 ID 为空或重复：{value or '<空>'}",
            )

    for path in sorted(root.rglob("*")):
        if not path.is_file() or ".git" in path.parts:
            continue
        rel = path.relative_to(root).as_posix()
        if path.name.lower() in SENSITIVE_NAMES:
            _issue(
                issues,
                "error",
                "private-file",
                rel,
                "私有资料库中不应混入凭据或敏感词清单",
            )
        _scan_private_text(path, rel, issues)
        if cloud:
            if any(part in {"历年试题", "课本", "迁移原件"} for part in path.parts):
                if path.name not in {"索引.md"}:
                    _issue(
                        issues,
                        "error",
                        "cloud-raw-material",
                        rel,
                        "云端资料包不能夹带完整历年试题、课本或迁移原件",
                    )
            if path.suffix.lower() in {".docx", ".pdf", ".jpg", ".jpeg", ".png", ".webp"}:
                _issue(
                    issues,
                    "error",
                    "cloud-binary",
                    rel,
                    "云端资料包只接收文本化、已审核内容，不直接携带二进制原件",
                )
    return issues


def summarize_issues(issues: List[Dict[str, str]]) -> Dict[str, int]:
    counts = Counter(item["severity"] for item in issues)
    return {"error": counts.get("error", 0), "warning": counts.get("warning", 0)}

