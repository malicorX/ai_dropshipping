"""Read-only B0 session/form reconnaissance. Never run as a listing writer."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sys
from urllib.parse import parse_qsl, urlsplit

try:
    from .browser_common import REPO_ROOT, browser_gate_errors, launch_context, playwright
except ImportError:
    from browser_common import REPO_ROOT, browser_gate_errors, launch_context, playwright


SELLER_HUB_URL = "https://www.ebay.de/sh/ovw"
SELL_ENTRY_URL = "https://www.ebay.de/sl/sell"
# Operator-approved URL-only probes. Never derive destinations from page links.
FORM_CANDIDATE_URLS = (
    "https://www.ebay.de/sl/prelist/suggest",
    "https://www.ebay.de/lstng?mode=AddItem",
    SELL_ENTRY_URL,
)
SELL_ALLOWED_PATHS = frozenset({"/sl/prelist/suggest", "/lstng", "/sl/sell"})
LOGIN_MESSAGE = "bitte tools/browser_login.py ausfuehren"
EXPECTED_LABELS = ["Vorschau", "Entwurf speichern"]

# Read DOM metadata only. No field values, hrefs, cookies, storage or page HTML
# leave the page. Even password values are never accessed. Visible here means
# rendered in the document, including below the fold in the off-screen window.
SNAPSHOT_SCRIPT = r"""() => {
    const visible = el => {
        if (el.closest('[hidden], [aria-hidden="true"], [inert]')) return false;
        const style = getComputedStyle(el);
        return style.display !== 'none' && style.visibility !== 'hidden'
            && style.visibility !== 'collapse' && el.getClientRects().length > 0;
    };
    const text = el => (el.innerText || el.textContent || '').trim();
    const label = el => {
        const ids = (el.getAttribute('aria-labelledby') || '').split(/\s+/).filter(Boolean);
        const named = ids.map(id => document.getElementById(id)).filter(Boolean).map(text).join(' ');
        if (named) return named;
        if (el.getAttribute('aria-label')) return el.getAttribute('aria-label').trim();
        if (el.labels && el.labels.length) return Array.from(el.labels).map(text).join(' ');
        if (el.matches('input[type="submit"], input[type="button"], input[type="reset"]'))
            return (el.getAttribute('value') || '').trim();
        if (el.matches('button, a, [role="button"], [role="link"]')) return text(el);
        return (el.getAttribute('title') || el.getAttribute('placeholder') || '').trim();
    };
    const all = selector => Array.from(document.querySelectorAll(selector)).filter(visible);
    const headings = all('h1, h2, [role="heading"]').map(text);
    const buttons = all('button, [role="button"], input[type="submit"], input[type="button"], input[type="reset"]').map(label);
    const anchors = all('a[href], [role="link"]');
    const controls = all('input, select, textarea, [role="textbox"], [role="combobox"], [role="checkbox"], [role="radio"], [role="spinbutton"], [contenteditable="true"]');
    const fields = controls.filter(el => !el.matches('input[type="hidden"], input[type="submit"], input[type="button"], input[type="reset"]')).map(el => ({
        label: label(el),
        type: el.tagName === 'INPUT' ? el.type : (el.getAttribute('role') || (el.isContentEditable ? 'contenteditable' : el.tagName.toLowerCase())),
        required: el.required === true || el.getAttribute('aria-required') === 'true'
    }));
    const has_signout = anchors.some(el => {
        try {
            const url = new URL(el.getAttribute('href'), location.href);
            return (url.hostname === 'ebay.de' || url.hostname.endsWith('.ebay.de'))
                && /signout|logout/i.test(url.pathname + url.search);
        } catch { return false; }
    });
    const challenge = all('iframe, [id], [class]').some(el =>
        /captcha|challenge-platform/i.test((el.id || '') + ' ' + (el.getAttribute('class') || '') + ' ' + (el.getAttribute('title') || '')))
        || headings.some(t => /sicherheitsüberprüfung|bestätigen sie.*mensch|verify.*human|pardon our interruption|security check/i.test(t));
    return {headings, buttons, links: anchors.map(label), fields, has_signout, challenge,
        has_password: controls.some(el => el.matches('input[type="password"]')),
        iframe_count: document.querySelectorAll('iframe').length,
        window: {screenX: window.screenX, screenY: window.screenY,
            outerWidth: window.outerWidth, outerHeight: window.outerHeight}};
}"""


def url_path(url: str) -> str:
    """Persist paths only, never query strings or fragments from authenticated URLs."""
    return urlsplit(url).path or "/"


def blocked_page_reason(url: str, evidence: dict) -> str | None:
    parsed = urlsplit(url)
    host = parsed.hostname or ""
    # Splash pages can have no challenge DOM markers, or also show login UI.
    # The challenge must win so the operator is not told simply to log in.
    if re.search(r"/splashui(?:/|$)", parsed.path, re.I) or evidence.get("challenge"):
        return "challenge_observed"
    signin_query = any(key.casefold() in {"signin", "login"} for key, _ in parse_qsl(parsed.query, keep_blank_values=True))
    if host.startswith("signin.") or re.search(r"/(?:signin|login)(?:/|$)", parsed.path, re.I) or signin_query:
        return "signin_redirect"
    if parsed.scheme != "https" or host not in {"www.ebay.de", "ebay.de"}:
        return "unexpected_origin"
    if evidence.get("has_password"):
        return "login_form_observed"
    return None


def print_session_stop(reason: str) -> None:
    if reason in {"signin_redirect", "login_form_observed", "session_not_proven"}:
        print(f"LOGGED_OUT ({reason}): {LOGIN_MESSAGE}")
    else:
        print(f"B0 stopped: {reason}; no further navigation.")


def decide_session(url: str, evidence: dict) -> tuple[str, str]:
    """Require positive Seller Hub evidence; ambiguity is treated as logged out."""
    blocked = blocked_page_reason(url, evidence)
    if blocked:
        return "LOGGED_OUT", blocked
    hub_path = url_path(url).rstrip("/") == "/sh/ovw"
    hub_heading = any(re.search(r"seller hub|verkäufer[\s-]*cockpit(?: pro)?", text, re.I)
                      for text in evidence.get("headings", []))
    if hub_path and (hub_heading or evidence.get("has_signout")):
        return "LOGGED_IN", "seller_hub_evidence"
    return "LOGGED_OUT", "session_not_proven"


def window_evidence(evidence: dict) -> dict:
    window = dict(evidence.get("window", {}))
    # Both coordinates must be far off-screen, as requested. A slightly negative
    # position can still expose most of a window on the operator's desktop.
    x, y = window.get("screenX"), window.get("screenY")
    window["off_screen"] = (
        isinstance(x, (int, float)) and isinstance(y, (int, float))
        and x <= -10000 and y <= -10000
        and 0 < window.get("outerWidth", 0) < -x
        and 0 < window.get("outerHeight", 0) < -y
    )
    return window


def listing_form_observed(fields: list[dict]) -> bool:
    labels = [field["label"].casefold() for field in fields]
    title = any(re.search(r"\b(titel|artikelbezeichnung|title)\b", label) for label in labels)
    detail = any(re.search(r"preis|beschreibung|price|description", label) for label in labels)
    return title and detail


def build_form_map(url: str, evidence: dict, session: dict) -> dict:
    labels = evidence["buttons"] + evidence["links"]
    candidates = list(dict.fromkeys(label for label in labels
        if ("vorschau" in label.casefold()
            or ("entwurf" in label.casefold() and "speicher" in label.casefold()))
        and not re.search(r"einstellen|veröffentlichen|publish|submit|aktivieren", label, re.I)))
    found = listing_form_observed(evidence["fields"])
    return {
        "schema_version": 1,
        "captured_at": datetime.now(timezone.utc).isoformat(),
        "session": session,
        "url_path": url_path(url),
        "buttons": evidence["buttons"],
        "links": evidence["links"],
        "fields": evidence["fields"],
        "form_detected": found,
        "stop_reason": "listing_form_observed" if found else "navigation_boundary_no_interaction",
        "click_allowlist_candidates": candidates,
        "missing_expected_labels": [label for label in EXPECTED_LABELS if label not in labels],
        "window": window_evidence(evidence),
        "screenshot": None,
        "iframe_count": evidence.get("iframe_count", 0),
        "limits": ["top-level DOM only; iframe and shadow-root fields are not mapped",
                   "form detection is a label heuristic, not field completeness proof",
                   "no links or buttons followed; no fields changed; candidates authorize no clicks"],
    }


def write_map(data_dir: Path, report: dict) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "b0_form_map.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def write_failure_map(data_dir: Path, reason: str, error_type: str | None = None) -> None:
    """A failed CLI attempt must not leave a previous successful map current."""
    report = build_form_map("/", {"buttons": [], "links": [], "fields": []},
                            {"status": "NOT_PROVEN", "reason": reason, "url_path": None})
    report.update(url_path=None, stop_reason=reason)
    if error_type:
        report["error_type"] = error_type
    write_map(data_dir, report)


def navigation_entry(stage: str, requested_url: str, report: dict) -> dict:
    """Keep metadata for every visit, with path-only requested/landed URLs."""
    return {"stage": stage, "requested_path": url_path(requested_url),
            **{key: report[key] for key in ("url_path", "buttons", "links", "fields", "window")}}


def run_spike(page, data_dir: Path) -> int:
    """Read the hub, then at most three fixed URLs; never interact with controls."""
    page.goto(SELLER_HUB_URL, wait_until="load", timeout=30000)
    evidence = page.evaluate(SNAPSHOT_SCRIPT)
    status, reason = decide_session(page.url, evidence)
    session = {"status": status, "reason": reason, "url_path": url_path(page.url)}
    report = build_form_map(page.url, evidence, session)
    navigation = [navigation_entry("seller_hub", SELLER_HUB_URL, report)]
    report["navigation"] = navigation
    if status == "LOGGED_OUT":
        report.update(stop_reason=reason, click_allowlist_candidates=[], form_detected=False)
        write_map(data_dir, report)
        print_session_stop(reason)
        return 3
    if not report["window"]["off_screen"]:
        report.update(stop_reason="window_not_off_screen", click_allowlist_candidates=[], form_detected=False)
        write_map(data_dir, report)
        print("Window is not off-screen; stopped.", file=sys.stderr)
        return 4

    for candidate_url in FORM_CANDIDATE_URLS[:3]:
        page.goto(candidate_url, wait_until="load", timeout=30000)
        evidence = page.evaluate(SNAPSHOT_SCRIPT)
        report = build_form_map(page.url, evidence, session)
        navigation.append(navigation_entry("form_candidate", candidate_url, report))
        report["navigation"] = navigation
        blocked = blocked_page_reason(page.url, evidence)
        if not blocked and url_path(page.url).rstrip("/") not in SELL_ALLOWED_PATHS:
            blocked = "unexpected_sell_path"
        if blocked:
            report.update(stop_reason=blocked, click_allowlist_candidates=[], form_detected=False)
            report["session"] = {"status": "LOGGED_OUT", "reason": blocked,
                                 "url_path": url_path(page.url)}
            write_map(data_dir, report)
            print_session_stop(blocked)
            return 3
        if not report["window"]["off_screen"]:
            report.update(stop_reason="window_not_off_screen", click_allowlist_candidates=[], form_detected=False)
            write_map(data_dir, report)
            print("Window is not off-screen; stopped.", file=sys.stderr)
            return 4
        if report["form_detected"]:
            break

    shots = data_dir / "b0_shots"
    shots.mkdir(parents=True, exist_ok=True)
    shot = shots / (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ") + ".png")
    # Viewport capture avoids scrolling, including page screenshot hooks tied
    # to scrolling. No credential page is ever captured.
    page.screenshot(path=str(shot), full_page=False, timeout=30000)
    report["screenshot"] = shot.relative_to(data_dir).as_posix()
    write_map(data_dir, report)
    print(f"LOGGED_IN: {report['stop_reason']}; map: {data_dir / 'b0_form_map.json'}")
    print("click_allowlist_candidates: " + json.dumps(report["click_allowlist_candidates"], ensure_ascii=False))
    if report["missing_expected_labels"]:
        print("Not observed: " + ", ".join(report["missing_expected_labels"]))
    return 0


def main(argv: list[str] | None = None) -> int:
    argparse.ArgumentParser(description=__doc__).parse_args(argv)
    errors = browser_gate_errors(REPO_ROOT)
    if errors:
        for error in errors:
            print(error, file=sys.stderr)
        return 2
    try:
        write_failure_map(REPO_ROOT / "data", "run_started")
        with playwright() as runtime:
            context = launch_context(runtime, REPO_ROOT)
            try:
                page = context.pages[0] if context.pages else context.new_page()
                return run_spike(page, REPO_ROOT / "data")
            finally:
                context.close()
    except Exception as exc:
        # Browser exception messages can contain URLs/tokens. Log the class only.
        try:
            write_failure_map(REPO_ROOT / "data", "runtime_error", type(exc).__name__)
        except OSError:
            print("Could not write failure map; disregard any earlier map.", file=sys.stderr)
        print(f"B0 stopped: {type(exc).__name__}; no retry. Close the login window before running the spike.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
