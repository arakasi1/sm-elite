# Glossary

Terms for the fork's network view (issue #25). The DARC hub is the first network it models.

**Room**
: A node that others join: the hub (603210), Event 1 (603214), Event 2 (603215). Anyone allowed may connect to a room. Set with `role = room` in `nodes.ini`.

**Repeater**
: A node with a radio that sits in one room at a time and isn't connected to directly by outsiders: Webb Hill, Utah Hill, Toquerville, and ZDL's 57278. Set with `role = repeater`. Which room it's in is never configured; it's read from its live links.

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

**Session**
: One link from connect to disconnect, with its IP, ISP, class, key-ups and talk time.

**Class**
: Who a session belongs to: Club (our own nodes), Partner (a repeater with an operator tag), Member (in the hub's allowlist), Guest (everyone else).

**Move**
: Put a repeater into a room (or onto an outside node), replacing its current link: connect the new one, confirm it, then drop the old one.

**Talk time / TX time**
: Talk time is how long a repeater's receiver was keyed by RF. TX time is how long it transmitted for any reason, network audio and IDs included.
