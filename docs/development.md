# Development

## Try it

```bash
python3 -m smelite
```

Open http://127.0.0.1:8420/ . The shipped config is in demo mode, so the page runs with synthetic nodes and no Asterisk. The first visit asks you to create the admin account.

Requires Python 3.11 or newer and aiohttp (`apt install python3-aiohttp` on Debian).

### The hub demo

A second demo config simulates a linked network, for checking the hub and repeater layout:

```bash
python3 -m smelite --config config/hub-demo/smelite.ini
```

It has eight nodes with made-up names and private numbers:

| Node | Name | What it is |
| --- | --- | --- |
| 1993 | Hub | The hub. Outside nodes, a monitoring node and an app client (Direct client) connect to it |
| 1994 | Event 1 | An event hub on the hub's host (`multinodes`), with one outside node connected |
| 1995 | Event 2 | An event hub that is empty except for a visitor for 30 s every 3 minutes |
| 1997 | Valley Hub | A partner hub (tag VRA) on the hub's host. It joins the hub for 2 minutes of every 3, and an outside station (1985) sits on it and talks once a minute |
| 1990, 1991, 1992 | Ridge Hill, Mesa Peak, Canyon Point | Repeaters linked into the hub |
| 1996 | Valley | A partner repeater (tag VRA), always in Valley Hub |

Traffic follows a one-minute script: RF key-ups on the repeaters that echo across every linked node, outside talkers and the app client on the hub, IDs, a talker in each event hub, a kerchunk of about 1 s, and two repeaters keyed at once. The repeaters have read-only AMI logins in the simulation, so commands sent to them fail with `Error: command was rejected`, as on a real site whose repeater logins are read-only. Their `control = hub` has the hubs dial and drop them instead. Commands to the hub, event hubs and Valley Hub are accepted, and in the hub demo link commands (connect, monitor, disconnect, disconnect all) change the simulated links, so Move, Add, ✕, Disconnect and Undo show on the page; a restart puts the links back. The stock demo's links never change.

Its `nodes.ini` gives every node a `role` and `label` (the event hubs through hostless sections, see [Configuration](configuration.md#node-roles-labels-and-operators)), so the page shows the repeater strip and hub cards: Hub, Event 1, Event 2 (collapsed to one line while it is empty) and Valley Hub, with Ridge Hill, Mesa Peak and Canyon Point in the hub and Valley in Valley Hub. While Valley Hub is joined, each hub lists the other as a row, and Valley's key-ups reach the hub's repeaters. An RF key-up lights that tile's RX and "TX Repeating" and the other tiles' "TX Network"; Canyon Point's ID lights "TX ID". For 40 seconds in every three minutes Canyon Point leaves the hub for a statewide net it dialed (1986), so its tile reads "On 1986 N0SWN" and the net's overs show in Last heard as "1986 (+40 linked)"; Event 1's net (1983) has 12 nodes behind it. Valley Hub's card has **Move**, which can take it onto an outside node. The repeaters' [health dots](fork-features.md#health-dot-on-repeater-tiles) show green on Ridge Hill, amber on Mesa Peak and red on Valley; Canyon Point publishes no machine stats, so it has none.

[Connection history](connection-history.md) is on in this demo (the **Connections** button); the hub's simulated allowlist lists 1981 and N0APP, so they are Members, Valley and Valley Hub are Partners, the repeaters are Club and the rest Visitors.

It keeps its users and history in `data/hub-demo/`, apart from the stock demo's. Run it on another port with `--port` to keep both open.

## Tests

```bash
python3 -m unittest discover -s tests
```

This fork's Actions are turned off, so a pre-commit hook runs the checks instead: the pyflakes checks (`python3 -m flake8 --select=F`), `node --check` on every script in `web/js/`, and the test suite. Turn it on once per clone with `git config core.hooksPath .githooks`. `tests/test_registries.py` checks the lists that are easy to forget: every database is in the settings backup, every script and stylesheet is in `ASSETS`, and every write route has an action-log name.

## Building the package

```bash
sudo apt install debhelper python3-aiohttp python3-maxminddb
./deploy/build-deb.sh              # both suites
./deploy/build-deb.sh bookworm     # Debian 12 only → dist/sm-elite_<ver>-1.deb12_all.deb
./deploy/build-deb.sh trixie       # Debian 13 only → dist/sm-elite_<ver>-1.deb13_all.deb
```

The `.deb` files land in `dist/`. The build runs the test suite first. Bump the upstream version in both `debian/changelog` (`dch -v <version>`) and `smelite/__init__.py`; the script refuses to build when they differ. At build time it rewrites the package version to `<ver>-1.deb12` or `<ver>-1.deb13` so the hardenedpenguin apt repo can put each build in the matching suite (`bookworm` or `trixie`).

## Releasing

Push a tag that matches the changelog upstream version, for example `git tag v0.2.8 && git push origin v0.2.8`. The Release workflow tests and builds on Debian 12 and 13, attaches both suite `.deb` files to a GitHub release, and asks the hardenedpenguin apt repository to publish them. That last step needs the `APT_REPO_DISPATCH_TOKEN` repository secret; without it the release still succeeds and the apt repository picks the packages up on its daily run.

## Layout

- `smelite/` the Python service: AMI, snapshots, stats cache, auth, history, admin, sounds, system info, DVSwitch, schedule, action log, settings backup, themes, connection history (`sessions.py`), the Stats page (`statspage.py`), the activity log import (`archive.py`)
- `web/` the dashboard (plain HTML, CSS, and JavaScript, with no build step)
- `config/` demo config and examples
- `debian/` Debian packaging
- `deploy/` package build script, config generator, Apache snippet, root helper, node status updater
- `docs/` the documentation pages linked from the README
- `data/` SQLite users and login sessions, last heard, daily totals, connection history, the action log, scheduled actions, and the node directory cache for the demo
- `images/` screenshots for the README

Node snapshots, last heard, and the favorites scan arrive on `/ws`. Commands are `POST /api/command` and stay off the socket.
