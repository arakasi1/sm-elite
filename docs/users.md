# Users and accounts

The first visit asks for the admin account (see [Install](install.md) for the setup code). After that there are three roles:

- **Viewers** watch the node cards and last heard. Find a node and Favorites (on a site with node roles, in the header's [Find & favorites](fork-features.md#find--favorites-drawer) drawer) are for operators and admins, so viewers and visitors who are not signed in do not see them.
- **Operators** also control nodes, optionally limited to certain node numbers, and get Announce, Schedule, Who can connect, DVSwitch, and the System page.
- **Admins** also manage users and the [admin tools](admin.md).

The control bar shows only for operators and admins, and lists only the nodes their account may control. On a site with [node roles](fork-features.md#advanced-drawer-announce-and-schedule-on-hub-menus), operators use the manager verbs instead, and only admins get the control bar, folded into an **Advanced** drawer; Disconnect all, DTMF, Monitor, Local monitor and `commands.ini` commands are refused to operators there. Someone who isn't logged in can watch when `public = read` or `public = limited` in `[server]`; with `public = none` they see nothing until they log in. See [Who sees what](#who-sees-what).

Anyone logged in can change their own password with **Account** in the header. It asks for the current password, and logs out every other browser signed in as that user.

Admins open **Users** to add, edit, or remove accounts. Edit changes the role and the node limit, and can set a new password (leave it blank to keep the current one); a new password logs that user out everywhere. The last admin cannot be removed or turned into an operator or viewer.

## Who sees what

`[server] public` decides only what someone who isn't logged in gets. Roles decide what logged-in people get, and they are the same under every `public` value.

- **`read`** (the default) lets anyone watch everything a viewer sees. It suits a LAN or a VPN.
- **`limited`** lets anyone watch the live network and its activity, but the server leaves out what is about running the site and its records (connection history, favorites). It is meant for a dashboard open to the internet. Someone who isn't logged in may hold 10 live connections per client address (an IPv6 client per /64); the next is refused (HTTP 429) until one closes.
- **`none`** shows the login screen until you log in.

An unknown value falls back to `read`.

| | Not logged in: `none` | `read` | `limited` | Viewer | Operator account | Admin |
|---|---|---|---|---|---|---|
| Node cards, links, keyed state, network strip | ✗ | ✓ | ✓ | ✓ | ✓ | ✓ |
| Last heard, today's counters, [Stats](stats.md) page | ✗ | ✓ | ✓ | ✓ | ✓ | ✓ |
| [Connection history](connection-history.md) and its CSV | ✗ | ✓ (no IPs) | ✗ | ✓ (no IPs) | ✓ (with IPs) | ✓ (with IPs) |
| Favorites files and their activity | ✗ | ✓ | ✗ | ✓ | ✓ | ✓ |
| Host-health pill (load, temperature, disk, uptime) | ✗ | ✓ | ✗ | ✓ | ✓ | ✓ |
| [Repeater health dots](fork-features.md#health-dot-on-repeater-tiles) (each repeater's own figures) | ✗ | ✓ | ✗ | ✓ | ✓ | ✓ |
| Operator tags on nodes | ✗ | ✓ | ✗ | ✓ | ✓ | ✓ |
| [Site tag](fork-features.md#site-tag) on your own nodes | ✗ | ✓ | ✓ | ✓ | ✓ | ✓ |
| Root-helper flag, setup state and setup-code path | ✓ (for the first-run setup) | ✓ | ✗ | ✓ | ✓ | ✓ |
| Command templates (`commands.ini`) | ✗ | ✗ | ✗ | ✗ | ✓ | ✓ |
| Control bar, manager verbs, Find a node, Favorites panel, Schedule, Announce | ✗ | ✗ | ✗ | ✗ | ✓ | ✓ |
| Users, action log, admin tools, backups | ✗ | ✗ | ✗ | ✗ | ✗ | ✓ |

With `limited`, everything is left out by the server itself, not just hidden by the page: anything sent to someone who isn't logged in counts as published. The page hides the health pill and repeater health dots, the operator tags and the **Connections** button when the server leaves them out. With `limited`, connection history and favorites answer "login required" to someone who isn't logged in, and the live connection sends them no favorites activity. IP addresses and ISPs never go to anyone below an operator account, whatever the setting.

Since `limited` leaves out the setup state, a new site with `limited` doesn't offer the first-run setup on its page. Create the admin account first (see [Install](install.md)), then switch to `limited`.
