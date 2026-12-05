"""Shared B0 profile, headed Chrome launch and existing Sprint 3 freeze gate."""

from __future__ import annotations

import json
from pathlib import Path

try:  # Both `python tools/browser_*.py` and `python -m tools.browser_*`.
    from .sprint3_freeze_check import RECORD, check_decisions
except ImportError:
    from sprint3_freeze_check import RECORD, check_decisions


REPO_ROOT = Path(__file__).resolve().parents[1]


def profile_path(root: Path = REPO_ROOT) -> Path:
    return root / "data" / "browser_profile"


def playwright():
    # Like amazon.product._playwright, importing the tools needs no browser.
    from playwright.sync_api import sync_playwright

    return sync_playwright()


def browser_gate_errors(root: Path) -> list[str]:
    """Reuse P0 validation, then enforce B0 routing (P0 notes aren't gates)."""
    decisions_file = root / "docs" / "sprint3-decisions.md"
    errors, _ = check_decisions(decisions_file, root=root)
    if errors:
        return errors
    decisions = {}
    for line in decisions_file.read_text(encoding="utf-8-sig").splitlines():
        match = RECORD.fullmatch(line.strip())
        if match:
            decisions[match[1]] = match[2]
    if decisions["D1"] != "allowed":
        errors.append("D1 denied: browser tasks are blocked")
    if decisions["D2"] == "declined":
        errors.append("D2 declined: browser tasks are blocked")
    if not (root / "docs" / "sprint3-risk-acceptance.md").is_file():
        errors.append("Missing sprint3-risk-acceptance.md: B0 requires recorded risk acceptance")
    if decisions["D2"] == "after-b0b":
        try:
            verdict = json.loads((root / "data" / "b0b_verdict.json").read_text(encoding="utf-8-sig"))
        except (OSError, UnicodeError, ValueError):
            verdict = None
        if not isinstance(verdict, dict) or verdict.get("status") != "FAIL":
            errors.append("D2 after-b0b: B0 requires data/b0b_verdict.json status FAIL")
    return errors


def launch_context(runtime, root: Path = REPO_ROOT, *, visible: bool = False):
    profile = profile_path(root)
    profile.mkdir(parents=True, exist_ok=True)
    position = "100,100" if visible else "-32000,-32000"
    return runtime.chromium.launch_persistent_context(
        user_data_dir=str(profile),
        channel="chrome",
        headless=False,
        args=[f"--window-position={position}", "--window-size=1280,900"],
        viewport={"width": 1280, "height": 900},
    )
