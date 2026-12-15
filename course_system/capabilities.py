from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Dict

from .util import CourseSystemError, load_json


HOST_IDS = ("workbuddy", "codex", "claude-code", "doubao-work", "dsh")


@dataclass(frozen=True)
class Capabilities:
    filesystem_read: bool = False
    filesystem_write: bool = False
    shell: bool = False
    browser: bool = False


def route_capabilities(host_id: str, capabilities: Capabilities) -> Dict[str, object]:
    """Map observed session capabilities to one of the documented execution paths."""
    if host_id not in HOST_IDS:
        raise CourseSystemError(f"未知宿主：{host_id}")

    if capabilities.filesystem_read and capabilities.filesystem_write:
        if capabilities.shell:
            workspace_path = "local_full"
            allowed = [
                "read-private-library",
                "edit-structured-content",
                "run-shared-cli",
                "export-word",
                "audit-library",
                "generate-mock-on-request",
            ]
        else:
            workspace_path = "file_only"
            allowed = [
                "read-private-library",
                "edit-structured-content",
                "audit-deferred-to-command-capable-host",
                "export-word-deferred",
            ]
    else:
        workspace_path = "approved-cloud-bundle"
        allowed = [
            "process-user-provided-text",
            "draft-evidence-labelled-content",
            "return-text-for-local-import",
        ]

    browser_path = (
        "single-lesson-visible-browser"
        if capabilities.browser and workspace_path == "local_full"
        else "manual-import"
    )
    return {
        "host_id": host_id,
        "workspace_path": workspace_path,
        "browser_path": browser_path,
        "allowed_actions": allowed,
        "must_disclose": [
            item
            for item in (
                "word-not-generated" if workspace_path != "local_full" else "",
                "browser-not-used" if browser_path != "single-lesson-visible-browser" else "",
            )
            if item
        ],
    }


def load_adapter(repo_root: Path, host_id: str) -> Dict[str, object]:
    if host_id not in HOST_IDS:
        raise CourseSystemError(f"未知宿主：{host_id}")
    path = repo_root / "adapters" / host_id / "adapter.json"
    data = load_json(path)
    if data.get("host_id") != host_id:
        raise CourseSystemError(f"适配器 host_id 不一致：{path}")
    for field in ("entry", "shared_skill"):
        target = (path.parent / str(data.get(field, ""))).resolve()
        if not target.is_file():
            raise CourseSystemError(f"适配器 {host_id} 的 {field} 不存在：{target}")
    return data

