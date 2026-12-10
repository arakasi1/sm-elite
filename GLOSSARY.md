# Glossary

Terms for the fork's network view (issue #25). The DARC network is the first it models, but the terms are general (ADR 0003).

**Hub**
: A node that others join, often with no radio of its own. On the DARC network: the club hub (603210), Event 1 (603214) and Event 2 (603215), which the club calls *rooms*; the page shows each hub's label, so managers never see the word. Set with `role = hub` in `nodes.ini`.

**Repeater**
: A node with a radio that joins hubs and isn't connected to directly by outsiders: Webb Hill, Utah Hill, Toquerville, and ZDL's 57278. Set with `role = repeater`. Which hub it's in is never configured; it's read from its live links.

**Operator** (of a repeater)
: The group that owns a third-party repeater, such as ZDL. Shown as a tag; makes its sessions class Partner. Not to be confused with SM-Elite's *operator* login role.

**Transmission**
: One key-up as heard across the network: an origin plus its echoes. Last heard shows one row per transmission.

**Origin**
: Where a transmission started: a repeater's local RF receiver ("Webb Hill RF"), or a link from a node the dashboard doesn't watch (an outside node or app user).

**Echo**
: A key-up on a watched node whose source is another watched node: the same audio relayed. Echoes are stored but never shown as their own row.

**Kerchunk**
: An RF key-up on a repeater shorter than the kerchunk threshold (1.5 s by default). Counted and tagged, not dropped.

**Visitor**
: The session class for everyone who is not Club, Partner or Member (see Class). Elsewhere the docs also say "visitors" for people browsing the page without logging in; that is about logins, not a session class.

**Session**
: One link from connect to disconnect, with its IP, ISP, class, key-ups and talk time.

**Class**
: Who a session belongs to: Club (our own nodes), Partner (a repeater with an operator tag), Member (in the hub's allowlist), Visitor (everyone else).

**Move**
: Put a repeater into a hub (or onto an outside node), replacing its current link: connect the new one, confirm it, then drop the old one.

**Talk time / TX time**
: Talk time is how long a repeater's receiver was keyed by RF. TX time is how long it transmitted for any reason, network audio and IDs included.

**Exclusive**
: A repeater setting (`exclusive = yes`, the default): the repeater sits in at most one hub, so Move replaces its link. With `no` it may sit in several hubs, and Move is offered as Add.

**Control mode**
: How a Move reaches a repeater (`control =`): `direct`, the default, sends the link commands to the repeater's own AMI login, or to `allstar-ami-gate`, which presents an AMI port; `hub` has the hubs dial and drop the repeater instead, for repeaters the dashboard can only read.
