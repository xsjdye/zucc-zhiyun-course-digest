from __future__ import annotations

import json
import shutil
import tempfile
import unittest
import zipfile
from pathlib import Path
from xml.etree import ElementTree

from course_system.audit import audit_library
from course_system.bundle import create_cloud_bundle
from course_system.capabilities import (
    Capabilities,
    HOST_IDS,
    load_adapter,
    route_capabilities,
)
from course_system.library import (
    add_course,
    add_lesson,
    append_exam_entry,
    build_library,
    find_course,
    find_lesson,
    ingest_material,
    init_library,
    iter_lessons,
    set_profile,
)
from course_system.migration import migrate_legacy
from course_system.mock import generate_mock, validate_mock_spec
from course_system.util import CourseSystemError, load_json, write_json


WORD_NS = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}


def docx_text(path: Path) -> str:
    with zipfile.ZipFile(path) as archive:
        bad = archive.testzip()
        if bad:
            raise AssertionError(f"损坏的 DOCX 条目：{bad}")
        root = ElementTree.fromstring(archive.read("word/document.xml"))
    return "\n".join(node.text or "" for node in root.findall(".//w:t", WORD_NS))


class CourseSystemTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.library = init_library(self.base / "library", "示例学习库")
        self.course = add_course(
            self.library,
            "数字媒体基础",
            "2026 秋季",
            teacher="示例教师",
            persona="内容策略师",
            course_id="course-test01",
        )

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_build_stable_ids_rename_and_valid_word(self) -> None:
        with self.assertRaises(CourseSystemError):
            add_course(
                self.library,
                "危险 ID 示例",
                "2026 秋季",
                course_id="../../逃逸",
            )
        first = add_lesson(
            self.library,
            "course-test01",
            "2026-10-08",
            1,
            "媒介环境",
            lesson_id="lesson-test01",
        )
        add_lesson(
            self.library,
            "course-test01",
            "2026-10-15",
            2,
            "媒介偏向",
            lesson_id="lesson-test02",
        )
        original_folder = first["path"]
        renamed = original_folder.parent / "改过名字的文件夹"
        original_folder.rename(renamed)

        outputs = build_library(self.library)
        self.assertTrue(outputs)
        course = find_course(self.library, "course-test01")
        lesson = find_lesson(course, "lesson-test01")
        self.assertEqual(lesson["path"], renamed)
        overview = (course["path"] / "课程概览.md").read_text(encoding="utf-8")
        self.assertIn("改过名字的文件夹/复习资料.md", overview)
        self.assertIn("[Word](课时/改过名字的文件夹/复习资料.docx)", overview)

        lesson_word = renamed / "复习资料.docx"
        text = docx_text(lesson_word)
        with zipfile.ZipFile(lesson_word) as archive:
            rels = archive.read("word/_rels/document.xml.rels").decode("utf-8")
            self.assertIn("relationships/styles", rels)
            self.assertIn('Target="styles.xml"', rels)
        self.assertIn("数字媒体基础", text)
        self.assertIn("课堂考勤", text)
        self.assertIn("不代表本人签到状态", text)
        sidecar = load_json(renamed / "复习资料.docx.json")
        self.assertEqual(sidecar["source_file"], "复习资料.md")
        self.assertEqual(len(sidecar["source_sha256"]), 64)

        course_word = course["path"] / "课程概览.docx"
        self.assertIn("课时索引", docx_text(course_word))
        root_index = (self.library / "学习总览.md").read_text(encoding="utf-8")
        self.assertIn("数字媒体基础", root_index)
        self.assertEqual(
            [item["severity"] for item in audit_library(self.library)],
            [],
        )

    def test_attendance_is_class_event_not_person_status(self) -> None:
        lesson = add_lesson(
            self.library,
            "course-test01",
            "2026-10-08",
            1,
            "课堂签到证据",
            attendance_state="detected",
            attendance_basis="转写开头出现教师组织课堂签到的明确口令",
        )
        with self.assertRaises(CourseSystemError):
            add_lesson(
                self.library,
                "course-test01",
                "2026-10-15",
                2,
                "错误口径",
                attendance_state="detected",
                attendance_basis="本人已签到",
            )
        metadata_path = lesson["metadata_path"]
        metadata = load_json(metadata_path)
        metadata["attendance"]["personal_status"] = "signed"
        write_json(metadata_path, metadata)
        issues = audit_library(self.library)
        self.assertTrue(
            any(item["code"] == "attendance-extra" for item in issues),
            issues,
        )

    def test_profile_controls_word_sections_and_order(self) -> None:
        lesson = add_lesson(
            self.library,
            "course-test01",
            "2026-10-08",
            1,
            "可选章节",
        )
        markdown = """# 数字媒体基础 · 第 01 讲 · 可选章节

## 课程正文

正文标记ALPHA

**【延】** 旧版补充
补充续行
**【课】** 课堂原话

```mermaid
媒介 -->|改变| 呈现方式
```

## 重点速览

重点标记BETA

> 证据级别：老师明确说明

## 延伸

延伸标记GAMMA

## 逐字稿

逐字稿标记DELTA
"""
        (lesson["path"] / "复习资料.md").write_text(markdown, encoding="utf-8")
        set_profile(
            self.library,
            {"transcript": False, "extensions": False, "attendance": False, "key_points": True},
            course_selector="course-test01",
            lesson_selector=lesson["meta"]["lesson_id"],
        )
        build_library(self.library, course_selector="course-test01")
        text = docx_text(lesson["path"] / "复习资料.docx")
        self.assertLess(text.index("重点标记BETA"), text.index("正文标记ALPHA"))
        self.assertIn("关系图", text)
        self.assertNotIn("-->", text)
        self.assertNotIn("逐字稿标记DELTA", text)
        self.assertNotIn("延伸标记GAMMA", text)
        self.assertNotIn("课堂考勤", text)
        self.assertNotIn("旧版补充", text)
        self.assertNotIn("补充续行", text)
        self.assertIn("课堂原话", text)
        output = self.base / "filtered"
        manifest = create_cloud_bundle(self.library, output, acknowledge_cloud=True)
        cloud = (output / manifest["courses"][0]["file"]).read_text(encoding="utf-8")
        self.assertNotIn("课堂签到", cloud)
        self.assertNotIn("旧版补充", cloud)
        self.assertIn("课堂原话", cloud)

        set_profile(
            self.library,
            {"transcript": True, "extensions": True},
            course_selector="course-test01",
            lesson_selector=lesson["meta"]["lesson_id"],
        )
        build_library(self.library, course_selector="course-test01")
        text = docx_text(lesson["path"] / "复习资料.docx")
        self.assertIn("逐字稿标记DELTA", text)
        self.assertIn("延伸标记GAMMA", text)
        self.assertIn("旧版补充", text)

    def test_exam_evidence_and_mock_validation(self) -> None:
        with self.assertRaises(CourseSystemError):
            append_exam_entry(
                self.library,
                "course-test01",
                "point",
                "无依据推断",
                "teacher_explicit",
                [],
                "不应登记",
            )
        point_id = append_exam_entry(
            self.library,
            "course-test01",
            "point",
            "媒介改变信息呈现",
            "teacher_explicit",
            [{"kind": "teacher", "locator": "第01讲 00:10-00:40"}],
            "教师明确说明媒介会改变信息呈现方式。",
            entry_id="EP-TEST1",
        )
        type_id = append_exam_entry(
            self.library,
            "course-test01",
            "question-type",
            "简答题",
            "teacher_explicit",
            [{"kind": "teacher", "locator": "第01讲 00:45-00:50"}],
            "结合例子解释概念。",
            entry_id="QT-TEST1",
        )
        self.assertEqual(point_id, "EP-TEST1")
        self.assertEqual(type_id, "QT-TEST1")

        spec = {
            "paper_id": "paper-test1",
            "course_id": "course-test01",
            "title": "数字媒体基础模拟卷",
            "duration_minutes": 30,
            "total_points": 10,
            "targets": [point_id],
            "blueprint": [
                {"type_id": type_id, "count": 1, "points_each": 10}
            ],
            "questions": [
                {
                    "question_id": "Q1",
                    "type_id": type_id,
                    "score": 10,
                    "prompt": "为什么说媒介会改变信息呈现？",
                    "answer": "结合信息组织、表达方式和接受方式说明。",
                    "explanation": "必须建立媒介与呈现方式变化的联系。",
                    "target_ids": [point_id],
                    "evidence_level": "teacher_explicit",
                    "sources": [
                        {"kind": "teacher", "locator": "第01讲 00:10-00:40"}
                    ],
                }
            ],
        }
        spec_path = self.base / "paper.json"
        write_json(spec_path, spec)
        result = generate_mock(
            self.library, "course-test01", spec_path, replace=False
        )
        self.assertTrue(result["ok"], result)
        output = Path(result["output_dir"])
        self.assertIn("试题", docx_text(output / "试卷.docx"))
        self.assertIn("答案与解析", docx_text(output / "答案与解析.docx"))
        self.assertIn("考点覆盖", docx_text(output / "题目来源映射.docx"))

        broken = dict(spec)
        broken["questions"] = [dict(spec["questions"][0], score=9)]
        errors, _warnings, _summary = validate_mock_spec(
            broken, self.course["path"]
        )
        self.assertTrue(any("总分" in item for item in errors), errors)

        upgrade = dict(spec)
        model_point = append_exam_entry(
            self.library,
            "course-test01",
            "point",
            "模型补充概念",
            "model_suggestion",
            [{"kind": "model", "locator": "生成建议"}],
            "仅作扩展。",
            entry_id="EP-MODEL1",
        )
        upgraded = dict(spec)
        upgraded["targets"] = [model_point]
        upgraded["questions"] = [
            dict(
                spec["questions"][0],
                target_ids=[model_point],
                evidence_level="material_inference",
                sources=[
                    {"kind": "textbook", "locator": "第1章第2页"}
                ],
            )
        ]
        errors, _warnings, _summary = validate_mock_spec(
            upgraded, self.course["path"]
        )
        self.assertTrue(any("不能把模型建议" in item for item in errors), errors)

    def test_cloud_bundle_cross_term_and_private_sections(self) -> None:
        add_course(self.library, "数字媒体基础", "2027 春季")
        lesson = add_lesson(self.library, "course-test01", "2026-10-08", 1, "测试")
        (lesson["path"] / "复习资料.md").write_text(
            "## 课程正文\n保留正文\n<!-- 私人备注 -->\n"
            "## 第 1 段逐字稿\n隐藏转写\n~~~\n## 重点\n隐藏示例\n~~~\n"
            "## 重点出处索引\n隐藏索引\n", encoding="utf-8"
        )
        output = self.base / "bundle"
        manifest = create_cloud_bundle(self.library, output, acknowledge_cloud=True)
        courses = manifest["courses"]
        self.assertEqual(len({c["file"] for c in courses}), 2)
        for course in courses:
            text = (output / course["file"]).read_text(encoding="utf-8")
            self.assertIn(course["course_id"], text)
            self.assertNotIn("隐藏", text)
            self.assertNotIn("私人备注", text)
            if course["course_id"] == "course-test01":
                self.assertIn("保留正文", text)

    def test_import_deduplication_and_ocr_collision(self) -> None:
        folder = self.course["path"] / "考试信息" / "课本"
        ocr = self.base / "text.md"
        def ingest(filename, content):
            source = self.base / filename
            source.write_bytes(content)
            return ingest_material(self.library, "course-test01", "textbook",
                                   "教材", source, ocr_file=ocr)

        with self.assertRaises(CourseSystemError):
            ingest("book.pdf", b"first")
        self.assertFalse((folder / "book.pdf").exists())
        ocr.write_text("第一本", encoding="utf-8")
        first = ingest("book.pdf", b"first")
        ocr.write_text("第二本", encoding="utf-8")
        second = ingest("book.docx", b"second")
        self.assertNotEqual(first["ocr_file"], second["ocr_file"])
        self.assertEqual((folder / first["ocr_file"]).read_text(encoding="utf-8"), "第一本")
        with self.assertRaises(CourseSystemError):
            ingest("duplicate.pdf", b"first")
        self.assertFalse((folder / "duplicate.pdf").exists())

    def test_bad_mock_fields_report_validation_errors(self) -> None:
        spec = {
            "targets": [{}],
            "blueprint": [{"type_id": "QT-A", "count": 1, "points_each": "bad"}],
            "questions": [{"type_id": "QT-A", "score": True, "sources": [None],
                           "target_ids": [[]], "evidence_level": "teacher_explicit"}],
            "total_points": float("nan"),
        }
        errors, _, _ = validate_mock_spec(spec, self.course["path"])
        for field in ("targets", "points_each", "score", "出处", "total_points"):
            self.assertTrue(any(field in error for error in errors), errors)

    def test_migration_refuses_recursive_target(self) -> None:
        legacy = self.base / "old"
        legacy.mkdir()
        with self.assertRaises(CourseSystemError):
            migrate_legacy(legacy, legacy / "new")
        self.assertFalse((legacy / "new").exists())

    def test_missing_word_with_sidecar(self) -> None:
        lesson = add_lesson(self.library, "course-test01", "2026-10-08", 1, "测试")
        build_library(self.library)
        (lesson["path"] / "复习资料.docx").unlink()
        self.assertIn("missing-word", {issue["code"] for issue in audit_library(self.library)})

    def test_material_copy_dedupe_cloud_bundle_and_safety(self) -> None:
        source_file = self.base / "课本样例.pdf"
        source_file.write_bytes(b"fictional textbook bytes")
        ocr_file = self.base / "课本样例.txt"
        ocr_file.write_text("虚构的本地 OCR 内容", encoding="utf-8")
        entry = ingest_material(
            self.library,
            "course-test01",
            "textbook",
            "课程课本",
            source_file,
            chapter="第一章",
            pages="1-10",
            ocr_file=ocr_file,
        )
        self.assertEqual(entry["chapter"], "第一章")
        stored = (
            self.course["path"] / "考试信息" / "课本" / entry["file"]
        )
        self.assertTrue(stored.exists())
        with self.assertRaises(CourseSystemError):
            ingest_material(
                self.library,
                "course-test01",
                "textbook",
                "重复课本",
                source_file,
            )

        lesson = add_lesson(
            self.library,
            "course-test01",
            "2026-10-08",
            1,
            "云端包边界",
        )
        (lesson["path"] / "复习资料.md").write_text(
            "# 课程\n\n## 重点速览\n\n公开复习重点CLOUDOK\n\n"
            "## 逐字稿\n\n不应进入云端包的逐字稿TRANSCRIPTBLOCK\n",
            encoding="utf-8",
        )
        bundle_dir = self.base / "cloud"
        manifest = create_cloud_bundle(
            self.library, bundle_dir, acknowledge_cloud=True
        )
        self.assertEqual(manifest["schema_version"], 1)
        generated = (bundle_dir / "数字媒体基础-云端资料包.md").read_text(
            encoding="utf-8"
        )
        self.assertIn("公开复习重点CLOUDOK", generated)
        self.assertNotIn("TRANSCRIPTBLOCK", generated)
        self.assertFalse((bundle_dir / "课本样例.pdf").exists())

        unsafe = add_lesson(
            self.library,
            "course-test01",
            "2026-10-15",
            2,
            "安全拦截",
        )
        number = "138" + "0013" + "8000"
        (unsafe["path"] / "复习资料.md").write_text(
            f"# 安全\n\n## 课程正文\n\n联系 {number}\n",
            encoding="utf-8",
        )
        with self.assertRaises(CourseSystemError):
            create_cloud_bundle(
                self.library, self.base / "cloud-unsafe", acknowledge_cloud=True
            )
        self.assertFalse((self.base / "cloud-unsafe").exists())

    def test_legacy_v2_migration_is_lossless_and_idempotent(self) -> None:
        legacy = self.base / "legacy"
        nested = legacy / "数字媒体基础"
        nested.mkdir(parents=True)
        original = nested / "第01讲.md"
        original_text = """---
course: 数字媒体基础
lecture: 第01讲
teacher: 示例教师
date: 2026-10-08
format: v2
persona: 内容策略师
---

# 数字媒体基础 · 第01讲 媒介环境

## 骨架

原有骨架原文

## 第 1 段（00:00–20:00）

【课】原有课堂正文

## 自定义内容

没有任何映射规则的原文MIGRATEKEEP
"""
        original.write_text(original_text, encoding="utf-8")
        (nested / "course-INDEX.md").write_text(
            "# 旧课程索引\n\n人工课程综述KEEPINDEX\n", encoding="utf-8"
        )

        target = self.base / "migrated"
        first = migrate_legacy(legacy, target)
        self.assertEqual(len(first["imported"]), 1)
        course = find_course(target, "数字媒体基础")
        lessons = iter_lessons(course["path"])
        self.assertEqual(len(lessons), 1)
        imported_md = (lessons[0]["path"] / "复习资料.md").read_text(
            encoding="utf-8"
        )
        self.assertIn("没有任何映射规则的原文MIGRATEKEEP", imported_md)
        self.assertIn("【课】原有课堂正文", imported_md)
        self.assertEqual(
            lessons[0]["meta"]["attendance"]["state"], "unknown"
        )
        self.assertEqual(
            original.read_text(encoding="utf-8"), original_text
        )
        snapshot_indexes = list(
            (target / "迁移原件").rglob("course-INDEX.md")
        )
        self.assertEqual(len(snapshot_indexes), 1)
        self.assertIn(
            "KEEPINDEX", snapshot_indexes[0].read_text(encoding="utf-8")
        )

        second = migrate_legacy(legacy, target)
        self.assertEqual(len(second["imported"]), 0)
        self.assertEqual(len(second["skipped"]), 1)
        self.assertEqual(
            len(iter_lessons(find_course(target, "数字媒体基础")["path"])),
            1,
        )

        build_library(target)
        docx = lessons[0]["path"] / "复习资料.docx"
        self.assertIn("旧版 v2", docx_text(docx))
        self.assertIn("MIGRATEKEEP", docx_text(docx))

    def test_audit_detects_stale_word_and_frame_link(self) -> None:
        lesson = add_lesson(
            self.library,
            "course-test01",
            "2026-10-08",
            1,
            "审计",
        )
        build_library(self.library)
        (lesson["path"] / "复习资料.md").write_text(
            "# 审计\n\n## 课程正文\n\n更新后未导出\n", encoding="utf-8"
        )
        issues = audit_library(self.library)
        self.assertTrue(any(item["code"] == "stale-word" for item in issues))

        (lesson["path"] / "复习资料.md").write_text(
            "# 审计\n\n## 重点速览\n\n没有任何证据行的重点\n", encoding="utf-8"
        )
        issues = audit_library(self.library)
        self.assertTrue(
            any(
                item["code"] == "keypoint-evidence-structure"
                for item in issues
            ),
            issues,
        )

        frame_link = "https://" + "video.hzcu.edu.cn/ai3/ppt/" + "fictional"
        (lesson["path"] / "复习资料.md").write_text(
            f"# 审计\n\n## 课程正文\n\n{frame_link}\n", encoding="utf-8"
        )
        issues = audit_library(self.library)
        self.assertTrue(
            any(item["code"] == "private-sensitive" for item in issues),
            issues,
        )

    def test_all_five_adapters_cover_three_capability_paths(self) -> None:
        repo_root = Path(__file__).resolve().parent.parent
        self.assertEqual(
            set(HOST_IDS),
            {"workbuddy", "codex", "claude-code", "doubao-work", "dsh"},
        )
        for host_id in HOST_IDS:
            adapter = load_adapter(repo_root, host_id)
            self.assertEqual(adapter["host_id"], host_id)
            self.assertTrue(
                all(value in {"probe", "not-assumed", "via-shared-cli-after-probe", "require-confirmed-capability"}
                    or value == "probe"
                    for value in adapter["capabilities"].values())
            )

            full = route_capabilities(
                host_id,
                Capabilities(
                    filesystem_read=True,
                    filesystem_write=True,
                    shell=True,
                    browser=True,
                ),
            )
            self.assertEqual(full["workspace_path"], "local_full")
            self.assertIn("export-word", full["allowed_actions"])
            self.assertEqual(
                full["browser_path"], "single-lesson-visible-browser"
            )

            file_only = route_capabilities(
                host_id,
                Capabilities(filesystem_read=True, filesystem_write=True),
            )
            self.assertEqual(file_only["workspace_path"], "file_only")
            self.assertIn("export-word-deferred", file_only["allowed_actions"])
            self.assertEqual(file_only["browser_path"], "manual-import")
            self.assertIn("word-not-generated", file_only["must_disclose"])

            cloud = route_capabilities(host_id, Capabilities())
            self.assertEqual(
                cloud["workspace_path"], "approved-cloud-bundle"
            )
            self.assertEqual(cloud["browser_path"], "manual-import")
            self.assertIn("word-not-generated", cloud["must_disclose"])


if __name__ == "__main__":
    unittest.main()

