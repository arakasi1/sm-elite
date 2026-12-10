# 2. Moves run from the hub until the gate exists

Date: 2026-12-09. Status: accepted, amended the same day for control modes (see below). Issue: #25 (#39 implements it).

## Context

Managers think of moving a repeater into a hub ("put Toquerville in Event 1"), and the clean way is for the repeater to dial the hub itself, so the link survives a hub restart. That needs commands on the repeater's AMI, and SM-Elite's logins on the DARC repeaters are read-only. `allstar-ami-gate` (repeater-lab #36), which would allow just the link commands, isn't built yet.

## Decision

Every Move goes through one move function that connects the new link permanently, confirms it is established, then drops the old link.

How it reaches the repeater is a per-repeater **control mode** (`control =` in `nodes.ini`):

- `direct` (the default): the link commands go to the repeater's own AMI login, so the repeater dials. This is the normal case on sites where the dashboard has full AMI access, and it also covers `allstar-ami-gate`, which presents an AMI port.
- `hub`: the target hub dials the repeater and the old hub drops it. The DARC repeaters use this until the gate exists, then switch to `direct` with one config line.

## Consequences

- Moves work now on the DARC network, with no new access to the repeaters, and work the natural way on sites with full access.
- In `hub` mode, a hub restart can strand a repeater that was moved into an event hub. The hub view shows it in red as "not in a hub", so it isn't silent.
- Connecting before dropping means a repeater is never left alone mid-move.
