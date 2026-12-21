from __future__ import annotations

import json
import math
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import SCHEMA_VERSION, __version__
from .docx import DocBuilder, render_markdown
from .library import (
    _validate_evidence,
    find_course,
    parse_exam_entries,
)
from .util import (
    EVIDENCE_LABELS,
    CourseSystemError,
    atomic_write_bytes,
    atomic_write_text,
    format_sources,
    load_json,
    new_id,
    now_iso,
    safe_name,
    sha256_text,
    validate_identifier,
    write_json,
)


def _error(errors: List[str], message: str) -> None:
    errors.append(message)


def _positive_score(value: object) -> bool:
    return type(value) in (int, float) and 0 < value < math.inf


def validate_mock_spec(
    spec: Dict[str, Any], course_dir: Path
) -> Tuple[List[str], List[str], Dict[str, Any]]:
    """Return errors, warnings and normalized summary for a paper blueprint."""
    errors: List[str] = []
    warnings: List[str] = []
    exam_dir = course_dir / "考试信息"
    points = parse_exam_entries(exam_dir / "考点.md")
    types = parse_exam_entries(exam_dir / "题型.md")
    point_map = {item["id"]: item for item in points}
    type_map = {item["id"]: item for item in types}

    paper_id = str(spec.get("paper_id", "")).strip()
    if paper_id:
        try:
            validate_identifier(paper_id, "paper_id")
        except CourseSystemError as exc:
            _error(errors, str(exc))
    title = str(spec.get("title") or "").strip()
    if not title:
        _error(errors, "模拟卷标题不能为空")
    duration = spec.get("duration_minutes")
    if type(duration) is not int or duration <= 0:
        _error(errors, "duration_minutes 必须是正整数")
    declared_total = spec.get("total_points")
    if not _positive_score(declared_total):
        _error(errors, "total_points 必须是正数")

    targets = spec.get("targets", [])
    if not isinstance(targets, list) or not targets or not all(isinstance(t, str) for t in targets):
        _error(errors, "targets 必须列出至少一个考点 ID")
        targets = []
    duplicate_targets = [
        item for item, count in Counter(targets).items() if count > 1
    ]
    if duplicate_targets:
        _error(errors, f"targets 中有重复考点：{', '.join(map(str, duplicate_targets))}")
    for target in targets:
        if target not in point_map:
            _error(errors, f"目标考点不存在：{target}")

    blueprint = spec.get("blueprint", [])
    if not isinstance(blueprint, list) or not blueprint:
        _error(errors, "blueprint 必须列出至少一种题型")
        blueprint = []
    blueprint_types: List[str] = []
    for index, item in enumerate(blueprint, 1):
        if not isinstance(item, dict):
            _error(errors, f"blueprint 第 {index} 项必须是对象")
            continue
        type_id = str(item.get("type_id", "")).strip()
        blueprint_types.append(type_id)
        if type_id not in type_map:
            _error(errors, f"蓝图题型不存在：{type_id or '<空>'}")
        count = item.get("count")
        points_each = item.get("points_each")
        if type(count) is not int or count <= 0:
            _error(errors, f"蓝图 {type_id or index} 的 count 必须是正整数")
        if not _positive_score(points_each):
            _error(errors, f"蓝图 {type_id or index} 的 points_each 必须是正数")
    if len(blueprint_types) != len(set(blueprint_types)):
        _error(errors, "blueprint 中同一题型不能出现两次")
    if not errors:
        blueprint_total = sum(
            float(item.get("count", 0)) * float(item.get("points_each", 0))
            for item in blueprint
            if isinstance(item, dict)
        )
        if _positive_score(declared_total) and abs(blueprint_total - declared_total) > 1e-6:
            _error(
                errors,
                f"蓝图小计 {blueprint_total:g} 与 total_points {declared_total:g} 不一致",
            )

    questions = spec.get("questions", [])
    if not isinstance(questions, list) or not questions:
        _error(errors, "questions 必须至少包含一道题")
        questions = []
    question_ids: List[str] = []
    type_counts: Counter[str] = Counter()
    type_scores: Dict[str, List[float]] = defaultdict(list)
    referenced_targets: Counter[str] = Counter()
    actual_total = 0.0
    evidence_counts: Counter[str] = Counter()
    norm_questions: List[Dict[str, Any]] = []

    for index, item in enumerate(questions, 1):
        if not isinstance(item, dict):
            _error(errors, f"questions 第 {index} 项必须是对象")
            continue
        question_id = str(item.get("question_id", "")).strip()
        if not question_id:
            question_id = f"Q{index}"
        question_ids.append(question_id)
        for field in ("prompt", "answer", "explanation"):
            if item.get(field) is None or not str(item[field]).strip():
                _error(errors, f"{question_id} 缺少 {field}")
        type_id = str(item.get("type_id", "")).strip()
        if type_id not in type_map:
            _error(errors, f"{question_id} 的题型不存在：{type_id or '<空>'}")
        score = item.get("score")
        if not _positive_score(score):
            _error(errors, f"{question_id} 的 score 必须是正数")
            score = 0
        else:
            actual_total += float(score)
        type_counts[type_id] += 1
        type_scores[type_id].append(float(score))

        item_targets = item.get("target_ids", [])
        if (not isinstance(item_targets, list) or not item_targets
                or not all(isinstance(t, str) for t in item_targets)):
            _error(errors, f"{question_id} 必须至少关联一个 target_id")
            item_targets = []
        for target in item_targets:
            if target not in targets:
                _error(errors, f"{question_id} 引用了未声明为目标的考点：{target}")
            elif target not in point_map:
                _error(errors, f"{question_id} 引用了不存在的考点：{target}")
            else:
                referenced_targets[target] += 1

        evidence_level = str(item.get("evidence_level", "")).strip()
        sources = item.get("sources", [])
        if not isinstance(sources, list):
            _error(errors, f"{question_id} 的 sources 必须是列表")
            sources = []
        else:
            try:
                sources = _validate_evidence(evidence_level, sources)
            except CourseSystemError as exc:
                _error(errors, f"{question_id}：{exc}")
        if evidence_level not in EVIDENCE_LABELS or evidence_level == "legacy_unclassified":
            _error(errors, f"{question_id} 的证据级别无效：{evidence_level}")
        elif evidence_level == "teacher_explicit":
            for target in item_targets:
                point = point_map.get(target)
                if point and point.get("evidence_level") != "teacher_explicit":
                    _error(
                        errors,
                        f"{question_id} 声称“老师明确说明”，但目标考点 {target} "
                        "不是该证据级别",
                    )
        elif evidence_level == "material_inference":
            for target in item_targets:
                point = point_map.get(target)
                if point and point.get("evidence_level") == "model_suggestion":
                    _error(
                        errors,
                        f"{question_id} 不能把模型建议目标 {target} 升级为材料归纳",
                    )
        evidence_counts[evidence_level] += 1
        norm_questions.append(
            {
                "question_id": question_id,
                "type_id": type_id,
                "score": score,
                "prompt": str(item.get("prompt", "")).strip(),
                "answer": str(item.get("answer", "")).strip(),
                "explanation": str(item.get("explanation", "")).strip(),
                "target_ids": item_targets,
                "evidence_level": evidence_level,
                "sources": sources,
            }
        )

    duplicate_questions = [
        item for item, count in Counter(question_ids).items() if count > 1
    ]
    if duplicate_questions:
        _error(errors, f"question_id 重复：{', '.join(duplicate_questions)}")
    if _positive_score(declared_total) and abs(actual_total - declared_total) > 1e-6:
        _error(errors, f"题目总分 {actual_total:g} 与 total_points {declared_total:g} 不一致")

    blueprint_map = {
        str(item.get("type_id", "")).strip(): item
        for item in blueprint
        if isinstance(item, dict)
    }
    for type_id in set(blueprint_map) | set(type_counts):
        expected = blueprint_map.get(type_id)
        if not expected:
            _error(errors, f"题目使用了蓝图未声明的题型：{type_id}")
            continue
        count = expected.get("count")
        points_each = expected.get("points_each")
        if type_counts.get(type_id, 0) != count:
            _error(
                errors,
                f"题型 {type_id} 数量为 {type_counts.get(type_id, 0)}，蓝图要求 {count}",
            )
        if _positive_score(points_each) and any(
            abs(value - float(points_each)) > 1e-6
            for value in type_scores[type_id]
        ):
            _error(
                errors,
                f"题型 {type_id} 的单题分值不都等于蓝图要求 {points_each}",
            )

    for target in targets:
        if target in point_map and referenced_targets.get(target, 0) == 0:
            _error(errors, f"声明了目标考点 {target}，但没有题目覆盖它")

    if not any(
        item.get("evidence_level") == "teacher_explicit"
        for item in norm_questions
    ):
        warnings.append("本卷没有老师明确说明级别的题目，请确认是否符合本次复习目标")
    if evidence_counts.get("model_suggestion", 0):
        warnings.append(
            f"本卷含 {evidence_counts['model_suggestion']} 道模型建议题，答案需人工核对"
        )

    summary = {
        "title": title,
        "duration_minutes": duration,
        "total_points": declared_total,
        "question_count": len(norm_questions),
        "actual_total": actual_total,
        "type_counts": dict(type_counts),
        "target_count": len(targets),
        "referenced_targets": referenced_targets,
        "evidence_counts": dict(evidence_counts),
        "questions": norm_questions,
    }
    return errors, warnings, summary


