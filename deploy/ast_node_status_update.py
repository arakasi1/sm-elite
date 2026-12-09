#!/usr/bin/env python3
"""Publish uptime, load, temperature, weather, disk, and weather alerts as
app_rpt variables, which the node status block on each SM-Elite card shows.

From supermon-ng (MIT, Jory A. Pratt), run by sm-elite-node-status.timer as
the asterisk user. Settings: /etc/sm-elite/node_info.ini (override with
SMELITE_NODE_INFO).
"""

import ipaddress
import os
import socket
import subprocess
import re
import time
import configparser
import requests
import json
from urllib.parse import urlsplit, urlunsplit

# Asterisk/app_rpt does not persist ALERT when it exceeds ~500 chars. Cap as large as practical.
ALERT_MAX_LEN = 500
# Hostnames that are classic cloud-metadata SSRF targets when API_URL is mis-set.
_BLOCKED_API_HOSTS = frozenset({
    "metadata.google.internal",
    "metadata.goog",
    "instance-data",
})


def run_command(argv):
    """Run a fixed argv list (no shell)."""
    try:
        process = subprocess.run(argv, capture_output=True, text=True, check=True)
        return process.stdout.strip()
    except subprocess.CalledProcessError as e:
        print(f"Error running command '{' '.join(argv)}': {e}")
        return None
    except FileNotFoundError:
        print(f"Command not found: {argv[0]}")
        return None

def get_uptime():
    uptime_output = run_command(["uptime", "-p"])
    if uptime_output:
        return f"Up {uptime_output.replace('up ', '')}"
    return None

def get_cpu_load():
    uptime_output = run_command(["uptime"])
    if uptime_output:
        load_match = re.search(r"load average: (.+)", uptime_output)
        if load_match:
            return f'"Load Average: {load_match.group(1)}"'
    return None


# AWS IMDS: IPv6 unique-local, plus IPv4-mapped forms some Pythons do not treat as link-local.
_BLOCKED_API_IPS = frozenset({
    ipaddress.ip_address("169.254.169.254"),
    ipaddress.ip_address("fd00:ec2::254"),
    ipaddress.ip_address("::ffff:169.254.169.254"),
    ipaddress.ip_address("100.100.100.200"),  # Alibaba Cloud IMDS
})


def _ascii_host(host: str) -> str | None:
    """IDNA-encode a DNS name for lookup, Host, and SNI."""
    try:
        return host.encode("idna").decode("ascii").lower()
    except (UnicodeError, ValueError):
        return None


def _resolved_ips(host):
    """Addresses for ``host``, or None when DNS fails."""
    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError, OSError):
        return None
    found = []
    for info in infos:
        try:
            found.append(ipaddress.ip_address(info[4][0]))
        except (ValueError, IndexError, TypeError):
            continue
    return found


def _unsafe_ip(ip):
    if ip.is_link_local or ip.is_unspecified or ip in _BLOCKED_API_IPS:
        return True
    mapped = getattr(ip, "ipv4_mapped", None)
    return mapped is not None and _unsafe_ip(mapped)


def _format_netloc(ip, port):
    host = f"[{ip}]" if ip.version == 6 else str(ip)
    return host if port is None else f"{host}:{port}"


def _host_ssl_adapter(server_hostname):
    """HTTPS adapter that connects to a literal IP but verifies/SNI as ``server_hostname``."""
    from requests.adapters import HTTPAdapter

    class HostSSLAdapter(HTTPAdapter):
        def init_poolmanager(self, connections, maxsize, block=False, **pool_kwargs):
            pool_kwargs["assert_hostname"] = server_hostname
            pool_kwargs["server_hostname"] = server_hostname
            return super().init_poolmanager(connections, maxsize, block=block, **pool_kwargs)

        def proxy_manager_for(self, proxy, **proxy_kwargs):
            # Same SNI/hostname settings if a proxy pool is ever used.
            proxy_kwargs["assert_hostname"] = server_hostname
            proxy_kwargs["server_hostname"] = server_hostname
            return super().proxy_manager_for(proxy, **proxy_kwargs)

    return HostSSLAdapter()


def _pin_url(parsed, ip, port):
    # urlsplit keeps ``;params`` inside path so appending a suffix does not move them.
    return urlunsplit(parsed._replace(netloc=_format_netloc(ip, port))).rstrip("/")


def _ordered_safe_ips(resolved):
    """Deduplicate validated addresses, IPv4 first, without another DNS lookup."""
    v4 = [addr for addr in resolved if addr.version == 4]
    v6 = [addr for addr in resolved if addr.version == 6]
    return list(dict.fromkeys(v4 + v6))


