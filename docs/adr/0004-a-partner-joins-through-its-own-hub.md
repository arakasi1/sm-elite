# 4. A partner joins through its own hub

Date: 2026-12-10. Status: accepted. Issue: #25 (#45 implements the classes, #46 the hub-to-hub join).

## Context

A partner is a group that owns its own repeater and joins the club's network part of the time; on the DARC network, ZDL. Until now the model had the partner repeater link straight into the club hub, beside its own network's link. That left open questions: how the partner visits another network (story 20) when SM-Elite can't send commands to its repeater until `allstar-ami-gate` exists, whether the partner gets its own talker list or a separate "Partner repeaters" section, and how a partner's allowlist would mix with the club's.

## Decision

- **The partner gets its own hub node** on the club hub's server: `role = hub` with an `operator` tag. Its repeater sits permanently in that hub.
- **The partner joins the club hub through a link between the two hubs.** It visits another network by having its hub drop the club hub and link to the outside node. Both hubs are on the dashboard host's own AMI, so this works without the gate.
- **Partner** is any session whose far end is an operator-tagged node, a hub or a repeater.
- **Member** comes only from the allowlists of hubs without an operator tag (club hubs). A club member is a Member on any node, the partner's included; a name only on a partner's allowlist is a Visitor.
- **The partner hub's own talker list** covers the partner's traffic; there is no separate Partner repeaters section. `needs_card` stays as it is.

Two edge cases settled when building the classes (#45), not in the decision itself: a site with roles but no hubs reads every node's allowlist except a partner's, and a site with no roles reads every node's, as before (an `operator` tag on a node with no role does nothing).

## Consequences

- Story 20 no longer waits for the gate.
- A partner's allowlist never grants club membership, so the partner can manage its own list freely.
- Hub cards need the operator tag, and Add, Move and Remove need to accept a hub-to-hub link (#46).
- A link between the club hub and the partner hub is kept as one session on whichever hub comes first in `nodes.ini`, so the club hub must be listed first for that session to read Partner.
- **Fallback:** if the hub-to-hub join turns out costly, the partner repeater links straight into the club hub again with `exclusive = no` (#46 decides). The class rules above hold either way.
