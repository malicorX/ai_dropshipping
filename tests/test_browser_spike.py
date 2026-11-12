"""B0 contracts: fake pages only; no browser or network is used here."""

import copy
import json
from pathlib import Path
import re

import pytest

from tools import browser_spike as spike


FORM_URLS = (
    "https://www.ebay.de/sl/prelist/suggest",
    "https://www.ebay.de/lstng?mode=AddItem",
    "https://www.ebay.de/sl/sell",
)


def snapshot(*, heading="Verkäufer-Cockpit Pro", fields=None, buttons=None,
             links=None, password=False, challenge=False, x=-32000, y=-32000):
    return {
        "headings": [heading], "has_password": password,
        "has_signout": False, "challenge": challenge,
        "buttons": buttons or [], "links": links or [], "fields": fields or [],
        "window": {"screenX": x, "screenY": y, "outerWidth": 1280, "outerHeight": 900},
    }


class FakePage:
    def __init__(self, *, hub_url="https://www.ebay.de/sh/ovw", hub=None,
                 sell_url="https://www.ebay.de/sl/sell", sell=None, candidates=None):
        self.url = "about:blank"
        self.hub_url, self.sell_url = hub_url, sell_url
        self.hub = snapshot() if hub is None else hub
        self.sell = snapshot(heading="Was möchten Sie verkaufen?") if sell is None else sell
        self.current = self.hub
        self.navigations = []
        self.shots = []
        self.scripts = []
        self.candidates = candidates

    def goto(self, url, **kwargs):
        self.navigations.append(url)
        if url == "https://www.ebay.de/sh/ovw":
            self.url, self.current = self.hub_url, self.hub
        elif url in FORM_URLS:
            if self.candidates is None:
                self.url, self.current = self.sell_url, self.sell
            else:
                index = len(self.navigations) - 2
                assert url == FORM_URLS[index], "Candidates must be tried in the authorized order"
                self.url, self.current = self.candidates[index]
        else:
            raise AssertionError(f"Unexpected navigation: {url}")

    def evaluate(self, script):
        self.scripts.append(script)
        return copy.deepcopy(self.current)

    def screenshot(self, *, path, **kwargs):
        assert kwargs.get("full_page") is False, "B0 must capture only the viewport"
        self.shots.append(path)
        Path(path).write_bytes(b"fake screenshot")

    def forbidden(self, *args, **kwargs):
        raise AssertionError("B0 attempted a forbidden browser interaction")

    click = fill = type = bring_to_front = press = focus = submit = dispatchEvent = forbidden


@pytest.mark.parametrize("url,evidence,expected", [
    ("https://www.ebay.de/sh/ovw", snapshot(), "LOGGED_IN"),
    ("https://www.ebay.de/sh/ovw?token=secret", snapshot(heading="Seller Hub"), "LOGGED_IN"),
    ("https://signin.ebay.de/ws/eBayISAPI.dll?SignIn&token=secret", snapshot(), "LOGGED_OUT"),
    ("https://www.ebay.de/signin/", snapshot(), "LOGGED_OUT"),
    ("https://www.ebay.de/ws/eBayISAPI.dll?SignIn&token=secret", snapshot(), "LOGGED_OUT"),
    ("https://www.ebay.de/sh/ovw", snapshot(password=True), "LOGGED_OUT"),
    ("https://www.ebay.de/sh/ovw", snapshot(challenge=True), "LOGGED_OUT"),
    ("https://www.ebay.de/sh/ovw", snapshot(heading=""), "LOGGED_OUT"),
    ("https://www.ebay.de/", snapshot(), "LOGGED_OUT"),
    ("https://www.ebay.de.attacker.invalid/sh/ovw", snapshot(), "LOGGED_OUT"),
])
def test_session_decision(url, evidence, expected):
    assert spike.decide_session(url, evidence)[0] == expected


def test_logged_out_returns_three_without_sell_navigation(tmp_path, capsys):
    page = FakePage(hub_url="https://signin.ebay.de/?secret=do-not-log")
    assert spike.run_spike(page, tmp_path) == 3
    out = capsys.readouterr().out
    assert "bitte tools/browser_login.py ausfuehren" in out
    assert "do-not-log" not in out
    assert page.navigations == ["https://www.ebay.de/sh/ovw"]
    report = json.loads((tmp_path / "b0_form_map.json").read_text(encoding="utf-8"))
    assert report["session"]["status"] == "LOGGED_OUT"
    assert report["click_allowlist_candidates"] == []
    assert not page.shots  # Never capture credentials on a sign-in page.


