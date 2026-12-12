# Glossary

Terms for the fork's network view (issue #25). The DARC network is the first it models, but the terms are general (ADR 0003).

**Hub**
: A node that others join, often with no radio of its own. On the DARC network: the club hub (603210), Event 1 (603214) and Event 2 (603215), which the club calls *rooms*; the page shows each hub's label, so managers never see the word. Set with `role = hub` in `nodes.ini`.

**Repeater**
: A node with a radio that joins hubs and isn't connected to directly by outsiders: Webb Hill, Utah Hill, Toquerville, and ZDL's 57278. Set with `role = repeater`. Which hub it's in is never configured; it's read from its live links.

**Operator** (of a repeater or hub)
: The group that owns a third-party node, such as ZDL. Set with `operator =` on a hub or repeater; shown as a tag. Not to be confused with SM-Elite's *operator* login role.

**Site tag**
: A short tag for the site's own hubs and repeaters (those with a role and no operator tag), set with `site_tag =` in `[site]` and shown where a partner's operator tag would be. Display only: a node with it is still Club and never a partner.

**Partner**
: A group with an operator tag on its nodes. It joins the club hub through its own hub, which its repeater sits in (ADR 0004). A session whose far end is any of its nodes is class Partner.

**Partner hub**
: A hub with an operator tag: the partner's own hub, which its repeater sits in. It joins a club hub through a link between the two hubs, and can be moved like a repeater (ADR 0004).

**Member**
: Someone on a club hub's allowlist (a hub without an operator tag). A Member is a Member on any node, the partner's included, unless a hub or repeater dialed it (then it's Linked); a partner's allowlist makes no Members.

**Transmission**
: One key-up as heard across the network: an origin plus its echoes. Last heard shows one row per transmission.

**Origin**
: Where a transmission started: a repeater's local RF receiver ("Webb Hill RF"), or a link from a node the dashboard doesn't watch (an outside node or app user).

**Echo**
: A key-up on a watched node whose source is another watched node: the same audio relayed. Echoes are stored but never shown as their own row.

**Key-up**
: A user keying a repeater's receiver on RF, each one, including those app_rpt's kerchunk filter holds back. IDs, telemetry and network audio are not key-ups. On repeaters SM-Elite times each one from app_rpt's key events (an RX 1 and then 0), however short; only while a repeater's event session is down, turned off (`key_events = no`) or not receiving does it fall back to polls, which can miss key-ups shorter than a poll. On nodes without `role = repeater` key-ups come from polls. Key-ups are the underlying count (`keyups` in the daily totals); the page shows them split into overs and kerchunks.

**TX key-up**
: The transmitter keying, for any reason: local repeat, link audio, IDs, telemetry. app_rpt's `KeyupsToday` counts these, so SM-Elite doesn't show it as key-ups.

**Kerchunk**
: An RF key-up on a repeater shorter than the kerchunk threshold (1.5 s by default). Counted and tagged, not dropped. Not app_rpt's "kerchunks" (`KerchunksToday`), which counts local overs of any length that reach a courtesy tone.

**Over**
: A real transmission: a key-up that isn't a kerchunk. A repeater's overs are its key-ups less its kerchunks ("37 overs · 10 kerchunks"). A hub's overs are the transmissions it heard directly less the kerchunks among them, so an outside talker's transmission on the hub is an over too.

**QSO**
: A stretch of traffic on a hub with at least `qso_quiet_seconds` of quiet (5 minutes by default) on either side, holding at least two overs. A transmission that starts that long after the hub's previous one ended begins a new stretch; kerchunks keep a stretch going but aren't overs. One over and then quiet is a call nobody answered, not a QSO. Counted per hub, on the day it started. A repeater took part in a QSO when one of its overs is in it. On RF nobody can tell who talked, so a QSO says that a conversation happened, not who was in it.

**Net**
: A QSO lasting at least `net_minutes` (30 by default), from the start of its first transmission to the end of its last. Counted apart from the QSOs ("2 QSOs · 1 net"), on the hub and on each repeater that took part, so a three-hour net isn't read as one long conversation. Told apart when the counts are read, so a new `net_minutes` applies to past days too. An outside net a hub dials into is a Linked link, not a Net: its traffic counts as a Net only when a QSO of it runs that long.

**Visitor**
: The session class for everyone who dialed in and is not Club, Partner or Member (see Class). Elsewhere the docs also say "visitors" for people browsing the page without logging in; that is about logins, not a session class.

**Session**
: One link from connect to disconnect, with its IP, ISP, class, key-ups and talk time.

**Class**
: Who is at the far end of a link, decided when it opens by the direction rule and kept until it drops: Club (our own nodes), Partner (a node with an operator tag, hub or repeater), Linked (an outside node a hub or repeater dialed), Member (in a club hub's allowlist; read only with connection history on), Visitor (everyone else). Sessions, hub rows and Last heard all carry it.

**Direction rule**
: How a link's class follows from its far end and which end dialed it (app_rpt's `OUT` or `IN`), in order: Partner if the far end has an operator tag; Club if it's one of our nodes; Linked if a hub or repeater dialed it out; Member if it's on a club hub's allowlist; else Visitor. Our own nodes and a partner's stay Club and Partner whichever end dialed; only a hub's or repeater's outgoing links are Linked.

**Linked**
: The class of an outside node a hub or repeater dialed out to: a net or another site's node it is visiting, as opposed to someone who called in. A member's node it dialed is Linked too. Not the "N linked" count on a node card, which is every node reachable through its links.

**Move**
: Put a repeater or a partner hub into a hub (or onto an outside node), replacing its current hub link: connect the new one, confirm it, then drop the old one.

**Talk time / Air time**
: Talk time is how long a repeater's receiver was keyed by RF (on a hub, how long the transmissions it heard directly lasted). Air time (also TX time; the page says air time) is how long it transmitted for any reason, network audio and IDs included; on repeaters it is app_rpt's own `TxTimeToday`.

**Exclusive**
: A repeater and partner hub setting (`exclusive = yes`, the default): the node sits in at most one hub, so Move replaces its link. With `no` it may sit in several hubs, and Move adds one.

**Control mode**
: How a Move reaches a repeater (`control =`): `direct`, the default, sends the link commands to the repeater's own AMI login, or to `allstar-ami-gate`, which presents an AMI port; `hub` has the hubs dial and drop the repeater instead, for repeaters the dashboard can only read.

**Limited view**
: What someone who isn't logged in gets with `public = limited`: the live network and its activity, without what is about running the site (operator tags, host facts, the root-helper flag, setup state) or its records (connection history, favorites and their activity). Not to be confused with a Visitor (a session class) or with an *operator account* (the login role), which, like every logged-in user, gets the full view its role allows. "Limited" here is about the site's `public` setting, not an operator account limited to certain nodes.

**Carrier floor**
: The RX level meter's zero for one key-up: the quietest 20 ms frame (`Min` in the driver's RxAudioStats) seen since the key-up's first second, digital silence (−96) aside. The driver measures its input before the DSP, so the carrier alone (CTCSS tone and noise) reads well above silence, and the floor stays there through speech. The tile draws the loudest frame from the floor up to 0 dBFS, and reads it as dB above the carrier. Not the squelch setting, and not a deviation in kHz.
