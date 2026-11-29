"""The Anchor and Drift settings cases the backend, the editor and the skill script share.

frontend/src/tests/h3-continuity-settings.test.ts runs the same cases against the editor.
"""
from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from utils.h3_anchor import anchor_settings  # noqa: E402
from utils.h3_drift_taper import drift_taper  # noqa: E402
from utils.h3_native_timing import NativePlanError  # noqa: E402

CASES = json.loads((ROOT / "tests/fixtures/h3_continuity_settings.json").read_text(encoding="utf-8"))["cases"]
READERS = {"context_anchor": anchor_settings, "context_drift": drift_taper}


@pytest.fixture(scope="module")
def patch_workflow():
    path = ROOT / "skills/easy-media-multitrack-workflow/scripts/patch_workflow.py"
    spec = importlib.util.spec_from_file_location("patch_workflow_continuity_cases", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _content(mode, fields):
    return {"task_mode": "default", "continuity_mode": mode, **fields}


def _read(mode, fields):
    """The settings the backend reads, as a list; None for a mode without them."""
    settings = [reader(_content(mode, fields)) for name, reader in READERS.items() if name == mode]
    return list(settings[0]) if settings else None


@pytest.mark.parametrize("case", CASES, ids=[case["name"] for case in CASES])
def test_backend_reads_the_settings_or_refuses_them(case):
    if case["accepted"]:
        assert _read(case["mode"], case["fields"]) == case["settings"]
        # A mode without these settings ignores them.
        for name, reader in READERS.items():
            if name != case["mode"]:
                assert reader(_content(case["mode"], case["fields"])) is None
    else:
        with pytest.raises(NativePlanError):
            _read(case["mode"], case["fields"])


@pytest.mark.parametrize("case", CASES, ids=[case["name"] for case in CASES])
def test_what_the_editor_stores_means_the_same_to_the_backend(case):
    stored = _read(case["mode"], case["stored"])
    if case["accepted"]:
        assert stored == case["settings"]
    else:
        # The editor drops a value the backend refuses, so the task runs with the default.
        assert stored == _read(case["mode"], {})


@pytest.mark.parametrize("case", CASES, ids=[case["name"] for case in CASES])
def test_the_skill_script_takes_what_the_backend_takes(patch_workflow, case):
    track_data = {
        "frame_rate": 24,
        "total_length": 48,
        "tracks": [{"id": "tasks", "type": "task", "segments": [
            {"id": "task-1", "start_frame": 0, "end_frame": 24, "content": {"images": []}},
            {"id": "task-2", "start_frame": 24, "end_frame": 48,
             "content": {"images": [], "continuity_mode": case["mode"], **case["fields"]}},
        ]}],
    }
    if case["accepted"]:
        patch_workflow.validate_track_data(track_data, recalculate=False)
    else:
        with pytest.raises(patch_workflow.WorkflowError):
            patch_workflow.validate_track_data(track_data, recalculate=False)