def test_form_map_shape_exact_labels_and_read_only_run(tmp_path):
    fields = [
        {"label": "Titel", "type": "text", "required": True},
        {"label": "Preis", "type": "number", "required": True},
        {"label": "Artikelbeschreibung", "type": "textarea", "required": False},
    ]
    page = FakePage(sell_url="https://www.ebay.de/sl/sell?token=secret#private",
                    sell=snapshot(heading="Angebot erstellen", fields=fields,
                                  buttons=["Vorschau", "Entwurf speichern", "Angebot einstellen"],
                                  links=["Hilfe", "Abbrechen"]))
    assert spike.run_spike(page, tmp_path) == 0
    raw = (tmp_path / "b0_form_map.json").read_text(encoding="utf-8")
    report = json.loads(raw)
    assert "secret" not in raw and "private" not in raw
    assert report["schema_version"] == 1
    assert report["session"]["status"] == "LOGGED_IN"
    assert report["url_path"] == "/sl/sell"
    assert report["buttons"] == ["Vorschau", "Entwurf speichern", "Angebot einstellen"]
    assert report["links"] == ["Hilfe", "Abbrechen"]
    assert report["fields"] == fields
    assert report["click_allowlist_candidates"] == ["Vorschau", "Entwurf speichern"]
    assert report["missing_expected_labels"] == []
    assert report["form_detected"] is True
    assert report["stop_reason"] == "listing_form_observed"
    assert report["window"]["screenX"] == -32000
    assert report["window"]["screenY"] == -32000
    assert report["window"]["off_screen"] is True
    assert (tmp_path / report["screenshot"]).is_file()
    assert page.navigations == ["https://www.ebay.de/sh/ovw", FORM_URLS[0]]


def test_sell_entry_stops_without_guessing_labels_or_following_actions(tmp_path):
    page = FakePage(sell=snapshot(heading="Was möchten Sie verkaufen?",
                                 buttons=["Weiter", "Jetzt verkaufen", "Speichern"],
                                 links=["Angebot erstellen"],
                                 fields=[{"label": "Suche", "type": "text", "required": False}]))
    assert spike.run_spike(page, tmp_path) == 0
    report = json.loads((tmp_path / "b0_form_map.json").read_text(encoding="utf-8"))
    assert report["form_detected"] is False
    assert report["stop_reason"] == "navigation_boundary_no_interaction"
    assert report["click_allowlist_candidates"] == []
    assert report["missing_expected_labels"] == ["Vorschau", "Entwurf speichern"]


@pytest.mark.parametrize("url,evidence", [
    ("https://signin.ebay.de/", snapshot()),
    ("https://www.ebay.de/sl/sell", snapshot(password=True)),
    ("https://www.ebay.de/sl/sell", snapshot(challenge=True)),
])
def test_lost_session_or_challenge_at_sell_stops(tmp_path, url, evidence):
    page = FakePage(sell_url=url, sell=evidence)
    assert spike.run_spike(page, tmp_path) == 3
    report = json.loads((tmp_path / "b0_form_map.json").read_text(encoding="utf-8"))
    assert report["click_allowlist_candidates"] == []
    assert not page.shots


@pytest.mark.parametrize("x,y", [(100, 100), (-50, -50), (-32000, 100), (100, -32000)])
def test_on_screen_window_fails_before_sell(tmp_path, x, y):
    page = FakePage(hub=snapshot(x=x, y=y))
    assert spike.run_spike(page, tmp_path) == 4
    assert page.navigations == ["https://www.ebay.de/sh/ovw"]


def test_labels_are_observed_candidates_not_permissions(tmp_path):
    page = FakePage(sell=snapshot(buttons=["Vorschau ansehen", "Als Entwurf speichern"]))
    assert spike.run_spike(page, tmp_path) == 0
    report = json.loads((tmp_path / "b0_form_map.json").read_text(encoding="utf-8"))
    assert report["click_allowlist_candidates"] == ["Vorschau ansehen", "Als Entwurf speichern"]
    assert report["missing_expected_labels"] == ["Vorschau", "Entwurf speichern"]


def test_main_returns_logged_out_code_and_closes_context(tmp_path, monkeypatch):
    page = FakePage(hub_url="https://signin.ebay.de/")

    class Context:
        pages = [page]
        closed = False

        def close(self):
            self.closed = True

    context = Context()

    class Runtime:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    monkeypatch.setattr(spike, "browser_gate_errors", lambda root: [])
    monkeypatch.setattr(spike, "playwright", Runtime)
    monkeypatch.setattr(spike, "launch_context", lambda runtime, root: context)
    monkeypatch.setattr(spike, "REPO_ROOT", tmp_path)
    assert spike.main([]) == 3
    assert context.closed


