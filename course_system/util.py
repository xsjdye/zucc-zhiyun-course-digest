from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, Optional, Tuple


class CourseSystemError(RuntimeError):
    """An expected user-facing error."""


ROOT = Path(__file__).resolve().parent.parent
TEMPLATE_ROOT = ROOT / "templates" / "course-system"

EVIDENCE_LABELS = {
    "teacher_explicit": "老师明确说明",
    "material_inference": "材料归纳",
    "model_suggestion": "模型建议",
    "legacy_unclassified": "旧版导入，未重新分级",
}

ATTENDANCE_LABELS = {
    "detected": "检测到课堂签到",
    "not_detected": "未发现课堂签到",
    "unknown": "无法判断课堂是否签到",
}

SOURCE_KIND_LABELS = {
    "teacher": "教师",
    "lesson": "课堂",
    "past_paper": "历年试题",
    "textbook": "教材",
    "model": "模型",
}

PROFILE_KEYS = (
    "attendance",
    "key_points",
    "course_content",
    "extensions",
    "tasks",
    "gaps_corrections",
    "transcript",
    "sources",
)

DEFAULT_PROFILE = {
    "attendance": True,
    "key_points": True,
    "course_content": True,
    "extensions": False,
    "tasks": True,
    "gaps_corrections": True,
    "transcript": True,
    "sources": False,
}


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:12]}"


def validate_identifier(value: str, label: str, max_length: int = 64) -> str:
    value = (value or "").strip()
    if not value or len(value) > max_length or not re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9._-]*", value
    ):
        raise CourseSystemError(
            f"{label} 只能包含英文字母、数字、点、下划线和连字符，"
            "并以字母或数字开头"
        )
    return value


def stable_id(prefix: str, value: str, length: int = 12) -> str:
    digest = hashlib.sha256(value.encode("utf-8")).hexdigest()[:length]
    return f"{prefix}-{digest}"


def load_json(path: Path) -> Dict[str, Any]:
    try:
        with path.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError as exc:
        raise CourseSystemError(f"找不到文件：{path}") from exc
    except (OSError, json.JSONDecodeError) as exc:
        raise CourseSystemError(f"无法读取 JSON：{path}（{exc}）") from exc
    if not isinstance(data, dict):
        raise CourseSystemError(f"JSON 顶层必须是对象：{path}")
    return data


def write_json(path: Path, data: Dict[str, Any]) -> None:
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    atomic_write_text(path, text)


def atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        os.replace(temporary, path)
    except Exception:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
    )
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(temporary, path)
    except Exception:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def safe_name(value: str, fallback: str = "未命名", limit: int = 64) -> str:
    value = (value or "").strip()
    value = re.sub(r"[<>:\"/\\|?*\x00-\x1f]", "-", value)
    value = re.sub(r"\s+", " ", value)
    value = value.strip(" .")
    if not value:
        value = fallback
    if len(value) > limit:
        value = value[:limit].rstrip(" .-")
    if value.upper() in {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *{f"COM{i}" for i in range(1, 10)},
        *{f"LPT{i}" for i in range(1, 10)},
    }:
        value = f"_{value}"
    return value


def template_text(name: str) -> str:
    path = TEMPLATE_ROOT / name
    try:
        return path.read_text(encoding="utf-8")
    except OSError as exc:
        raise CourseSystemError(f"缺少模板：{path}") from exc


def render_template(name: str, values: Dict[str, str]) -> str:
    text = template_text(name)
    for key, value in values.items():
        text = text.replace("{{" + key + "}}", value)
    return text


def unique_child(parent: Path, name: str, suffix: Optional[str] = None) -> Path:
    candidate = parent / name
    if not candidate.exists() and not candidate.is_symlink():
        return candidate
    tag = safe_name(suffix or new_id("n").split("-")[-1], fallback="copy", limit=24)
    candidate = parent / f"{name}-{tag}"
    number = 1
    while candidate.exists() or candidate.is_symlink():
        number += 1
        candidate = parent / f"{name}-{tag}-{number}"
    return candidate


def relative_posix(path: Path, root: Path) -> str:
    return path.resolve().relative_to(root.resolve()).as_posix()


def normalize_newlines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def strip_frontmatter(text: str) -> Tuple[Dict[str, str], str]:
    text = normalize_newlines(text)
    if not text.startswith("---\n"):
        return {}, text
    lines = text.split("\n")
    end = None
    for index in range(1, len(lines)):
        if lines[index].strip() == "---":
            end = index
            break
    if end is None:
        return {}, text
    metadata: Dict[str, str] = {}
    for line in lines[1:end]:
        if ":" not in line or line.lstrip().startswith("#"):
            continue
        key, value = line.split(":", 1)
        metadata[key.strip()] = value.strip().strip("\"'")
    return metadata, "\n".join(lines[end + 1 :]).lstrip("\n")


def upsert_marked_block(text: str, name: str, generated: str) -> str:
    start = f"<!-- generated:{name}:start -->"
    end = f"<!-- generated:{name}:end -->"
    block = f"{start}\n{generated.rstrip()}\n{end}"
    pattern = re.compile(
        re.escape(start) + r".*?" + re.escape(end), re.DOTALL
    )
    if pattern.search(text):
        return pattern.sub(lambda _: block, text, count=1)
    return text.rstrip() + "\n\n" + block + "\n"


def bool_from_text(value: str) -> bool:
    normalized = value.strip().lower()
    if normalized in {"1", "true", "yes", "on", "开", "是"}:
        return True
    if normalized in {"0", "false", "no", "off", "关", "否"}:
        return False
    raise CourseSystemError(f"无法识别开关值：{value}（使用 true/false）")


def human_join(items: Iterable[str], separator: str = "；") -> str:
    return separator.join(item for item in items if item)


def format_sources(sources: Iterable[Dict[str, str]]) -> str:
    parts = []
    for source in sources:
        kind = source.get("kind", "lesson")
        locator = source.get("locator", "").strip()
        label = SOURCE_KIND_LABELS.get(kind, kind)
        parts.append(f"{label}：{locator}" if locator else label)
    return "；".join(parts)


def remove_html_comments(text: str) -> str:
    return re.sub(r"<!--.*?-->", "", text, flags=re.DOTALL)

