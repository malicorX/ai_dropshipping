# B0: dedicated login and read-only browser reconnaissance

B0 provides a manual-login helper and a read-only spike. It does not fill fields,
save drafts, preview an offer, submit, publish, delete, or implement the later
browser cards. The builder has not run either tool against real eBay. The driver
runs the spike after the operator has logged in. Actual German labels and window
coordinates remain unverified until that run; test labels are fixtures, not eBay
observations.

## Operator: log in once

From the repository, using the Python environment with Playwright 1.57 installed:

```powershell
python tools/browser_login.py
```

This launches installed Chrome with `channel="chrome"`, `headless=False` and
`launch_persistent_context`. Its window starts at `100,100` and opens
`https://www.ebay.de`. Log in by hand in that window, then close **all windows of
this dedicated profile**. The helper waits for the browser context to close and
prints the profile's absolute location. It does not inspect the page, read or
store credentials, enter text, or click anything. It does not claim that login
succeeded merely because the window closed; the spike checks the session.

Both tools use `<repository>/data/browser_profile/`, resolved relative to the
scripts, not the shell's current directory. They never use the operator's normal
Chrome profile. Finish login and close its windows before running the spike;
Chrome cannot safely share a persistent profile between concurrent processes.
No executable-path fallback, bundled Chromium, headless mode or focus call is
used. Installed Chrome is expected at
`C:/Program Files/Google/Chrome/Application/chrome.exe`; Playwright selects it
through the Chrome channel.

## Driver: run the spike

```powershell
python tools/browser_spike.py
```

Both tools first reuse `tools/sprint3_freeze_check.py` validation and additionally
enforce B0 routing: D1 must be `allowed`, D2 must not be `declined`, and
`docs/sprint3-risk-acceptance.md` must exist. D2 `after-b0b` requires a readable
`data/b0b_verdict.json` object whose `status` is exactly `FAIL`. D2 `accepted`
allows B0 without a B0b verdict, as specified in the plan. These checks do not
authorize filling or publishing. No decisions are changed by the tools.

The spike launches the same profile headed at `--window-position=-32000,-32000`
and performs at most two fixed navigations:

1. `https://www.ebay.de/sh/ovw`: require the expected HTTPS eBay origin and Seller
   Hub path, plus a visible Seller Hub / Verkäufer-Cockpit heading or sign-out
   link evidence. A sign-in URL, visible password control, detected challenge,
   unexpected origin or missing positive evidence stops the run. Ambiguous
   session evidence is conservatively reported as `LOGGED_OUT`, with a reason.
2. `https://www.ebay.de/sl/sell`: inspect the rendered top-level DOM without
   interacting. Record the first page reached after normal redirects. Stop there
   whether it is a listing form or an entry/category/product-selection page.
   Do not follow arbitrary links or guess creation URLs: even navigation could
   start a draft. If progress requires a click, consent action, selection or
   text entry, B0 records the boundary and stops.

Each navigation waits for the page's `load` event with a 30-second timeout.
There are no retries, CAPTCHA bypasses or keep-alive requests. Off-screen
coordinates are checked after each navigation. Both `screenX` and `screenY`
must be at most `-10000`, with the complete window dimensions ending before
zero. Unexpected positioning stops the run; the tool does not try to move or
focus the window. This coordinate check is not B1's foreground-event probe.

## Output and interpretation

`data/b0_form_map.json` is UTF-8 JSON with these main fields:

