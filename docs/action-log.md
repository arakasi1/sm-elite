# Action log

Admins find it under **System**, then **Action log**. It lists each control action (connect, disconnect, DTMF, commands; on a hub network also move, add to hub, remove from hub, disconnect repeater and undo, with the link commands sent), announcement (and a polite one that gave up waiting), sound saved, uploaded, or deleted, allow and deny list change, DVSwitch change, favorite added or removed, scheduled action added, edited, run, paused, or removed, config file save or restore, settings backup download or restore, site theme change, Asterisk restart, reboot, user added, edited, or removed, password change, login, and login lockout. Each entry has the user, node, target, a short detail, the address it came from, and a result. Passwords and file contents are never stored. A failed login keeps the username as typed, whether or not it matches an account (one that matches none has the detail "unknown username"), which helps when someone can't log in. A password typed into the username box is therefore kept too, so only the first 32 characters are stored (the longest a username can be), and a typed name that matches no account is left out of the user filter list; the search box still finds it.

## Results

- **done**: the action happened.
- **refused**: the dashboard said no: the user lacks the role, the node is outside their node limit, the input was not valid, or they tried too often. The detail holds the reason shown to them.
- **failed**: the dashboard tried and Asterisk or the server did not do it, for example when Asterisk rejects a command. A wrong password at login is recorded as `login failed` with the result failed.

Refusals are recorded only for logged-in users. Requests from visitors who are not logged in are left out, apart from logins and login lockouts, so nobody can fill the log by poking at the API. Logins themselves are limited to 8 failures per address in 5 minutes (an IPv6 address counts with the rest of its /64); attempts past that are turned away. The first one turned away is recorded as `login locked out`, refused, with the address; the rest of that lockout are not recorded. Once an old failure ages out and the address tries again, a new lockout is recorded the same way.

A scheduled action that is skipped (its owner was removed or lost access to the node) is recorded as refused, and one Asterisk rejects as failed.

## Finding entries

The bar above the table picks a time range (past hour, 3, 12, 24 or 48 hours, 7 days, or everything kept) and narrows by user, action, node, and result. The search box matches every word you type anywhere in an entry, including the address. **Load older** pages back through the matching entries.

**Download CSV** saves every entry that matches the current range, filters, and search, newest first, with the time in the server's time zone. Cells that a spreadsheet would read as a formula start with an apostrophe.

Entries are kept for 90 days (`action_days` in `[history]`) in `/var/lib/sm-elite/actions.db`. Settings backups include the log, results and all; restoring a backup made before results existed marks its failed logins as failed and everything else as done.