def test_gate_blocks_browser_launch(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(spike, "browser_gate_errors", lambda root: ["D1 denied"])
    monkeypatch.setattr(spike, "REPO_ROOT", tmp_path)

    def forbidden():
        pytest.fail("Playwright must not load before the freeze gate passes")

    monkeypatch.setattr(spike, "playwright", forbidden)
    assert spike.main([]) == 2
    assert "D1 denied" in capsys.readouterr().err


@pytest.mark.parametrize("operation", ["goto", "evaluate", "screenshot"])
def test_runtime_error_replaces_stale_success_and_closes_context(tmp_path, monkeypatch, capsys, operation):
    data = tmp_path / "data"
    data.mkdir()
    (data / "b0_form_map.json").write_text('{"stop_reason":"old_success"}', encoding="utf-8")
    page = FakePage()

    def fail(*args, **kwargs):
        raise RuntimeError("https://www.ebay.de/?token=secret-exception-content")

    setattr(page, operation, fail)

    class Context:
        pages = [page]
        closed = False

        def close(self):
            self.closed = True

    context = Context()

    class Runtime:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    monkeypatch.setattr(spike, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(spike, "browser_gate_errors", lambda root: [])
    monkeypatch.setattr(spike, "playwright", Runtime)
    monkeypatch.setattr(spike, "launch_context", lambda runtime, root: context)
    assert spike.main([]) == 1
    assert context.closed
    raw = (data / "b0_form_map.json").read_text(encoding="utf-8")
    report = json.loads(raw)
    assert report["stop_reason"] == "runtime_error"
    assert report["error_type"] == "RuntimeError"
    assert report["click_allowlist_candidates"] == []
    assert "old_success" not in raw
    assert "secret-exception-content" not in raw + capsys.readouterr().err


def test_off_screen_checked_again_on_sell_page(tmp_path):
    page = FakePage(sell=snapshot(x=100, y=100))
    assert spike.run_spike(page, tmp_path) == 4
    report = json.loads((tmp_path / "b0_form_map.json").read_text(encoding="utf-8"))
    assert report["stop_reason"] == "window_not_off_screen"
    assert not page.shots


def test_candidate_filter_excludes_submit_wording(tmp_path):
    page = FakePage(sell=snapshot(buttons=["Vorschau und Angebot einstellen", "Entwurf speichern und veröffentlichen"]))
    assert spike.run_spike(page, tmp_path) == 0
    report = json.loads((tmp_path / "b0_form_map.json").read_text(encoding="utf-8"))
    assert report["click_allowlist_candidates"] == []


@pytest.mark.parametrize("stage", ["hub", "sell"])
@pytest.mark.parametrize("path", ["/splashui/challenge", "/splashui/", "/foo/splashui/check"])
def test_splashui_is_a_challenge_without_dom_markers(tmp_path, capsys, stage, path):
    page = FakePage(**{f"{stage}_url": f"https://www.ebay.de{path}?token=private"})
    assert spike.run_spike(page, tmp_path) == 3
    report = json.loads((tmp_path / "b0_form_map.json").read_text(encoding="utf-8"))
    assert report["stop_reason"] == "challenge_observed"
    assert report["session"]["reason"] == "challenge_observed"
    assert report["click_allowlist_candidates"] == []
    assert report["form_detected"] is False
    assert len(page.navigations) == (1 if stage == "hub" else 2)
    assert not page.shots
    out = capsys.readouterr().out
    assert "challenge_observed" in out
    assert spike.LOGIN_MESSAGE not in out
    assert "private" not in out


def test_challenge_takes_precedence_over_login_evidence():
    assert spike.blocked_page_reason(
        "https://www.ebay.de/splashui/check?SignIn", snapshot(password=True)
    ) == "challenge_observed"


@pytest.mark.parametrize("path", ["/", "/sh/ovw", "/sl/sell/unknown", "/lstng/unknown"])
def test_sell_redirect_must_land_on_allowlisted_path(tmp_path, capsys, path):
    page = FakePage(sell_url=f"https://www.ebay.de{path}", sell=snapshot(
        buttons=["Vorschau"], fields=[
            {"label": "Titel", "type": "text", "required": True},
            {"label": "Preis", "type": "number", "required": True},
        ]))
    assert spike.run_spike(page, tmp_path) == 3
    report = json.loads((tmp_path / "b0_form_map.json").read_text(encoding="utf-8"))
    assert report["stop_reason"] == "unexpected_sell_path"
    assert report["form_detected"] is False
    assert report["click_allowlist_candidates"] == []
    assert not page.shots
    assert spike.LOGIN_MESSAGE not in capsys.readouterr().out


def test_snapshot_script_has_no_mutating_dom_operations_or_field_values():
    # Selector strings such as input[type="submit"] are legitimate metadata.
    # Reject calls/property access instead, including bracket notation.
    forbidden = (
        r"\b(?:click|submit|focus|dispatchEvent)\s*\("
        r"|\.\s*(?:click|submit|focus|dispatchEvent|value)\b"
        r"|\[\s*['\"](?:click|submit|focus|dispatchEvent|value)['\"]\s*\]"
    )
    assert not re.search(forbidden, spike.SNAPSHOT_SCRIPT), "Snapshot must only read DOM metadata"


def form_snapshot():
    return snapshot(heading="Angebot erstellen", buttons=["Vorschau", "Entwurf speichern"],
                    links=["Hilfe"], fields=[
                        {"label": "Titel", "type": "text", "required": True},
                        {"label": "Preis", "type": "number", "required": True},
                    ])


@pytest.mark.parametrize("form_index", [0, 1, 2])
def test_url_candidates_stop_at_first_form_and_record_every_visit(tmp_path, form_index):
    candidates = [(url, snapshot(heading="Auswahl", buttons=[f"Weiter {i}"],
                                links=[f"Hilfe {i}"], fields=[
                                    {"label": f"Suche {i}", "type": "text", "required": False}
                                ])) for i, url in enumerate(FORM_URLS)]
    candidates[form_index] = (FORM_URLS[form_index] + "#private", form_snapshot())
    page = FakePage(candidates=candidates)
    assert spike.run_spike(page, tmp_path) == 0
    assert page.navigations == [spike.SELLER_HUB_URL, *FORM_URLS[:form_index + 1]]
    raw = (tmp_path / "b0_form_map.json").read_text(encoding="utf-8")
    report = json.loads(raw)
    assert "private" not in raw and "mode=AddItem" not in raw
    assert report["stop_reason"] == "listing_form_observed"
    assert report["form_detected"] is True
    assert report["click_allowlist_candidates"] == ["Vorschau", "Entwurf speichern"]
    assert len(page.shots) == 1
    assert len(report["navigation"]) == form_index + 2
    for visit, (url, evidence) in zip(report["navigation"][1:], candidates):
        assert visit["stage"] == "form_candidate"
        assert visit["url_path"] == spike.url_path(url)
        assert visit["requested_path"] == spike.url_path(url)
        for key in ("buttons", "links", "fields"):
            assert visit[key] == evidence[key]
        assert visit["window"]["off_screen"] is True


def test_url_candidates_exhaust_at_three_without_following_page_links(tmp_path):
    candidates = [(url, snapshot(heading="Auswahl", buttons=["Weiter"],
                                links=["Formular öffnen"])) for url in FORM_URLS]
    page = FakePage(candidates=candidates)
    assert spike.run_spike(page, tmp_path) == 0
    assert page.navigations == [spike.SELLER_HUB_URL, *FORM_URLS]
    report = json.loads((tmp_path / "b0_form_map.json").read_text(encoding="utf-8"))
    assert report["stop_reason"] == "navigation_boundary_no_interaction"
    assert report["form_detected"] is False
    assert report["click_allowlist_candidates"] == []
    assert len(report["navigation"]) == 4


@pytest.mark.parametrize("blocked_index", [0, 1, 2])
@pytest.mark.parametrize("url,evidence,reason,code", [
    ("https://www.ebay.de/splashui/check", form_snapshot(), "challenge_observed", 3),
    ("https://signin.ebay.de/", form_snapshot(), "signin_redirect", 3),
    (FORM_URLS[0], snapshot(password=True), "login_form_observed", 3),
    (FORM_URLS[0], snapshot(challenge=True), "challenge_observed", 3),
    ("https://www.ebay.de/unknown", form_snapshot(), "unexpected_sell_path", 3),
    ("https://other.invalid/sl/sell", form_snapshot(), "unexpected_origin", 3),
    (FORM_URLS[0], snapshot(x=100, y=100), "window_not_off_screen", 4),
])
def test_candidate_block_stops_without_trying_next_url(tmp_path, blocked_index, url, evidence, reason, code):
    candidates = [(candidate, snapshot(heading="Auswahl")) for candidate in FORM_URLS]
    candidates[blocked_index] = (url, evidence)
    page = FakePage(candidates=candidates)
    assert spike.run_spike(page, tmp_path) == code
    assert page.navigations == [spike.SELLER_HUB_URL, *FORM_URLS[:blocked_index + 1]]
    assert not page.shots
    report = json.loads((tmp_path / "b0_form_map.json").read_text(encoding="utf-8"))
    assert report["stop_reason"] == reason
    assert report["form_detected"] is False
    assert report["click_allowlist_candidates"] == []
    assert len(report["navigation"]) == blocked_index + 2


def test_candidate_limit_remains_three_if_constant_is_extended(tmp_path, monkeypatch):
    monkeypatch.setattr(spike, "FORM_CANDIDATE_URLS", (*FORM_URLS, "https://www.ebay.de/extra"))
    page = FakePage(candidates=[(url, snapshot(heading="Auswahl")) for url in FORM_URLS])
    assert spike.run_spike(page, tmp_path) == 0
    assert page.navigations == [spike.SELLER_HUB_URL, *FORM_URLS]
