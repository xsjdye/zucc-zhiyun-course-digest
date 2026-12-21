from __future__ import annotations

import re
import shutil
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .library import (
    add_course,
    add_lesson,
    find_course,
    init_library,
    is_library,
    iter_courses,
    iter_lessons,
    require_library,
)
from .util import (
    CourseSystemError,
    atomic_write_text,
    load_json,
    now_iso,
    sha256_file,
    sha256_text,
    stable_id,
    strip_frontmatter,
    write_json,
)


TEXT_SUFFIXES = {".md", ".txt"}
BLOCKED_SOURCE_NAMES = {
    ".env",
    "cookies.json",
    "privacy-keywords.txt",
    "credentials.json",
}


def _is_safe_snapshot_file(path: Path, source: Path) -> bool:
    try:
        relative = path.relative_to(source)
    except ValueError:
        return False
    if path.is_symlink():
        return False
    if any(part.startswith(".") for part in relative.parts):
        return False
    lowered = path.name.lower()
    if lowered in BLOCKED_SOURCE_NAMES or "cookie" in lowered or "keyword" in lowered:
        return False
    if path.suffix.lower() not in TEXT_SUFFIXES:
        return False
    try:
        if path.stat().st_size > 2 * 1024 * 1024:
            return False
    except OSError:
        return False
    return True


def _snapshot_id(files: List[Path], source: Path) -> str:
    records = []
    for path in sorted(files, key=lambda item: item.relative_to(source).as_posix()):
        records.append(
            f"{path.relative_to(source).as_posix()}\0{sha256_file(path)}"
        )
    return stable_id("legacy", "\n".join(records), 16).split("-")[-1]


def _snapshot(source: Path, library: Path) -> Tuple[str, List[Path]]:
    files = [
        path
        for path in source.rglob("*")
        if path.is_file() and _is_safe_snapshot_file(path, source)
    ]
    if not files:
        raise CourseSystemError("旧资料目录里没有可迁移的 Markdown/文本文件")
    snapshot_id = _snapshot_id(files, source)
    target = library / "迁移原件" / snapshot_id
    if not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=target.parent) as staging:
            staged = Path(staging) / snapshot_id
            for path in files:
                destination = staged / path.relative_to(source)
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, destination)
            staged.rename(target)
    return snapshot_id, [target / path.relative_to(source) for path in files]


def _legacy_record(path: Path, source: Path) -> Optional[Dict[str, Any]]:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    metadata, body = strip_frontmatter(text)
    if metadata.get("format") != "v2":
        return None
    course_name = metadata.get("course", "").strip()
    date_value = metadata.get("date", "").strip()
    if not course_name or course_name.startswith("<") or not re.fullmatch(
        r"\d{4}-\d{2}-\d{2}", date_value
    ):
        return None
    lecture = metadata.get("lecture", "").strip()
    sequence_match = re.search(r"\d+", lecture)
    sequence = int(sequence_match.group(0)) if sequence_match else 0
    h1_match = re.search(r"^#\s+(.+?)\s*$", body, re.MULTILINE)
    title = h1_match.group(1).strip() if h1_match else (lecture or path.stem)
    title = re.sub(r"^.*?·\s*", "", title).strip() or path.stem
    year = date_value[:4]
    term = metadata.get("term", "").strip() or f"{year} 学年"
    return {
        "path": path,
        "relative": path.relative_to(source).as_posix(),
        "metadata": metadata,
        "body": body,
        "course_name": course_name,
        "term": term,
        "teacher": metadata.get("teacher", "").strip(),
        "persona": metadata.get("persona", "").strip(),
        "date": date_value,
        "lecture": lecture,
        "sequence": sequence,
        "title": title,
    }


