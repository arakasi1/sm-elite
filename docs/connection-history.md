# Connection history

Connection history records a **session** for every link on the nodes SM-Elite watches: who linked in or out, on which node, when the link came up and when it dropped, how often they keyed up and for how long, their IP address, and a class. It is a [fork feature](fork-features.md#connection-history) and is **off** unless you turn it on, because it stores the IP address of everyone who connects.

## Turning it on

In `smelite.ini`:

```ini
[sessions]
enabled = yes
; How long ended sessions are kept, in days (default 90).
keep_days = 90
```

Restart the service. While it is on, every configured node is polled all the time, so links are recorded with no browser open (as Last heard does). With it off nothing is recorded, the **Connections** button is hidden, and the API says `{"enabled": false}`.

## What a session holds

| Field | Meaning |
| --- | --- |
| On | The watched node the link is on (a hub or repeater with node roles) |
| Who | The node number at the far end, or the callsign of an app user, and its description from the node directory |
| Connected | When the link came up: the time of the poll that first saw it, less the link's own elapsed time. A link still connecting (or retrying a node that doesn't answer) is not a session until it is established |
| Disconnected | The last poll that still listed the link, or **Active** while it is up |
| Key-ups, Talk | Key-ups heard from that link during the session, and their total length. Counted whether or not Last heard is on |
| Class | Club, Partner, Linked, Member or Visitor (below) |
| IP | The address from the node's link list. Operators and admins only |
| ISP | Who owns the address's network, from an offline database ([below](#isp)). Operators and admins only, and only once the site has the database |

A link between two nodes SM-Elite watches shows on both of them, so it is kept once: on the hub end, or, when neither or both ends are hubs, on the node that comes first in `nodes.ini`.

### Class

Each session gets its class when it starts, from the far end and the link's direction (whether this node dialed it, `OUT` in app_rpt's link list, or the far end did, `IN`), in this order. It keeps that class until it ends.

1. **Partner**: the far end is a hub or repeater with an `operator` tag in `nodes.ini`. A node linked into a partner's node is classed by the rules below, like anywhere else.
2. **Club**: the far end is another node SM-Elite watches, whichever end dialed.
3. **Linked**: a hub or repeater (`role = hub` or `role = repeater`) dialed the link out to a node that isn't the site's own or a partner's: an outside node it is visiting, such as a net. A member's node it dialed is Linked too, since the class says what the link is doing. Only outgoing links from a hub or repeater are Linked, so a site without roles has none.
4. **Member**: the far end's node number or callsign is in an allowlist (`allowlist/<node>` in the Asterisk database, as the **Who can connect** dialog edits). With node roles, the allowlists of the nodes with `role = hub` and no `operator` tag are read (with roles but no hubs, every node's but a partner's); with no roles, every configured node's. So a partner's allowlist makes no Members, and a club member is a Member on the partner's nodes too. Matches are exact (a callsign is compared without regard to case). The lists are read at startup and every 5 minutes; a list that can't be read keeps its last contents. With no allowlist there are simply no Members.
5. **Visitor**: everyone else.

With node roles the same classes also show live, as small tags on each hub card's rows and in Last heard (see [Fork features](fork-features.md#link-classes-by-direction)). The allowlists are read only while connection history is on, so with it off nobody is a Member there: someone who dialed in and isn't ours or a partner's reads Visitor.

### Restarts and lost nodes

Sessions are saved as they start and end, and each open session's last sighting is saved every minute. After a restart, a link that has been up since before its last sighting carries on in its session; a link that dropped while SM-Elite was down is closed at its last sighting, and one made again since is a new session. While running, a link is a new session when its link timer starts again from zero. A node whose poll fails leaves its sessions open; after 5 minutes without a reading they are closed at the last poll that saw them, and reopened if the node comes back with the same link still up.

### Days before the dashboard

