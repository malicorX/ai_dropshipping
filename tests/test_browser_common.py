"""The shared launcher and decision routing use fakes and temporary files."""

import json
from types import SimpleNamespace

import pytest

from tools import browser_common as common


@pytest.fixture
def root(tmp_path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "sprint3-decisions.md").write_text(
        "D1 | allowed | 2026-11-10\nD2 | accepted | 2026-11-10\nD3 | waived | 2026-11-10\n",
        encoding="utf-8")
    (tmp_path / "docs" / "sprint3-risk-acceptance.md").write_text("Accepted\n", encoding="utf-8")
    return tmp_path


def change_decision(root, old, new):
    path = root / "docs" / "sprint3-decisions.md"
    path.write_text(path.read_text(encoding="utf-8").replace(old, new), encoding="utf-8")


def test_accepted_route_uses_existing_freeze_check(root):
    assert common.browser_gate_errors(root) == []
    change_decision(root, "D3 | waived", "D3 | nonsense")
    assert any("D3" in error for error in common.browser_gate_errors(root))


@pytest.mark.parametrize("old,new", [("allowed", "denied"), ("accepted", "declined")])
def test_valid_but_blocking_decisions_block_browser(root, old, new):
    change_decision(root, old, new)
    assert common.browser_gate_errors(root)


@pytest.mark.parametrize("d2", ["accepted", "after-b0b"])
def test_risk_file_required_on_both_routes(root, d2):
    change_decision(root, "accepted", d2)
    (root / "docs" / "sprint3-risk-acceptance.md").unlink()
    assert any("risk-acceptance" in error for error in common.browser_gate_errors(root))


@pytest.mark.parametrize("content,allowed", [
    (None, False), ('{"status":"PASS"}', False), ('{"status":"UNKNOWN"}', False),
    ('{"status":"FAIL"}', True), ("[]", False), ("null", False), ("{bad", False),
])
def test_after_b0b_route_requires_recorded_fail(root, content, allowed):
    change_decision(root, "accepted", "after-b0b")
    if content is not None:
        (root / "data").mkdir()
        (root / "data" / "b0b_verdict.json").write_text(content, encoding="utf-8")
    assert (common.browser_gate_errors(root) == []) is allowed


def test_accepted_route_does_not_require_optional_b0b(root):
    (root / "data").mkdir()
    (root / "data" / "b0b_verdict.json").write_text(json.dumps({"status": "PASS"}), encoding="utf-8")
    assert common.browser_gate_errors(root) == []


@pytest.mark.parametrize("visible,position", [(False, "-32000,-32000"), (True, "100,100")])
def test_launch_uses_same_dedicated_profile_and_real_headed_chrome(root, visible, position):
    calls = []
    context = object()

    def launch(**kwargs):
        calls.append(kwargs)
        return context

    runtime = SimpleNamespace(chromium=SimpleNamespace(launch_persistent_context=launch))
    assert common.launch_context(runtime, root, visible=visible) is context
    assert calls == [{
        "user_data_dir": str(root / "data" / "browser_profile"),
        "channel": "chrome", "headless": False,
        "args": [f"--window-position={position}", "--window-size=1280,900"],
        "viewport": {"width": 1280, "height": 900},
    }]
    assert common.profile_path(root).is_dir()
