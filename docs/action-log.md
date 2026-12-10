# Action log

Admins find it under **System**, then **Action log**. It lists each control action (connect, disconnect, DTMF, commands; on a hub network also move, add to hub, remove from hub, disconnect repeater and undo, with the link commands sent), announcement (and a polite one that gave up waiting), sound saved, uploaded, or deleted, allow and deny list change, DVSwitch change, favorite added or removed, scheduled action added, edited, run, paused, or removed, config file save or restore, settings backup download or restore, site theme change, Asterisk restart, reboot, user added, edited, or removed, password change, and login. Each entry has the user, node, target, a short detail, the address it came from, and a result. Passwords and file contents are never stored. A failed login with an unknown username is recorded without the name, since that is often a password typed into the wrong box.

## Results

- **done**: the action happened.
- **refused**: the dashboard said no: the user lacks the role, the node is outside their node limit, the input was not valid, or they tried too often. The detail holds the reason shown to them.
- **failed**: the dashboard tried and Asterisk or the server did not do it, for example when Asterisk rejects a command. A wrong password at login is recorded as `login failed` with the result failed.

Refusals are recorded only for logged-in users. Requests from visitors who are not logged in are left out, apart from logins, so nobody can fill the log by poking at the API. Logins themselves are limited to 8 failures per address in 5 minutes; attempts past that are turned away and not recorded.

A scheduled action that is skipped (its owner was removed or lost access to the node) is recorded as refused, and one Asterisk rejects as failed.

## Finding entries

The bar above the table picks a time range (past hour, 3, 12, 24 or 48 hours, 7 days, or everything kept) and narrows by user, action, node, and result. The search box matches every word you type anywhere in an entry, including the address. **Load older** pages back through the matching entries.

**Download CSV** saves every entry that matches the current range, filters, and search, newest first, with the time in the server's time zone. Cells that a spreadsheet would read as a formula start with an apostrophe.

Entries are kept for 90 days (`action_days` in `[history]`) in `/var/lib/sm-elite/actions.db`. Settings backups include the log, results and all; restoring a backup made before results existed marks its failed logins as failed and everything else as done.
