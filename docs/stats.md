# Stats

The **Stats** button at the top of the page opens a day, week, month or year of the [daily totals](last-heard.md#daily-totals), for everyone who can see the dashboard. It is on for sites with [node roles](configuration.md#node-roles-labels-and-operators); a site without roles turns it on with `[history] stats_page = yes`. It needs Last heard on.

## What it shows

- **Day, Week, Month, Year** pick the period; the arrows step to the one before or after. Weeks run Monday to Sunday, and days midnight to midnight in `[history] timezone`.
- **Repeaters** (every node, on a site without roles): key-ups on the node's own receiver with the kerchunks among them stacked at the start of the bar, talk time, and air time (how long the transmitter was on, for any reason), one bar per repeater on one scale. For a week or a month, each repeater also gets its key-ups by day (by month for a year), on a scale shared by all of them. Days still to come are hatched.
- **Hubs**: the transmissions each hub heard directly and their length, the number of different outside nodes heard on the busiest day, transmissions by day, sessions by class, and the busiest outside talkers.
- **Compare with the previous period** puts the period before beside each figure ("was 64 · −17%") and as a tick on each bar. While a period is still running, it is compared with the same stretch of the one before: this week to Thursday with last week to Thursday, 1-10 December with 1-10 November, this year to date with last year to the same date. A finished period is compared with the whole one before. The choice is remembered in the browser.

Everything comes from the daily totals, so a year costs a few hundred stored rows, never a scan of Last heard.

## How exact the counts are

- **Air time** on repeaters is app_rpt's own count of transmitter time (`TxTimeToday`), read every `nodestat_seconds`, so it matches app_rpt to within one read. On other nodes, and on a repeater whose AMI login refuses `NodeStat`, it is measured from polls, as before (see [daily totals](last-heard.md#daily-totals)). It is the same `tx_seconds` count as before: only where it comes from changed, so earlier days keep their polled figures.
- **Key-ups and kerchunks** on a repeater's receiver are counted from polls. A key-up shorter than the time between two polls (0.4 s on repeaters) can fall between them and be missed, so these counts can be a little low, kerchunks most of all. app_rpt's own "key-ups" and "kerchunks" count other things (transmitter key-ups, and overs that reach a courtesy tone), so they aren't shown here; see the [glossary](../GLOSSARY.md).

## Sessions and talkers

Sessions by class and the busiest outside talkers come from [connection history](connection-history.md), so they need `[sessions] enabled = yes`. With it off, each hub says so.

- **Sessions by class** are counted on the day each session connected.
- **Busiest outside talkers** are the visitors and members on each hub, ranked by talk time, from the sessions that connected in the period (a link that came up before the period started isn't in it). Club and partner sessions are the site's own nodes and its partners' hubs and repeaters, so they aren't listed. Up to 10 per hub, each with its sessions in the period (talking or not), key-ups and talk time, under its latest description and class. Without roles, each node gets its own list.
- Connection history keeps sessions for `[sessions] keep_days` (90 by default), so the list for an older period, or a whole year, covers only what is still kept. The page says so.
- **No addresses:** the list shows the node number or callsign and its description, never an IP address or ISP, to anyone, operators and admins included. Use the Connections page for those.

## Settings

| `[history]` key | Default | Meaning |
| --- | --- | --- |
| `stats_page` | `auto` | `auto`: the Stats button shows on sites with node roles. `yes`: show it on any site. `no`: never. |
| `nodestat_seconds` | `5` | How often each repeater's air time is read from app_rpt |

## API

`GET /api/stats?period=week&day=2026-12-09` returns the period (`day`, `week`, `month` or `year`; default `week`) holding `day` (default today; a later day is refused):

- `enabled`, `timezone`, `today`, `period`, `start` and `end` (the whole calendar period), and `by` (`day`, or `month` for a year).
- `current` and `previous`: the same shape as [`/api/totals`](last-heard.md#api) (`from`, `to`, `by`, `periods`, `total`). `current.to` is today while the period is running.
- `talkers`: `{"enabled": false}` with connection history off, else `{"enabled": true, "keep_days", "nodes": {node: [{"remote", "desc", "class", "sessions", "keyups", "talk_seconds"}]}}`.

With the page off (or Last heard off), the reply is `{"enabled": false}`. Like the other read-only APIs it is public unless `public = none`.
