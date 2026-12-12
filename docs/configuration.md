# Configuration

`smelite.ini`, with paths relative to the file's own folder:

| Section | Keys |
| --- | --- |
| `[server]` | `listen` (comma-separated), `port`, `public` (`read` lets anyone watch, `limited` lets anyone watch the network but not what's about running the site, and caps someone who isn't logged in at 10 live connections per client address (behind a trusted proxy, the client's own address, not the proxy's; an IPv6 client counts per /64; the next is refused with HTTP 429), `none` requires a login; anything else means `read`; see [Who sees what](users.md#who-sees-what)), `data_dir`, `demo`, `trusted_proxies` |
| `[site]` | `title`, `callsign`, `location`, `welcome`, `site_tag` (a short tag such as a club's initials, shown on your own hubs and repeaters like a partner's `operator` tag; [below](#node-roles-labels-and-operators)), `stylesheet` (the [site stylesheet](themes.md#site-stylesheet-and-fonts); default `custom.css` beside `smelite.ini`, so `/etc/sm-elite/custom.css`) |
| `[nodes]` | `file`: AMI logins in Allmon3 / supermon-ng stanza format (`host`, `port`, `user`, `pass` or `passwd`, `voters`, `multinodes`), plus `role`, `label`, `operator`, `exclusive`, `control`, `key_events` and `rx_meter` ([below](#node-roles-labels-and-operators)) |
| `[favorites]` | `directory` holding Supermon-style `favorites.ini` files |
| `[commands]` | `file` with the command templates for the More commands menu |
| `[database]` | `url`, `file`, `private` (your own node names, see [Private node names](node-names.md)), `refresh_minutes` for the AllStar node directory |
| `[stats]` | `enabled`, `min_gap_seconds` between AllStar per-node stats request starts (default 2.2, floor 2.0, max 60, non-finite falls back to the default; ASL allows 30/minute/IP) |
| `[history]` | `enabled`, `keep_days` for last heard (default 90; older installs have `30` written in), `kerchunk_seconds` (default 1.5, see [Last heard](last-heard.md#kerchunks)), `timezone` for [daily totals](last-heard.md#daily-totals) (blank: the system's), `stats_page` (`auto`, `yes` or `no`; default `auto`, on with node roles) for the [Stats](stats.md) page, `nodestat_seconds` (default 5) for how often each repeater's [air time](last-heard.md#daily-totals) is read from app_rpt, `qso_quiet_seconds` (default 300) for the quiet on a hub that ends a [QSO](last-heard.md#qsos), `net_minutes` (default 30) for how long a QSO lasts to count as a [net](last-heard.md#nets), `action_days` for the [action log](action-log.md) (default 90) |
| `[sessions]` | `enabled` (default `no`) and `keep_days` (default 90) for [connection history](connection-history.md), which stores the IP address of every link; `isp_database` (default `dbip-asn-lite.mmdb` in the data folder) for [each session's ISP](connection-history.md#isp) |
| `[admin]` | `enabled`, `config_dir` (`/etc/asterisk`), `log_file`, `helper` |
| `[sounds]` | `directory`, `voices` (Piper `.onnx` models), `piper`, `sox`, `max_chars` (see [Announce](announce.md)) |
| `[system]` | `services` to show on the System page |
| `[dvswitch]` | `file` with the DVSwitch bridges and talkgroups (default `dvswitch.ini`, see [DVSwitch](dvswitch.md)) |

## Node roles, labels and operators

These `nodes.ini` keys describe a linked network: hubs that other nodes join, and repeaters that join them. They are a [fork feature](fork-features.md#node-roles-labels-and-hub-membership). A site that sets no `role` anywhere sees the page as before, `label` included (it names the node's button in the node bar only).

| Key | Values | Meaning |
| --- | --- | --- |
| `role` | `hub` or `repeater` | `hub`: a node others join, often with no radio of its own. `repeater`: a node with a radio that joins hubs. Any other value is ignored with a warning in the log. |
| `label` | text | The name the page uses for the node, with its number kept beside it |
| `operator` | text, e.g. `VRA` | For a repeater or hub another group owns: shown as a tag after its label. A hub with this tag is a partner hub, which managers can join to a club hub, drop, or Move onto an outside node ([ADR 0004](adr/0004-a-partner-joins-through-its-own-hub.md)) |
| `exclusive` | `yes` (default) or `no` | Repeaters and partner hubs: `yes` means it should sit in at most one hub, so Move replaces its hub link; `no` means it may sit in several, and Move is offered as Add, dropping nothing. Either way, a repeater linked to several hubs is listed in all of them |
| `control` | `direct` (default) or `hub` | Repeaters: how [Move, Remove and Disconnect](fork-features.md#manager-verbs-move-add-remove-disconnect-undo) reach it. `direct` sends the link commands to the repeater's own AMI login; `hub` has the hubs dial and drop it, for repeaters whose login is read-only (such a repeater can only move between hubs, and Disconnect drops only its hub links, leaving any links it made itself) |
| `key_events` | `yes` (default) or `no` | Repeaters: count local RF key-ups from app_rpt's AMI key events, exact however short, on a session of their own ([exact key-ups](fork-features.md#exact-key-ups-from-key-events)). The login needs `read = call` in `manager.conf`. `no` counts them from polls only. Means nothing on other nodes |
| `rx_meter` | `no` (default), `usbradio` or `simpleusb` | Repeaters: show an [RX level meter](fork-features.md#rx-level-meter-on-repeater-tiles) on the tile while RX is keyed, read from the named USB driver's `RxAudioStats`. Through `allstar-ami-gate`, its `[rx_audio_stats]` section must be on. Means nothing on other nodes |

Once any node has a role:

- The page lists nodes in this file's order (each stanza, then the nodes in its `multinodes`), not by node number.
- Card titles, connection rows, Last heard and the node pickers show the label first, then the number: "Ridge Hill · 1990 · N0RDG Ridge Hill 146.640".
- Each repeater's card says which hubs it is in, read from its live links: a repeater is in a hub while it has an established link to a node whose role is `hub`. Membership is never configured. "Not in a hub" shows in red, unless the repeater dialed an outside node itself, such as a net: then it reads "On 1983 N0NET" in the usual colour.
- The main column becomes a [repeater strip and hub cards](fork-features.md#repeater-strip-and-hub-cards): a tile per repeater with RX and TX lamps, then a card per hub with its repeaters and outside connections. A repeater's full card shows only while something about it is unusual; nodes with no role keep their cards.
- While anyone has the page open, SM-Elite polls every hub and repeater, whichever cards are shown, so membership stays current with the last-heard log turned off.
- Repeaters are polled every 0.4 s whatever their `pollinterval`. Their local key-ups come from [key events](fork-features.md#exact-key-ups-from-key-events), and polls fill in while those aren't coming. Nodes are polled in one cycle, so the other nodes go at 0.4 s too.
- With `site_tag` set in `[site]`, every node with a role and no `operator` shows that tag after its label, wherever a partner's operator tag shows ([site tag](fork-features.md#site-tag)). It is only a label: the nodes stay your own (class Club) and don't become partners.
- Last heard reads by origin, with a **Via** column: "Ridge Hill RF" via "Hub" (see [Last heard](last-heard.md)).
- Operators and admins get Move, Add, ✕ (remove) and Disconnect on the tiles (in each tile's menu) and hub cards, with Undo ([manager verbs](fork-features.md#manager-verbs-move-add-remove-disconnect-undo)).

Nodes listed in `multinodes` share their stanza's AMI login and have no section of their own. To give one a role or label, add a section named after its number with no `host`; it keeps using the login of the stanza that lists it, so there is still one AMI connection per host for polling (a host with repeaters opens a second one for [air time](fork-features.md#air-time-from-app_rpt) and a third for [key events](fork-features.md#exact-key-ups-from-key-events)):

```ini
[1993]
host = 127.0.0.1
user = admin
pass = change-me
role = hub
label = Hub
multinodes = 1994,1995

[1994]
role = hub
label = Event 1

[1995]
role = hub
label = Event 2

[1990]
host = 192.0.2.10
user = readonly
pass = change-me
role = repeater
label = Ridge Hill
```

Only `role`, `label`, `operator`, `exclusive`, `control`, `key_events` and `rx_meter` are read from such a section. A hostless section whose number isn't in any `multinodes` is ignored with a warning. Older SM-Elite versions skip these sections, so the file still loads there.

The root helper that saves files works only in fixed folders: `/etc/asterisk`, `/etc/sm-elite`, and `/usr/local/share/asterisk/sounds`. You can point `[admin] config_dir`, `[sounds] directory`, or the config file itself (`--config`, `SMELITE_CONFIG`) somewhere else, and SM-Elite will read from there, but the Admin page then refuses to save those files, restore them from a settings backup, or save and delete announcements. Playing existing sounds still works. See [Admin](admin.md).