def skywarn_api_target(api_url):
    """Return ``(urls, headers)`` pinned to validated IPs, or None if unsafe.

    Each URL uses a literal address so a later DNS rebind cannot send the GET to
    link-local or cloud metadata. ``Host`` (and HTTPS SNI) keep the name.
    When DNS returns several safe addresses, all of them are kept so the GET can
    fall back without resolving the hostname again.
    """
    raw = str(api_url or "").strip().rstrip("/")
    if not raw:
        return None
    try:
        parsed = urlsplit(raw)
    except ValueError:
        return None
    if parsed.scheme not in {"http", "https"}:
        return None
    if parsed.username is not None or parsed.password is not None:
        return None
    try:
        host = (parsed.hostname or "").lower()
    except (ValueError, UnicodeError):
        return None
    if not host:
        return None
    try:
        port = parsed.port
    except ValueError:
        return None
    # Request path uses its own query; drop any configured query/fragment so they
    # are never sent or logged.
    parsed = parsed._replace(query="", fragment="")
    headers = {}
    try:
        ip = ipaddress.ip_address(host.rstrip("."))
    except ValueError:
        ip = None
    if host.rstrip(".") == "localhost":
        # Keep Host/SNI as localhost so HTTPS certs for that name still verify.
        headers["Host"] = "localhost" if port is None else f"localhost:{port}"
        loopbacks = (ipaddress.ip_address("127.0.0.1"), ipaddress.ip_address("::1"))
        if any(_unsafe_ip(addr) for addr in loopbacks):
            return None
        return [_pin_url(parsed, addr, port) for addr in loopbacks], headers
    if ip is None:
        # Keep a trailing dot for absolute DNS lookup; strip only for Host/SNI/policy.
        ascii_lookup = _ascii_host(host)
        if not ascii_lookup:
            return None
        ascii_host = ascii_lookup.rstrip(".")
        if not ascii_host or ascii_host in _BLOCKED_API_HOSTS:
            return None
        resolved = _resolved_ips(ascii_lookup)
        if not resolved or any(_unsafe_ip(addr) for addr in resolved):
            return None
        ordered = _ordered_safe_ips(resolved)
        if not ordered:
            return None
        headers["Host"] = ascii_host if port is None else f"{ascii_host}:{port}"
        return [_pin_url(parsed, addr, port) for addr in ordered], headers
    if host.rstrip(".") in _BLOCKED_API_HOSTS or _unsafe_ip(ip):
        return None
    return [_pin_url(parsed, ip, port)], headers


def skywarn_api_base(api_url):
    """Return the first cleaned base URL pinned to a safe IP, or None when unsafe."""
    target = skywarn_api_target(api_url)
    return None if target is None else target[0][0]


def _ca_bundle_verify():
    """CA path from the env Requests would use, without re-enabling proxies."""
    for key in ("REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE"):
        path = (os.environ.get(key) or "").strip()
        if path:
            return path
    return True


def skywarn_get(base_urls, headers, suffix, timeout=5):
    """GET ``base_url + suffix`` for each IP-pinned base until one connects.

    Environment HTTP(S)_PROXY is ignored on purpose so a proxy cannot undo
    address pinning or skip the Host/SNI adapter; proxy-only Skywarn routes are
    not supported. ``REQUESTS_CA_BUNDLE`` / ``CURL_CA_BUNDLE`` are still honored
    via an explicit verify path.
    """
    if isinstance(base_urls, str):
        base_urls = [base_urls]
    verify = _ca_bundle_verify()
    last_error = None
    for base_url in base_urls:
        parsed = urlsplit(base_url)
        path, _, query = suffix.partition("?")
        status_url = urlunsplit(parsed._replace(path=parsed.path.rstrip("/") + path, query=query))
        session = requests.Session()
        session.trust_env = False
        try:
            if parsed.scheme == "https" and headers.get("Host"):
                session.mount("https://", _host_ssl_adapter(headers["Host"].rsplit(":", 1)[0]))
            return session.get(
                status_url,
                headers=headers,
                timeout=timeout,
                allow_redirects=False,
                proxies={"http": None, "https": None},
                verify=verify,
            )
        except (requests.exceptions.ConnectionError, requests.exceptions.Timeout) as err:
            last_error = err
        finally:
            session.close()
    if last_error is not None:
        raise last_error
    raise requests.exceptions.ConnectionError("no Skywarn API addresses to try")

_CPU_HWMON_NAMES = frozenset({
    "coretemp", "k10temp", "zenpower", "cpu_thermal", "soc_thermal", "cpu-thermal", "scpi_sensors",
})
# Skip these entirely: wrong sensor, and reading them can wake spindown drives.
_SKIP_HWMON_NAMES = frozenset({
    "amdgpu", "nouveau", "nvidia", "radeon", "i915",
    "drivetemp", "nvme",
})
_CPU_LABEL_HINTS = ("cpu", "core", "package", "tctl", "tdie", "soc", "pck")


def _parse_millidegree(raw):
    text = str(raw or "").strip()
    if not text.lstrip("-").isdigit():
        return None
    celsius = int(text) / 1000
    return celsius if celsius > 0 else None


