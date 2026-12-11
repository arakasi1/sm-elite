# Coding standards

Read at review time. Mechanical rules are enforced by the pre-commit hook and `tests/test_registries.py` (see `docs/development.md`), so they aren't repeated here. These are the judgement calls a reviewer checks by reading the diff. Fork-wide rules (opt-in and general, no site names in code) are in `docs/adr/0003-fork-features-are-opt-in-and-general.md`.

## Gate parity

Every route that sends, arms, schedules, enables or replays a command passes the same permission gate as its siblings. When a diff adds or tightens a check on one path, look for the others that reach the same effect: `/api/command`, schedule add, edit, pause/resume and Run now, the run-time check in `Engine._run_job`, the network verbs and Undo. A rule lives in one helper (for example `commands.refuses_advanced`) that every path calls. A check copied inline at each path drifts.

## Private fields per row

Fields that identify a visitor (IP address, ISP) are decided for each row against the requesting user, never once per role: a node-limited operator sees them only on rows for nodes they may control. The same decision covers the JSON, the CSV (header and cells), search filters and anything sent over the websocket. Viewers and logged-out visitors never receive the field at all, not even empty.

## Bounded work on public endpoints

Anything a logged-out visitor can call (`public = read` or `limited`) has a fixed cap on the rows it reads and the work it does per request, across every pass and query it makes, not only the first query. Matching that would be quadratic is indexed instead (by node, then time). Network calls to outside services stay paced (`StatsLimiter`), never per client.

## Upstream edits stay small and labelled

An edit to a file that came from upstream is as small as the feature allows and carries a `Fork feature (...)` or `Fork fix (...)` comment naming the feature, so the next upstream merge shows what is ours. New behaviour goes in new modules and files.

## Test the no-roles case

A change to the page or the API includes a test that a site with no `role` keys behaves as before, unless ADR 0003's Exceptions list the change as a general fix.
