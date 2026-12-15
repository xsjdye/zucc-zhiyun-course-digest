from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from . import __version__
from .audit import audit_library, summarize_issues
from .bundle import create_cloud_bundle
from .library import (
    add_course,
    add_lesson,
    append_exam_entry,
    build_library,
    ingest_material,
    init_library,
    set_profile,
)
from .migration import migrate_legacy
from .mock import generate_mock
from .util import CourseSystemError, bool_from_text


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _emit(data: Any, as_json: bool, text: str) -> None:
    if as_json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        print(text)


def _parse_changes(values: Sequence[str]) -> Dict[str, bool]:
    changes: Dict[str, bool] = {}
    for item in values:
        if "=" not in item:
            raise CourseSystemError(f"导出选项要写成 key=true/false：{item}")
        key, raw = item.split("=", 1)
        changes[key.strip()] = bool_from_text(raw)
    return changes


def _parse_sources(values: Sequence[str]) -> List[Dict[str, str]]:
    sources: List[Dict[str, str]] = []
    for item in values:
        if "=" not in item:
            raise CourseSystemError(f"出处要写成 kind=locator：{item}")
        kind, locator = item.split("=", 1)
        sources.append({"kind": kind.strip(), "locator": locator.strip()})
    return sources


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="course-system",
        description="本地优先、可核验的智云课堂课程复习资料库",
    )
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument(
        "--json", action="store_true", help="以 JSON 输出结果，便于宿主适配器读取"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init-library", help="建立新的私有课程资料库")
    p.add_argument("path", type=Path)
    p.add_argument("--name", default="我的课程资料库")

    p = sub.add_parser("add-course", help="添加课程")
    p.add_argument("library", type=Path)
    p.add_argument("--name", required=True)
    p.add_argument("--term", required=True, help="例如 2026 秋季")
    p.add_argument("--teacher", default="")
    p.add_argument("--persona", default="")
    p.add_argument("--course-id")

    p = sub.add_parser("add-lesson", help="添加一个待整理的课时")
    p.add_argument("library", type=Path)
    p.add_argument("--course", required=True, help="course_id 或课程名")
    p.add_argument("--date", required=True, help="YYYY-MM-DD")
    p.add_argument("--sequence", required=True, type=int)
    p.add_argument("--title", required=True)
    p.add_argument("--sub-id", default="")
    p.add_argument(
        "--attendance",
        choices=("detected", "not_detected", "unknown"),
        default="unknown",
    )
    p.add_argument("--attendance-basis", default="尚未取得可判断课堂是否签到的材料")
    p.add_argument("--lesson-id")

    p = sub.add_parser("profile", help="设置 Word 导出包含哪些章节")
    p.add_argument("library", type=Path)
    p.add_argument("--course", help="course_id 或课程名")
    p.add_argument("--lesson", help="lesson_id、讲次序号或主题；需同时给 --course")
    p.add_argument(
        "--set",
        action="append",
        required=True,
        metavar="KEY=true|false",
        help="可重复，例如 --set transcript=false",
    )

    p = sub.add_parser("add-exam-entry", help="登记可追溯考点或题型")
    p.add_argument("library", type=Path)
    p.add_argument("--course", required=True)
    p.add_argument("--kind", choices=("point", "question-type"), required=True)
    p.add_argument("--title", required=True)
    p.add_argument(
        "--evidence-level",
        choices=("teacher_explicit", "material_inference", "model_suggestion"),
        required=True,
    )
    p.add_argument(
        "--source",
        action="append",
        default=[],
        metavar="KIND=LOCATOR",
        help="KIND 可为 teacher、lesson、past_paper、textbook、model",
    )
    p.add_argument("--content", required=True)
    p.add_argument("--entry-id")

    p = sub.add_parser("ingest-material", help="把历年试题或课本文件复制到私有资料库并登记")
    p.add_argument("library", type=Path)
    p.add_argument("--course", required=True)
    p.add_argument("--kind", choices=("past-paper", "textbook"), required=True)
    p.add_argument("--title", required=True)
    p.add_argument("--file", type=Path, required=True)
    p.add_argument("--year")
    p.add_argument("--chapter", default="")
    p.add_argument("--pages", default="")
    p.add_argument("--ocr-file", type=Path)

    p = sub.add_parser("export", help="更新索引并生成课程概览与课时 Word")
    p.add_argument("library", type=Path)
    p.add_argument("--course")
    p.add_argument("--no-word", action="store_true", help="只更新 Markdown 索引")

    p = sub.add_parser("mock", help="校验试卷蓝图并生成模拟卷 Word")
    p.add_argument("library", type=Path)
    p.add_argument("--course", required=True)
    p.add_argument("spec", type=Path, help="试卷规格 JSON")
    p.add_argument("--validate-only", action="store_true")
    p.add_argument("--replace", action="store_true")

    p = sub.add_parser("audit", help="检查引用、证据、考勤、Word 新鲜度和隐私风险")
    p.add_argument("library", type=Path)
    p.add_argument("--strict", action="store_true", help="提示级也返回非零")
    p.add_argument("--cloud", action="store_true", help="按云端资料包标准检查")

    p = sub.add_parser("migrate", help="把旧版 v2 Markdown 图文笔记迁入新资料库")
    p.add_argument("source", type=Path)
    p.add_argument("library", type=Path)
    p.add_argument("--library-name", default="迁移后的课程资料库")

    p = sub.add_parser("bundle", help="为无本地文件权限的宿主生成经明确批准的脱敏资料包")
    p.add_argument("library", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument(
        "--acknowledge-cloud",
        action="store_true",
        help="确认内容将交给云端宿主；工具仍只生成本地目录，不会上传",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    _configure_stdio()
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "init-library":
            path = init_library(args.path, args.name)
            _emit({"path": str(path)}, args.json, f"已建立私有课程资料库：{path}")
            return 0

        if args.command == "add-course":
            item = add_course(
                args.library,
                args.name,
                args.term,
                teacher=args.teacher,
                persona=args.persona,
                course_id=args.course_id,
            )
            data = {
                "course_id": item["meta"]["course_id"],
                "path": str(item["path"]),
            }
            _emit(
                data,
                args.json,
                f"已添加课程 {args.name}，course_id={data['course_id']}",
            )
            return 0

        if args.command == "add-lesson":
            item = add_lesson(
                args.library,
                args.course,
                args.date,
                args.sequence,
                args.title,
                sub_id=args.sub_id,
                attendance_state=args.attendance,
                attendance_basis=args.attendance_basis,
                lesson_id=args.lesson_id,
            )
            data = {
                "lesson_id": item["meta"]["lesson_id"],
                "path": str(item["path"]),
            }
            _emit(
                data,
                args.json,
                f"已添加课时，lesson_id={data['lesson_id']}：{data['path']}",
            )
            return 0

        if args.command == "profile":
            changes = _parse_changes(args.set)
            profile = set_profile(
                args.library,
                changes,
                course_selector=args.course,
                lesson_selector=args.lesson,
            )
            _emit(profile, args.json, "已更新导出选项；重新运行 export 后生效。")
            return 0

        if args.command == "add-exam-entry":
            sources = _parse_sources(args.source)
            entry_id = append_exam_entry(
                args.library,
                args.course,
                args.kind,
                args.title,
                args.evidence_level,
                sources,
                args.content,
                entry_id=args.entry_id,
            )
            data = {"entry_id": entry_id}
            _emit(data, args.json, f"已登记考试条目：{entry_id}")
            return 0

        if args.command == "ingest-material":
            entry = ingest_material(
                args.library,
                args.course,
                args.kind,
                args.title,
                args.file,
                year=args.year,
                chapter=args.chapter,
                pages=args.pages,
                ocr_file=args.ocr_file,
            )
            _emit(entry, args.json, f"已登记材料：{entry['id']}")
            return 0

        if args.command == "export":
            paths = build_library(
                args.library,
                course_selector=args.course,
                word=not args.no_word,
            )
            data = [str(path) for path in paths]
            _emit(data, args.json, "\n".join(f"已生成：{path}" for path in paths))
            return 0

        if args.command == "mock":
            result = generate_mock(
                args.library,
                args.course,
                args.spec,
                replace=args.replace,
                validate_only=args.validate_only,
            )
            if args.json:
                print(json.dumps(result, ensure_ascii=False, indent=2))
            else:
                if result["errors"]:
                    print("模拟卷校验失败：")
                    for message in result["errors"]:
                        print(f"  - {message}")
                else:
                    print("模拟卷校验通过。")
                    for message in result["warnings"]:
                        print(f"  ⚠ {message}")
                    if result.get("output_dir"):
                        print(f"已生成：{result['output_dir']}")
            return 0 if result["ok"] else 1

        if args.command == "audit":
            issues = audit_library(args.library, cloud=args.cloud)
            counts = summarize_issues(issues)
            result = {"summary": counts, "issues": issues}
            if args.json:
                print(json.dumps(result, ensure_ascii=False, indent=2))
            else:
                print(
                    f"检查完成：错误 {counts['error']}，提示 {counts['warning']}。"
                )
                for item in issues:
                    marker = "ERROR" if item["severity"] == "error" else "提示"
                    print(
                        f"  [{marker}] {item['path']}：{item['message']} "
                        f"({item['code']})"
                    )
            return 1 if counts["error"] or (args.strict and counts["warning"]) else 0

        if args.command == "migrate":
            result = migrate_legacy(
                args.source, args.library, library_name=args.library_name
            )
            if args.json:
                print(json.dumps(result, ensure_ascii=False, indent=2))
            else:
                print(
                    f"原件快照已保存：{result['snapshot_id']}，"
                    f"共 {result['snapshot_files']} 个文本文件。"
                )
                print(f"导入 {len(result['imported'])} 节课，跳过 {len(result['skipped'])} 项。")
                for item in result["skipped"]:
                    print(f"  - {item['source']}：{item['reason']}")
            return 0

        if args.command == "bundle":
            result = create_cloud_bundle(
                args.library,
                args.output,
                acknowledge_cloud=args.acknowledge_cloud,
            )
            _emit(
                result,
                args.json,
                f"已生成云端资料包：{args.output}（未上传，使用前仍需人工复核第三方信息）",
            )
            return 0
    except CourseSystemError as exc:
        if args.json:
            print(
                json.dumps(
                    {"ok": False, "error": str(exc)}, ensure_ascii=False, indent=2
                )
            )
        else:
            print(f"错误：{exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("已取消。", file=sys.stderr)
        return 130
    return 2


if __name__ == "__main__":
    raise SystemExit(main())

