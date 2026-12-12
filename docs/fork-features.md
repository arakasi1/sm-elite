# Fork features

This fork (`arakasi1/sm-elite`) adds the features below to upstream SM-Elite. Each one is general and opt-in where it changes what a site sees (see [ADR 0003](adr/0003-fork-features-are-opt-in-and-general.md)): a site that configures nothing sees the stock page, apart from the general fixes marked as such. Each feature lands as one self-contained commit with its setting, docs and tests.

Each section names the feature, what it does, how to turn it on, and its settings.

<!-- One "## Feature name" section per feature, in the order they landed. Keep every entry when merging. -->

## Side panel order and visibility

The side panel lists Last heard, then Find a node, then Favorites, then Voters (hidden when there are no voters, as before). Find a node and Favorites show only to users who can control a node: operators and admins. Viewers and visitors who are not signed in see Last heard and Voters.

This is a general fix, so it applies to every site (see [ADR 0003](adr/0003-fork-features-are-opt-in-and-general.md), "Exceptions"). There is no setting. Favorites are still read from the `[favorites]` folder as before, and the Display menu only offers the two panels to users who can see them.

## Quiet status block, machine stats in the header pill (general fix)

This is a general fix, so it applies to every site (see [ADR 0003](adr/0003-fork-features-are-opt-in-and-general.md), "Exceptions"). There is no setting.

- The node status updater publishes an empty alert when SkywarnPlus-NG is off or has no alerts, instead of the orange "SkywarnPlus-NG Disabled" or red "No Alerts" lines. Real alerts still publish. The page also ignores those banners from older updaters and supermon-ng's own.
- A node with a real alert shows it as a small badge next to the card's title.
- CPU temperature, uptime, load and disk leave the cards. The health pill at the top of the page shows them for the SM-Elite machine: hover for the figures, click or tap to open them. It turns amber, then red, past set limits (65 °C and 75 °C; load of 1 and 2 per core; disk 80% and 90%). The Display settings for the old CPU, load and disk lines are gone.
- With `public = none` the pill is hidden on the login screen: `/api/health` leaves out the machine's figures until you log in (a general fix, see [ADR 0003](adr/0003-fork-features-are-opt-in-and-general.md), "Exceptions"). Any reply without them hides the pill, so the page needs no setting for it.

See [Node status block](node-status.md) for the limits.

## Hub demo network

A second demo config, `config/hub-demo/smelite.ini`, simulates a linked network for checking the hub and repeater layout without touching a live site: a hub with two event hubs and a partner hub on its host, three repeaters linked into it, a partner repeater in the partner hub, which joins the hub part of the time, outside nodes and an app client, and a one-minute traffic script with RF key-ups that echo across every linked node, IDs and a kerchunk. The repeaters' simulated AMI logins are read-only, so the demo refuses commands sent to them.

