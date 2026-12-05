"""Open the dedicated B0 Chrome profile for the operator to log in by hand."""

from __future__ import annotations

import argparse
import sys

try:
    from .browser_common import REPO_ROOT, browser_gate_errors, launch_context, playwright, profile_path
except ImportError:
    from browser_common import REPO_ROOT, browser_gate_errors, launch_context, playwright, profile_path


def wait_for_manual_login(context) -> None:
    """Only navigate; never inspect or interact with the operator's credentials."""
    closed = False

    def on_close(*_):
        nonlocal closed
        closed = True

    # Register before navigating, so an immediate operator close is not missed.
    context.on("close", on_close)
    page = context.pages[0] if context.pages else context.new_page()
    try:
        page.goto("https://www.ebay.de", wait_until="domcontentloaded", timeout=30000)
        if not closed:
            context.wait_for_event("close", timeout=0)
    except Exception:
        if not closed:
            raise


def main(argv: list[str] | None = None) -> int:
    argparse.ArgumentParser(description=__doc__).parse_args(argv)
    errors = browser_gate_errors(REPO_ROOT)
    if errors:
        for error in errors:
            print(error, file=sys.stderr)
        return 2
    print(f"Profile: {profile_path(REPO_ROOT)}", flush=True)
    print("Bitte in Chrome von Hand anmelden. Danach alle Fenster dieses Profils schliessen.", flush=True)
    try:
        with playwright() as runtime:
            context = launch_context(runtime, REPO_ROOT, visible=True)
            try:
                wait_for_manual_login(context)
            finally:
                context.close()
    except Exception as exc:
        print(f"Login window stopped: {type(exc).__name__}. Close other windows using this profile and retry.", file=sys.stderr)
        return 1
    print(f"Chrome closed. Profile saved at: {profile_path(REPO_ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