def migrate_legacy(
    source_path: Path, library_path: Path, *, library_name: str = "迁移后的课程资料库"
) -> Dict[str, Any]:
    source = source_path.expanduser().resolve()
    if not source.is_dir():
        raise CourseSystemError(f"旧资料目录不存在：{source}")
    if is_library(source):
        raise CourseSystemError("迁移源已经是新资料库，拒绝递归迁入")
    library = library_path.expanduser().resolve()
    if library == source or source in library.parents:
        raise CourseSystemError("新资料库不能位于旧资料目录内，以免重复迁入")
    if not library.exists():
        library = init_library(library, library_name)
    else:
        library = require_library(library)
    snapshot_id, snapshot_files = _snapshot(source, library)

    records: List[Dict[str, Any]] = []
    for path in snapshot_files:
        record = _legacy_record(path, library / "迁移原件" / snapshot_id)
        if record:
            records.append(record)
    if not records:
        raise CourseSystemError(
            "已保存原件快照，但没有发现带 format: v2、课程与日期 front matter 的课时笔记"
        )

    course_groups: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
    for record in records:
        course_groups.setdefault(
            (record["course_name"], record["term"]), []
        ).append(record)
    for group in course_groups.values():
        missing = [item for item in group if item["sequence"] <= 0]
        used = {item["sequence"] for item in group}
        fallback = 1
        for item in sorted(missing, key=lambda x: (x["date"], x["relative"])):
            while fallback in used:
                fallback += 1
            item["sequence"] = fallback
            fallback += 1

    existing_courses = {
        (item["meta"].get("name"), item["meta"].get("term")): item
        for item in iter_courses(library)
    }
    existing_lessons = []
    for course in iter_courses(library):
        existing_lessons.extend(iter_lessons(course["path"]))
    migration_identities = {
        item["meta"].get("migration", {}).get("source_identity")
        for item in existing_lessons
        if isinstance(item["meta"].get("migration"), dict)
    }
    migration_identities.discard(None)

    imported: List[Dict[str, str]] = []
    skipped: List[Dict[str, str]] = []
    for (course_name, term), group in sorted(course_groups.items()):
        course = existing_courses.get((course_name, term))
        if not course:
            teacher = next((item["teacher"] for item in group if item["teacher"]), "")
            persona = next((item["persona"] for item in group if item["persona"]), "")
            course_id = stable_id("course", f"{term}\0{course_name}", 14)
            try:
                course = add_course(
                    library,
                    course_name,
                    term,
                    teacher=teacher,
                    persona=persona,
                    course_id=course_id,
                )
            except CourseSystemError:
                course = next(
                    item
                    for item in iter_courses(library)
                    if item["meta"].get("course_id") == course_id
                )
            existing_courses[(course_name, term)] = course
        for record in sorted(group, key=lambda item: (item["date"], item["sequence"], item["relative"])):
            identity = sha256_text(
                "\0".join(
                    [
                        record["course_name"],
                        record["date"],
                        record["lecture"],
                        record["relative"],
                    ]
                )
            )
            if identity in migration_identities:
                skipped.append(
                    {
                        "source": record["relative"],
                        "reason": "同一旧笔记已经迁移过；为避免重复未再次导入",
                    }
                )
                continue
            lesson_id = stable_id("lesson-legacy", identity, 14)
            try:
                lesson = add_lesson(
                    library,
                    course["meta"]["course_id"],
                    record["date"],
                    record["sequence"],
                    record["title"],
                    sub_id=record["metadata"].get("sub_id", ""),
                    attendance_state="unknown",
                    attendance_basis="旧版 v2 笔记没有可核验的课堂签到记录",
                    lesson_id=lesson_id,
                )
            except CourseSystemError as exc:
                skipped.append(
                    {
                        "source": record["relative"],
                        "reason": str(exc),
                    }
                )
                continue
            body = record["body"].rstrip() + "\n"
            if not re.search(r"^#\s+", body, re.MULTILINE):
                body = f"# {course_name} · {record['title']}\n\n{body}"
            atomic_write_text(lesson["path"] / "复习资料.md", body)
            lesson["meta"].update(
                {
                    "status": "migrated",
                    "source_type": "legacy-v2",
                    "updated_at": now_iso(),
                    "migration": {
                        "from_format": "v2",
                        "snapshot_id": snapshot_id,
                        "source_relative": record["relative"],
                        "source_sha256": sha256_text(
                            record["path"].read_text(encoding="utf-8")
                        ),
                        "source_identity": identity,
                        "imported_at": now_iso(),
                    },
                }
            )
            write_json(lesson["metadata_path"], lesson["meta"])
            migration_identities.add(identity)
            imported.append(
                {
                    "source": record["relative"],
                    "lesson_id": lesson_id,
                    "course_id": course["meta"]["course_id"],
                }
            )
    return {
        "snapshot_id": snapshot_id,
        "snapshot_files": len(snapshot_files),
        "imported": imported,
        "skipped": skipped,
    }

