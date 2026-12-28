"""A user's own folders and files named like the data home's runtime state still export.

The runtime folders (``snapshots/``, ``outbox/``, ``uploads/``), the pid files, the
session map and the pid lists, and ``skills/auto/`` are left out only where the data home
keeps them. The same names deeper inside ``workspace/``, ``plan_memory/``, ``skills/`` or
``memory_stores/`` are the user's files and go into the archive, so a Replace import of it keeps them.
"""

from __future__ import annotations

import io
import os
import zipfile
from pathlib import PurePosixPath

import portability_helpers
import pytest

from kiro_crew import portability, portability_stream
from kiro_crew.portability import EXCLUDE_DIRS, EXPORT_EXCLUDE, _is_excluded, create_export_zip

fake_kirocrew_home = portability_helpers.fake_kirocrew_home
patched_config_dir = portability_helpers.patched_config_dir

#: The issue's own user files: each sits inside an exported tree.
USER_FILES = (
    "workspace/app/tests/snapshots/home.snap",
    "workspace/site/public/uploads/logo.png",
    "workspace/mail/outbox/draft.txt",
    "workspace/tools/session_map.json",
    "workspace/tools/server.pid",
    "workspace/tools/kiro_pids.txt",
    "plan_memory/snapshots/p1.md",
    "skills/release-notes/auto/template.md",
    "skills/deploy/scripts/auto/run.sh",
    "memory_stores/team/notes/snapshots/user.md",
)

#: Where the runtime writes these names, relative to the data home.
RUNTIME_PATHS = (
    "snapshots/old.tar.gz",
    "outbox/file.txt",
    "uploads/a.png",
    "run/gateway-7878.pid",
    "workspace/sim-mirror/ABC-123.pid",
    "session_map.json",
    "kiro_pids.txt",
    "kiro_session_pids.txt",
    "skills/auto/generated/SKILL.md",
    "workspace/app/__pycache__/mod.cpython-312.pyc",
)


def _members(zip_bytes: bytes) -> set[str]:
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        return {name.split("/", 1)[1] for name in zf.namelist() if "/" in name}


def test_the_export_carries_user_files_named_like_runtime_state(patched_config_dir) -> None:
    for rel in USER_FILES:
        path = patched_config_dir / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"user data {rel}\n", encoding="utf-8")

    zip_bytes, _ = create_export_zip()

    missing = [rel for rel in USER_FILES if rel not in _members(zip_bytes)]
    assert missing == [], f"left out of the export: {missing}"


@pytest.mark.parametrize("rel", RUNTIME_PATHS)
def test_the_runtime_position_of_each_name_is_still_left_out(rel: str) -> None:
    assert portability._keep_for_export(PurePosixPath(rel)) is False, rel


@pytest.mark.parametrize("name", sorted(EXPORT_EXCLUDE))
def test_an_excluded_name_alone_is_still_refused(name: str) -> None:
    """The ``.crewmate`` writer asks about one file name; that answer does not change."""
    assert _is_excluded(PurePosixPath(name)), name


@pytest.mark.parametrize("name", [*sorted(EXCLUDE_DIRS), "x.pid"])
def test_a_runtime_name_alone_is_still_refused(name: str) -> None:
    assert _is_excluded(PurePosixPath(name)), name


def _export_with_workspace_root(home, monkeypatch, root: str, files) -> set[str]:
    monkeypatch.setenv("KIROCREW_WORKSPACE", str(home / root))
    for rel in files:
        path = home / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"data {rel}\n", encoding="utf-8")
    zip_bytes, _ = create_export_zip()
    return _members(zip_bytes)


@pytest.mark.parametrize(
    ("root", "outbox_file", "kept_file"),
    [
        ("workspace", "workspace/outbox/report.pdf", "workspace/notes/outbox/draft.txt"),
        (
            "memory_stores/team",
            "memory_stores/team/outbox/report.pdf",
            "memory_stores/team/notes.md",
        ),
    ],
)
def test_the_runtime_outbox_stays_out_when_the_workspace_root_is_inside_the_home(
    patched_config_dir, monkeypatch, root: str, outbox_file: str, kept_file: str
) -> None:
    members = _export_with_workspace_root(
        patched_config_dir, monkeypatch, root, [outbox_file, kept_file]
    )
    assert kept_file in members
    assert outbox_file not in members


def test_the_runtime_outbox_stays_out_when_the_root_is_spelled_in_another_case(
    patched_config_dir, monkeypatch
) -> None:
    # A case-insensitive volume: the configured "Project" is the listed "project".
    def same_file_ignoring_case(a: str, b: str) -> bool:
        return os.path.normpath(a).casefold() == os.path.normpath(b).casefold()

    monkeypatch.setattr(portability_stream, "_same_file", same_file_ignoring_case)
    members = _export_with_workspace_root(
        patched_config_dir,
        monkeypatch,
        "workspace/Project",
        ["workspace/project/outbox/report.pdf", "workspace/project/notes.md"],
    )
    assert "workspace/project/notes.md" in members
    assert "workspace/project/outbox/report.pdf" not in members


def test_the_size_estimate_counts_what_the_archive_holds_without_the_runtime_outbox(
    patched_config_dir, monkeypatch
) -> None:
    members = _export_with_workspace_root(
        patched_config_dir,
        monkeypatch,
        "workspace",
        ["workspace/outbox/report.pdf", "workspace/notes/plan.md"],
    )
    assert "workspace/notes/plan.md" in members
    counted, _ = portability_stream._measure_nonsession_footprint(
        os.path.realpath(patched_config_dir), memory_only=False, include_agent_templates=False
    )
    assert counted == len(members - {"MANIFEST.json"})
