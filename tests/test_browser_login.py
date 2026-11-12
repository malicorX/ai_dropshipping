"""Manual login lifecycle, without a real browser or any credential access."""

import pytest

from tools import browser_login as login


class LoginPage:
    def __init__(self, context):
        self.context = context
        self.navigations = []

    def goto(self, url, **kwargs):
        self.navigations.append(url)
        if self.context.close_on_navigation:
            self.context.operator_close()
            raise RuntimeError("Operator closed window during navigation")

    def __getattr__(self, name):
        pytest.fail(f"Login must not inspect/interact with page: {name}")


class LoginContext:
    def __init__(self, *, close_on_navigation=False):
        self.close_on_navigation = close_on_navigation
        self.pages = [LoginPage(self)]
        self.events = []
        self.closed_by_operator = False
        self.cleanup_called = False

    def on(self, event, callback):
        assert event == "close"
        self.callback = callback

    def operator_close(self):
        self.closed_by_operator = True
        self.callback(self)

    def wait_for_event(self, event, *, timeout):
        assert not self.cleanup_called
        self.events.append((event, timeout))
        self.operator_close()

    def close(self):
        assert self.closed_by_operator, "Tool closed the login before the operator"
        self.cleanup_called = True


def test_waits_for_context_close_without_credentials():
    context = LoginContext()
    login.wait_for_manual_login(context)
    assert context.pages[0].navigations == ["https://www.ebay.de"]
    assert context.events == [("close", 0)]
    assert context.closed_by_operator


def test_immediate_operator_close_does_not_wait_forever():
    context = LoginContext(close_on_navigation=True)
    login.wait_for_manual_login(context)
    assert context.closed_by_operator
    assert context.events == []


def test_main_uses_visible_shared_profile_and_waits(tmp_path, monkeypatch, capsys):
    context = LoginContext()
    launches = []

    class Runtime:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

    def launch(runtime, root, *, visible):
        launches.append((root, visible))
        return context

    monkeypatch.setattr(login, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(login, "browser_gate_errors", lambda root: [])
    monkeypatch.setattr(login, "playwright", Runtime)
    monkeypatch.setattr(login, "launch_context", launch)
    assert login.main([]) == 0
    assert launches == [(tmp_path, True)]
    assert context.cleanup_called
    assert str(tmp_path / "data" / "browser_profile") in capsys.readouterr().out


def test_gate_stops_login_before_loading_browser(monkeypatch, capsys):
    monkeypatch.setattr(login, "browser_gate_errors", lambda root: ["D2 declined"])

    def forbidden():
        pytest.fail("Browser loaded before gate passed")

    monkeypatch.setattr(login, "playwright", forbidden)
    assert login.main([]) == 2
    assert "D2 declined" in capsys.readouterr().err