def _paper_markdown(
    spec: Dict[str, Any],
    summary: Dict[str, Any],
    course_name: str,
    type_map: Dict[str, Dict[str, Any]],
) -> str:
    lines = [
        f"# {spec['title']}",
        "",
        f"> 课程：{course_name}　建议时长：{summary['duration_minutes']} 分钟　"
        f"满分：{summary['total_points']:g} 分",
        "> 模拟卷只依据登记的考点、题型、历年试题和课本生成；请以任课教师公布的信息为准。",
        "",
        "## 考生须知",
        "",
        "1. 按题号作答，主观题写出必要步骤或论证。",
        "2. 试卷不含答案；答案、解析与逐题依据见配套文件。",
        "",
        "## 试题",
        "",
    ]
    for index, question in enumerate(summary["questions"], 1):
        type_label = type_map.get(question["type_id"], {}).get("title", question["type_id"])
        lines.extend(
            [
                f"### {index}. {question['question_id']}（{type_label}，{question['score']:g} 分）",
                "",
                question["prompt"],
                "",
            ]
        )
    return "\n".join(lines).rstrip() + "\n"


def _answers_markdown(
    spec: Dict[str, Any],
    summary: Dict[str, Any],
    point_map: Dict[str, Dict[str, Any]],
) -> str:
    lines = [
        f"# {spec['title']} · 答案与解析",
        "",
        "> 每题保留证据级别、目标考点和来源。模型建议题不能直接当作教师公布的考试结论。",
        "",
    ]
    for index, question in enumerate(summary["questions"], 1):
        level = question["evidence_level"]
        point_titles = "；".join(
            f"{target} {point_map.get(target, {}).get('title', '')}".strip()
            for target in question["target_ids"]
        )
        lines.extend(
            [
                f"## {index}. {question['question_id']}（{question['score']:g} 分）",
                "",
                f"**答案：** {question['answer']}",
                "",
                f"**解析：** {question['explanation']}",
                "",
                f"> 证据级别：{EVIDENCE_LABELS.get(level, level)}　目标考点：{point_titles}",
                f"> 出处：{format_sources(question['sources'])}",
                "",
            ]
        )
    return "\n".join(lines).rstrip() + "\n"


