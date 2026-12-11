# Handoffs 2026-12-03

## ai_aiRouterSupervisor: register ai_dropshipping in Desk Lite

`lite_client.py branch ai_dropshipping csv-export ... --weitere-bauer openai` returned HTTP 400
`unknown project 'ai_dropshipping'`. Request: register the project so the Rule 11 branch entry works.

## Review still owed (Rule 11, landed without an other-family review)

Landed by the project's own gate (full suite, 486 passed, at merge 5c2dfdf):
931892a, 4e2411e, 42f9290, 09ce2fb (builder: openai), 2ac393b, acdf90d (builder: anthropic).
The review must come from a third family.

Also owed: b257028 (test data isolation, builder: anthropic; suite 486 passed).

Also owed (2026-12-05): sprint3-b0 landed at merge 60d1ad5 without an other-family review of its final
commits (241d18c, 1f9d2aa, 79e005b, 8511ea4, 8ee4c21, 2ff19f7, 575cf53; builder per sprint records: openai,
driver: anthropic; the review must come from a third family). Suite at 6763b7f: 571 passed.
The browser track itself stays stopped (eBay /splashui/challenge); nothing calls these tools automatically.

Also owed (2026-12-05): e045acd (CSV draft export, builder: anthropic; suite 573 passed). Third-party family review.

Also owed (2026-12-09): 926c95d (CSV export description without shop footer, builder: anthropic; suite 574 passed).

Also owed (2026-12-11): 5dc3013 (item specific length limit, builder: anthropic; suite 575 passed).

Also owed (2026-12-11): 40231d1 (duplicate-listing guard, builder: anthropic; suite 576 passed).

Also owed (2026-12-11): b36ca2a (description styling and footer file, builder: anthropic; suite 577 passed).

Also owed (2026-12-11): 7392fcd (description revision file, builder: anthropic; suite 578 passed).

Also owed (2026-12-11): c83e490 (listing picture publishing, builder: anthropic; suite 580 passed).

Also owed (2026-12-11): 14f981c (claim check before CSV export, builder: anthropic; suite 585 passed; see docs/claim-check-20261211.md).
