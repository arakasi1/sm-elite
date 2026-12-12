# 3. Fork features are opt-in and general

Date: 2026-12-09. Status: accepted. Issue: #25.

## Context

The fork's rework (#25) began as a DARC dashboard. Upstream doesn't take issues or PRs from us, but it cherry-picked five of our fix commits as they were into 0.2.24. Features built so any SM-Elite site could use them help other clubs, keep our merges small, and stay pickable.

## Decision

- **No site-specific names, numbers or colours in code.** DARC's labels, roles, allowlist and branding live in config and in repeater-lab. Demos use made-up names and private node numbers.
- **A site that configures nothing sees no change.** The hub layout and manager verbs switch on when nodes have a `role`; with none, the page is today's. The stock demo (nodes 1998 and 1999) stays as the check.
- **Defaults follow cost and privacy.** Cheap features that only show a difference where it matters are on: Last heard merged by origin, short key-ups kept and tagged, daily totals. Anything that stores visitors' data or fetches from the internet is off until a site turns it on: connection history, and the ISP database download.
- **General terms.** Config and code say `hub` and `repeater`, the AllStar terms; `exclusive` and `control` cover networks unlike ours.
- **Branding goes through generic hooks:** a built-in light theme, an optional site stylesheet, and custom themes that can carry a font, not a branded theme.
- **Pickable commits:** one self-contained commit per feature, with its setting, docs and tests, listed on a "Fork features" docs page. Nothing is filed upstream.

## Consequences

- Some features take a little more design (settings, two control modes, `exclusive = no`) than a DARC-only version would.
- Every ticket's tests include the no-roles case.
- If upstream wants a feature, it can take that feature's commits without our branding.

## Exceptions

