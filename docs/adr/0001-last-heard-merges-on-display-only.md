# 1. Last heard merges on display only

Date: 2026-12-09. Status: accepted. Issue: #25 (#29 implements it).

## Context

On a linked network every watched node records the same audio: one RF key-up on Webb Hill is stored on Webb (local), on the hub (link 603211), and on Utah Hill and Toquerville (link 603210). Last heard showed four rows for one transmission.

## Decision

Keep storing one heard row per node and source, as upstream does. Group them into transmissions (an origin plus its echoes) when Last heard is read, not when it is written.

## Consequences

- The raw per-node rows stay available for troubleshooting a link, and the grouping rule can change without migrating data.
- Reads do a little more work; counts and daily totals are computed from transmissions, so they use the same rule.
- Upstream's storage code stays nearly untouched, which keeps merges cheap.
