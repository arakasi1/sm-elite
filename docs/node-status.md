# Node status block

The lines under each node card's title (weather, SkywarnPlus-NG alerts, CPU temperature, uptime, load, and disk) are app_rpt variables the node publishes. The package keeps them current with `sm-elite-node-status.timer`, which runs `/usr/lib/sm-elite/ast_node_status_update.py` one minute after boot and every 4 minutes after that. The updater comes from supermon-ng.

Its settings are in `/etc/sm-elite/node_info.ini`:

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
