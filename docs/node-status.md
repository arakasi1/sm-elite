# Node status block

Each node publishes app_rpt variables for weather, SkywarnPlus-NG alerts, CPU temperature, uptime, load, and disk. The package keeps them current with `sm-elite-node-status.timer`, which runs `/usr/lib/sm-elite/ast_node_status_update.py` one minute after boot and every 4 minutes after that. The updater comes from supermon-ng.

## What the page shows

- **Weather** is the one line under the card's title.
- **Alerts** show as a small badge next to the card's title, coloured by the first alert's severity. A node with several alerts shows the first and a count (`Tornado Warning +1`); hover the badge for the full list. The updater publishes an empty alert when SkywarnPlus-NG is turned off (`MASTER_ENABLE` not `yes`) or has no alerts, so a quiet node shows no badge. If the alert service can't be reached, the badge shows that (`API Offline`, `API Timeout`, `API Error`). Older updaters and supermon-ng's own one publish "SkywarnPlus-NG Enabled", "Disabled" or "No Alerts" banners; the page ignores those.
- **Machine stats** (CPU temperature, load, disk and uptime) are no longer on the cards. They're in the health pill at the top of the page, which describes the machine SM-Elite runs on, not remote AllStar nodes. Hover the pill for the full figures, or click or tap it to open them.

Settings, then Display, then "Alerts and weather" hides the badge and the weather line.

On a site with [node roles](fork-features.md#node-roles-labels-and-hub-membership), each `role = repeater` node that publishes these figures gets a small health dot on its tile and card, coloured on the same limits as the pill, from the repeater's own figures (load per core from its `cpu_cores` variable, one core when it doesn't publish one). Hover the dot for the figures, or click or tap it. It shows to the same people as the pill. See [Health dot on repeater tiles](fork-features.md#health-dot-on-repeater-tiles).

The pill turns amber, then red, when any figure passes these limits. The open panel marks which figure is high.

| Figure | Amber from | Red from |
| --- | --- | --- |
| CPU temperature | 65 °C (149 °F) | 75 °C (167 °F) |
| Load, 1-minute average per CPU core | 1.0 | 2.0 |
| Disk use on `/` | 80% | 90% |

A Raspberry Pi 4 or 5 starts slowing itself down at 80 °C, so red leaves some room before that. A load of one per core means the CPU is fully busy. The limits are in `smelite/sysinfo.py` (`TEMP_LIMITS_C`, `LOAD_LIMITS_PER_CORE`, `DISK_LIMITS_PCT`).

## Updater settings

The updater's settings are in `/etc/sm-elite/node_info.ini`:

```ini
[general]
NODE = 546050 546051
WX_USE_GPS = no
WX_CODE = 77511
WX_LOCATION = Alvin, Texas
TEMP_UNIT = F

[skywarnplus]
MASTER_ENABLE = yes
API_URL = http://127.0.0.1:8100
```

- `NODE` lists the nodes to update. A fresh install fills it in from `rpt.conf`.
- Weather needs [saytime_weather_rb](https://github.com/hardenedpenguin/saytime_weather_rb) (`sudo apt install saytime-weather-rb`). Set `WX_CODE` to a ZIP or airport code and `WX_LOCATION` to the name to show, or set `WX_USE_GPS = yes`. With the placeholder `00000` the weather line stays empty.
- Alerts come from [SkywarnPlus-NG](https://github.com/hardenedpenguin/SkywarnPlus-NG). The install turns SkywarnPlus-NG alerts on when that package is installed. `API_URL` must be the final `http` or `https` base (no credentials, no redirects — set the HTTPS URL directly if the service redirects). The updater refuses link-local addresses, AWS IMDS (`169.254.169.254` / `fd00:ec2::254`), Alibaba IMDS (`100.100.100.200`), and classic metadata hostnames such as `metadata.google.internal` — not every cloud provider's metadata endpoint. Requests go to the pinned address directly; `HTTP(S)_PROXY` and `.netrc` are ignored so neither can bypass that pinning (proxy-only or netrc-only routes are unsupported).


- `TEMP_UNIT` is `F` or `C`.

The updater runs as the `asterisk` user, the same account Asterisk runs as on ASL3, so it needs no root access. A weather script it calls must be runnable by that user, as it already is when `rpt.conf` calls it.

Edit it on the Admin page (Config files, then `node_info.ini`); saving there runs the updater right away. Changes made from a shell apply on the next run, or run it now with `sudo systemctl start sm-elite-node-status`. Its output is in `journalctl -u sm-elite-node-status`.

While supermon-ng is installed with its own status timer on, SM-Elite's updater skips each run and leaves the job to supermon-ng. After supermon-ng is removed, SM-Elite's copy of its `node_info.ini` takes over.