def _read_cpu_temp_celsius():
    """Read CPU/SoC temperature in Celsius from hwmon or thermal zones.

    Same preference order as ``smelite.sysinfo.cpu_temp_c``: labeled CPU/package
    sensors first (return immediately), then unlabeled temp1 on non-skipped
    devices, then any readable thermal_zone. Skips GPU/drive hwmon so drive
    standby is not reset by a health poll.
    """
    import glob

    unlabeled = []
    for device in sorted(glob.glob("/sys/class/hwmon/hwmon*")):
        try:
            with open(os.path.join(device, "name"), encoding="utf-8") as handle:
                name = handle.read().strip().lower()
        except OSError:
            name = ""
        if name in _SKIP_HWMON_NAMES:
            continue
        for path in sorted(glob.glob(os.path.join(device, "temp*_input"))):
            try:
                with open(path, encoding="utf-8") as handle:
                    value = _parse_millidegree(handle.read())
            except OSError:
                continue
            if value is None:
                continue
            label = ""
            label_path = path.replace("_input", "_label")
            try:
                with open(label_path, encoding="utf-8") as handle:
                    label = handle.read().strip().lower()
            except OSError:
                pass
            base = os.path.basename(path)
            if label and any(hint in label for hint in _CPU_LABEL_HINTS):
                return value
            if name in _CPU_HWMON_NAMES and base == "temp1_input":
                return value
            if not label and base == "temp1_input":
                unlabeled.append(value)
    if unlabeled:
        return unlabeled[0]
    for path in sorted(glob.glob("/sys/class/thermal/thermal_zone*/temp")):
        try:
            with open(path, encoding="utf-8") as handle:
                value = _parse_millidegree(handle.read())
        except OSError:
            continue
        if value is not None:
            return value
    return None


def get_cpu_temperature(temp_unit):
    temp_c = _read_cpu_temp_celsius()

    if temp_c is not None:
        temp_unit_upper = temp_unit.upper()
        if temp_unit_upper == "F":
            temp_val = (temp_c * 9 / 5) + 32
            unit_str = "F"
        elif temp_unit_upper == "C":
            temp_val = temp_c
            unit_str = "C"
        else:
            return '"Temp Unit Invalid in config"'

        temp_int = int(temp_val)
        temp_display = f"{temp_int} {unit_str}"
        temp_style = 'color: black; font-weight: bold;'

        if unit_str == "C":
            if temp_int <= 50:
                return f'"<span style=\'background-color:lightgreen;\'><b><span style=\'{temp_style}\'>{temp_display}</span></b></span>"'
            elif temp_int <= 60:
                return f'"<span style=\'background-color:yellow;\'><b><span style=\'{temp_style}\'>{temp_display}</span></b></span>"'
            else:
                return f'"<span style=\'background-color:#fa4c2d;\'><b><span style=\'{temp_style}\'>{temp_display}</span></b></span>"'
        elif unit_str == "F":
            if temp_int <= 140:
                return f'"<span style=\'background-color:lightgreen;\'><b><span style=\'{temp_style}\'>{temp_display}</span></b></span>"'
            elif temp_int <= 158:
                return f'"<span style=\'background-color:yellow;\'><b><span style=\'{temp_style}\'>{temp_display}</span></b></span>"'
            else:
                return f'"<span style=\'background-color:#fa4c2d;\'><b><span style=\'{temp_style}\'>{temp_display}</span></b></span>"'
    else:
        return '"N/A"'

def _config_flag_yes(value):
    return str(value or "").strip().lower() in ("yes", "1", "true", "on")


def _weather_config_path():
    return os.environ.get("WEATHER_CONFIG", "/etc/asterisk/local/weather.ini")


def _weather_ini_location_source():
    """Return location_source from weather.ini (postal or gps), if readable."""
    path = _weather_config_path()
    if not os.path.isfile(path):
        return ""
    try:
        ini = configparser.ConfigParser()
        ini.read(path)
        for section in ("weather", "DEFAULT"):
            if ini.has_section(section) and ini.has_option(section, "location_source"):
                return ini.get(section, "location_source", fallback="").strip().lower()
        if ini.has_option("DEFAULT", "location_source"):
            return ini.get("DEFAULT", "location_source", fallback="").strip().lower()
    except Exception:
        pass
    return ""


def _is_placeholder_wx_code(wx_code):
    code = str(wx_code or "").strip().lower()
    if not code:
        return True
    if code in ("00000", "000000", "none", "n/a", "na", "unset", "placeholder"):
        return True
    return bool(re.fullmatch(r"0+", code))


def _is_placeholder_wx_location(wx_location):
    loc = str(wx_location or "").strip().lower()
    if not loc:
        return True
    return loc in ("city, state", "city state", "n/a", "na", "none", "unset")