def _mapping_markdown(
    summary: Dict[str, Any], point_map: Dict[str, Dict[str, Any]]
) -> str:
    lines = [
        "# 题目来源映射",
        "",
        "| 题号 | 分值 | 证据级别 | 目标考点 | 出处 |",
        "|---|---:|---|---|---|",
    ]
    for question in summary["questions"]:
        lines.append(
            "| "
            + " | ".join(
                [
                    question["question_id"],
                    f"{question['score']:g}",
                    EVIDENCE_LABELS.get(
                        question["evidence_level"], question["evidence_level"]
                    ),
                    "；".join(
                        f"{target} {point_map.get(target, {}).get('title', '')}".strip()
                        for target in question["target_ids"]
                    ).replace("|", "\\|"),
                    format_sources(question["sources"]).replace("|", "\\|"),
                ]
            )
            + " |"
        )
    lines.extend(
        [
            "",
            "## 考点覆盖",
            "",
            "| 考点 | 证据级别 | 题目数量 |",
            "|---|---|---:|",
        ]
    )
    for target, count in sorted(summary["referenced_targets"].items()):
        point = point_map.get(target, {})
        lines.append(
            f"| {target} {point.get('title', '')} | "
            f"{EVIDENCE_LABELS.get(point.get('evidence_level', ''), '未分级')} | {count} |"
        )
    return "\n".join(lines).rstrip() + "\n"


