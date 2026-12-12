# Stats

The **Stats** button at the top of the page opens a day, week, month or year of the [daily totals](last-heard.md#daily-totals), for everyone who can see the dashboard. It is on for sites with [node roles](configuration.md#node-roles-labels-and-operators); a site without roles turns it on with `[history] stats_page = yes`. It needs Last heard on.

## What it shows

- **Day, Week, Month, Year** pick the period; the arrows step to the one before or after. Weeks run Monday to Sunday, and days midnight to midnight in `[history] timezone`.
- **Repeaters** (every node, on a site without roles): overs on the node's own receiver with its kerchunks stacked at the start of the bar ("37 · 10"), talk time, air time (how long the transmitter was on, for any reason), and, on a site with hubs, the QSOs and the nets each repeater took part in, one bar per repeater on one scale. For a week or a month, each repeater also gets its overs and kerchunks by day (by month for a year), on a scale shared by all of them. Days still to come are hatched.
- **Hubs**: the [QSOs](last-heard.md#qsos) on each hub, the longest and the average, its [nets](last-heard.md#nets), the overs the hub heard directly, their talk time, the number of different outside nodes heard on the busiest day, QSOs by day, nets by day, sessions by class, and the busiest outside talkers. Hover over QSOs and Nets for what counts as one.
- **Compare with the previous period** puts the period before beside each figure ("was 64 · −17%") and as a tick on each bar. While a period is still running, it is compared with the same stretch of the one before: this week to Thursday with last week to Thursday, 1-10 December with 1-10 November, this year to date with last year to the same date. A finished period is compared with the whole one before. The choice is remembered in the browser.

Everything comes from the daily totals and the length kept for each QSO (to tell nets apart), summed by day in the database, so a year never scans Last heard. Telling nets apart reads the period's QSO lengths in one pass over an index that covers it, so the work grows with the QSOs in the period, and a period is at most a year (the totals API takes at most 3660 days).

## How exact the counts are

- **Air time** on repeaters is app_rpt's own count of transmitter time (`TxTimeToday`), read every `nodestat_seconds`, so it matches app_rpt to within one read. On other nodes, and on a repeater whose AMI login refuses `NodeStat`, it is measured from polls, as before (see [daily totals](last-heard.md#daily-totals)). It is the same `tx_seconds` count as before: only where it comes from changed, so earlier days keep their polled figures.
- **Overs and kerchunks** on a repeater's receiver come from app_rpt's key events, so every key-up counts, however short, kerchunks included, timed to when each event reached SM-Elite (see [exact key-ups](fork-features.md#exact-key-ups-from-key-events)). While a repeater's event session is down, turned off or not receiving, they are counted from polls instead, and a key-up shorter than the time between two polls (0.4 s on repeaters) can fall between them and be missed. Overs are the key-ups that aren't kerchunks. app_rpt's own "key-ups" and "kerchunks" count other things (transmitter key-ups, and overs that reach a courtesy tone), so they aren't shown here; see the [glossary](../GLOSSARY.md).
- **QSOs** are worked out from the transmissions each hub heard directly, so they are as exact as Last heard. A QSO counts on the day it started. The longest and average QSO are from the start of a QSO's first transmission to the end of its last; the average is the QSOs' total length over their number.
- **Nets** are the QSOs lasting `net_minutes` or more (30 by default). They are counted apart: the QSO count, the longest and the average leave them out. Nets are told from QSOs when the page is read, so a new `net_minutes` applies to past days too, back to when the dashboard began keeping each QSO's length; QSOs counted before then all stay QSOs.

## Sessions and talkers

Sessions by class and the busiest outside talkers come from [connection history](connection-history.md), so they need `[sessions] enabled = yes`. With it off, each hub says so.

- **Sessions by class** are counted on the day each session connected.
- **Busiest outside talkers** are the visitors, members and Linked nodes (outside nodes a hub or repeater dialed, such as a net) on each hub, ranked by talk time, from the sessions that connected in the period (a link that came up before the period started isn't in it). Club and partner sessions are the site's own nodes and its partners' hubs and repeaters, so they aren't listed. Up to 10 per hub, each with its sessions in the period (talking or not), overs (its key-ups over the link) and talk time, under its latest description and class. Without roles, each node gets its own list.
- Connection history keeps sessions for `[sessions] keep_days` (90 by default), so the list for an older period, or a whole year, covers only what is still kept. The page says so.
- **No addresses:** the list shows the node number or callsign and its description, never an IP address or ISP, to anyone, operators and admins included. Use the Connections page for those.

## Settings

| `[history]` key | Default | Meaning |
| --- | --- | --- |
| `stats_page` | `auto` | `auto`: the Stats button shows on sites with node roles. `yes`: show it on any site. `no`: never. |
| `nodestat_seconds` | `5` | How often each repeater's air time is read from app_rpt |
| `qso_quiet_seconds` | `300` | How long a hub is quiet before the next transmission begins a new QSO |
| `net_minutes` | `30` | How long a QSO lasts to count as a net |

## API

`GET /api/stats?period=week&day=2026-12-09` returns the period (`day`, `week`, `month` or `year`; default `week`) holding `day` (default today; a later day is refused):

- `enabled`, `timezone`, `today`, `period`, `start` and `end` (the whole calendar period), and `by` (`day`, or `month` for a year). With hubs, `qso_quiet_seconds` and `net_minutes` too.
- `current` and `previous`: the same shape as [`/api/totals`](last-heard.md#api) (`from`, `to`, `by`, `periods`, `total`). `current.to` is today while the period is running.
- `talkers`: `{"enabled": false}` with connection history off, else `{"enabled": true, "keep_days", "nodes": {node: [{"remote", "desc", "class", "sessions", "keyups", "talk_seconds"}]}}`.

With the page off (or Last heard off), the reply is `{"enabled": false}`. It is open to someone who isn't logged in unless `public = none` (`limited` keeps it open).
