# 2. Moves run from the hub until the gate exists

Date: 2026-12-09. Status: accepted. Issue: #25 (#39 implements it).

## Context

Managers think of moving a repeater into a room ("put Toquerville in Event 1"), and the clean way is for the repeater to dial the room itself, so the link survives a hub restart. That needs commands on the repeater's AMI, and SM-Elite's repeater logins are read-only. `allstar-ami-gate` (repeater-lab #36), which would allow just the link commands, isn't built yet.

## Decision

Every Move goes through one move function that connects the new link permanently, confirms it is established, then drops the old link. Until the gate exists it runs from the hub's side: the target room dials the repeater and the old room drops it. When the gate is available, only that function changes to have the repeater dial; the screen and API stay the same.

## Consequences

- Moves work now, with no new access to the repeaters.
- A hub restart can strand a repeater that was moved into an event room. The room view shows it in red as "not in a room", so it isn't silent.
- Connecting before dropping means a repeater is never left alone mid-move.