def _write_docx(path: Path, markdown: str, title: str) -> None:
    builder = DocBuilder()
    render_markdown(builder, markdown, include_title=True)
    atomic_write_bytes(path, builder.to_bytes(title, "模拟考试"))


def generate_mock(
    root: Path,
    course_selector: str,
    spec_path: Path,
    *,
    replace: bool = False,
    validate_only: bool = False,
) -> Dict[str, Any]:
    course = find_course(root, course_selector)
    spec = load_json(spec_path.expanduser().resolve())
    if spec.get("course_id") and spec["course_id"] != course["meta"]["course_id"]:
        raise CourseSystemError("试卷规格里的 course_id 与所选课程不一致")
    errors, warnings, summary = validate_mock_spec(spec, course["path"])
    result = {
        "ok": not errors,
        "errors": errors,
        "warnings": warnings,
        "summary": summary,
    }
    if errors or validate_only:
        return result

    exam_dir = course["path"] / "考试信息"
    points = parse_exam_entries(exam_dir / "考点.md")
    types = parse_exam_entries(exam_dir / "题型.md")
    point_map = {item["id"]: item for item in points}
    type_map = {item["id"]: item for item in types}
    paper_id = str(spec.get("paper_id", "")).strip()
    if not paper_id:
        paper_id = new_id("paper")
    else:
        paper_id = validate_identifier(paper_id, "paper_id")
    folder_name = safe_name(
        f"{summary['title']}-{paper_id.split('-')[-1]}", fallback="模拟卷", limit=90
    )
    target_dir = exam_dir / "模拟卷" / folder_name
    if target_dir.exists() and not replace:
        raise CourseSystemError(
            f"该模拟卷已存在：{target_dir}；确认覆盖时传 --replace"
        )
    if target_dir.exists():
        previous = load_json(target_dir / "试卷规格.json")
        if previous.get("paper_id") != paper_id:
            raise CourseSystemError("输出目录属于另一份模拟卷，请使用不同的标题或 ID")
    target_dir.mkdir(parents=True, exist_ok=True)
    normalized = dict(spec)
    normalized["schema_version"] = SCHEMA_VERSION
    normalized["paper_id"] = paper_id
    normalized["course_id"] = course["meta"]["course_id"]
    write_json(target_dir / "试卷规格.json", normalized)

    paper_md = _paper_markdown(
        normalized, summary, course["meta"]["name"], type_map
    )
    answers_md = _answers_markdown(normalized, summary, point_map)
    mapping_md = _mapping_markdown(summary, point_map)
    atomic_write_text(target_dir / "试卷.md", paper_md)
    atomic_write_text(target_dir / "答案与解析.md", answers_md)
    atomic_write_text(target_dir / "题目来源映射.md", mapping_md)
    _write_docx(target_dir / "试卷.docx", paper_md, f"{summary['title']} · 试卷")
    _write_docx(
        target_dir / "答案与解析.docx", answers_md, f"{summary['title']} · 答案与解析"
    )
    _write_docx(
        target_dir / "题目来源映射.docx",
        mapping_md,
        f"{summary['title']} · 题目来源映射",
    )
    write_json(
        target_dir / "生成记录.json",
        {
            "schema_version": SCHEMA_VERSION,
            "paper_id": paper_id,
            "source_spec_sha256": sha256_text(
                json.dumps(normalized, ensure_ascii=False, sort_keys=True)
            ),
            "question_count": summary["question_count"],
            "total_points": summary["actual_total"],
            "evidence_counts": summary["evidence_counts"],
            "warnings": warnings,
            "renderer": f"stdlib-docx/{__version__}",
            "generated_at": now_iso(),
            "files": [
                "试卷.md",
                "试卷.docx",
                "答案与解析.md",
                "答案与解析.docx",
                "题目来源映射.md",
                "题目来源映射.docx",
                "试卷规格.json",
            ],
        },
    )
    result["output_dir"] = str(target_dir)
    return result

