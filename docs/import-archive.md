# Import app_rpt's activity logs

The dashboard only counts what happens while it runs. If your nodes logged their activity before it was installed, `import-archive` brings those days into the [daily totals](last-heard.md#daily-totals), so the [Stats](stats.md) page covers them too.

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
- **Logs from several machines:** the import reads one folder, with a subfolder per node. Copy each node's folder from its own machine into one folder (for example with `scp -r`), and make sure the service's user can read it.

## What it imports

- **Each node's own receiver:** every `RXKEY,MAIN` to `RXUNKEY,MAIN` is a key-up, counted into that node's key-ups, kerchunks and talk time for the day it started, by the same kerchunk rule as live counting (`[history] kerchunk_seconds`; with node roles, only repeaters' key-ups can be kerchunks). The Stats page shows them as overs and kerchunks.
- **Only the days before the dashboard's own records:** for each node, the import fills only days before the first day the daily totals hold key-ups, kerchunks or talk time for that node (an earlier session count doesn't move it: a link that was up for days when the service started counts its session on the day it connected), and never today (the service recounts today from Last heard when it starts). A node the dashboard has no totals for gets every day before today. Running the import again changes nothing.
- **Only the dashboard's nodes:** logs of nodes the dashboard doesn't watch are left out, and the report lists them.
- **Not imported:** air time, links and link key-ups, and a hub's transmissions and QSOs. Other events app_rpt logs (DTMF, TELEMETRY and the rest) are skipped, and the report counts them by name. Lines that can't be read are skipped and counted.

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

- **What moves:** every record kept under the old number, in the node's column and wherever it's the far end. That covers the daily totals (key-ups, kerchunks, talk and air time, QSOs it took part in, and its sessions by class), Last heard (its own key-ups, and its key-ups heard on other nodes), and connection history (sessions on it, and its links into other nodes). Sessions still open under the old number end at the last poll that saw them, since that number's links are over. The old number's last air-time reading is dropped, as the new number's counters are its own.
- **What stays:** the action log keeps the number each action was taken on. Scheduled jobs, users' node limits, favorites and `nodes.ini` are settings, so change them yourself.
- **When the new number already has records** (the service ran under it before the rename), the rename refuses unless you add `--merge`. With `--merge`, the old number's key-ups and sessions join the new number's, and on days both numbers have daily totals the counts and times are added together; for the longest QSO and the most outside talkers, the higher of the two is kept. The report lists the days that merged.
- **Dry run:** `--dry-run` prints the rows it would move from each store, and what the new number already has, and writes nothing. A refused rename exits 1 in a dry run too.
- **Safe to repeat:** once the old number has no records, running it again moves nothing.
- **With an import:** run them one after the other, either way round. After the rename, import the logs with `--map 1991=1992` so the old number's logs count under the new one too.

## How exact it is

- **Whole seconds:** app_rpt logs times to the second, so an imported key-up's length is off by up to a second. A key-up of 1.4 s may be logged as 1 s or 2 s, so the kerchunk count near `kerchunk_seconds` is rougher than the live count.
- **Time zone:** the logs are in the node's local time. The import reads them in `[history] timezone` (the system's zone when blank); give `--timezone America/Denver` when the logs came from a machine in another zone.
- **Restarts:** app_rpt logs `STARTUP` when it starts. A key-up still open at a `STARTUP` has no logged end, so it isn't counted. Neither is one still open where the logs end, an unkey without a key-up, or a second key-up logged before the first one's unkey (the first is kept). The report counts each.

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
