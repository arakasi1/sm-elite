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