def run_weather_command(argv):
    """Run a weather script; return stdout text or None (no exception spam)."""
    try:
        process = subprocess.run(argv, capture_output=True, text=True, check=True)
        out = process.stdout.strip()
        return out if out else None
    except subprocess.CalledProcessError as e:
        err = (e.stderr or e.stdout or "").strip()
        hint = err.split("\n", 1)[0][:240] if err else str(e)
        print(f"[NodeStatus] Weather lookup failed ({' '.join(argv)}): {hint}")
        return None
    except FileNotFoundError:
        print(f"[NodeStatus] Weather command not found: {argv[0]}")
        return None


def resolve_weather_gps(wx_use_gps, wx_code):
    """True when node status should call weather.rb --gps."""
    if wx_use_gps:
        return True
    if _weather_ini_location_source() != "gps":
        return False
    # weather.ini GPS mode: use --gps unless node_info.ini has a real postal/airport code set
    return _is_placeholder_wx_code(wx_code)


def _wx_text(value):
    """Make text safe inside the double-quoted WX variable value."""
    text = str(value).replace('"', "'")
    return text.replace("\r\n", " ").replace("\r", " ").replace("\n", " ")


LOG_DIR = "/var/log/sm-elite"
CACHE_DIR = "/var/cache/sm-elite"
GPS_PLACE_CACHE = os.path.join(CACHE_DIR, "gps-place-cache.json")


def _saytime_tmp_dir():
    return os.environ.get("SAYTIME_TMP", "/tmp")


def _read_saytime_gps_fix():
    """Read lat/lon written by saytime weather.rb from gpsd (saytime-gps-fix.json)."""
    path = os.path.join(_saytime_tmp_dir(), "saytime-gps-fix.json")
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        lat = float(data["lat"])
        lon = float(data["lon"])
        if abs(lat) < 0.0001 and abs(lon) < 0.0001:
            return None, None
        return lat, lon
    except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError):
        return None, None


def _format_nominatim_address(address):
    """Build a short place name from Nominatim reverse-geocode address parts."""
    if not isinstance(address, dict):
        return None
    locality = (
        address.get("city")
        or address.get("town")
        or address.get("village")
        or address.get("hamlet")
        or address.get("municipality")
        or address.get("suburb")
    )
    region = address.get("state") or address.get("region") or address.get("county")
    parts = [p for p in (locality, region) if p]
    if parts:
        return ", ".join(parts)
    country = address.get("country")
    return country if country else None


