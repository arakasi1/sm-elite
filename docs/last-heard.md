# Last heard

Last heard lists who keyed up, where, and for how long. It needs `[history] enabled = yes` (the default); entries are kept for `keep_days` (default 90). Each browser picks how many rows it shows under **Settings**, then **Display**: 5, 10, 25 or 50, or, on a site with [node roles](configuration.md#node-roles-labels-and-operators), **Fit the column**, the default there, which lists as many rows as fit beside the hub cards. Other sites default to 5.

## One row per transmission

Every node SM-Elite watches records its own key-ups: its local receiver keying, and each link whose audio comes in. On a linked network the same audio is heard on several of them. One RF key-up on a repeater is recorded on the repeater (its receiver), on the hub (the link from that repeater), and on every other repeater in the hub (the link from the hub).

Last heard groups those records into one row per **transmission**, shown at its **origin**:

- A key-up whose audio came over a link from another node SM-Elite watches is an **echo**. It is stored, but not shown as a row of its own.
- An echo with no record on the node it came from around that time is shown as its own row after all, as it was before this grouping. That happens when SM-Elite can't read that node (it is down, or its AMI login fails), so a site with an unreadable node loses no rows, and when that node sent audio it didn't hear itself, such as an ID or announcement played on a hub (one row on each node that heard it). A live echo waits a second for its origin to show before it is listed.
- Everything else is an origin: a node's own receiver, or a link from a node SM-Elite does not watch (an outside node, an app user, a reflector).
- A page that shows only some nodes lists every transmission heard on any of them, so a page showing just the hub still lists a repeater's RF key-ups.

The grouping happens when Last heard is read; the stored records stay one per node and source ([ADR 0001](adr/0001-last-heard-merges-on-display-only.md)). With nodes that aren't linked to each other, every record is its own origin, so Last heard looks as it always has.

With [node roles](configuration.md#node-roles-labels-and-operators) set, the rows read by origin (**From**) and the way in (**Via**): "**Ridge Hill** RF" via "Hub", or an outside talker with the hub they talked on ("1981 · N0OUT Home station" via "Hub"). A talker that came in on a repeater's own link names the repeater, then its hub when it is in one ("Valley · Valley Hub"). The hubs are read from which hubs heard the origin directly, so older rows keep the hub they were in at the time. The **Via** column was called **Hub** until it also named a repeater's direct link. An outside talker's row carries the class its link had when it keyed up (Club, Partner, Linked, Member or Visitor; see [Connection history](connection-history.md#class)), which the row keeps after the link drops; the API sends it as `class` on link rows. Rows stored before the dashboard had classes carry none. A Linked node (an outside node a hub or repeater dialed, such as a net) is many stations, so its row reads "1983 (+12 linked)": the net and the nodes behind it when the over started. The API sends that count as `linked` on Linked rows. app_rpt reports only the whole tree a node reaches, never which link each node sits behind, so the count is the dialer's linked nodes less every node it reaches another way (its other links, and the links of our own nodes beyond them). When a hub or repeater has two outside links that each have nodes behind them, each row counts both trees.

Talkers behind a node SM-Elite doesn't watch still show as that node: AllStar reports only the direct link audio came in on.

## Kerchunks

Every key-up is kept, however short. A key-up on a node's own receiver shorter than `kerchunk_seconds` (default 1.5 s) is a **kerchunk**: it is tagged "kerchunk" in the list. With [node roles](configuration.md#node-roles-labels-and-operators) set, only nodes with `role = repeater` have kerchunks; without roles, any node's receiver does. Short link key-ups are not tagged. To hide kerchunks in one browser, tick **Hide kerchunks** under **Settings**, then **Display**.

| `[history]` key | Default | Meaning |
| --- | --- | --- |
| `kerchunk_seconds` | `1.5` | Local-receiver key-ups shorter than this are tagged as kerchunks |

## Polling

The local receiver has no timer in AllStar, so a poll only sees it keyed while the poll lands. On nodes with `role = repeater`, SM-Elite instead takes the local receiver's key-ups from app_rpt's key events, which come on every change however short the key-up, kerchunks included ([exact key-ups](fork-features.md#exact-key-ups-from-key-events)). Polls count them on other nodes, and on a repeater while its event session is down, turned off (`key_events = no`) or not receiving; there a key-up shorter than the time between two polls can fall between them and be missed. Link key-ups are exact either way, since app_rpt keeps a timer for each link. Nodes with `role = repeater` are polled every 0.4 s, the fastest SM-Elite polls, whatever their `pollinterval`. SM-Elite polls all its nodes in one cycle that runs as often as its fastest node needs, so while a repeater is polled, every node is polled every 0.4 s. Sites without repeaters keep their `pollinterval` (0.4 s at the fastest, 1 s by default).

## Daily totals

SM-Elite also counts what Last heard records, per day, in `totals.db` in the data folder. The counts are never pruned, so they outlive the entries in Last heard.

| Count | For | Where it comes from |
| --- | --- | --- |
| `keyups` | every node | Key-ups on the node's own receiver |
| `kerchunks` | every node (with roles, repeaters) | Those key-ups shorter than `kerchunk_seconds` (they are in `keyups` too), by the same rule as [Last heard](#kerchunks) |
| `talk_seconds` | every node | The length of those key-ups: talk time |
| `tx_seconds` | every node | How long the node's transmitter was keyed for any reason (repeating, network audio, IDs, telemetry): air time, also called TX time |
| `transmissions` | hubs | Transmissions the hub heard directly (see [one row per transmission](#one-row-per-transmission)), kerchunks included |
| `transmission_seconds` | hubs | Their total length |
| `outside_talkers` | hubs | How many different outside nodes started a transmission the hub heard that day (only the count is kept) |
| `transmission_kerchunks` | hubs | The kerchunks among those transmissions; the rest are the hub's **overs** |
| `qsos` | hubs | [QSOs](#qsos) on the hub, [nets](#nets) left out |
| `qso_seconds` | hubs | Their total length |
| `qso_longest_seconds` | hubs | The longest QSO that day, nets left out |
| `nets` | hubs | [Nets](#nets) on the hub: QSOs lasting `net_minutes` or more |
| `net_seconds` | hubs | Their total length |
| `qsos` | repeaters | The QSOs the repeater took part in: those holding one of its overs, nets left out |
| `nets` | repeaters | The nets the repeater took part in |

A repeater's **overs** are its `keyups` less its `kerchunks`, so they have no count of their own. Hub counts need [node roles](configuration.md#node-roles-labels-and-operators); without them, each node gets its own counts and there are no hub counts.

- **Days** run from midnight to midnight in `[history] timezone` (blank: the system's zone), and are 23 or 25 hours on daylight saving days. A key-up belongs wholly to the day it started, even if it ran past midnight. TX time is counted as it happens.
- **Air time** on nodes with `role = repeater` is app_rpt's own count, `TxTimeToday`, read with `RptStatus` / `NodeStat` every `nodestat_seconds` (5 s by default). The change between two reads is added, so it is exact however short the transmissions were; a read-only AMI login can read it. When the count goes down (Asterisk restarted, or the node passed midnight), the new count is added from 0. The last reading is saved with the totals, so a restart of SM-Elite neither loses nor repeats any. If SM-Elite was stopped across a reset (a reading from an earlier day, or app_rpt's count since it started has gone down), the new count is added from 0 as well.
- **Other nodes**, and a repeater whose login refuses `NodeStat` or doesn't answer it, get air time from each poll, which says only whether the transmitter is keyed at that moment: time between two polls counts in full when both saw it keyed, and half when one did. Polls more than 5 s apart (an unreadable node, a stalled poll) add nothing. A repeater goes back to this when `NodeStat` fails, and is asked again a minute later. Air time is saved once a minute either way.
- **Restarts:** at startup, today's counts are recounted from Last heard, so they are right after a restart or a crash; air time is not in Last heard and keeps its saved value. Earlier days are never recounted.
- With node roles, each repeater tile shows today's overs, kerchunks, talk time (**Heard**) and air time (**On air**), one per line, and each hub card today's QSOs, overs and talk time ("Today 4 QSOs · 52 overs · 18:40 talk"), with its nets once it has one ("Today 2 QSOs · 1 net · 417 overs · 3:18:16 talk").
- The [Stats](stats.md) page shows them by day, week, month or year.
- **Days before the dashboard:** if your nodes kept app_rpt's activity log (`archivedir`), [import-archive](import-archive.md) fills in each node's key-ups, kerchunks and talk time for the days before its first count here, and Last heard for the days before its first entry.

### QSOs

A QSO is a stretch of traffic on a hub with at least `qso_quiet_seconds` of quiet (5 minutes by default) on either side, holding at least two overs. It is worked out from the transmissions each hub heard directly, the same ones Last heard shows:

- A transmission that starts `qso_quiet_seconds` or more after the hub's previous one ended begins a new stretch. Outside talkers on the hub count as overs. Kerchunks keep a stretch going, but they aren't overs, so kerchunks alone never make a QSO.
- One over and then quiet is a call nobody answered, not a QSO. A stretch becomes a QSO when its second over ends, and counts on the day the stretch started, even when it runs past midnight.
- Each hub counts its own QSOs. A repeater took part in a QSO when one of its overs is in it; that is counted on the repeater.
- A QSO's length runs from the start of its first transmission to the end of its last. Each hub keeps the total and the longest.
- On RF nobody can tell who is talking, so a QSO says that a conversation happened, not who was in it.
- At startup, today's QSOs are recounted from Last heard with the rest; traffic that goes on from a stretch begun before midnight stays that day's.

`qso_quiet_seconds` is only about when a conversation is over. It has nothing to do with the quiet window of app_rpt's kerchunk filter (`first_keyup_inactivity_time`), which is about how long a repeater has been asleep, so the two can differ. QSOs need hubs, so a site without node roles has none.

### Nets

A QSO lasting `net_minutes` or more (30 by default) is a **net**. A net never has 5 minutes of quiet, so without this a three-hour net would read as one very long QSO. Nets are counted apart from the QSOs, everywhere they show: "Today 2 QSOs · 1 net" is three QSOs in all, one of them a net.

- A net's length is the QSO's: from the start of its first transmission to the end of its last. A QSO becomes a net while it runs, as soon as it has lasted `net_minutes`.
- Each hub counts its nets and their total length; the QSO total, longest and average leave nets out. A repeater that took part in a net (one of its overs is in it) counts it as a net, not a QSO.
- The dashboard keeps each QSO's length, and tells nets from QSOs when the counts are read. A new `net_minutes` therefore applies to every day counted since this came in. Days counted before it kept no lengths, so their QSOs all stay QSOs, as do days filled by [import-archive](import-archive.md), which doesn't import QSOs.

To check the counts against app_rpt over a day, run `asterisk -rx "rpt stats 1990"` (with your node number) on the node shortly before midnight and compare it with the day's totals (`/api/totals?nodes=1990`). On a repeater, "TX time today" should match `tx_seconds` to within one read, since that is where it comes from; on other nodes it should be close. "Keyups today" counts the transmitter keying for any reason (network audio and IDs too), so it is higher than `keyups`, which counts only the node's own receiver. "Kerchunks today" uses app_rpt's own rule, not `kerchunk_seconds`. app_rpt resets its counts at midnight on the Asterisk host's clock, so set `timezone` to the same zone, or leave it blank on the same machine.

| `[history]` key | Default | Meaning |
| --- | --- | --- |
| `timezone` | blank (the system's) | The time zone days run in, such as `America/Denver` |
| `nodestat_seconds` | `5` | How often each repeater's air time is read from app_rpt (`NodeStat`) |
| `qso_quiet_seconds` | `300` | How long a hub is quiet before the next transmission begins a new [QSO](#qsos) |
| `net_minutes` | `30` | How long a QSO lasts to count as a [net](#nets); fractions are allowed. A value that isn't a positive number logs a warning and keeps the default |
| `keep_days` | `90` | How long Last heard entries are kept; the totals are kept forever |

## API

`GET /api/heard?nodes=1990,1993&limit=50` returns `{"enabled", "items", "live"}`. Each item is one transmission: the origin record's `id`, `node`, `source`, `desc`, `kind` (`local` or `link`), `started`, `ended`, `seconds` and `live`, plus `kerchunk`, `heard_on` (every watched node that heard it, origin first) and `hubs` (the hubs that heard it directly). `limit` counts transmissions. Add `kerchunks=no` to leave kerchunks out. One request reads a bounded number of stored records, so on a log that is nearly all kerchunks, `kerchunks=no` can return fewer than `limit`.

`GET /api/totals?from=2026-11-01&to=2026-12-31&by=month&nodes=1990,1993` returns the daily totals summed over periods: `by` is `day` (the default), `week` (Monday to Sunday), `month` or `year`, and the first and last periods are cut to the range. `from` and `to` are days like `2026-12-09`, inclusive, at most 3660 days apart, and default to today; `nodes` defaults to every node. The reply is `{"enabled", "timezone", "today", "from", "to", "by", "periods": [{"start", "end", "nodes": {node: counts}}], "total": {node: counts}}`. Every node has the four node counts, hubs the hub counts too, and on a site with hubs repeaters their `qsos` and `nets`, zero when nothing happened. `outside_talkers` is a count per day, so it can't be added up: a period gives its busiest day's count as `outside_talkers_peak`. `qso_longest_seconds` is the longest of any day in the period. `qsos`, `qso_seconds` and `qso_longest_seconds` leave [nets](#nets) out, by the `net_minutes` set now. With [connection history](connection-history.md#daily-totals) on, nodes that had sessions also have `sessions_club`, `sessions_partner`, `sessions_linked`, `sessions_member` and `sessions_visitor` (absent means zero). With Last heard off, the reply is `{"enabled": false}`.

With node roles, the websocket also sends `{"type": "today", "data": {"day", "qso_quiet_seconds", "net_minutes", "nodes": {node: counts}}}` to every page when today's counts change (TX time at most once a minute) and at midnight, and on connecting.

Each AllStar node number in the From (or Node) column has small **stats** and **map** links to AllStarLink's page for the node and its bubble chart of the linked tree. They open in a new tab; see [Fork features](fork-features.md#links-to-allstarlink-stats-and-the-bubble-chart-general-change).
