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
| Class | Club, Partner, Member or Guest (below) |
| IP | The address from the node's link list. Operators and admins only |

A link between two nodes SM-Elite watches shows on both of them, so it is kept once: on the hub end, or, when neither or both ends are hubs, on the node that comes first in `nodes.ini`.

### Class

Each session gets its class when it starts, in this order:

1. **Partner**: the far end is a repeater with an `operator` tag in `nodes.ini`. A node linked into a partner repeater is classed by the rules below, like anywhere else.
2. **Club**: the far end is another node SM-Elite watches.
3. **Member**: the far end's node number or callsign is in an allowlist (`allowlist/<node>` in the Asterisk database, as the **Who can connect** dialog edits). With node roles, the allowlists of the nodes with `role = hub` are read; with no roles, every configured node's. Matches are exact (a callsign is compared without regard to case). The lists are read at startup and every 5 minutes; a list that can't be read keeps its last contents. With no allowlist there are simply no Members.
4. **Guest**: everyone else.

### Restarts and lost nodes

Sessions are saved as they start and end, and each open session's last sighting is saved every minute. After a restart, a link that has been up since before its last sighting carries on in its session; a link that dropped while SM-Elite was down is closed at its last sighting, and one made again since is a new session. While running, a link is a new session when its link timer starts again from zero. A node whose poll fails leaves its sessions open; after 5 minutes without a reading they are closed at the last poll that saw them, and reopened if the node comes back with the same link still up.

## The page

The **Connections** button at the top of the page opens the history, newest first. Pick a time range (past hour, 3, 12, 24 or 48 hours, 7 or 90 days: every session that was up at some point in it), the node it was on, the class, and active or ended, and search by node number, callsign, description or class. **Download CSV** saves every matching session; the table shows the newest 500.

Anyone who can see the dashboard can open it, like Last heard (with `public = none`, only logged-in users). Only operators and admins get the IP column, in the page and the CSV, and only they can search by address. Viewers and visitors who are not logged in never receive an address: the server leaves the field out.

Since this feature, link addresses are no longer sent over the page's live connection to anyone, on any site: the page never showed them, and that connection is open to visitors on a public site.

## Daily totals

Each new session adds one to its node's [daily totals](last-heard.md#daily-totals), on the day it connected, as `sessions_club`, `sessions_partner`, `sessions_member` or `sessions_guest`. A session carried on after a restart is not counted again, and the counts are kept when today's totals are recounted at startup. They appear in `GET /api/totals` for nodes that have them.

## API

`GET /api/sessions?hours=24&node=1993&class=guest&state=active&q=word&limit=500` returns `{"enabled", "keep_days", "private", "total", "items"}`. Every filter is optional: `hours` back from now, `node` (a configured node), `class` (`club`, `partner`, `member`, `guest`), `state` (`active` or `ended`), `q` (words that must each appear in the node, far end, description or class, and the IP for operators and admins), `limit` (1 to 1000, default 500). `total` counts every match; `items` are the newest, each `{"id", "node", "remote", "desc", "class", "direction", "connected", "disconnected", "active", "seconds", "keyups", "talk_seconds"}` plus `"ip"` when `private` is true (operators and admins). `GET /api/sessions.csv` takes the same filters and returns every match.

## Backup

Sessions are in `sessions.db` in the data folder and travel with the "Last heard, daily totals, connection history and the action log" part of a [settings backup](backup.md). A backup holds IP addresses when the feature is on.