| Field | Meaning |
| --- | --- |
| `schema_version`, `captured_at` | Format version 1 and UTC timestamp |
| `session` | Session decision, evidence reason and URL path |
| `url_path` | Final path only; query strings and fragments are omitted |
| `navigation` | Observed paths and window coordinates for the two stages |
| `buttons`, `links` | Visible control labels, retaining observed German wording |
| `fields` | Label, input/control type and HTML/ARIA required flag; no field values |
| `form_detected` | Heuristic: title field plus price or description field |
| `stop_reason` | Form observed, interaction boundary, session failure or runtime failure |
| `click_allowlist_candidates` | Observed preview/save-draft labels only; no permission to click |
| `missing_expected_labels` | Which of `Vorschau`, `Entwurf speichern` were not observed exactly |
| `window` | Actual `screenX`, `screenY`, outer dimensions and `off_screen` result |
| `screenshot` | Relative path to the screenshot, or null if none was taken |
| `iframe_count`, `limits` | Explicit map limitations |

Candidate detection recognizes labels containing `Vorschau`, or both `Entwurf`
and `speicher`, and excludes publish/submit wording. It preserves each candidate's
actual text; it never substitutes an expected label for one that was absent.
For example, an observed `Als Entwurf speichern` remains that exact string, and
the expected exact `Entwurf speichern` is still marked missing. Unknown wording
is not guessed. B3 must review and pin the real labels before allowing clicks;
this list is neither an executable allowlist nor proof an action is harmless.

On an authenticated, off-screen, non-challenge sell page, a timestamped viewport
screenshot is written under `data/b0_shots/`. It is not a full-page screenshot
and does not scroll the page. Login/challenge pages are not captured. The profile,
map and screenshots remain local under git-ignored `data/`; they may contain
account information. No cookies, local storage, HTML dumps, passwords, field
values or link destinations are exported by the DOM collector. Exception text
is suppressed because it can include authenticated URLs; only its class is logged.

| Exit | Meaning |
| --- | --- |
| `0` | Read-only observation completed; consult `form_detected` and `stop_reason` |
| `1` | Launch, navigation, extraction, screenshot or output error; no retry |
| `2` | Startup freeze/routing gate blocked, or invalid CLI arguments |
| `3` | Session absent, lost, challenged or not proven; prints `bitte tools/browser_login.py ausfuehren` |
| `4` | Observed window position is not safely off-screen |

A runtime failure replaces a prior map with sanitized failure metadata if the
output directory is writable. A `run_started` marker invalidates an old map
before launching. A startup gate failure does not touch the profile or map;
always check the exit code and timestamp before using any existing artifact.

## Known limits and verification

- DOM visibility includes rendered controls below the fold, but excludes hidden
  controls. Labels use associated labels, ARIA naming, or title/placeholder
  fallback; controls with no exposed label retain an empty label. Required flags
  reflect HTML/ARIA only, not unexposed eBay validation rules.
- The collector covers the top-level document. Cross-origin iframes and shadow
  roots are not traversed. A single post-load snapshot can miss later lazy-loaded
  UI. An entry-page result is useful boundary evidence, not a complete form map.
- A listing-form label heuristic is not proof that all required fields are
  visible or that the form could be filled safely. No field-source or read-back
  claims for B1–B3 are made. `docs/sprint3-field-sources.md` remains the corrected
  source table for those cards.
- Browser redirects and site JavaScript still run during the two authorized
  navigations. B0 itself makes no click, fill, type, press, focus or submit calls
  and does not advance a creation workflow.
- No real eBay map or screenshot was generated during implementation. The driver
  still needs to establish session evidence, actual on-host window coordinates,
  the observed navigation boundary and exact German candidate labels.

Tests use fake pages/contexts and temporary directories, with no real browser or
network. The fake page raises on `click`, `fill`, `type`, `press` and
`bring_to_front`. Coverage includes session decisions, JSON shape, query removal,
off-screen checks, lost sessions, routing, shared launch options, manual-close
lifecycle, context cleanup and sanitized failure artifacts. The initial empty
spike produced 22 failing tests. Both tested single-line mutants were killed:
inserting `page.click("button")`, and changing the logged-out `return 3` to
`return 0`. The uncommitted `_report.md` contains RED output, mutant output and
the complete `python -m pytest -q` result. `_heartbeat.txt` and router partial
reports are also ignored and not committed.
