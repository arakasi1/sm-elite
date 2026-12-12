# Import app_rpt's activity logs

The dashboard only counts what happens while it runs. If your nodes logged their activity before it was installed, `import-archive` brings those days into the [daily totals](last-heard.md#daily-totals) (so the [Stats](stats.md) page covers them too), [connection history](connection-history.md) and [Last heard](last-heard.md).

app_rpt writes the activity log when `archivedir` is set in `rpt.conf` (with `archiveaudio = no` for text only): one file per node per day, `<archivedir>/<node>/YYYYMMDD.txt`, with lines like `20261202093015,RXKEY,MAIN`.

## Running it

The import writes to the dashboard's stores, so stop the service first, and run it as the service's user (`smelite` on a package install):

```bash
sudo systemctl stop sm-elite
cd /usr/share/sm-elite
sudo -u smelite python3 -m smelite import-archive /var/spool/asterisk/monitor --config /etc/sm-elite/smelite.ini --dry-run
sudo -u smelite python3 -m smelite import-archive /var/spool/asterisk/monitor --config /etc/sm-elite/smelite.ini
sudo systemctl start sm-elite
```

- **Dry run first:** `--dry-run` reads everything and prints what it would import, node by node, and writes nothing. It only reads the stores, so it may run while the service is up.
- **The service must be stopped:** an import refuses to run while the service (or another import) holds the stores, and says so. While an import runs, the service waits for it to finish before it starts.
- **Run it as the data folder's owner:** the import refuses to run as anyone else (root included), since files it created would be unreadable to the service.
- **Leave Asterisk running:** with connection history on, the import reads today's allowlists from Asterisk over AMI, as the service does, to tell Members from Visitors ([below](#what-the-logs-cant-tell)).
- **Logs from several machines:** the import reads one folder, with a subfolder per node. Copy each node's folder from its own machine into one folder (for example with `scp -r`), and make sure the service's user can read it.

## What it imports

- **Each node's own receiver:** every `RXKEY,MAIN` to `RXUNKEY,MAIN` is a key-up, counted into that node's key-ups, kerchunks and talk time for the day it started, by the same kerchunk rule as live counting (`[history] kerchunk_seconds`; with node roles, only repeaters' key-ups can be kerchunks). The Stats page shows them as overs and kerchunks.
- **Links, into connection history:** with `[sessions] enabled = yes`, each link becomes a session, from its connect (`LINK` when the far end called in, `LINKTRX`, `LINKMONITOR` or `LINKLOCALMONITOR` when the node dialed out) to its `LINKDISC`. Its key-ups and talk time are the key-ups logged from that far end (`RXKEY,<far end>` to `RXUNKEY`) while it was up. App users keep their callsigns as logged. A link between two of the dashboard's nodes is kept once, on the hub end (or the node first in `nodes.ini`), as live; it's read from that node's logs, so without them it isn't imported. Each session is classed by the live rule (Club, Partner, Linked, Member or Visitor; see [Class](connection-history.md#class)) and counted by class in the daily totals, as live sessions are. With connection history off, no sessions are imported and no allowlists are read.
- **Key-ups, into Last heard:** each node's own key-ups, and its key-ups from links, with their length, as the live dashboard records them, so Last heard shows each transmission with the nodes that heard it. With node roles, a key-up from a link carries that link's class, like live ones. With `[history] enabled = no`, none are imported.
- **Only the days before the dashboard's own records:** for each node and each store, the import fills only days before the first day that store holds for the node, and never today (the service recounts today's totals from Last heard when it starts). The first day is the first day with key-ups, kerchunks or talk time for the totals (an earlier session count doesn't move it: a link that was up for days when the service started counts its session on the day it connected), the day the first session connected for connection history, and the first key-up for Last heard. A node a store has nothing for gets every day before today. Running the import again changes nothing.
- **Only what the service would keep:** sessions and key-ups older than `[sessions] keep_days` and `[history] keep_days` are left out, since the service would remove them as soon as it starts. The report counts them.
- **Only the dashboard's nodes:** logs of nodes the dashboard doesn't watch are left out, and the report lists them.
- **Not imported:** air time, and a hub's transmissions and QSOs (the totals for past days aren't recounted from the imported Last heard). Other events app_rpt logs (DTMF, TELEMETRY and the rest) are skipped, and the report counts them by name. Lines that can't be read are skipped and counted.

A live session's start is the time of the poll that first saw the link, less the link's own timer, so a link that was already up when the dashboard started (a hub's permanent link to a repeater, say) dates that node's first session back to when the link came up. Connection history on that node is then filled only up to that day.

## Renumbered nodes

When a node changed number, `--map OLD=NEW,FROM..TO` counts the old number's logs under the new one for the days given (inclusive, days in `[history] timezone`). Leave either end open: `--map 1980=1990,..2026-12-06` maps every day up to 6 December, `--map 1980=1990,2026-12-07..` every day from 7 December, and `--map 1980=1990` every day. Repeat it for several numbers. Each number is mapped once, so two numbers can swap (`--map 1990=1991,..2026-12-06 --map 1991=1990,..2026-12-06`). Two ranges for the same old number may not overlap.

## Moving a node's history to its new number

`--map` only changes how the logs are read. When a node the dashboard already watched gets a new number, `--rename OLD=NEW` moves the history the dashboard holds for it to the new number, so the renumbered node keeps its past. It runs on its own, with no log folder:

```bash
sudo systemctl stop sm-elite
cd /usr/share/sm-elite
sudo -u smelite python3 -m smelite import-archive --rename 1991=1992 --config /etc/sm-elite/smelite.ini --dry-run
sudo -u smelite python3 -m smelite import-archive --rename 1991=1992 --config /etc/sm-elite/smelite.ini
# change 1991 to 1992 in nodes.ini (and anywhere else below), then:
sudo systemctl start sm-elite
```

- **What moves:** every record kept under the old number, in the node's column and wherever it's the far end. That covers the daily totals (key-ups, kerchunks, talk and air time, QSOs and nets it took part in with each QSO's length, and its sessions by class), Last heard (its own key-ups, and its key-ups heard on other nodes), and connection history (sessions on it, and its links into other nodes). Sessions still open under the old number end at the last poll that saw them, since that number's links are over. The old number's last air-time reading is dropped, as the new number's counters are its own.
- **What stays:** the action log keeps the number each action was taken on. Scheduled jobs, users' node limits, favorites and `nodes.ini` are settings, so change them yourself.
- **When the new number already has records** (the service ran under it before the rename), the rename refuses unless you add `--merge`. With `--merge`, the old number's key-ups and sessions join the new number's, and on days both numbers have daily totals the counts and times are added together; for the longest QSO and the most outside talkers, the higher of the two is kept. A QSO whose length both numbers kept keeps the longer one, so a net stays a net. The report lists the days that merged.
- **Dry run:** `--dry-run` prints the rows it would move from each store, and what the new number already has, and writes nothing. A refused rename exits 1 in a dry run too.
- **Safe to repeat:** once the old number has no records, running it again moves nothing.
- **With an import:** run them one after the other, either way round. After the rename, import the logs with `--map 1991=1992` so the old number's logs count under the new one too.

## How exact it is

- **Whole seconds:** app_rpt logs times to the second, so an imported key-up's length is off by up to a second. A key-up of 1.4 s may be logged as 1 s or 2 s, so the kerchunk count near `kerchunk_seconds` is rougher than the live count.
- **Time zone:** the logs are in the node's local time. The import reads them in `[history] timezone` (the system's zone when blank); give `--timezone America/Denver` when the logs came from a machine in another zone.
- **Restarts:** app_rpt logs `STARTUP` when it starts. A key-up still open at a `STARTUP` has no logged end, so it isn't counted. Neither is one still open where the logs end, an unkey without a key-up, or a second key-up logged before the first one's unkey (the first is kept). The report counts each.

## What the logs can't tell

The import gives each imported link the class the live dashboard would have, as far as the logs allow:

- **Who dialed:** read from which event opened the link: `LINK` is logged when a call comes in to the node, `LINKTRX` and the monitor events when a call the node placed is answered. A link that was already up when the logs begin has no connect logged, so it isn't a session (the report counts its disconnect). Its key-ups are in Last heard, with a class only where who dialed doesn't change it: Club or Partner, or on a node that isn't a hub or repeater.
- **Who was a Member that day:** app_rpt doesn't log the allowlists. The import reads today's, over AMI from the same nodes as the live dashboard (the hubs without an `operator` tag; with no hubs, every node but a partner's), and the report names them. Someone added since then reads Member on the earlier days too, and someone removed since then reads Visitor. A list that can't be read makes no Members, and the report says so.
- **When a link ended at a restart:** app_rpt logs no disconnect when Asterisk stops, so a link still up at a `STARTUP` ends at the `STARTUP`. That runs a little long when the node was off for a while.
- **Short drops:** app_rpt redials a dropped outgoing link without logging it, and logs a second `LINK` when a new call replaces an incoming link, so each of those is one session.
- **Links still up where the logs end** have no end yet, so they aren't imported; the service holds them if they're still up. `LINKFAIL` (a link that never connected) is never a session. The report counts both.
- **Addresses:** the logs hold no IP address, so imported sessions have no IP or ISP.
- **Names:** descriptions come from the node directory as it is today (the saved `astdb.txt` and your private file; the import never fetches it).

## Options

| Option | Meaning |
| --- | --- |
| `<folder>` | app_rpt's `archivedir`, or a copy of it: one subfolder per node (left out with `--rename`) |
| `--config PATH` | the dashboard's `smelite.ini` (as for the service: `SMELITE_CONFIG`, then `config/smelite.ini`, then `/etc/sm-elite/smelite.ini`) |
| `--map OLD=NEW[,FROM..TO]` | count a node number's logs under a new number, for the days given; repeatable |
| `--timezone ZONE` | the zone the logs' times are in (default: `[history] timezone`, else the system's) |
| `--dry-run` | print what would be imported (or renamed) and write nothing |
| `--rename OLD=NEW` | move a renumbered node's history in the stores to its new number; on its own, without a folder or `--map` |
| `--merge` | with `--rename`: add the history to the new number's own records when it has some |

The exit code is 0 when done, 1 when refused (stores in use, wrong user, or a rename onto a number with records and no `--merge`), and 2 for bad options or a missing folder or config.