def _load_gps_place_cache():
    try:
        with open(GPS_PLACE_CACHE, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _save_gps_place_cache(cache):
    try:
        os.makedirs(CACHE_DIR, mode=0o755, exist_ok=True)
        with open(GPS_PLACE_CACHE, "w", encoding="utf-8") as f:
            json.dump(cache, f)
    except OSError:
        pass


def _reverse_geocode_place_name(lat, lon, max_age_seconds=30 * 24 * 3600):
    """Resolve city/region from coordinates (gpsd has no place names). Uses Nominatim + cache."""
    key = f"{round(lat, 4)},{round(lon, 4)}"
    cache = _load_gps_place_cache()
    entry = cache.get(key)
    if isinstance(entry, dict) and entry.get("name"):
        age = time.time() - float(entry.get("ts", 0))
        if max_age_seconds <= 0 or age <= max_age_seconds:
            return entry["name"]

    url = (
        "https://nominatim.openstreetmap.org/reverse"
        f"?lat={lat}&lon={lon}&format=json&zoom=12&addressdetails=1"
    )
    headers = {
        "User-Agent": "SM-Elite/1.0 (AllStar node status; amateur radio dashboard)",
    }
    try:
        response = requests.get(url, timeout=10, headers=headers)
        if response.status_code != 200:
            return None
        data = response.json()
        name = _format_nominatim_address(data.get("address"))
        if not name:
            display = (data.get("display_name") or "").strip()
            if display:
                name = ", ".join(display.split(", ")[:2])
        if name:
            cache[key] = {"name": name, "ts": time.time()}
            _save_gps_place_cache(cache)
            return name
    except requests.RequestException:
        return None
    return None


def _gps_display_label(wx_location):
    """Dashboard label for GPS weather: custom WX_LOCATION, reverse-geocoded place, or coords."""
    custom = (wx_location or "").strip()
    if custom and not _is_placeholder_wx_location(custom):
        return custom

    lat, lon = _read_saytime_gps_fix()
    if lat is not None and lon is not None:
        place = _reverse_geocode_place_name(lat, lon)
        if place:
            return place
        return f"GPS {lat:.4f}, {lon:.4f}"

    return "GPS"


def get_weather(wx_code, wx_location, use_gps=False):
    """Fetch weather text for the node WX variable.

    When use_gps is True, calls saytime_weather_rb weather.rb --gps v (gpsd).
    Otherwise uses wx_code (postal, ICAO, lat,lon, etc.) with legacy scripts as fallback.
    """
    wx_code = str(wx_code or "").strip()
    label = (wx_location or "").strip()

    if use_gps:
        weather_rb = "/usr/sbin/weather.rb"
        if os.access(weather_rb, os.X_OK):
            print("[NodeStatus] Weather: GPS (weather.rb --gps)")
            wx_raw = run_weather_command([weather_rb, "--gps", "v"])
            label = _gps_display_label(wx_location)
            if label != "GPS":
                print(f"[NodeStatus] GPS place label: {label}")
            if wx_raw:
                return f'"<b>{_wx_text(label)}   ({_wx_text(wx_raw)})</b>"'
        else:
            print("[NodeStatus] GPS weather requested but /usr/sbin/weather.rb not found or not executable")
        return '" "'

    if _is_placeholder_wx_code(wx_code) or _is_placeholder_wx_location(label):
        print(
            "[NodeStatus] Weather skipped: set a real WX_CODE and WX_LOCATION, "
            "enable WX_USE_GPS=yes, or set location_source=gps in weather.ini"
        )
        return '" "'

    weather_scripts = [
        "/usr/sbin/weather.rb",
        "/usr/sbin/weather.pl",
        "/usr/local/sbin/weather.sh",
    ]

    for weather_script in weather_scripts:
        if os.access(weather_script, os.X_OK):
            wx_raw = run_weather_command([weather_script, wx_code, "v"])
            if wx_raw:
                return f'"<b>{_wx_text(label)}   ({_wx_text(wx_raw)})</b>"'

    return '" "'

def get_disk_usage():
    disk_usage_output = run_command(["df", "-h", "/"])
    if disk_usage_output:
        lines = disk_usage_output.strip().split('\n')
        if len(lines) > 1:
            parts = lines[1].split()
            if len(parts) >= 5:
                used = parts[2]
                percent = parts[4]
                available = parts[3]
                return f'"Disk - {used} {percent} used, {available} remains"'
    return '"Disk - N/A"'

def _debug_log(msg: str) -> None:
    """Append to LOG_DIR/node_status_debug.log for debugging API → ALERT flow."""
    if os.environ.get("SMELITE_NODE_STATUS_DEBUG", "").lower() not in ("1", "true", "yes", "on"):
        return
    from datetime import datetime
    try:
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with open(os.path.join(LOG_DIR, "node_status_debug.log"), "a", encoding="utf-8") as f:
            f.write(f"[{ts}] {msg}\n")
    except Exception:
        pass


def _debug_log_clear() -> None:
    """Truncate debug log at start of run so we only see latest."""
    if os.environ.get("SMELITE_NODE_STATUS_DEBUG", "").lower() not in ("1", "true", "yes", "on"):
        return
    try:
        with open(os.path.join(LOG_DIR, "node_status_debug.log"), "w", encoding="utf-8") as f:
            f.write("")
    except Exception:
        pass


def _log_skywarn_api_error(msg, status_code=None, body_snippet=None):
    """Log API error to stderr and LOG_DIR/skywarn_api_errors.log for debugging."""
    from datetime import datetime
    line = f"[{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    if status_code is not None:
        line += f" (HTTP {status_code})"
    print(line)
    try:
        with open(os.path.join(LOG_DIR, "skywarn_api_errors.log"), "a", encoding="utf-8") as f:
            f.write(line + "\n")
            if body_snippet:
                # Log first 500 chars inline; if longer, add truncated traceback/body
                snippet = body_snippet[:500] if len(body_snippet) > 500 else body_snippet
                f.write(f"  | {snippet}\n")
                if len(body_snippet) > 500:
                    f.write("  (truncated)\n")
    except Exception:
        pass


def _format_alert_html(enabled_text, has_alerts, alerts, no_alerts_text="<span style='color: #FF0000;'>No Alerts</span>", max_len=None):
    """Format alert data as HTML. Add full alerts only; stop before exceeding max_len (no mid-word truncation).
    When max_len is set, alerts that would exceed it are left out."""
    if not has_alerts or not alerts:
        return f'"{enabled_text}<br>{no_alerts_text}"'
    prefix = f"{enabled_text}<br>"
    total = prefix
    first = True
    for alert in alerts[:5]:
        if not isinstance(alert, dict):
            continue
        event = alert.get('event', 'Unknown')
        severity = alert.get('severity', 'Unknown')
        if severity == 'Extreme':
            color = '#FF0000'
        elif severity == 'Severe':
            color = '#FF6600'
        elif severity == 'Moderate':
            color = '#FFCC00'
        elif severity == 'Minor':
            color = '#FFFF00'
        else:
            color = '#FF0000'
        seg = f"<span style='color: {color};'><b>{event}</b></span>"
        candidate = total + ("" if first else "<br>") + seg
        if max_len is not None and len(candidate) > max_len:
            break
        total = candidate
        first = False
    if total == prefix:
        head = enabled_text
        return f'"{head}<br>{no_alerts_text}"'
    return f'"{total}"'


def get_alerts_from_api(api_url, master_enable, nodes=None):
    """
    Get alerts from the SkywarnPlus-NG API.

    Uses per-node alerts (alerts_by_node) when the API provides them and nodes
    are configured, so each node shows alerts only for its counties.

    API errors (timeout, connection refused, HTTP errors) are logged to
    /var/log/sm-elite/skywarn_api_errors.log and to stdout (journalctl -u sm-elite-node-status
    when run by the timer). Check those when the dashboard shows "API Offline" or no alerts.

    Args:
        api_url: Base URL for SkywarnPlus-NG API (e.g. http://10.0.0.5:8100).
                 When using a reverse proxy at /skywarnplus-ng, include the path
                 (e.g. https://host/skywarnplus-ng).
        master_enable: "yes" to enable, anything else to disable.
        nodes: List of node IDs (strings) from [general] NODE. Used for per-node alerts.

    Returns:
        Dict mapping node -> formatted HTML string (including quoted wrapper).
        Fallback key "" used for nodes not in alerts_by_node when using global fallback.
    """
    product = "SkywarnPlus-NG"
    github_link = '<a href=\'https://github.com/hardenedpenguin/SkywarnPlus-NG\' style=\'color: inherit; text-decoration: none;\'>SkywarnPlus-NG</a>'

    enabled_text = f'<span style=\'color: SpringGreen;\'><b><u>{github_link} Enabled</u></b></span>'
    disabled_text = f'<span style=\'color: darkorange;\'><b><u>{github_link} Disabled</u></b></span>'
    no_alerts_text = '<span style=\'color: #FF0000;\'>No Alerts</span>'
    error_text = '<span style=\'color: #FF0000;\'>API Error</span>'

    node_list = [n.strip() for n in (nodes or []) if n and str(n).strip()]
    fallback = f'"{disabled_text}"'
    if master_enable.lower() != "yes":
        _debug_log("MASTER_ENABLE != yes | returning disabled for all")
        return {n: fallback for n in node_list} if node_list else {"": fallback}

    target = skywarn_api_target(api_url)
    if target is None:
        print(f"[{product}] refusing unsafe API_URL")
        _debug_log("API_URL rejected | returning API Error for all")
        one = f'"{enabled_text}<br>{error_text}"'
        return {n: one for n in node_list} if node_list else {"": one}
    api_urls, api_headers = target
    # Peers are validated literal addresses (localhost already rewritten to 127.0.0.1).
    suffix = "/api/status"
    if node_list:
        nodes_param = ",".join(str(n).strip() for n in node_list)
        suffix = f"{suffix}?nodes={nodes_param}"
    status_url = api_urls[0].rstrip("/") + suffix
    print(f"[{product}] GET {status_url}" + (f" Host={api_headers.get('Host')}" if api_headers.get("Host") else ""))

    try:
        # No redirects: a 302 to a link-local metadata URL would bypass the checks above.
        response = skywarn_get(api_urls, api_headers, suffix, timeout=5)
        peer_url = getattr(response, "url", None) or status_url
        peer_url = str(peer_url)
        if response.status_code != 200:
            body_snippet = getattr(response, 'text', None) or ""
            err_detail = ""
            try:
                parsed = json.loads(body_snippet)
                if isinstance(parsed, dict) and parsed.get("error"):
                    err_detail = parsed["error"]
            except Exception:
                pass
            msg = f"{product} API error: {peer_url}"
            if err_detail:
                msg += f" | {err_detail}"
            _log_skywarn_api_error(msg, status_code=response.status_code, body_snippet=body_snippet or err_detail)
            _debug_log(f"API HTTP error {response.status_code} request={peer_url} | returning API Error for all")
            one = f'"{enabled_text}<br>{error_text}"'
            return {n: one for n in node_list} if node_list else {"": one}

        try:
            data = response.json()
        except json.JSONDecodeError as e:
            _log_skywarn_api_error(
                f"SkywarnPlus-NG API JSON decode error: {e}",
                body_snippet=response.text[:500] if getattr(response, 'text', None) else None
            )
            _debug_log("API JSON decode error | returning API Error for all")
            one = f'"{enabled_text}<br>{error_text}"'
            return {n: one for n in node_list} if node_list else {"": one}

        if not isinstance(data, dict):
            _log_skywarn_api_error(f"{product} API returned non-dict response", body_snippet=str(type(data)))
            _debug_log("API non-dict response | returning API Error for all")
            one = f'"{enabled_text}<br>{error_text}"'
            return {n: one for n in node_list} if node_list else {"": one}

        alerts_by_node = data.get("alerts_by_node") or {}
        has_alerts = data.get("has_alerts", False)
        alerts = data.get("alerts", [])
        if not isinstance(alerts, list):
            alerts = []
        abn_keys = list(alerts_by_node.keys()) if isinstance(alerts_by_node, dict) else []
        print(f"[{product}] API OK 200 | has_alerts={has_alerts} | alerts_by_node keys={abn_keys}")

        _debug_log(f"API request={status_url} | has_alerts={has_alerts} | alerts_by_node keys={abn_keys} | alerts count={len(alerts)}")

        use_per_node = bool(node_list and isinstance(alerts_by_node, dict))
        result = {}

        def _snippet(s: str, n: int = 72) -> str:
            t = (s or "").replace("\n", " ").strip()
            return (t[:n] + "..") if len(t) > n else t

        if use_per_node:
            for node in node_list:
                node_key = str(node).strip()
                per = alerts_by_node.get(node_key) if node_key else None
                if isinstance(per, dict) and "alerts" in per:
                    has = per.get("has_alerts", False)
                    alist = per.get("alerts", [])
                    if not isinstance(alist, list):
                        alist = []
                    result[node] = _format_alert_html(enabled_text, has, alist, no_alerts_text, max_len=ALERT_MAX_LEN)
                    _debug_log(f"node={node} source=per_node has_alerts={has} alerts={len(alist)} snippet={_snippet(result[node])}")
                else:
                    result[node] = _format_alert_html(enabled_text, has_alerts, alerts, no_alerts_text, max_len=ALERT_MAX_LEN)
                    _debug_log(f"node={node} source=global_fallback has_alerts={has_alerts} snippet={_snippet(result[node])}")
        else:
            single = _format_alert_html(enabled_text, has_alerts, alerts, no_alerts_text, max_len=ALERT_MAX_LEN)
            _debug_log(f"source=global single snippet={_snippet(single)}")
            for node in node_list:
                result[node] = single
            if not node_list:
                result[""] = single

        return result

    except requests.exceptions.Timeout:
        import traceback
        _log_skywarn_api_error(
            f"{product} API timeout: {status_url}",
            body_snippet=traceback.format_exc()
        )
        _debug_log(f"API TIMEOUT request={status_url} | returning API Timeout for all nodes")
        one = f'"{enabled_text}<br><span style=\'color: #FF6600;\'>API Timeout</span>"'
        return {n: one for n in node_list} if node_list else {"": one}
    except requests.exceptions.ConnectionError as e:
        import traceback
        _log_skywarn_api_error(
            f"{product} API offline / connection refused: {status_url} | {e!r}",
            body_snippet=traceback.format_exc()
        )
        _debug_log(f"API CONNECTION ERROR request={status_url} | {e!r} | returning API Offline for all nodes")
        one = f'"{enabled_text}<br><span style=\'color: #FF6600;\'>API Offline</span>"'
        return {n: one for n in node_list} if node_list else {"": one}
    except Exception as e:
        import traceback
        _log_skywarn_api_error(
            f"{product} unexpected error: {e!r}",
            body_snippet=traceback.format_exc()
        )
        _debug_log(f"API ERROR request={status_url} | {e!r} | returning API Error for all nodes")
        one = f'"{enabled_text}<br>{error_text}"'
        return {n: one for n in node_list} if node_list else {"": one}

def _rpt_conf_exists():
    return os.path.isfile("/etc/asterisk/rpt.conf")


NODE_RE = re.compile(r"^[0-9]{1,8}$")


def clean_nodes(values):
    """Node numbers from [general] NODE, in order, without repeats.

    The dashboard admin can edit node_info.ini and the values reach the
    Asterisk CLI, so anything that is not a plain node number is dropped here.
    """
    found = []
    for value in values:
        text = str(value or "").strip()
        if not text:
            continue
        if not NODE_RE.fullmatch(text):
            print(f"[NodeStatus] Ignoring {text!r} in NODE: not a node number")
            continue
        if text not in found:
            found.append(text)
    return found


def alert_command(node, alert):
    """The Asterisk CLI command that sets ALERT, with quotes and backslashes escaped."""
    escaped = str(alert).rstrip("\n").replace("\\", "\\\\").replace('"', '\\"')
    return f'rpt set variable {node} ALERT="{escaped}"'


def update_node_variables(node, cpu_up, cpu_load, cpu_temp_dsp, wx, disk_usage, alert):
    """Update RPT variables for a node. Returns 'ok', 'skip_rpt', 'error_vars', or 'error_alert'."""
    if not NODE_RE.fullmatch(str(node)):
        print(f"Invalid Node {node!r}: not a node number")
        return "skip_rpt"
    # Match section headers: [546051] or [546051](node-main) etc. at line start
    check_node_command = ["grep", "-qE", rf"^[[:blank:]]*\[{re.escape(str(node))}\]([[:blank:]]*\([^)]*\))?[[:blank:]]*$", "/etc/asterisk/rpt.conf"]
    process_check = subprocess.run(check_node_command, capture_output=True, text=True)
    if process_check.returncode != 0:
        if process_check.returncode == 1:
            print(f"Invalid Node {node}: not found in /etc/asterisk/rpt.conf")
        else:
            err = (process_check.stderr or "Unknown error").strip()
            if "No such file" in err:
                pass  # Already logged once at start
            else:
                print(f"Error checking node {node} in /etc/asterisk/rpt.conf: {err}")
        return "skip_rpt"

    command = [
        "/usr/sbin/asterisk",
        "-rx",
        f"rpt set variable {node} cpu_up=\"{cpu_up}\" cpu_load={cpu_load} cpu_temp={cpu_temp_dsp} WX={wx} DISK={disk_usage}"
    ]
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        print(f"Error setting variables for node {node}: {result.stderr}")
        return "error_vars"
    print(f"Updated Variables Node {node} using rpt set variable")

    # Pass the alert as one argv entry; no shell ever sees it or the node number.
    result_alert = subprocess.run(
        ["/usr/sbin/asterisk", "-rx", alert_command(node, alert)],
        capture_output=True, text=True, check=False,
    )
    if result_alert.returncode != 0:
        print(f"Error setting ALERT for node {node}: return code {result_alert.returncode}")
        if result_alert.stderr:
            print(f"Stderr: {result_alert.stderr[:200]}")
        if result_alert.stdout:
            print(f"Stdout: {result_alert.stdout[:200]}")
        return "error_alert"
    print(f"Updated ALERT Node {node} using rpt set variable")
    return "ok"


if __name__ == "__main__":
    _debug_log_clear()
    config_file = os.environ.get("SMELITE_NODE_INFO") or "/etc/sm-elite/node_info.ini"

    if not os.path.exists(config_file):
        print(f"Error: Configuration file '{config_file}' not found.")
        exit(1)

    config = configparser.ConfigParser(interpolation=None)
    config.read(config_file)
    print(f"[NodeStatus] config={config_file}")

    nodes = config.get("general", "NODE", fallback="").split()
    wx_code = config.get("general", "WX_CODE", fallback="")
    wx_location = config.get("general", "WX_LOCATION", fallback="")
    wx_use_gps = _config_flag_yes(config.get("general", "WX_USE_GPS", fallback="no"))
    wx_use_gps = resolve_weather_gps(wx_use_gps, wx_code)
    temp_unit = config.get("general", "TEMP_UNIT", fallback="F")

    # Alerts come from SkywarnPlus-NG via [skywarnplus] MASTER_ENABLE / API_URL.
    master_enable = config.get("skywarnplus", "MASTER_ENABLE", fallback="no").strip()
    api_url = config.get("skywarnplus", "API_URL", fallback="http://localhost:8100").strip()

    print(f"[NodeStatus] API_URL={api_url!r} MASTER_ENABLE={master_enable!r} NODES={nodes}")

    cpu_up = get_uptime()
    cpu_load = get_cpu_load()
    cpu_temp_dsp = get_cpu_temperature(temp_unit)
    if wx_use_gps:
        print("[NodeStatus] WX_USE_GPS=yes or weather.ini location_source=gps")
    wx = get_weather(wx_code, wx_location, use_gps=wx_use_gps)
    disk_usage_info = get_disk_usage()

    node_list = clean_nodes(nodes)

    if not node_list:
        _debug_log("exit early: no nodes configured")
        print("No nodes specified in the configuration file.")
        exit(0)

    if not _rpt_conf_exists():
        _debug_log(f"exit early: no rpt.conf | nodes={node_list}")
        print("[NodeStatus] /etc/asterisk/rpt.conf not found; cannot update any node variables.")
        print(f"[NodeStatus] Summary: all {len(node_list)} node(s) skipped (no rpt.conf)")
        exit(0)

    print(f"[NodeStatus] Updating {len(node_list)} node(s): {', '.join(node_list)}")
    alerts_map = get_alerts_from_api(api_url, master_enable, nodes=node_list)
    default_alert = alerts_map.get(node_list[0], "") if node_list else ""

    def _snippet(s: str, n: int = 72) -> str:
        t = (s or "").replace("\n", " ").strip()
        return (t[:n] + "..") if len(t) > n else t

    summary = []
    for node in node_list:
        a = alerts_map.get(node)
        b = alerts_map.get("")
        alert = a or b or default_alert
        if a:
            src = "map[node]"
        elif b:
            src = "map['']"
        else:
            src = "default_alert"
        if isinstance(alert, str) and alert.startswith('"') and alert.endswith('"'):
            alert = alert[1:-1]
        _debug_log(f"WRITE node={node} source={src} len={len(alert)} snippet={_snippet(alert)}")
        status = update_node_variables(node, cpu_up, cpu_load, cpu_temp_dsp, wx, disk_usage_info, alert)
        _debug_log(f"WRITE node={node} status={status}")
        if status == "ok":
            summary.append(f"{node} OK")
        elif status == "skip_rpt":
            summary.append(f"{node} skipped (not in rpt.conf)")
        elif status == "error_vars":
            summary.append(f"{node} error (vars)")
        else:
            summary.append(f"{node} error (ALERT)")

    print(f"[NodeStatus] Summary: {' | '.join(summary)}")
    _debug_log(f"run complete | summary={' | '.join(summary)}")
    exit(0)

