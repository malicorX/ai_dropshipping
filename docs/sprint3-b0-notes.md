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
and performs the Seller Hub check followed by at most three fixed form probes:

1. `https://www.ebay.de/sh/ovw`: require the expected HTTPS eBay origin and Seller
   Hub path, plus a visible Seller Hub / Verkäufer-Cockpit heading or sign-out
   link evidence. A sign-in URL, visible password control, detected challenge,
   unexpected origin or missing positive evidence stops the run. Ambiguous
   session evidence is conservatively reported as `LOGGED_OUT`, with a reason.
2. Try the operator-approved `FORM_CANDIDATE_URLS` from
   `tools/browser_spike.py` in this order, using page navigation only:
   - `https://www.ebay.de/sl/prelist/suggest`
   - `https://www.ebay.de/lstng?mode=AddItem`
   - `https://www.ebay.de/sl/sell`
   Inspect the rendered top-level DOM after each load. Stop at the first page
   whose field labels show a title and a price or description. If no candidate
   shows that form evidence, record `navigation_boundary_no_interaction` after
   the third probe. There are never more than three form probes, even if the
   module constant is extended. No link destinations are used for navigation.

Every form landing must have the expected HTTPS eBay origin and a path in
`SELL_ALLOWED_PATHS`: `/sl/prelist/suggest`, `/lstng`, or `/sl/sell` (trailing
slashes are ignored for this check). An unexpected path stops immediately with
`unexpected_sell_path`, even if its labels resemble a form. Changing the
candidate URLs requires reviewing that separate path allowlist too.

At either the hub or any form probe, a path containing `/splashui/` (also a
terminal `/splashui`) means `challenge_observed`, even with no DOM challenge
markers. This reason takes precedence over login evidence. A challenge, sign-in
redirect, password control, unexpected origin/path or unsafe window position
stops immediately; no remaining candidates are tried. Challenge output says
`challenge_observed` and does not recommend logging in. Actual sign-in or
unproven-session output retains `bitte tools/browser_login.py ausfuehren`.

These fixed URLs are the operator-approved extension to the original single
sell-entry probe. If reaching the form requires a click, consent action,
selection or text entry after those probes, B0 records the boundary and stops.
Page loads and normal redirects still execute site JavaScript; the builder has
not verified their effects on real eBay.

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
| `navigation` | Hub and each form probe: stage, requested path, landed path, buttons, links, fields and window evidence |
| `buttons`, `links` | Visible control labels, retaining observed German wording |
| `fields` | Label, input/control type and HTML/ARIA required flag; no field values |
| `form_detected` | Heuristic: title field plus price or description field |
| `stop_reason` | Form observed, interaction boundary, challenge, session/origin/path failure, unsafe window or runtime failure |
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

The top-level labels describe the final page; `navigation` also retains all
observed button/link labels and field metadata from earlier visits. Requested
and landed URLs are stored as paths only, including the `/lstng` probe: its
`mode=AddItem` query is used for navigation but is not persisted. Candidate
labels come only from the final accepted page, never an earlier probe or an
expected-label guess. All candidates are cleared when a run is blocked.

On the final allowed, off-screen, non-challenge form-probe page, a timestamped viewport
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
| `3` | Session absent/lost/unproven, challenge or unexpected origin/path; login guidance only for actual login/session evidence |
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
- Browser redirects and site JavaScript still run during the authorized
  navigations. B0 itself makes no click, fill, type, press, focus or submit calls
  and does not operate any form controls.
- No real eBay map or screenshot was generated during implementation. The driver
  still needs to establish session evidence, actual on-host window coordinates,
  the observed navigation boundary and exact German candidate labels.

Tests use fake pages/contexts and temporary directories, with no real browser or
network. The fake page raises on `click`, `fill`, `type`, `press`, `focus`,
`submit`, `dispatchEvent` and `bring_to_front`; its screenshot method requires
`full_page=False`. A separate test rejects DOM click/submit/focus/dispatchEvent
operations and `.value` access inside `SNAPSHOT_SCRIPT`, while allowing metadata
selectors such as `input[type="submit"]`. Coverage includes session decisions,
splashui at both stages, allowlisted landings, ordered probes and first-form
stops, early failure at every candidate position, the three-probe cap,
per-visit labels, JSON shape, query removal, off-screen checks, lost sessions,
routing, shared launch options, manual-close lifecycle, context cleanup and
sanitized failure artifacts.

The follow-up regressions first produced 11 failures for challenge/landing
guards and 27 failures for the candidate stage. Both review-surviving mutants
now fail: inserting a DOM `.click()` inside `SNAPSHOT_SCRIPT`, and changing the
screenshot to `full_page=True`. Mutations were restored before committing.
The uncommitted `_report.md` contains RED output, mutant output and the complete
`python -m pytest -q` result. `_heartbeat.txt` and router partial reports are
also ignored and not committed.