- **Turn it on:** `python3 -m smelite --config config/hub-demo/smelite.ini` (add `--port` to run it beside the stock demo). Details in [Development](development.md#the-hub-demo).
- **Settings:** none. The stock demo (`config/smelite.ini`, nodes 1998 and 1999) is unchanged and stays the default.

## Audit log: results, logins, filters and CSV (general fix)

The action log (**System**, then **Action log**, admins only) records a result for every entry: done, refused, or failed. Logins are recorded whether they succeed or fail, with the address and the username as typed, even one that matches no account (it helps when someone can't log in; a password typed into the username box is kept too, cut to 32 characters, and such names are left out of the user filter list). A login lockout (too many failures from one address) is recorded once, as `login locked out` with the address. When a logged-in user's request to change something is turned away (wrong role, a node outside their limit, bad input) or Asterisk or the server fails to carry it out, the log gets a refused or failed entry under the same action name a success would have, with the reason. The page picks a time range, filters by user, action, node, and result, searches every field, and downloads the matching entries as CSV.

**Turn it on:** nothing to set. This is a general fix (see [ADR 0003](adr/0003-fork-features-are-opt-in-and-general.md), "Exceptions"): it upgrades the existing admin-only action log on every site; the rest of the page is unchanged. Other refusals from visitors who are not logged in are not recorded.

**Settings:** `action_days` in `[history]` (default 90) sets how long entries are kept, as before. See [Action log](action-log.md).

## Node roles, labels and hub membership

Marks which of a site's nodes are hubs (nodes others join) and which are repeaters (nodes with a radio that join hubs), names them, and works out live which hubs each repeater is in. This is the base the later network features build on.

- **Turn it on:** give nodes a `role = hub` or `role = repeater` in `nodes.ini`. With no role anywhere, the page is unchanged.
- **What changes:** nodes are listed in the config file's order instead of by number; card titles, connection rows, Last heard and the node pickers lead with each node's label and keep its number ("Ridge Hill · 1990"); a partner's repeater or hub shows its operator tag; each repeater's card says which hubs it is in ("In Hub", "Not in a hub" in red, or "On 1983 N0NET" for a repeater in no hub on an outside node it dialed), read from its established links, never configured. While the page is open, every hub and repeater is polled so membership stays current.
- **Settings** (per node in `nodes.ini`): `role`, `label`, `operator`, `exclusive` (repeaters, default `yes`), `control` (repeaters, default `direct`; read now, used by later network actions). Nodes in `multinodes` take these keys from a section named after their number with no `host`, which keeps the stanza's AMI login. See [Configuration](configuration.md#node-roles-labels-and-operators).

## Last heard by origin, short key-ups kept

Last heard shows one row per transmission, at its origin, instead of one row per node that heard it. A key-up whose audio came over a link from another node the site watches is an echo: it is still stored, one row per node as before, but grouped into its origin's row when Last heard is read ([ADR 0001](adr/0001-last-heard-merges-on-display-only.md)). The API and the live feed send transmissions with the nodes that heard them and, with node roles, the hubs that heard them directly, so a page that shows only the hub still lists a repeater's RF key-ups. With roles, rows read "Ridge Hill RF", with the hub under **Via**. An echo with no record on the node it came from (a node that can't be read) is still shown as its own row, so no rows are lost. Key-ups shorter than half a second are no longer dropped: every key-up is kept, and a key-up on a node's own receiver shorter than the kerchunk threshold is tagged "kerchunk" (with roles, only on repeaters); **Display** has a box to hide them. Repeaters are polled every 0.4 s.

- **Turn it on:** nothing to set (on by default, per [ADR 0003](adr/0003-fork-features-are-opt-in-and-general.md)). A site whose nodes aren't linked to each other sees Last heard as before, apart from short key-ups now being kept and tagged.
- **Settings:** `kerchunk_seconds` in `[history]` (default 1.5). See [Last heard](last-heard.md).

## Repeater strip and hub cards

With node roles set, the main column shows the network instead of one card per node.

- **Repeater strip:** a tile per repeater, in config order: its label and operator tag, its number on the line below, the hubs it is in ("In Hub", "Not in a hub" in red, or "On 1983 N0NET" for a repeater in no hub on an outside node it dialed; a repeater with `exclusive = no` lists every hub it is linked to), an **RX** lamp (someone is keyed on its own input) and a **TX** lamp with the reason: Repeating (its own receiver), Network (audio from the hub), ID (an ID or telemetry) or Playback, and today's figures (see [Repeater tile figures and menu](#repeater-tile-figures-and-menu)). On a phone the strip is two tiles wide.
- **Hub cards:** one per hub, in config order. The header has the label, number, operator tag (a partner hub) and an "On the air:" line naming where the audio comes from (a repeater's RF, an outside node with its callsign, an app user), worked out on the server so echoes across linked nodes don't count as talkers. The hub's repeaters come first, then outside connections in compact rows (number and node description; app users as their callsign with an "app" tag), each with how long it has been connected and when it last talked ("Not since joining" for a link that joined after its last over; see [Via column and "Not since joining"](#via-column-and-not-since-joining)). State and mode show only when unusual ("connecting", "monitor"). A hub with no connections collapses to one line. Clicking a row puts the node in Target, with the hub as the local node.
- **Full repeater cards** are hidden while a repeater sits plainly in its hub. One shows, as before, when the repeater is in no hub, is in several hubs while `exclusive = yes`, has any other link (an outside node, a link still connecting), or can't be read.
- **Turn it on:** give nodes a `role` in `nodes.ini` (see [Node roles](#node-roles-labels-and-hub-membership)). A site with no roles sees the card view unchanged; nodes with no role keep their cards on a site that has roles.
- **Settings:** none of its own. See [Configuration](configuration.md#node-roles-labels-and-operators).

## Daily totals and today's counters

SM-Elite keeps a count for each day in `totals.db`, which is never pruned, so the counts outlive the Last heard entries they come from. Every node gets its own receiver's key-ups, the kerchunks among them, its talk time (how long its receiver was keyed), and its air time (how long its transmitter was keyed for any reason: repeating, network audio, IDs). With node roles, each hub also gets the transmissions it heard directly, their total length, and how many different outside nodes talked on it that day. Today's counts are rebuilt from Last heard at startup, so a restart loses none of them. Air time isn't in Last heard: a repeater's comes from app_rpt and loses nothing either (see [Air time from app_rpt](#air-time-from-app_rpt)), while on other nodes a restart can lose the last minute of it measured from polls. With roles, each repeater tile shows its overs, kerchunks, talk time (**Heard**) and air time (**On air**), one per line (see [Repeater tile figures and menu](#repeater-tile-figures-and-menu)), and each hub card "Today 4 QSOs · 52 overs · 18:40 talk" (see [Overs and QSOs](#overs-and-qsos)). `GET /api/totals` returns the counts summed by day, week, month or year for a later Stats page. Last heard now keeps entries for 90 days by default instead of 30; that change is a general fix and applies to every site (see [ADR 0003](adr/0003-fork-features-are-opt-in-and-general.md), "Exceptions").

- **Turn it on:** nothing to set (on by default, per [ADR 0003](adr/0003-fork-features-are-opt-in-and-general.md)); it needs Last heard on (`[history] enabled = yes`, the default). A site with no roles gets the counts per node through the API and sees no change on the page.
- **Settings** in `[history]`: `timezone` (the zone days run in, such as `America/Denver`; blank, the default, uses the system's), `kerchunk_seconds` (default 1.5), `keep_days` (default now 90; a site set up by an older package has `keep_days = 30` written in its `smelite.ini` and keeps that until changed). The totals are in the "Last heard, daily totals and the action log" part of a [settings backup](backup.md). See [Last heard](last-heard.md#daily-totals).

## Manager verbs: Move, Add, Remove, Disconnect, Undo

With node roles set, operators and admins control the network from the strip and the hub cards, in the terms managers use, instead of app_rpt link codes.

- **Move** (in a repeater tile's menu) puts the repeater into another hub, or onto a node outside the network, replacing its hub link. It connects the new link permanently, waits until it is established, and only then drops the old one, so the repeater is never left off the air ([ADR 0002](adr/0002-moves-run-from-the-hub-until-the-gate-exists.md)). If the new link is refused or doesn't come up within 12 s, the attempt is cancelled and the old link is kept. Links to nodes outside the network are left alone; Disconnect drops those. A repeater with `exclusive = no` gets **Add** instead: the new hub is added and nothing is dropped.
- **Add** (on a hub card) links a node into the hub: a favorite, a directory search result, or one of our repeaters or partner hubs (which is moved there).
- **Partner hubs** (a hub with an `operator` tag, [ADR 0004](adr/0004-a-partner-joins-through-its-own-hub.md)) move like repeaters. **Move** on the partner hub's card joins it to another hub or takes it onto an outside node, replacing its link to the hub it was in; its repeater and outside nodes stay linked. Add on a club hub's card joins it, as does Add on the partner hub's card with a club hub picked, and ✕ on either card drops the join. Move and Add dial and drop through the partner hub's own AMI login; ✕ drops the join through the login of the hub whose card it is on, and Undo dials it again from there. Nothing asks first, since its repeater stays in it.
- **✕** (on a hub connection) drops that one connection. App clients, which have no node number, have no ✕.
- **Disconnect** (in a repeater tile's menu) drops all of the repeater's links. With `control = hub` it drops only the hubs' links to it, since only the hubs can be told to drop; links the repeater made itself (to an outside node) stay.
- When an action would leave a repeater in no hub (removing it from its last hub, Disconnect, Move onto an outside node), the page asks inline first: "Remove Ridge Hill from Hub? Yes / Cancel". Everything else runs on one click.
- **Undo:** after a change, a toast offers Undo for 10 seconds. It reverses that user's last change (a monitor link comes back as a monitor link), reading the links again first. If someone has since moved a repeater the change moved, Undo is refused and logged as refused; if undoing would leave a repeater in no hub, it asks first, like the other verbs. Only the latest change can be undone, once.
- The pickers list the hubs (or, for Add, our repeaters and partner hubs, plus the club hubs on a partner hub's card) first, then favorites, then a node directory search, as number · callsign · description. Links are always permanent; there is no checkbox.
- **Who may act:** operators and admins, on nodes their account may control. A change must be allowed on every one of the site's nodes it touches: the repeater (or partner hub), the hub it joins and the hubs it leaves. Every action is logged with its result (`move`, `add to hub`, `remove from hub`, `disconnect repeater`, `undo`) and the link commands sent.
- **Control mode:** with `control = direct` (the default) the commands go to the repeater's own AMI login, so the repeater dials. With `control = hub` the hub dials the repeater and the old hub drops it, for repeaters whose login is read-only; such a repeater can only be moved between hubs, since no hub can make it dial an outside node. In the hub demo the repeaters use `hub`.
- **Behind an AMI gate:** when a repeater's AMI login passes through a gate that allows only certain link targets (for example `allstar-ami-gate`), the gate decides what Move, Add and Disconnect can reach in `direct` mode. Move or Add to a node the gate doesn't allow is refused before anything is dropped. Disconnect on a repeater with a link the gate won't drop stops partway, and the error names that link. A monitor-mode relink (as Undo can send) is refused if the gate has monitor off. Each refusal shows the gate's reason and lands in the action log.
- The old control bar became the admin-only [Advanced drawer](#advanced-drawer-announce-and-schedule-on-hub-menus).
- **Turn it on:** give nodes a `role` in `nodes.ini`. With no roles the routes don't exist (404) and the page is unchanged.
- **Settings** (per repeater in `nodes.ini`): `control` and `exclusive`; a partner hub takes `operator` and `exclusive`. See [Configuration](configuration.md#node-roles-labels-and-operators).

## Advanced drawer, Announce and Schedule on hub menus

With node roles set, the old control bar (local node, target, Permanent and Disconnect first, Connect / Monitor / Local monitor / Disconnect / Disconnect all / DTMF, More commands) is retired for managers: the [manager verbs](#manager-verbs-move-add-remove-disconnect-undo) are their controls.

- **Operators** no longer see the control bar.
- **Admins** get it folded into a closed **Advanced** drawer under the node buttons. It works as the bar always has, with Who can connect (and DVSwitch, where a bridge is set up) beside it. It stays open or closed across node picks for the browser tab.
- **Announce and Schedule** move to a **More** menu on each hub card, with that hub as the node: Announce plays on the hub (no node picker), and Schedule opens with the hub picked. The menu shows only to users who may control that hub.
- **Refused to non-admins on the server:** Disconnect all, DTMF, Monitor, Local monitor, `commands.ini` commands (**More commands**), and Connect with Disconnect first (which sends a Disconnect all first). They answer 403 and the refusal is in the action log. The scheduler follows the same rule: operators aren't offered a scheduled Disconnect all, Monitor, Local monitor or Command, can't save, Run now, pause or resume one (a resumed job runs as its owner, who may be an admin), and such a job an operator saved before roles were set is skipped when it comes due ("skipped: only admins may schedule disconnect all on a hub network"). Every other control bar route (Connect, Disconnect) still works for operators. The page doesn't offer what the server would refuse: Find a node shows operators no Monitor button, and their schedule list shows only Edit and Remove for such a job.
- **Refused by the node:** when Asterisk or an AMI gate in front of it (such as `allstar-ami-gate`) refuses a Connect, Monitor, Disconnect or DTMF, the result box shows the node's or gate's reason (for example "Error: 1981 is not in connect targets"), and the action log records the command as failed with that reason. This works the same on every site, with or without roles.
- **A hub without the root helper:** saving typed text and uploading sounds go through the [root helper](admin.md#root-access). On a site with roles, the dashboard checks the helper when an admin opens Announce; when `[admin] enabled = no`, or the helper doesn't answer (no sudoers rule), Save and Upload are hidden and the dialog says why. Typed speech and the sounds already in the sounds folder still play, since neither needs the helper.
- **Turn it on:** give nodes a `role` in `nodes.ini`. With no roles the control bar, Announce and Schedule are unchanged, operators may still Disconnect all, send DTMF, monitor and run `commands.ini` commands, and the Announce dialog never checks the helper.
- **Settings:** none of its own; `[admin] enabled` decides whether Announce offers saving and uploading on a site with roles.

## Connection history

Records a session for every link on the watched nodes: who (node number or app user's callsign) and their description, the node it's on, when it connected and dropped, the key-ups and talk time heard from it, the IP address, and a class: **Club** (another of the site's nodes), **Partner** (the far end is a hub or repeater with an `operator` tag), **Member** (in the allowlists of the hubs without an `operator` tag, `allowlist/<hub>`, exact node number or callsign; with no hubs, every node's allowlist but a partner's) or **Visitor**. A partner's allowlist makes no Members, and a club member is a Member on the partner's nodes too ([ADR 0004](adr/0004-a-partner-joins-through-its-own-hub.md)). A **Connections** button at the top of the page opens the history with time ranges from the past hour to 90 days, filters for node, class and active or ended, search, and CSV. Active sessions read "Active". A restart carries on with links still up instead of starting new sessions. Each new session counts once in its node's daily totals as `sessions_club`, `sessions_partner`, `sessions_member` or `sessions_visitor`.

- **Who sees addresses:** operators and admins only, in the page, the API and the CSV, and only they can search by address. Viewers and visitors get no IP field at all.
- **Change on every site (general fix):** the page's live connection no longer carries link IP addresses, whether or not this feature is on (see [ADR 0003](adr/0003-fork-features-are-opt-in-and-general.md), "Exceptions"). The page never showed them, but with `public = read` anyone could read them from it.
- **Turn it on:** `[sessions] enabled = yes` in `smelite.ini`. Off by default, since it stores visitors' IP addresses ([ADR 0003](adr/0003-fork-features-are-opt-in-and-general.md)). With it off nothing is recorded, the button is hidden and `/api/sessions` answers `{"enabled": false}`. The hub demo has it on.
- **Settings** in `[sessions]`: `enabled` (default `no`), `keep_days` (default 90). Sessions are in the "Last heard, daily totals, connection history and the action log" part of a [settings backup](backup.md). See [Connection history](connection-history.md).
- **Operators limited to certain nodes** get addresses (and ISPs) only for sessions on those nodes, and can search by them only there.

## ISP for connection sessions

Adds the ISP (the network owner) to each [connection history](#connection-history) session, looked up once when the session starts in DB-IP's free **IP to ASN Lite** database, an offline file read with `python3-maxminddb`. No address is sent to any outside service. Operators and admins see an ISP column in the history page and CSV, with a credit to DB-IP under the table, and can search by ISP; viewers never receive it.

- **Turn it on:** put the database at `/var/lib/sm-elite/dbip-asn-lite.mmdb`, by hand or with the monthly download: `sudo systemctl enable --now sm-elite-isp-update.timer`. The timer is installed **off**, since it fetches from the internet ([ADR 0003](adr/0003-fork-features-are-opt-in-and-general.md)). With no file the ISP stays blank and the page has no ISP column. Connection history must be on.
- **Settings** in `[sessions]`: `isp_database` (default `dbip-asn-lite.mmdb` in the data folder). See [Connection history: ISP](connection-history.md#isp).
- **Packaging:** the `.deb` recommends `python3-maxminddb` (without it, ISPs stay blank) and ships `sm-elite-isp-update.service` and `.timer` (disabled), which run `/usr/lib/sm-elite/isp_update.py` as `smelite`. A failed download keeps the old file.
- **Credit:** the data is by [DB-IP](https://db-ip.com), CC BY 4.0.

## Daylight theme, site stylesheet, theme fonts and phone layout

Generic branding hooks ([ADR 0003](adr/0003-fork-features-are-opt-in-and-general.md)): a club gets its look from config, not from a branded theme in the code.

- **Daylight theme:** a new built-in light theme, listed in **Theme**. Quiet ink and paper, one cobalt blue meaning "on the air" (local and network transmit, keyed rows, live Last heard rows, the RX and TX lamps), red only for warnings and errors, tabular numerals for timers and counts, and WCAG AA contrast (checked by the tests). The other built-in themes, the old Light included, are unchanged, and the stock theme is still dark. Daylight, and custom themes whose warning red is too dark for black text, get white text on a node's alert badge; the upstream themes keep theirs.
- **Site stylesheet:** if `/etc/sm-elite/custom.css` exists, the page loads it after its own CSS, like Allmon3's `custom.css`. With no file the page is byte-for-byte the same. Fonts it uses go in `/etc/sm-elite/fonts/` and are served from the dashboard's own address; nothing is fetched from the internet.
- **Theme fonts:** a custom theme can name a font family (**Font** in the theme editor). It goes with the theme when exported, imported or made the site default. Only plain family names (letters, digits, spaces, hyphens) are accepted.
- **Phone layout** (sites with node roles): below 640 px the page runs repeater strip (two tiles wide), hub cards, then Last heard; Find a node and Favorites are in their drawer (see [Find & favorites drawer](#find--favorites-drawer)), which fills the screen. Every control in them is at least 44 px tall (a tile's menu button and its Move and Disconnect, Add, More, ✕, the Yes/Cancel questions, Undo, and the drawer's fields and buttons), and Move and Add open their picker as a sheet from the bottom of the screen. A site with no roles keeps today's phone page.
- **Turn it on:** pick Daylight in **Theme** (admins can make it the site default); create `custom.css`; type a font name in a custom theme. The phone layout comes with node roles.
- **Settings:** `stylesheet` in `[site]` (default `custom.css` beside `smelite.ini`). See [Themes](themes.md#site-stylesheet-and-fonts).

## Stats page

A **Stats** button at the top of the page opens a day, week, month or year of the daily totals, for everyone who can see the dashboard: per repeater, overs with kerchunks stacked, talk time, air time and the QSOs it took part in, plus overs by day (or by month for a year); per hub, QSOs with the longest and average, overs, talk time, outside talkers on the busiest day, QSOs by day, sessions by class and the busiest outside talkers (visitors and members, by talk time, from connection history). "Compare with the previous period" sets each figure beside the period before, or the same stretch of it while the period is still running. Built only on the daily totals, so a year never scans Last heard. The talker list never carries an IP address or ISP, for any role. Charts are plain HTML and CSS.

- **Turn it on:** on by default for sites with node roles; a site without roles sets `[history] stats_page = yes`. It needs Last heard on. A site without roles sees no change until it does.
- **Settings** in `[history]`: `stats_page` (`auto`, the default: on with roles; `yes`; `no`). Sessions and talkers need `[sessions] enabled = yes`; with it off the page says so. Talkers cover only the sessions still kept (`[sessions] keep_days`, 90 by default). See [Stats](stats.md).

## Air time from app_rpt

Each repeater's air time (`tx_seconds` in the daily totals: how long its transmitter was keyed, for any reason) comes from app_rpt's own count, `TxTimeToday`, instead of being measured from polls. SM-Elite reads it with `RptStatus` / `NodeStat` every few seconds, which a read-only AMI login allows, and adds the change since the last read, so short transmissions between polls are no longer missed. A count that goes down (Asterisk restarted, or the node's midnight) is added from 0. The last reading is saved with the totals, so a restart of SM-Elite neither loses nor repeats air time, and a reading taken after SM-Elite was down across a reset is added from 0. The Stats page calls the figure **Air time**.

- **Turn it on:** give nodes `role = repeater` in `nodes.ini`. A site with no roles never sends `NodeStat`, and its TX time is measured from polls as before. Hubs and nodes without a role are measured from polls too.
- **Fallback:** a repeater whose login refuses `NodeStat`, or that sends a reply without the count or doesn't answer, goes back to polled air time and is asked again a minute later. A failed `NodeStat` never fails the node's poll, never marks it down and never holds off its AMI connection.
- **AMI sessions:** `NodeStat` goes out on a second manager session per host, beside the one that polls, so a slow or failed read never holds up polling. An Asterisk whose `manager.conf` sets `allowmultiplelogin = no` in `[general]` refuses that second login, and its repeaters stay on polled air time.
- **Not used:** app_rpt's `KeyupsToday` (transmitter key-ups) and `KerchunksToday` (local overs that reach a courtesy tone) count other things than SM-Elite's key-ups and kerchunks, which SM-Elite counts itself (see the [glossary](../GLOSSARY.md) and [exact key-ups](#exact-key-ups-from-key-events)).
- **Settings** in `[history]`: `nodestat_seconds` (default 5). See [Last heard: daily totals](last-heard.md#daily-totals) and [Stats](stats.md#how-exact-the-counts-are).
- **Hub demo:** its nodes answer `NodeStat` with the air time the traffic script gives them.

## Overs and QSOs

The page describes repeater activity the way hams talk about it. **Overs** replace key-ups on the repeater tiles, hub cards and Stats page: an over is a key-up that isn't a kerchunk, so "47 key-ups · 10 kerchunks" now reads "37 overs · 10 kerchunks". A hub's overs are the transmissions it heard directly, less the kerchunks among them. **QSOs** are new: a stretch of traffic on a hub with at least 5 minutes of quiet on either side, holding at least two overs. A transmission that starts 5 minutes or more after the hub's previous one ended begins a new stretch; outside talkers on the hub count as overs, and kerchunks keep a stretch going without being overs. One over and then quiet is a call nobody answered, not a QSO. QSOs are counted per hub in the daily totals, on the day they started, with their total and longest length; each repeater also counts the QSOs it took part in (those holding one of its overs). Today's QSOs are recounted from Last heard at startup with the other counts.

- **Where:** repeater tiles show Overs, Kerchunks, Heard (talk time) and On air (air time), one per line; hub cards "QSOs · overs · talk", with a hover note saying what a QSO is. The Stats page shows overs with kerchunks stacked, talk time, air time and QSOs taken part in per repeater, and per hub QSOs (by day too, with the period comparison), the longest and average QSO, overs and talk time. The busiest talkers list says overs.
- **Turn it on:** give nodes a `role` in `nodes.ini`; QSOs need hubs. A site with no roles and the Stats page off sees no change. A site without roles that turned the Stats page on (`[history] stats_page = yes`) sees overs instead of key-ups there, and no QSOs.
- **Settings** in `[history]`: `qso_quiet_seconds` (default 300), the quiet that ends a QSO. It is independent of the kerchunk filter's `first_keyup_inactivity_time` on the repeaters. See [Last heard: QSOs](last-heard.md#qsos) and [Stats](stats.md).
- **Daily totals:** hubs get `transmission_kerchunks`, `qsos`, `qso_seconds` and `qso_longest_seconds`; repeaters `qsos`. Days counted before this have no hub kerchunks, so their overs on the Stats page are all their transmissions, and they have no QSOs.
- **Hub demo:** sets `qso_quiet_seconds = 15`, since its one-minute traffic script is never quiet for 5 minutes.

## Exact key-ups from key events

A repeater's local RF key-ups come from app_rpt's AMI key events instead of polls, so every key-up counts, however short, kerchunks included. A poll only sees the receiver keyed if it lands while the key-up lasts, and the short key-ups it misses are the kerchunks the counts are meant to show. app_rpt sends `RPT_RXKEYED` with `EventValue` 1, then 0, on every change, even for key-ups its kerchunk filter keeps off the air. SM-Elite keeps one session per AMI host with `Events: call` and turns each 1 → 0 pair into a local key-up, timed by SM-Elite's clock when each event arrives (`LastKeyedTime` only moves for key-ups that pass the filter). They are Last heard's RF rows and feed key-ups, kerchunks, overs, talk time and QSOs just as polled ones did, the startup recount included.

- **Turn it on:** give nodes `role = repeater` in `nodes.ini`; key events are on for them unless `key_events = no`. The login needs `read = call` in `manager.conf`. A site with no roles opens no event sessions and sees no change.
- **No minimum length, one debounce:** a 21 ms pair is a key-up, and a kerchunk. An RX 1 within 100 ms of the same node's 0 continues that key-up. Neither is a setting.
- **Not key-ups:** `RPT_TXKEYED` and `RPT_ETXKEYED` (IDs, telemetry, the repeat itself) never make one.
- **Fallback:** while a repeater's session is down or hasn't connected, polls count its key-ups as before, and the session is tried again every 15 s. One source owns each key-up, so none counts twice: a key-up the poll had open when the session came up stays the poll's until it ends; one the listener had open when the session dropped passes to the poll, which carries it on if it still sees RX and otherwise ends it at the drop. Failure and recovery are logged once each.
- **Login without `read = call`:** Asterisk accepts it but sends no events. When polls see the receiver keyed for a second and the session has sent nothing for that repeater, SM-Elite logs a warning once and counts that repeater from polls until the session reconnects; the key-up that showed it counts once.
- **AMI sessions:** the event session is one more login per host, beside the poll's and air time's. It logs in only after a poll of that host has answered, after a drop too, so the poll always holds the first login. An Asterisk whose `manager.conf` sets `allowmultiplelogin = no` in `[general]` then refuses the event session, and its repeaters stay on polls.
- **Settings:** `key_events = no` on a repeater in `nodes.ini` (in its stanza, or its own section under `multinodes`). See [Configuration](configuration.md#node-roles-labels-and-operators) and [Last heard: polling](last-heard.md#polling).
- **Hub demo:** its repeaters send key events from the traffic script, including a 50 ms tap on Ridge Hill each minute that app_rpt's filter would keep off the air, so Last heard shows a kerchunk only key events see.

## RX level meter on repeater tiles

While a repeater's RX lamp is lit, its tile shows how far the talker rises above the carrier. The bar is the loudest 20 ms frame of the last second, a tick marks the peak (held 1.5 s), the reading is the bar in dB above the carrier (`+12 dB`), and a red **CLIP** shows for 2 s after any clipped sample. The bar starts at the key-up's *carrier floor*, its quietest frame, and runs to 0 dBFS. The driver measures its input before its DSP, so the carrier alone, CTCSS tone and noise, reads well above silence (often 20 to 30 dB above the −60 end of a fixed scale) and holds there through speech, so on a fixed scale voice moved the bar only a few dB. Digital silence (−96) never sets the floor. The bar's start is kept between −60 and −18 dBFS, so a quiet input or a hot carrier still leaves a usable bar, and the reading is measured from that same start. The end of the track above the −3 dBFS peak target is shaded, so the tick in the shade means the peak is too hot, and the bar and reading turn amber past the targets in the ASL USB-interface docs: average −12 dBFS, peak −3 dBFS, no clips. These stay in absolute dBFS. Hover for the figures, the carrier floor included.

The reading isn't a deviation in kHz. That needs the driver's level after its DSP, which only an interactive tune-menu item gives today.

- **Where the figures come from:** the USB driver's tune menu item Y, `radio tune menu-support Y` (chan_usbradio) or `susb tune menu-support Y` (chan_simpleusb). It prints one line, `RxAudioStats: Pk -2.1  Avg Pwr -32  Min -60  Max -12  dBFS  ClipCnt 0`, and changes no setting. The figures cover the last second of ADC input, before the driver's DSP. ClipCnt is the clipped samples in that second, not a running total, and silence reads −96. The command names no node: it reads the driver's *active* USB device, so on a host with several USB nodes the reading follows whichever is active.
- **When it polls:** about five times a second, one request at a time, only while a poll sees the repeater's RX keyed and a page is watching it. The first second of each key-up isn't shown: the driver's window still holds the squelch noise from before the carrier came up, which reads hot with a peak near 0 dBFS. Each reading is shown half a second late, and the ones still waiting when RX drops are dropped too, since the squelch noise is back by the time a poll sees RX off. So the bar runs about half a second behind the voice, and a key-up shorter than 1.5 s shows no meter. It stops when RX drops, or 3 s after polls stop reporting, and the tile clears. It uses an AMI session of its own per host, beside the poll's, so it never slows a poll.
- **Refusals are quiet:** a reply without the stats line means the meter isn't available on that node. That covers [`allstar-ami-gate`](https://github.com/arakasi1/allstar-ami-gate) with `[rx_audio_stats]` off or missing, a node without that driver, and a node with no USB device. It is logged once at INFO, nothing shows on the tile, and the node is asked again 5 minutes later, the next time its RX is keyed. A dropped connection is retried after 30 s without a log line, since the poll already reports a node that is down.
- **Through allstar-ami-gate:** turn on `[rx_audio_stats]` in the gate. It lets any login run exactly those two commands, the read-only one included, and doesn't log them, so confirm the polling from SM-Elite's side.
- **Who sees it:** everyone who can see the strip, including people who aren't logged in with `public = read` or `limited`.
- **Turn it on:** `rx_meter = usbradio` or `rx_meter = simpleusb` on a `role = repeater` node in `nodes.ini` (in its stanza, or its own section under `multinodes`). Off by default (`no`). Nodes without `role = repeater` never poll it, and a site with no roles sees no change. See [Configuration](configuration.md#node-roles-labels-and-operators).
- **Hub demo:** Ridge Hill (a hot talker who clips) and Mesa Peak (a weak one) are metered. Canyon Point is set to `simpleusb` on a demo node that only has usbradio, so it shows the quiet refusal.

## Command templates only for operator accounts (general fix)

`commands.ini` templates (the **More commands** menu and the Schedule Command action) are sent only to operator accounts and admins. `GET /api/commands` answers 401 to everyone else, and the page's bootstrap carries an empty list for someone who isn't logged in and for viewers. Before, with `public = read`, anyone could read every raw template. The control bar shows only for operator accounts and admins, so what they see is unchanged.

This is a general fix, so it applies to every site (see [ADR 0003](adr/0003-fork-features-are-opt-in-and-general.md), "Exceptions"). There is no setting.

## Host vars off the live connection (general fix)

This is a general fix, so it applies to every site (see [ADR 0003](adr/0003-fork-features-are-opt-in-and-general.md), "Exceptions"). There is no setting. A node's live connection no longer carries its host `vars` (`cpu_temp`, `cpu_up`, `cpu_load`, `ALERT`, `WX`, `DISK`). The page never read them, but with `public = read` anyone could. The `status` block is cut to `alert` and `wx`, the only parts the page shows; its temperature, load, disk and uptime stay on the server. The machine stats in the header pill come from the host health check and are unchanged.

## Public = limited

A third `[server] public` value for a dashboard open to the internet. With `public = limited`, someone who isn't logged in sees the live network and its activity (node cards, links, who's keyed, the network strip, Last heard, today's counters and the Stats page), and the server leaves out what is about running the site and its records:

- **Startup data** without each node's operator tag, the root-helper flag, the setup state and the setup-code path. The [site tag](#site-tag) stays: it names the site publishing the page, like its title.
- **The health check** with its "ok" answer and no host facts, so the page shows no health pill. The live connection sends no [repeater health dots](#health-dot-on-repeater-tiles) either.
- **Connection history and favorites** refused with "login required" (the history list and its CSV, the favorites files and the favorites "watch" call). The startup data reports connection history as off and lists no favorites files, so the page shows no **Connections** button, and the live connection sends no favorites activity, on connect or later.

Logged-in viewers, operator accounts and admins get exactly what they get with `read`. See [Who sees what](users.md#who-sees-what).

- **Turn it on:** `public = limited` in `[server]`. Create the admin account first: the page offers no first-run setup to someone who isn't logged in with `limited`.
- **Settings:** `public` (`read`, the default; `limited`; `none`). An unknown value still means `read`, and sites with `read` or `none` see no change.
- **Live connections:** someone who isn't logged in may hold 10 per client address. The address is the one after [trusted-proxy](configuration.md) handling, so behind a tunnel or reverse proxy it is the client's own, not the proxy's. An IPv6 client counts per /64 network, since it can pick any address in its /64; an IPv4 client counts per address. The next connection is refused with HTTP 429 before the websocket opens, and nothing is logged as an error; closing a connection frees its slot. Logged-in users aren't capped, and `read` and `none` have no cap.

## Failed attempts counted per IPv6 /64 (general fix)

The limit of 8 failed attempts in 5 minutes counts an IPv6 client by its /64 network instead of its exact address, since a client given a /64 can pick any address in it. It covers logins, first-run setup with a setup code, changing your own password, and the password re-check before admin tools. An IPv4 client still counts per address, and an IPv4-mapped IPv6 address counts as its IPv4 address. The action log keeps each client's full address. The /64 width is fixed.

This is a general fix, so it applies to every site (see [ADR 0003](adr/0003-fork-features-are-opt-in-and-general.md), "Exceptions"). There is no setting.

## Health dot on repeater tiles

Each repeater's tile, and its full card when one shows, has a small dot for the health of the repeater's own machine: green, amber or red on the header pill's limits (65 °C and 75 °C; load of 1 and 2 per core; disk 80% and 90%), the worst figure deciding. Hover the dot for the figures (CPU temperature, the three load averages with the core count, disk use and uptime), or click or tap it to open them. The header pill still describes the dashboard's own machine.

- **Where the figures come from:** the node's own `cpu_temp`, `cpu_load`, `cpu_up` and `DISK` app_rpt variables, in the node status updater's format (supermon-ng's, or [`allstar-ami-gate`](https://github.com/arakasi1/allstar-ami-gate)'s optional node stats), read from each poll's `RptStatus` reply. A temperature in °F is converted to °C for the limits. Load is per core from the node's `cpu_cores` variable; a node that doesn't publish it counts as one core. A figure that can't be read is left out, and a repeater with no temperature, load or disk figure gets no dot (uptime alone has nothing to colour it by).
- **Who sees it:** the same people as the header pill (`may_see_host`): everyone logged in, and people who aren't logged in only with `public = read`. The server works out each dot and sends only that, on the live connection's `repeater_health` message, to pages allowed to see it. With `public = limited` or `none`, someone who isn't logged in gets no dot, and the figures reach neither their startup data nor their live connection. The variables themselves stay off the live connection for everyone, as before (see [Host vars off the live connection](#host-vars-off-the-live-connection-general-fix)).
- **Turn it on:** give repeaters `role = repeater` in `nodes.ini` and have the nodes publish the variables. Nodes without `role = repeater` never get a dot, and a site with no roles sees no change, even when its nodes publish. There is no setting.
- **Hub demo:** Ridge Hill is green, Mesa Peak amber (its temperature is published in °F), and Valley red (high load on one core, and a nearly full disk). Canyon Point publishes nothing and has no dot. The stock demo has no roles, so it shows none.

See [Node status block](node-status.md) for the limits.

## Links to AllStarLink stats and the bubble chart (general change)

Each AllStar node number on the page has two small links beside it: **stats**, AllStarLink's page for the node with its live connections (`https://stats.allstarlink.org/stats/<node>`), and **map**, AllStarLink's bubble chart of everything linked to it (`https://stats.allstarlink.org/stats/<node>/networkMap`). The link map on a node card draws only direct links, so the bubble chart is how to see the network behind a net.

- **Where:** hub card rows, a node card's connection table, and the From (or Node) column of Last heard.
- **Plain links:** they open in a new tab (`rel="noopener"`) in the visitor's own browser. The dashboard fetches nothing from the internet and the page's content security policy is unchanged.
- **Only real nodes:** an entry that isn't a number, such as an app user's callsign, gets no links.
- **Who sees them:** everyone, including people who aren't logged in with `public = limited`, since the stats are public data. The server sends nothing new.
- **Settings:** none. This is a general change, so it applies to every site (see [ADR 0003](adr/0003-fork-features-are-opt-in-and-general.md), "Exceptions").

## Import app_rpt's activity logs

A command, `python3 -m smelite import-archive <folder>`, reads app_rpt's activity logs (`archivedir`: `<folder>/<node>/YYYYMMDD.txt`) into the daily totals, connection history and Last heard, so the days before the dashboard was installed show on the Stats, Connections and Last heard pages. Each node's own key-ups (`RXKEY,MAIN` to `RXUNKEY,MAIN`) become its key-ups, kerchunks (by the live kerchunk rule) and talk time for the day they started. It fills only the days before the first day each store holds for each node, never today, so running it again changes nothing. `--map OLD=NEW,FROM..TO` counts a renumbered node's old logs under its new number for the days given, and `--dry-run` prints what would be imported and writes nothing. Lines it can't read, and events it doesn't import, are skipped and counted in its report.

- **Turn it on:** nothing to set: it does nothing until you run it. Stop the service first and run it as the service's user. It refuses to run while the service or another import holds the stores, which the service now holds (shared) while it runs; a service started during an import waits for it to finish.
- **Connection history:** with `[sessions] enabled = yes`, each link (`LINK` in, `LINKTRX` or a monitor link out, to `LINKDISC`, or to a `STARTUP`, since app_rpt logs no disconnect when Asterisk stops) becomes a session with its key-ups and talk time, kept once on the hub end and classed by the live rule, with its count by class in the daily totals. Members come from today's allowlists, read over AMI from the same nodes as live, since the logs don't say who was on them that day. Sessions have no IP or ISP.
- **Last heard:** every node's own key-ups and its key-ups from links, with their length; with node roles, a link's key-ups carry its class.
- **Not imported:** air time, and hubs' transmissions and QSOs (so nets too).
- **Renaming a node's history:** `import-archive --rename OLD=NEW` moves everything the dashboard holds under a renumbered node's old number (daily totals with QSOs and sessions by class, Last heard and connection history, as the node and as the far end) to its new number. It refuses when the new number already has records unless given `--merge`, which adds them together and reports the days that merged; `--dry-run` prints the rows it would move. The action log and settings (scheduled jobs, users' node limits, favorites) are left alone.
- **Settings:** none. It reads `[history] timezone`, `kerchunk_seconds` and `keep_days`, and `[sessions] enabled` and `keep_days`, like the service. See [Import app_rpt's activity logs](import-archive.md), which also lists what the logs can't tell.

## Via column and "Not since joining"

Two wording fixes on sites with node roles.

- **Via:** Last heard's **Hub** column is now **Via**. It reads correctly for a hub, an event hub or a repeater's direct link. The cells are just the names, with no "in" or "via": "Hub", "Event 1", or a repeater's direct link and its hub ("Valley · Valley Hub").
- **Not since joining:** app_rpt starts a link's timers when the link joins, so a hub card row read "Never" in **Last talked** for a link that joined minutes ago, even when that node had talked on the hub earlier. Such a row now reads "Not since joining", and hovering it shows when the node last talked there. "Never" is kept for a node with no over on that hub in Last heard. The live connection's `network_view` message carries `last_over`: for each hub, its links with no over since they joined, with when that node's last over on the hub ended. It is read from Last heard once per link and kept current as overs are stored. With Last heard turned off, the server can't tell the two apart, so `last_over` is left out and rows read "Never" as before.
- **Who sees it:** everyone who sees the hub cards, including people who aren't logged in with `public = limited`. It comes from Last heard, which `limited` keeps open.
- **Turn it on:** give nodes a `role` in `nodes.ini`. The Via column and the hub cards show only with roles, so a site with no roles sees no change. There is no setting.

## Link classes by direction

Every link on a site with node roles gets a class from its far end and its direction, as app_rpt reports it in each node's link list (`OUT` when this node dialed, `IN` when the far end did): **Partner** (the far end has an `operator` tag), **Club** (one of the site's own nodes, whichever end dialed), **Linked** (a hub or repeater dialed it out to an outside node, such as a net), **Member** (it dialed in and is on a club hub's allowlist; only with connection history on) or **Visitor** (everyone else). A link keeps the class it had when it opened.

- **Hub rows and Last heard:** each row on a hub card carries its class as a small tag, Linked in the accent colour so a net being visited stands out. In Last heard an outside talker's row carries the class its link had when it keyed up, and keeps it after the link drops. Someone who isn't logged in sees the tags too under `public = limited`: membership isn't a login, and a Partner tag names no group.
- **Connection history:** sessions are classed by the same rule, and Linked joins the class filter, the CSV and the daily totals (`sessions_linked`). On the Stats page Linked gets its own row in sessions by class, and a Linked node counts among the busiest outside talkers.
- **Turn it on:** give nodes a `role` in `nodes.ini`. Member tags need the hubs' allowlists, which the dashboard reads only with connection history on, as before; with it off, someone who dialed in and isn't ours or a partner's reads Visitor. A site with no roles sees no change: no tags and no Linked class. This reaches every site with roles (see [ADR 0003](adr/0003-fork-features-are-opt-in-and-general.md), "Exceptions"). There is no setting.
- **Hub demo:** Event 1 has dialed out to an outside net (1983), and Canyon Point to a statewide net (1986) part of the time, so they show Linked; the hub's outside node on its allowlist is a Member, and its listening post a Visitor. The stock demo has no roles, so it shows no tags.

See [Connection history](connection-history.md#class) for the rule in full.

## Site tag

A partner's nodes carry its `operator` tag ("VRA"), while the site's own carried none, so the page read as if only the partner had a name. `site_tag` in `[site]` gives the site's own hubs and repeaters a tag of their own, such as a club's initials.

- **Where it shows:** every node with a `role` and no `operator` carries the tag after its label, wherever a partner's operator tag shows: repeater tiles, hub cards, hub rows, node cards, connection rows, the Move and Add picker's list of your own nodes, and Last heard's RF rows. A hub row shows it beside the link's class tag (Club).
- **Display only:** it changes no class, partner rule or permission. A node with the site tag is still Club, is never a partner, and the manager verbs treat it as before.
- **Who sees it:** everyone who sees the page, including people who aren't logged in under `public = limited`, which still leaves out partners' operator tags.
- **Turn it on:** `site_tag = <text>` in `[site]`, on a site with node roles. Without it, or on a site with no roles, nothing changes.
- **Hub demo:** the demo's own nodes carry the made-up tag `HDC`, the partner's `VRA`.

## Linked nets in Last heard and on repeater tiles

Two wording changes for Linked nodes (see [Link classes by direction](#link-classes-by-direction)) on sites with node roles.

- **Last heard:** a Linked node is many stations behind one link, so its row reads "1983 (+12 linked)": the node and how many nodes sat behind it when the over started. The API and the live feed send the count as `linked` on Linked rows, and the live connection's snapshots send it on each Linked link, counted afresh every poll. app_rpt reports only the whole tree a node reaches (the card's "N linked"), so the count is that less every node the hub or repeater reaches another way: its other links, and the links of our own nodes beyond them. Two outside links that each have nodes behind them can't be told apart, so each counts both. Rows stored before this carry no count and read as before.
- **Repeater tiles:** a repeater in no hub that dialed an outside node itself, such as a net, reads "On 1983 N0NET" (the node and its callsign) in the tile's usual colour instead of a red "Not in a hub". With neither a hub nor a Linked node, "Not in a hub" stays red. Its card, when shown, says the same.
- **Via cells:** the Via column's cells drop "in" and "via", so they read "Hub", "Event 1" or "Valley · Valley Hub".
- **Who sees it:** everyone who sees Last heard and the tiles, including people who aren't logged in with `public = limited`: the count is live activity, like the card's own "N linked".
- **Turn it on:** give nodes a `role` in `nodes.ini`. A site with no roles has no Linked class, so it sees no change. There is no setting.
- **Hub demo:** Event 1's net (1983) has 12 nodes behind it. For 40 seconds in every three minutes, Canyon Point leaves the hub for a statewide net it dialed (1986, with 40 behind it), so its tile reads "On 1986 N0SWN" and the net's overs show "1986 (+40 linked)".

## Repeater tile figures and menu

During a long net a repeater transmits for hours, but its tile's "talk" counted only its own receiver, so a repeater carrying the net looked idle. The tile's one-line summary also wrapped mid-item, a long name wrapped away from its number, and Move and Disconnect were always on show.

- **Figures:** each repeater tile shows today's figures in a small grid, one per line: **Overs**, **Kerchunks**, **Heard** (how long its own receiver was keyed by RF, the talk time) and **On air** (how long its transmitter was keyed for any reason: repeating, network audio, IDs). On air is the repeater's air time, the Stats page's **Air time**: app_rpt's own `TxTimeToday` (see [Air time from app_rpt](#air-time-from-app_rpt)), saved and sent about once a minute, so it can trail Heard for up to a minute. Hover a label for what it counts.
- **Name and number:** the label and its tag sit on one line and the node number on the next, and every tile in the strip is as tall as the tallest, so the strip reads evenly.
- **Menu:** Move (Add for a repeater with `exclusive = no`) and Disconnect move into a **⋯** menu in the tile's header, for the same people as before: operators who may control the repeater, and admins. A click outside the menu or Escape closes it. A question such as "Disconnect Ridge Hill? It will be in no hub." still shows on the tile.
- **Startup data:** the page's startup data (`GET /api/bootstrap`) now carries `today`, the same counters as the live connection's `today` message, so the tiles show their figures at once. With `public = none` it is left out until you log in. Under `public = limited` it goes to everyone, like the live connection's: the figures are the network's activity.
- **Turn it on:** give nodes a `role` in `nodes.ini`. These changes reach every site with node roles, with no setting (see [ADR 0003](adr/0003-fork-features-are-opt-in-and-general.md), "Exceptions"). A site with no roles has no tiles and sees no change, and its startup data carries no `today`.
- **Hub demo:** each repeater's tile shows the four figures, and On air grows as the demo's repeaters transmit.

## Closing popups (general fix)

Popups used to close only through a button at the bottom, which on a long one (Stats, Connections, Admin) meant scrolling down to find it, and a click outside did nothing. Every popup now closes the same way.

- **✕, Escape, or a click outside:** every popup (Log in, Settings' Theme, Display and Alerts, Password, Users, System, Admin, Announce, Schedule, Who can connect, DVSwitch, Stats, Connections, the Move and Add picker, and command results) has a ✕ in its top right corner, which stays in view as a long popup scrolls. The Close, Done and Cancel buttons that only closed the popup are gone; buttons that do something else stay (Show everything, Test, Refresh, Cancel edit, and Watch first on the first-run screen). Escape also closes an open dropdown menu (Settings, your account menu, a hub card's More, the health pill and tile dots), which already closed on a click outside.
- **Unsaved input:** a popup where you have typed something that isn't saved (a login, a new user, an announcement's text, a theme's name, a schedule entry, an edited config file in Admin) ignores a click outside, so a stray click doesn't lose it. ✕ and Escape still close it, and Admin still asks before throwing away an edited file, now for Escape too (a second Escape straight after closes it without asking: browsers don't let a page refuse that one). Search boxes and choices don't count, and Alerts keeps its click outside because it saves as it closes.
- **Keyboard:** the ✕ is a button you can reach with Tab (Shift+Tab from a popup's first field). A popup still opens with its first field focused, and when it closes, focus goes back to what opened it: the button, or for a menu item, the menu's button.
- **Turn it on:** nothing to set. This is a general fix (see [ADR 0003](adr/0003-fork-features-are-opt-in-and-general.md), "Exceptions"), so it reaches every site, with or without node roles.

## Nets

A net on a hub never has 5 minutes of quiet, so it counted as one QSO lasting hours ("3 QSOs · 417 overs · 3:18:16 talk"). A QSO lasting `net_minutes` or more (30 by default) now counts as a **net**, apart from the QSOs.

- **Where:** hub cards read "Today 2 QSOs · 1 net · 417 overs · 3:18:16 talk", the net part showing once there is a net, with a hover note saying what a net is. The Stats page gives each hub its nets beside the QSOs, nets by day under QSOs by day, and each repeater the nets it took part in under its QSOs. The repeater tiles show no QSOs, so they show no nets. The QSO count, the longest and the average QSO leave nets out, so the figures agree everywhere.
- **How:** the daily totals keep each QSO's length (`qso_lengths` in `totals.db`), for the hub and each repeater that took part. Nets are told from QSOs when the counts are read, so a new `net_minutes` applies to past days too. Days counted before this kept no lengths, so their QSOs stay QSOs; [import-archive](import-archive.md) doesn't import QSOs, so imported days have no nets either. `import-archive --rename` moves the lengths with the rest.
- **Data:** the daily totals, `/api/totals`, the Stats page and today's counters (`today` in the startup data and on the live connection) give hubs `nets` and `net_seconds`, and repeaters `nets`; `today` and the Stats page also send `net_minutes`. Someone who isn't logged in gets them too under `public = limited`, like the QSOs.
- **Turn it on:** give nodes a `role` in `nodes.ini`; nets, like QSOs, need hubs. A site with no roles has no QSOs, so it sees no change, with or without the Stats page. This reaches every site with hubs (see [ADR 0003](adr/0003-fork-features-are-opt-in-and-general.md), "Exceptions").
- **Settings** in `[history]`: `net_minutes` (default 30; fractions allowed). A value that isn't a positive number logs a warning and keeps the default. See [Last heard: Nets](last-heard.md#nets).
- **Hub demo:** sets `net_minutes = 0.65` (39 s), since its QSOs last 34 to 44 s, so the longest of them show as nets.

## Find & favorites drawer

During a net Last heard is the panel people watch, but Find a node and Favorites, which are wider and longer, took most of the right column under it.

- **Last heard gets the column:** on a site with node roles, Last heard (with Voters below it, when there are any) has the right column to itself, as tall as the page beside it. How many rows it lists is **Display**'s Last heard rows, which defaults to filling the column (see [Last heard fills its column](#last-heard-fills-its-column)).
- **The drawer:** Find a node and Favorites move into a drawer that slides in from the right, opened by the **Find & favorites** button in the header. It works like every other popup (see [Closing popups](#closing-popups-general-fix)): ✕, Escape or a click outside closes it, and focus goes back to the button. While it's open the page behind waits, as it does for any popup; commands sent from it report in their usual popup on top. Closing it with ✕ or a click outside loses nothing: a search or a half-typed favorite is still there when it opens again, so a click outside closes it even with something typed. Escape in a search with text clears the search, as it does outside the drawer, and the next Escape closes the drawer. On a phone it fills the screen.
- **Busy dot:** the button carries a red dot while a favorite in the open favorites file is busy, by the same rule that colours its badge in the list (transmitting more than 5% of the time), so activity isn't missed while the drawer is shut.
- **Who sees it:** the same people who saw the two panels: operators and admins. Viewers and people who aren't logged in get no button and no dot, under any `public` setting, and the page receives nothing it didn't before. **Display** still hides either panel; hiding both hides the button, and hiding Favorites hides the dot.
- **Turn it on:** give nodes a `role` in `nodes.ini`; there is no setting. A site with no roles keeps today's right column.
- **Hub demo:** log in as an operator or admin and the header shows **Find & favorites**; the demo's favorites include busy ones, so the dot is on.

## Accessibility pass (general fix)

An audit against WCAG 2.2 AA found controls the keyboard couldn't reach, a screen reader reading timers nonstop, a few colours below contrast, and a stock page wider than a phone. These fixes reach every site.

- **Keyboard:** for an operator, a node you can click into Target (a node card's link rows, hub card rows, Last heard, Find a node and Favorites) is a button, so Tab reaches it and Enter puts it in Target. Double-click to connect or disconnect stays mouse-only; from the keyboard, use the control bar's Connect and Disconnect once the node is in Target. Favorites' column headers are buttons too, and the sorted one tells a screen reader its order. Someone who can't control a node sees plain text as before.
- **Screen readers:** the node cards are no longer a live region, so their timers aren't read out every second; results and alerts still come through the toasts. On a site with node roles, the repeater tiles sit under a "Repeaters" heading only a screen reader hears.
- **Focus:** every control the keyboard reaches shows a ring in the theme's accent colour.
- **Size and contrast:** tags (Club, Partner, kerchunk, app, site tags) and the stats and map links are at least 11 px, and each link is a 24 px target. On a touch screen the node buttons and the status pill are taller. A transmitting row's amber tint is lighter, so its text reads at 5:1, and the key's Favorite activity label is mixed toward the text colour. Upstream's built-in themes are unchanged: the Light theme's status colours are still faint on white, so a light-page site should use Daylight.
- **Phone width:** under 980 px a full node card's table (stock sites' seven columns) scrolls inside the card instead of widening the whole page. Sites with node roles already did this.
- **Turn it on:** nothing to set. This is a general fix (see [ADR 0003](adr/0003-fork-features-are-opt-in-and-general.md), "Exceptions"), so it reaches every site, with or without node roles.

## Last heard fills its column

With node roles, Last heard has the right column to itself, as tall as the hub cards beside it, but it still listed 5 rows by default, leaving most of the column empty.

- **What changes:** **Display**'s Last heard rows has a new choice, **Fit the column**, the default on a site with node roles. It lists as many whole rows as fit (up to 50), and fits again as hub cards gain or lose rows or the window is resized. The column takes its height from the hub cards, so a long Last heard no longer makes the page taller. On a phone, where Last heard sits below the hub cards, Fit shows 10 rows. A browser that already chose 10, 25 or 50 keeps its choice. One that has 5 gets Fit, since older pages saved 5 whenever any Display setting changed, so an earlier 5 can't be told from the old default; choose 5 again to keep it.
- **Turn it on:** give nodes a `role` in `nodes.ini`. This reaches every site with node roles, with no setting (see [ADR 0003](adr/0003-fork-features-are-opt-in-and-general.md), "Exceptions"). A site with no roles keeps 5 rows and isn't offered Fit.
- **Hub demo:** Last heard runs down to the bottom of the last hub card.
