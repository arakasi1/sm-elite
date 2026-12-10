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

How the manager verbs treat a partner hub, settled when building the join (#46):

- **A partner hub moves like a repeater.** Move on its card replaces its links to other hubs with a link to the hub or outside node picked, and leaves its repeater and any outside nodes linked. Add on a club hub's card with the partner hub, or on the partner hub's card with a club hub, is the same Move. ✕ on either card drops the join.
- **The partner hub dials its moves.** Move and Add send every link they make or drop through the partner hub's own AMI login (`rpt cmd <partner hub> ilink 13 <club hub>`), as with `control = direct`. ✕ is sent from the hub whose card it is on, so ✕ on the club hub's card drops the join through the club hub's login, and its Undo dials the join again from there. Both hubs share the dashboard host's AMI, so either login can always send commands.
- **No question first.** Its repeater stays in it, so leaving the club hub strands nothing. Undo is refused when someone has moved the partner hub since, as for a repeater.
- **Same permissions.** An operator needs every one of the site's nodes a change touches: the partner hub, and the hub it joins or leaves.
- Its own `exclusive` setting applies: with `no`, Move adds a hub and keeps the one it is in.

## Consequences

- Story 20 no longer waits for the gate.
- A partner's allowlist never grants club membership, so the partner can manage its own list freely.
- Hub cards show the operator tag, and Add, Move and Remove accept a hub-to-hub link (#46).
- The partner repeater sits plainly in its own hub, so its tile shows it there and it gets no full card. Its tile names only the partner hub; the join shows as the partner hub's row on the club hub's card.
- A link between the club hub and the partner hub is kept as one session on whichever hub comes first in `nodes.ini`, so the club hub must be listed first for that session to read Partner.
- **Fallback not taken:** the hub-to-hub join turned out to be a small change (#46), so the partner repeater does not link straight into the club hub.
