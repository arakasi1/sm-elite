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

See [Node status block](node-status.md) for the limits.

## Hub demo network

A second demo config, `config/hub-demo/smelite.ini`, simulates a linked network for checking the hub and repeater layout without touching a live site: a hub with two event hubs on its host, three repeaters linked into it, a partner repeater that links in part of the time, outside nodes and an app client, and a one-minute traffic script with RF key-ups that echo across every linked node, IDs and a kerchunk. The repeaters' simulated AMI logins are read-only, so the demo refuses commands sent to them.

- **Turn it on:** `python3 -m smelite --config config/hub-demo/smelite.ini` (add `--port` to run it beside the stock demo). Details in [Development](development.md#the-hub-demo).
- **Settings:** none. The stock demo (`config/smelite.ini`, nodes 1998 and 1999) is unchanged and stays the default.

## Audit log: results, logins, filters and CSV (general fix)

The action log (**System**, then **Action log**, admins only) records a result for every entry: done, refused, or failed. Logins are recorded whether they succeed or fail, with the address and the username (a name that matches no account is left out, since it is often a password typed into the wrong box). When a logged-in user's request to change something is turned away (wrong role, a node outside their limit, bad input) or Asterisk or the server fails to carry it out, the log gets a refused or failed entry under the same action name a success would have, with the reason. The page picks a time range, filters by user, action, node, and result, searches every field, and downloads the matching entries as CSV.

**Turn it on:** nothing to set. This is a general fix (see [ADR 0003](adr/0003-fork-features-are-opt-in-and-general.md), "Exceptions"): it upgrades the existing admin-only action log on every site; the rest of the page is unchanged. Refusals from visitors who are not logged in are not recorded.

**Settings:** `action_days` in `[history]` (default 90) sets how long entries are kept, as before. See [Action log](action-log.md).

## Node roles, labels and hub membership

Marks which of a site's nodes are hubs (nodes others join) and which are repeaters (nodes with a radio that join hubs), names them, and works out live which hubs each repeater is in. This is the base the later network features build on.

- **Turn it on:** give nodes a `role = hub` or `role = repeater` in `nodes.ini`. With no role anywhere, the page is unchanged.
- **What changes:** nodes are listed in the config file's order instead of by number; card titles, connection rows, Last heard and the node pickers lead with each node's label and keep its number ("Ridge Hill · 1990"); a partner repeater shows its operator tag; each repeater's card says which hubs it is in ("In Hub", or "Not in a hub" in red), read from its established links, never configured. While the page is open, every hub and repeater is polled so membership stays current.
- **Settings** (per node in `nodes.ini`): `role`, `label`, `operator`, `exclusive` (repeaters, default `yes`), `control` (repeaters, default `direct`; read now, used by later network actions). Nodes in `multinodes` take these keys from a section named after their number with no `host`, which keeps the stanza's AMI login. See [Configuration](configuration.md#node-roles-labels-and-operators).

## Last heard by origin, short key-ups kept

Last heard shows one row per transmission, at its origin, instead of one row per node that heard it. A key-up whose audio came over a link from another node the site watches is an echo: it is still stored, one row per node as before, but grouped into its origin's row when Last heard is read ([ADR 0001](adr/0001-last-heard-merges-on-display-only.md)). The API and the live feed send transmissions with the nodes that heard them and, with node roles, the hubs that heard them directly, so a page that shows only the hub still lists a repeater's RF key-ups. With roles, rows read "Ridge Hill RF · in Hub". An echo with no record on the node it came from (a node that can't be read) is still shown as its own row, so no rows are lost. Key-ups shorter than half a second are no longer dropped: every key-up is kept, and a key-up on a node's own receiver shorter than the kerchunk threshold is tagged "kerchunk" (with roles, only on repeaters); **Display** has a box to hide them. Repeaters are polled every 0.4 s.

- **Turn it on:** nothing to set (on by default, per [ADR 0003](adr/0003-fork-features-are-opt-in-and-general.md)). A site whose nodes aren't linked to each other sees Last heard as before, apart from short key-ups now being kept and tagged.
- **Settings:** `kerchunk_seconds` in `[history]` (default 1.5). See [Last heard](last-heard.md).

## Repeater strip and hub cards

With node roles set, the main column shows the network instead of one card per node.

- **Repeater strip:** a tile per repeater, in config order: its label, number and operator tag, the hubs it is in ("In Hub", or "Not in a hub" in red; a repeater with `exclusive = no` lists every hub it is linked to), an **RX** lamp (someone is keyed on its own input) and a **TX** lamp with the reason: Repeating (its own receiver), Network (audio from the hub), ID (an ID or telemetry) or Playback. On a phone the strip is two tiles wide.
- **Hub cards:** one per hub, in config order. The header has the label, number and an "On the air:" line naming where the audio comes from (a repeater's RF, an outside node with its callsign, an app user), worked out on the server so echoes across linked nodes don't count as talkers. The hub's repeaters come first, then outside connections in compact rows (number and node description; app users as their callsign with an "app" tag), each with how long it has been connected and when it last talked. State and mode show only when unusual ("connecting", "monitor"). A hub with no connections collapses to one line. Clicking a row puts the node in Target, with the hub as the local node.
- **Full repeater cards** are hidden while a repeater sits plainly in its hub. One shows, as before, when the repeater is in no hub, is in several hubs while `exclusive = yes`, has any other link (an outside node, a link still connecting), or can't be read.
- **Turn it on:** give nodes a `role` in `nodes.ini` (see [Node roles](#node-roles-labels-and-hub-membership)). A site with no roles sees the card view unchanged; nodes with no role keep their cards on a site that has roles.
- **Settings:** none of its own. See [Configuration](configuration.md#node-roles-labels-and-operators).

## Daily totals and today's counters

SM-Elite keeps a count for each day in `totals.db`, which is never pruned, so the counts outlive the Last heard entries they come from. Every node gets its own receiver's key-ups, the kerchunks among them, its talk time (how long its receiver was keyed), and its TX time (how long its transmitter was keyed for any reason: repeating, network audio, IDs). With node roles, each hub also gets the transmissions it heard directly, their total length, and how many different outside nodes talked on it that day. Today's counts are rebuilt from Last heard at startup, so a restart loses nothing but a minute of TX time at most. With roles, each repeater tile reads "Today 14 key-ups · 3 kerchunks · 6:12 talk" and each hub card "Today 52 transmissions · 18:40 talk". `GET /api/totals` returns the counts summed by day, week, month or year for a later Stats page. Last heard now keeps entries for 90 days by default instead of 30; that change is a general fix and applies to every site (see [ADR 0003](adr/0003-fork-features-are-opt-in-and-general.md), "Exceptions").

- **Turn it on:** nothing to set (on by default, per [ADR 0003](adr/0003-fork-features-are-opt-in-and-general.md)); it needs Last heard on (`[history] enabled = yes`, the default). A site with no roles gets the counts per node through the API and sees no change on the page.
- **Settings** in `[history]`: `timezone` (the zone days run in, such as `America/Denver`; blank, the default, uses the system's), `kerchunk_seconds` (default 1.5), `keep_days` (default now 90; a site set up by an older package has `keep_days = 30` written in its `smelite.ini` and keeps that until changed). The totals are in the "Last heard, daily totals and the action log" part of a [settings backup](backup.md). See [Last heard](last-heard.md#daily-totals).