If your nodes kept app_rpt's activity log (`archivedir`), [import-archive](import-archive.md) turns its links into sessions for the days before each node's first session here. Imported sessions have no IP or ISP, and their Members come from today's allowlists; [What the logs can't tell](import-archive.md#what-the-logs-cant-tell) lists the rest.

## ISP

Each session can show the ISP behind its address: the network owner (AS organization) from DB-IP's free **IP to ASN Lite** database, read from a file on the node with Debian's `python3-maxminddb` (a recommended package, installed with SM-Elite unless recommends are turned off). The ISP is looked up once, when the session starts, and saved with it. No address is ever sent to an outside service.

The ISP appears only while the database file is there: `/var/lib/sm-elite/dbip-asn-lite.mmdb` (`dbip-asn-lite.mmdb` in the data folder), or the path in `[sessions] isp_database`. With no file, or without `python3-maxminddb`, the ISP stays blank and nothing else changes. Sessions saved without it stay blank; a new or replaced file is used from the next session on, with no restart.

Get the file either way:

- **Monthly download.** The package installs `sm-elite-isp-update.timer`, **off**, since it fetches from the internet. Turn it on with `sudo systemctl enable --now sm-elite-isp-update.timer`; it downloads the current month's file (or last month's, early in a month) from `download.db-ip.com` on the 3rd of each month, as the `smelite` account. Run it now with `sudo systemctl start sm-elite-isp-update`; its output is in `journalctl -u sm-elite-isp-update`. A failed or damaged download keeps the copy already there. It saves to `/var/lib/sm-elite/dbip-asn-lite.mmdb`; if you set `isp_database` elsewhere, copy the file there yourself.
- **By hand.** Download `dbip-asn-lite-YYYY-MM.mmdb.gz` from [db-ip.com](https://db-ip.com/db/download/ip-to-asn-lite), then `gunzip` it to `/var/lib/sm-elite/dbip-asn-lite.mmdb` (readable by the `smelite` account).

The data is [IP to ASN data by DB-IP](https://db-ip.com), under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). The history page credits DB-IP under the table whenever it shows the ISP column.

## The page

The **Connections** button at the top of the page opens the history, newest first. Pick a time range (past hour, 3, 12, 24 or 48 hours, 7 or 90 days: every session that was up at some point in it), the node it was on, the class, and active or ended, and search by node number, callsign, description or class. **Download CSV** saves every matching session; the table shows the newest 500.

Anyone logged in can open it. Someone who isn't logged in can too with `public = read`, like Last heard, but not with `public = limited` or `public = none`: the page shows them no **Connections** button, and the history and its CSV answer "login required". Only operators and admins get the IP and ISP columns, in the page and the CSV, and only they can search by address or ISP. An operator limited to certain nodes gets them only for sessions on those nodes: other nodes' sessions come without the fields (blank in the CSV), and a search by address or ISP doesn't match them. Viewers and visitors who are not logged in never receive an address or ISP: the server leaves the fields out.

Since this feature, link addresses are no longer sent over the page's live connection to anyone, on any site: the page never showed them, and that connection is open to visitors on a public site.

## Daily totals

Each new session adds one to its node's [daily totals](last-heard.md#daily-totals), on the day it connected, as `sessions_club`, `sessions_partner`, `sessions_member` or `sessions_visitor`. A session carried on after a restart is not counted again, and the counts are kept when today's totals are recounted at startup. They appear in `GET /api/totals` for nodes that have them.

## API

`GET /api/sessions?hours=24&node=1993&class=visitor&state=active&q=word&limit=500` returns `{"enabled", "keep_days", "private", "total", "items"}`. Every filter is optional: `hours` back from now, `node` (a configured node), `class` (`club`, `partner`, `linked`, `member`, `visitor`), `state` (`active` or `ended`), `q` (words that must each appear in the node, far end, description or class, and the IP or ISP for operators and admins), `limit` (1 to 1000, default 500). `total` counts every match; `items` are the newest, each `{"id", "node", "remote", "desc", "class", "direction", "connected", "disconnected", "active", "seconds", "keyups", "talk_seconds"}` plus `"ip"` and `"isp"` (blank when unknown) when `private` is true (operators and admins; for an operator limited to certain nodes, on those nodes' sessions only). A `private` reply also has `"isp"`: whether the site has the ISP database. `GET /api/sessions.csv` takes the same filters and returns every match, with `ip` and `isp` columns for operators and admins.

## Backup

Sessions are in `sessions.db` in the data folder and travel with the "Last heard, daily totals, connection history and the action log" part of a [settings backup](backup.md). A backup holds IP addresses when the feature is on.