Two changes ship to every site as general fixes, by decision on 2026-12-09: the quiet SkywarnPlus-NG status output with machine stats in the header pill (#27), and the side panel order with Find a node and Favorites shown only to users who can control a node (#28). Both are listed on the Fork features page as general fixes.

These also reach every site, and are marked as general fixes on the Fork features page:

- The action log upgrade (#34): results, logins, filters and CSV. It changes only the admin-only action log page.
- The action log keeps the username as typed on a failed login, known or not, and records each login lockout once with the address (#47), by decision on 2026-12-10. Usernames aren't secrets, and both help when someone can't log in. Two guards were added while building it, not part of that decision: a typed name is cut to the 32 characters a username can have, and one that matches no account stays out of the user filter list, since it may be a password. Other refusals to visitors who aren't logged in stay unrecorded.
- Last heard keeps entries for 90 days by default instead of 30 (#30), as decided in spec #25. A site set up by an older package keeps the `keep_days = 30` written in its `smelite.ini`.
- The page's live connection no longer carries link IP addresses (#33), a privacy fix: the page never showed them, but with `public = read` anyone could read them. It ships with connection history, which stays off by default.
- The session class Guest is renamed Visitor (#44). Stock sites see the new word only if they turn connection history on, which is off by default. No site has stored sessions under the fork, so nothing is migrated.
- Command templates are no longer sent to anyone who isn't an operator account or admin (#56), by decision on 2026-12-10. `GET /api/commands` answers 401 and the page's bootstrap carries `commands: []`. With `public = read` anyone could read every raw `commands.ini` template, and only the control bar, which shows for operator accounts and admins, uses them.
- With `public = none`, `/api/health` no longer sends the machine's vitals (`host`) to someone who isn't logged in (#58), by decision on 2026-12-10. The login screen still gets `ok`, `demo` and `watching`; the header pill appears once you log in. Sites with `public = read` see no change.
- The page's live connection no longer carries each node's host `vars` or the unused parts of `status` (`cpu_temp`, `cpu_up`, `cpu_load`, `ALERT`, `WX`, `DISK`) (#57), a privacy fix: no page code reads them, but with `public = read` anyone could. The `status` block is cut to the alert and weather the page shows (temperature, load, disk and uptime stay on the server), and the header pill's machine stats come from the health check, so they are unchanged.
- The failed-attempt limit (logins, setup-code guesses, password changes and the admin password re-check) counts an IPv6 client by its /64 instead of its exact address (#64), by decision on 2026-12-11. A client with a /64 could otherwise pick a new address for each guess. IPv4 clients count per address as before, and the action log keeps the full address. The live-connection cap counts per /64 too, but only under `public = limited`, so it needs no exception.
- The service holds a shared lock on its data folder while it runs (#67), by decision on 2026-12-12, so `import-archive` can refuse to write while the service is up: an idle SQLite file holds no lock of its own. At startup the service waits while an import holds the folder. Two services on one folder still start, and a folder that can't be locked logs a warning and the service runs as before.
- Each AllStar node number gets two small links, to AllStarLink's stats page for the node and to its bubble chart of the linked tree (#74), by decision on 2026-12-11. They are plain links opened by the visitor's browser in a new tab, so the dashboard fetches nothing, and they show public data, so they also appear under `public = limited`. An entry that isn't a number, such as an app user's callsign, gets none.
- Last heard's **Hub** column is renamed **Via** (#73), by decision on 2026-12-12. It reaches every site with node roles, the only sites that show the column, and reads correctly for a hub, an event hub or a repeater's direct link. Sites with no roles see no change.
- Every site with node roles gets link classes by direction (#72): a hub's or repeater's outgoing link to an outside node is classed Linked instead of Member or Visitor, in sessions, the Connections and Stats pages and their totals, and the classes show as tags on hub rows and in Last heard, also to someone who isn't logged in under `public = limited`. A site with no roles sees no change.
- Every site with node roles gets the Linked wording (#79), by decision on 2026-12-12: a Last heard row whose source is a Linked node reads "<node> (+N linked)", with N the nodes behind it; a repeater in no hub on an outside node it dialed reads "On <node>" in the tile's usual colour instead of a red "Not in a hub"; and Last heard's Via cells drop the "in" and "via" prefixes, so they read just the hub or link label. Anonymous visitors under `public = limited` see the same. A site with no roles sees no change.
- Every site with node roles gets the new repeater tiles (#68), by decision on 2026-12-11: today's figures one per line (Overs, Kerchunks, **Heard** for the receiver's talk time and **On air** for the transmitter's air time), the name and node number on lines of their own with every tile the same height, and Move and Disconnect in a menu on the tile, for the same people as before. The startup data carries today's counters too, as the live connection already did, to everyone under `public = limited` and only after login under `public = none`. A site with no roles sees no change.
- Every popup closes the same way on every site (#70), by decision on 2026-12-11: a ✕ in its top right corner replaces the Close, Done and Cancel buttons at the bottom, and Escape or a click outside closes it, with focus going back to what opened it. A popup holding typed but unsaved input ignores the click outside and closes only on ✕ or Escape. Escape also closes the dropdown menus.
- Every site with hubs counts a QSO lasting `net_minutes` (30 by default) as a net, apart from the QSOs (#71), as decided on 2026-12-11: hub cards read "2 QSOs · 1 net", and the QSO count, longest and average QSO on the Stats page leave nets out. QSOs need hubs, so a site with no roles sees no change.
- An accessibility pass reaches every site (#83), by decision on 2026-12-12, to meet WCAG 2.2 AA: for an operator, a node you can click into Target is a button the keyboard reaches, and Favorites' sort headers are buttons; the node cards are no longer a live region, so a screen reader doesn't read their timers; every focused control gets a ring in the theme's accent; tags and the stats links are at least 11 px, and the links are 24 px targets; a transmitting row's amber tint is lighter and the key's Favorite activity label is mixed toward the text colour, both for contrast; and under 980 px a full node card's table scrolls inside the card instead of widening the page. Upstream's built-in themes are unchanged.
- Every site with node roles gets Last heard filling its column by default (#84), by decision on 2026-12-12: Display's Last heard rows gains **Fit the column**, the default there, listing as many rows as fit beside the hub cards (10 on a phone). A browser that chose 10, 25 or 50 keeps it; a saved 5 can't be told from the old default, so it gets Fit. A site with no roles keeps 5 and isn't offered Fit.
