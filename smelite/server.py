"""HTTP and WebSocket API for the dashboard."""

from __future__ import annotations

import asyncio
import csv
import io
import json
import logging
import os
import re
import shutil
import socket
import time
from collections.abc import Awaitable, Callable
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

from aiohttp import BodyPartReader, WSCloseCode, WSMsgType, web

from . import __version__, backup, themes
from .actions import DONE, FAILED, REFUSED, RESULTS, UNKNOWN_USERNAME
from .admin import ASTERISK_ACTIONS, POWER_ACTIONS, AdminError
from .ami import AmiError
from .astdb import search_directory
from .auth import User, setup_code, setup_code_matches
from .commands import NODE_RE, CommandError, action_command, check_command, refuses_advanced
from .favorites import Favorite, add_favorite, list_files, load_file, remove_favorite, save_file
from .monitor import Engine
from .schedule import ACTIONS as SCHEDULE_ACTIONS, Job, validate
from .sessions import CLASSES as SESSION_CLASSES, PRIVATE as SESSION_PRIVATE, STATES as SESSION_STATES, public_view
from .sessions import Private as SessionPrivate
from .statspage import stats_on, stats_page
from .verbs import UNDO_SECONDS, Change, Verbs
from . import sysinfo
from . import limited_view  # Fork feature (public limited)
from .limit_key import limit_key  # Fork fix (per-network limits)
from .sounds import MAX_UPLOAD_BYTES, SCOPES

log = logging.getLogger("smelite")

SCOPE_LABELS = {"local": "this node only", "links": "node and links"}
ADMIN_ACTION_LABELS = {
    "reload": "reload Asterisk",
    "rpt_restart": "restart app_rpt",
    "asterisk_restart": "restart Asterisk",
    "reboot": "reboot server",
    "poweroff": "shut down server",
}
COOKIE = "smelite"
SECURE_COOKIE = "__Secure-smelite"
WEB = Path(__file__).resolve().parent.parent / "web"
ICONS = {
    "favicon.svg": "image/svg+xml",
    "favicon.ico": "image/x-icon",
    "apple-touch-icon.png": "image/png",
}


def create_app(engine: Engine) -> web.Application:
    app = web.Application(middlewares=[forwarded, headers, guard])
    app["engine"] = engine
    app.on_startup.append(_start)
    app.on_shutdown.append(_close_sockets)
    app.on_cleanup.append(_stop)
    app.router.add_get("/", index)
    app.router.add_get("/api/bootstrap", bootstrap)
    app.router.add_get("/api/health", health)
    app.router.add_post("/api/setup", setup)
    app.router.add_post("/api/login", login)
    app.router.add_post("/api/logout", logout)
    app.router.add_get("/api/users", users_list)
    app.router.add_post("/api/users", users_create)
    app.router.add_post("/api/users/{name}", users_update)
    app.router.add_delete("/api/users/{name}", users_delete)
    app.router.add_post("/api/account/password", account_password)
    app.router.add_post("/api/site/theme", site_theme_set)
    app.router.add_post("/api/site/disconnect-first", site_disconnect_first_set)
    app.router.add_get("/api/actions", actions_list)
    # Fork feature (action log): CSV download.
    app.router.add_get("/api/actions.csv", actions_csv)
    app.router.add_get("/api/favorites", favorites_get)
    app.router.add_post("/api/favorites", favorites_add)
    app.router.add_delete("/api/favorites", favorites_delete)
    app.router.add_post("/api/favorites/watch", favorites_watch)
    app.router.add_get("/api/heard", heard)
    # Fork feature (daily totals).
    app.router.add_get("/api/totals", totals)
    app.router.add_get("/api/sessions", sessions_list)
    app.router.add_get("/api/sessions.csv", sessions_csv)
    app.router.add_get("/api/stats", stats_page)
    app.router.add_get("/api/directory", directory_search)
    app.router.add_get("/api/access", access_get)
    app.router.add_post("/api/access", access_post)
    app.router.add_get("/api/admin", admin_info)
    app.router.add_get("/api/admin/file", admin_file_get)
    app.router.add_post("/api/admin/file", admin_file_save)
    app.router.add_get("/api/admin/log", admin_log)
    app.router.add_get("/api/admin/backups", admin_backups)
    app.router.add_get("/api/admin/backup", admin_backup_compare)
    app.router.add_post("/api/admin/restore", admin_restore)
    app.router.add_post("/api/admin/action", admin_action)
    app.router.add_post("/api/admin/settings-backup", settings_backup)
    app.router.add_post("/api/admin/settings-inspect", settings_inspect)
    app.router.add_post("/api/admin/settings-restore", settings_restore)
    app.router.add_get("/api/sounds", sounds_get)
    app.router.add_post("/api/sounds/speak", sounds_speak)
    app.router.add_post("/api/sounds/play", sounds_play)
    app.router.add_post("/api/sounds/save", sounds_save)
    app.router.add_post("/api/sounds/upload", sounds_upload)
    app.router.add_post("/api/sounds/delete", sounds_delete)
    app.router.add_get("/api/dvswitch", dvswitch_get)
    app.router.add_post("/api/dvswitch/mode", dvswitch_mode)
    app.router.add_post("/api/dvswitch/tune", dvswitch_tune)
    app.router.add_post("/api/dvswitch/restart", dvswitch_restart)
    app.router.add_get("/api/system", system_info)
    app.router.add_get("/api/system/database", system_database)
    app.router.add_get("/api/schedule", schedule_get)
    app.router.add_post("/api/schedule", schedule_add)
    app.router.add_post("/api/schedule/{id}", schedule_update)
    app.router.add_put("/api/schedule/{id}", schedule_edit)
    app.router.add_delete("/api/schedule/{id}", schedule_delete)
    app.router.add_post("/api/schedule/{id}/run", schedule_run)
    app.router.add_get("/api/commands", commands_list)
    app.router.add_post("/api/command", command)
    # Fork feature (manager verbs).
    for path, handler in VERB_ROUTES.items():
        app.router.add_post(path, handler)
    app.router.add_get("/ws", websocket)
    for name in ICONS:
        app.router.add_get(f"/{name}", icon)
    # Fork feature (site stylesheet): custom.css and its fonts.
    add_site_routes(app)
    if (WEB / "css").is_dir():
        app.router.add_static("/css", WEB / "css")
        app.router.add_static("/js", WEB / "js")
    return app


async def _start(app: web.Application) -> None:
    engine: Engine = app["engine"]
    await engine.start()
    if _setup_code_required(engine) and engine.auth.user_count() == 0:
        path = _setup_code_path(engine)
        setup_code(path)
        log.warning("No accounts yet. Create the admin account with the setup code in %s", path)


def _setup_code_path(engine: Engine) -> Path:
    return engine.settings.data_dir / "setup-code"


def _setup_code_required(engine: Engine) -> bool:
    return not engine.settings.demo


async def _close_sockets(app: web.Application) -> None:
    for client in list(app["engine"].hub.clients):
        await client.close(code=WSCloseCode.GOING_AWAY, message=b"server restarting")


async def _stop(app: web.Application) -> None:
    await app["engine"].close()


def _session_tokens(request: web.Request) -> list[str]:
    """Our cookie values, read without trusting other cookies on the host.

    Browsers send every cookie for the address regardless of port, and one
    malformed cookie from another app makes the stdlib parser drop the rest.
    """
    tokens = []
    for header in request.headers.getall("Cookie", []):
        for part in header.split(";"):
            name, _, value = part.strip().partition("=")
            if name == _cookie_name(request) and value:
                tokens.append(value.strip('"'))
    return tokens


def _session_user(engine: Engine, request: web.Request):
    for token in _session_tokens(request):
        user = engine.auth.user_for_token(token)
        if user is not None:
            request["token"] = token
            return user
    return None


@web.middleware
async def forwarded(request: web.Request, handler):
    """Use the client's scheme and address when a trusted reverse proxy relays the request.

    The last X-Forwarded-For hop is the one our proxy added; earlier hops come
    from the client and can be forged.
    """
    if request.remote in request.app["engine"].settings.trusted_proxies:
        changes = {}
        proto = request.headers.get("X-Forwarded-Proto", "").split(",")[0].strip().lower()
        if proto in {"http", "https"}:
            changes["scheme"] = proto
        joined = ",".join(request.headers.getall("X-Forwarded-For", []))
        hops = [hop.strip() for hop in joined.split(",") if hop.strip()]
        if hops:
            changes["remote"] = hops[-1]
        if changes:
            request = request.clone(**changes)
    return await handler(request)


def _cross_origin(request: web.Request) -> bool:
    """True when the browser says the request came from another site's page."""
    origin = request.headers.get("Origin")
    return bool(origin) and urlparse(origin).netloc != request.host


SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
    "X-Frame-Options": "SAMEORIGIN",
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: blob:; media-src 'self' data: blob:; connect-src 'self'; "
        "object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'self'"
    ),
}


@web.middleware
async def headers(request: web.Request, handler):
    """Browser hardening headers, also when the dashboard is reached without Apache."""
    try:
        response = await handler(request)
    except web.HTTPException as exc:
        exc.headers.update({key: value for key, value in SECURITY_HEADERS.items() if key not in exc.headers})
        raise
    if not response.prepared:
        for key, value in SECURITY_HEADERS.items():
            response.headers.setdefault(key, value)
    return response


@web.middleware
async def guard(request: web.Request, handler):
    engine: Engine = request.app["engine"]
    request["token"] = None
    request["user"] = _session_user(engine, request)
    if request.method in {"POST", "PUT", "DELETE", "PATCH"} or request.path == "/ws":
        if _cross_origin(request):
            return web.json_response({"error": "cross-origin request was rejected"}, status=403)
    if engine.settings.public == "none" and request.path.startswith("/api/"):
        open_paths = {"/api/bootstrap", "/api/health", "/api/login", "/api/setup"}
        if request.path not in open_paths and request["user"] is None:
            return web.json_response({"error": "login required"}, status=401)
    # Fork feature (public limited): connection history and favorites need a login with limited.
    if limited_view.needs_login(request):
        return web.json_response({"error": "login required"}, status=401)
    # Fork feature (action log): errors become responses here so a refused or failed write can be logged.
    try:
        response = await handler(request)
    except CommandError as exc:
        response = web.json_response({"error": str(exc)}, status=400)
    except ValueError as exc:
        response = web.json_response({"error": str(exc)}, status=400)
    except AmiError as exc:
        response = web.json_response({"error": f"Asterisk did not accept the request: {exc}"}, status=502)
    except web.HTTPException as exc:
        await _audit_unfinished(request, exc.status, exc)
        raise
    except Exception:
        await _audit_unfinished(request, 500, None)
        raise
    await _audit_unfinished(request, response.status, response)
    return response


async def _audit_unfinished(request: web.Request, status: int, reply: web.StreamResponse | None) -> None:
    """Fork feature (action log): log a refused (4xx) or failed (5xx) write the handler did not log itself.

    Visitors who are not logged in are left out, so anyone on the internet
    cannot fill the log or have their address kept by poking at the API.
    A problem here is logged and never changes the response.
    """
    if status < 400 or request.method not in {"POST", "PUT", "DELETE", "PATCH"}:
        return
    try:
        await _record_unfinished(request, status, reply)
    except Exception:
        log.exception("action log: could not record a %s on %s", status, request.path)


async def _record_unfinished(request: web.Request, status: int, reply: web.StreamResponse | None) -> None:
    """Log the refusal or failure under the name the handler logs a success by (``AUDIT_LABELS``)."""
    if request.get("user") is None or request.get("logged_unfinished"):
        return
    match = request.match_info
    if match.http_exception is not None or match.handler in UNAUDITED:
        return
    body: dict = {}
    if request.content_type == "application/json":
        try:
            loaded = await request.json()
        except Exception:
            loaded = None
        body = loaded if isinstance(loaded, dict) else {}
    label = AUDIT_LABELS.get(match.handler) or getattr(match.handler, "__name__", "request").replace("_", " ")
    if callable(label):
        label = label(body)
    target = body.get("target") or match.get("name") or (f"#{match['id']}" if "id" in match else "")
    _log(
        request, label,
        node=str(body.get("node") or ""),
        target=str(target),
        detail=_error_text(reply) or ("server error" if reply is None else f"HTTP {status}"),
        result=FAILED if status >= 500 else REFUSED,
    )


def _error_text(reply: web.StreamResponse | None) -> str:
    """The error message in a JSON error reply, or its plain text."""
    try:
        text = reply.text if reply is not None else None
    except (UnicodeDecodeError, AttributeError):
        return ""
    if not text:
        return ""
    try:
        data = json.loads(text)
    except ValueError:
        return text
    return str(data.get("error") or "") if isinstance(data, dict) else text


async def icon(request: web.Request) -> web.StreamResponse:
    name = request.path.rsplit("/", 1)[-1]
    path = WEB / name
    if name not in ICONS or not path.is_file():
        raise web.HTTPNotFound()
    return web.FileResponse(path, headers={"Content-Type": ICONS[name], "Cache-Control": "public, max-age=86400"})


# Fork feature (repeater strip): network.js and network.css hold the hub layout;
# (manager verbs) verbs.js and verbs.css its controls; (connection history) sessions.js its page;
# (stats page) statspage.js and stats.css; (popup close) popups.js and popups.css.
ASSETS = (
    "js/theme.js", "js/popups.js", "js/network.js", "js/verbs.js", "js/advanced.js", "js/sessions.js", "js/statspage.js", "js/drawer.js", "js/app.js",
    "css/app.css", "css/network.css", "css/verbs.css", "css/advanced.css", "css/stats.css", "css/popups.css", "css/drawer.css",
)


def _asset_version() -> str:
    stamps = [(WEB / name).stat().st_mtime_ns for name in ASSETS if (WEB / name).is_file()]
    return format(max(stamps, default=0), "x")


def index(request: web.Request) -> web.Response:
    page = WEB / "index.html"
    if not page.is_file():
        return web.Response(text="dashboard files are missing", status=500)
    version = _asset_version()
    html = page.read_text(encoding="utf-8")
    for name in ASSETS:
        html = html.replace(f'"{name}"', f'"{name}?v={version}"')
    # Fork feature (site stylesheet): linked after the app's CSS.
    html = _with_site_stylesheet(request, html)
    return web.Response(text=html, content_type="text/html", headers={"Cache-Control": "no-cache"})


# Fork feature (site stylesheet): a site's own CSS, linked after the app's when the
# file exists (no file, no change), plus fonts from a fonts/ folder beside it.
# Both are served from this origin; the CSP keeps the page from loading anything remote.
FONT_TYPES = {".woff2": "font/woff2", ".woff": "font/woff", ".ttf": "font/ttf", ".otf": "font/otf"}
FONT_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}")


def add_site_routes(app: web.Application) -> None:
    """Serve the site stylesheet and its fonts."""
    app.router.add_get("/site/custom.css", site_stylesheet)
    app.router.add_get("/site/fonts/{name}", site_font)


def _site_stylesheet_path(request: web.Request) -> Path | None:
    path = getattr(request.app["engine"].settings, "stylesheet", None)
    return path if path is not None and path.is_file() else None


def _with_site_stylesheet(request: web.Request, html: str) -> str:
    path = _site_stylesheet_path(request)
    if path is None:
        return html
    link = f'  <link rel="stylesheet" href="site/custom.css?v={path.stat().st_mtime_ns:x}">\n'
    return html.replace("</head>", link + "</head>", 1)


async def site_stylesheet(request: web.Request) -> web.StreamResponse:
    """The site's own CSS, when the file exists."""
    path = _site_stylesheet_path(request)
    if path is None:
        raise web.HTTPNotFound()
    return web.FileResponse(path, headers={"Content-Type": "text/css; charset=utf-8", "Cache-Control": "no-cache"})


async def site_font(request: web.Request) -> web.StreamResponse:
    """A font from the fonts folder beside the site stylesheet; only plain font file names."""
    name = request.match_info["name"]
    stylesheet = getattr(request.app["engine"].settings, "stylesheet", None)
    kind = FONT_TYPES.get(Path(name).suffix.lower())
    if stylesheet is None or kind is None or not FONT_NAME.fullmatch(name):
        raise web.HTTPNotFound()
    path = stylesheet.parent / "fonts" / name
    if not path.is_file():
        raise web.HTTPNotFound()
    return web.FileResponse(path, headers={"Content-Type": kind, "Cache-Control": "public, max-age=86400"})


def _user_payload(user) -> dict | None:
    if user is None:
        return None
    return {
        "name": user.name,
        "role": user.role,
        "nodes": list(user.nodes) if user.nodes else None,
    }


async def bootstrap(request: web.Request) -> web.Response:
    engine: Engine = request.app["engine"]
    settings = engine.settings
    files = list_files(settings.favorites_dir)
    nodes = []
    for node in settings.nodes:
        if not node.menu:
            continue
        # Fork feature (node roles): each node's role, label and operator, and config order once roles are set.
        nodes.append({"id": node.node, "system": node.system, "voters": node.voters, "extras": node.extras})
        for extra in node.extras:
            nodes.append({"id": extra, "system": node.system, "voters": [], "extras": []})
    for item in nodes:
        item.update(asdict(settings.node_info(item["id"])))
        # Fork feature (site tag): our own hubs and repeaters (a role, no operator tag) carry the site's tag.
        if settings.site_tag and item["role"] and not item["operator"]:
            item["site_tag"] = settings.site_tag
    nodes.sort(key=lambda item: settings.display_key(item["id"]))
    reply = {
        "title": settings.title,
        "callsign": settings.callsign,
        "location": settings.location,
        "welcome": settings.welcome,
        "demo": settings.demo,
        "public": settings.public,
        "needs_setup": engine.auth.user_count() == 0,
        "setup_code_file": (
            str(_setup_code_path(engine)) if _setup_code_required(engine) and engine.auth.user_count() == 0 else None
        ),
        "admin_tools": engine.admin.enabled,
        "dvswitch": [node for node in engine.dvswitch.nodes() if node in settings.monitored_ids()],
        "user": _user_payload(request["user"]),
        "nodes": nodes,
        # Fork feature (node roles): whether the hub layout is on.
        "network": settings.has_roles(),
        "sessions": engine.sessions is not None,
        "stats_page": engine.daily is not None and stats_on(settings),
        "groups": [
            # Fork feature (node roles): config order once roles are set.
            {"name": group.name, "nodes": sorted(group.nodes, key=settings.display_key), "system": group.system}
            for group in settings.groups
        ],
        "favorites": files,
        # Fork fix (command templates): raw templates go to operator accounts and admins only.
        "commands": _command_items(settings) if _require(request, "operator") else [],
        "site_theme": _site_theme(engine),
        "disconnect_first_default": _disconnect_first_default(engine),
    }
    # Fork feature (repeater tile figures): today's counters, as the socket sends them, so tiles show them at once.
    today = engine.today_counters(time.time()) if limited_view.may_see_activity(request) else None
    if today is not None:
        reply["today"] = today
    # Fork feature (public limited): with limited, someone who isn't logged in gets no operator tags or setup facts.
    return web.json_response(limited_view.trim_bootstrap(request, reply))


def _site_theme(engine: Engine) -> dict | None:
    raw = engine.auth.get_setting("theme")
    if not raw:
        return None
    try:
        return themes.clean(json.loads(raw))
    except ValueError:
        return None


def _disconnect_first_default(engine: Engine) -> bool:
    raw = (engine.auth.get_setting("disconnect_first") or "").strip().lower()
    return raw in {"1", "true", "yes", "on"}


async def site_theme_set(request: web.Request) -> web.Response:
    if _require(request, "admin") is None:
        return web.json_response({"error": "admin required"}, status=401)
    engine: Engine = request.app["engine"]
    body = await _json(request)
    theme = themes.clean(body.get("theme"))
    engine.auth.set_setting("theme", None if theme is None else json.dumps(theme))
    _log(request, "set site theme", detail=themes.label(theme))
    return web.json_response({"site_theme": theme})


async def site_disconnect_first_set(request: web.Request) -> web.Response:
    if _require(request, "admin") is None:
        return web.json_response({"error": "admin required"}, status=401)
    engine: Engine = request.app["engine"]
    body = await _json(request)
    enabled = bool(body.get("enabled"))
    engine.auth.set_setting("disconnect_first", "yes" if enabled else "no")
    _log(request, "set disconnect first default", detail="on" if enabled else "off")
    return web.json_response({"disconnect_first_default": enabled})


def _host_facts() -> dict:
    """Vitals for the dashboard host (the top-bar pill), not remote AllStar nodes.

    Temp uses the same hwmon/thermal_zone0 path as the node-status updater so a
    single-box install does not show two different sensors. Disk percent is an
    integer like ``df`` Use%% on ``/``.
    """
    facts: dict = {}
    load_path = Path("/proc/loadavg")
    if load_path.is_file():
        facts["load"] = load_path.read_text(encoding="utf-8").split()[:3]
    temp_c = sysinfo.cpu_temp_c()
    if temp_c is not None:
        facts["temp_c"] = temp_c
    usage = shutil.disk_usage("/")
    facts["disk_free_gb"] = round(usage.free / 1024**3, 1)
    facts["disk_pct"] = round(100 * usage.used / usage.total) if usage.total else None
    # Fork fix (machine stats in the header pill): uptime and levels for the pill's detail.
    uptime = Path("/proc/uptime")
    if uptime.is_file():
        facts["uptime"] = float(uptime.read_text(encoding="utf-8").split()[0])
    facts["cores"] = os.cpu_count() or 1
    facts["levels"] = sysinfo.health_levels(facts)
    return facts


async def health(request: web.Request) -> web.Response:
    engine: Engine = request.app["engine"]
    reply = {
        "ok": True,
        "demo": engine.settings.demo,
        "watching": sorted(engine.hub.wanted()),
    }
    # Fork fix (public none): the login screen needs ok/demo/watching, not the machine's vitals.
    # Fork feature (public limited): nor does someone who isn't logged in with limited.
    if limited_view.may_see_host(request):
        reply["host"] = _host_facts()
    return web.json_response(reply)


FAILURE_WINDOW = 300
FAILURE_LIMIT = 8
# Fork feature (action log): the most of a typed login name kept, the longest name USERNAME_RE accepts.
TYPED_NAME_LIMIT = 32


def _recent_failures(engine: Engine, peer: str, now: float) -> list[float]:
    """Failed attempts from ``peer`` in the last five minutes; stale peers are dropped."""
    failures = engine.login_failures
    for other in [key for key, stamps in failures.items() if not stamps or now - stamps[-1] >= FAILURE_WINDOW]:
        failures.pop(other, None)
    return [stamp for stamp in failures.get(peer, []) if now - stamp < FAILURE_WINDOW]


def _reserve_attempt(engine: Engine, peer: str, now: float) -> bool:
    """Count an attempt as failed before checking it, or refuse when the peer is at the limit.

    The check and the write happen with no await between them, so requests
    that verify at the same time each take their own slot. A right password
    gives its own slot back with _release_attempt.
    """
    recent = _recent_failures(engine, peer, now)
    if len(recent) >= FAILURE_LIMIT:
        return False
    engine.login_failures[peer] = recent + [now]
    return True


def _release_attempt(engine: Engine, peer: str, now: float) -> None:
    """Give back a slot taken by _reserve_attempt once the password proved right."""
    stamps = engine.login_failures.get(peer)
    if stamps and now in stamps:
        stamps.remove(now)


def _new_lockout(engine: Engine, peer: str, now: float) -> bool:
    """Fork feature (action log): whether a refused login starts a new lockout, so each one is logged once.

    While ``peer`` is locked out no attempt is let through, so a lockout already
    logged after its newest attempt is the same one.
    """
    logged = engine.login_lockouts
    for other in [key for key, stamp in logged.items() if now - stamp >= FAILURE_WINDOW]:
        logged.pop(other)
    newest = max(engine.login_failures.get(peer, []), default=0.0)
    if peer in logged and logged[peer] >= newest:
        return False
    logged[peer] = now
    return True


def _cookie_name(request: web.Request) -> str:
    """HTTPS and plain HTTP on the same host keep separate sessions.

    Cookies ignore the port, and a browser will not let an http:// page
    replace a Secure cookie, so a shared name breaks login on one of them.
    """
    return SECURE_COOKIE if request.secure else COOKIE


def _set_cookie(response: web.Response, request: web.Request, token: str) -> None:
    response.set_cookie(
        _cookie_name(request), token, max_age=12 * 3600, httponly=True, samesite="Lax", secure=request.secure, path="/",
    )


async def setup(request: web.Request) -> web.Response:
    engine: Engine = request.app["engine"]
    if engine.auth.user_count() != 0:
        return web.json_response({"error": "setup is already complete"}, status=409)
    body = await _json(request)
    if _setup_code_required(engine):
        # Fork fix (per-network limits): attempts count per IPv6 /64 (arakasi1/sm-elite#64).
        peer = limit_key(request.remote or "local")
        now = time.time()
        recent = _recent_failures(engine, peer, now)
        if len(recent) >= FAILURE_LIMIT:
            return web.json_response({"error": "too many attempts; wait a few minutes"}, status=429)
        if not setup_code_matches(_setup_code_path(engine), str(body.get("code") or "")):
            engine.login_failures[peer] = recent + [now]
            return web.json_response({"error": "that setup code is not right"}, status=403)
    name = str(body.get("username") or "").strip()
    password = str(body.get("password") or "")
    engine.auth.create_user(name, password, "admin")
    _setup_code_path(engine).unlink(missing_ok=True)
    log.warning("setup: created admin account %s", name)
    _log(request, "create admin account", user=name)
    user = engine.auth.get_user(name)
    token = engine.auth.create_session(user)
    response = web.json_response({"user": _user_payload(user)})
    _set_cookie(response, request, token)
    return response


async def login(request: web.Request) -> web.Response:
    engine: Engine = request.app["engine"]
    # Fork fix (per-network limits): attempts count per IPv6 /64; the action log keeps the full address.
    peer = limit_key(request.remote or "local")
    now = time.time()
    if not _reserve_attempt(engine, peer, now):
        # Fork feature (action log): a lockout is logged with the address, once rather than per request.
        if _new_lockout(engine, peer, now):
            _log(request, "login locked out", detail="too many login attempts", result=REFUSED)
        return web.json_response({"error": "too many login attempts"}, status=429)
    body = await _json(request)
    name = str(body.get("username") or "").strip()
    user = await engine.auth.verify_async(name, str(body.get("password") or ""))
    if user is None:
        known = engine.auth.get_user(name) is not None
        # Fork feature (action log): a failed login is logged as failed, with the name as typed (no longer than a
        # real one), known or not.
        _log(request, "login failed", user=name[:TYPED_NAME_LIMIT], detail="" if known else UNKNOWN_USERNAME,
             result=FAILED)
        return web.json_response({"error": "login failed"}, status=401)
    _release_attempt(engine, peer, now)
    _log(request, "log in", user=user.name)
    token = engine.auth.create_session(user)
    response = web.json_response({"user": _user_payload(user)})
    _set_cookie(response, request, token)
    return response


async def logout(request: web.Request) -> web.Response:
    engine: Engine = request.app["engine"]
    if request["user"] is not None:
        _log(request, "log out")
    engine.auth.drop_session(request["token"])
    response = web.json_response({"ok": True})
    response.del_cookie(_cookie_name(request), path="/", secure=request.secure)
    return response


def _log(request: web.Request, action: str, *, user: str | None = None, result: str = DONE, **fields: str) -> None:
    """Record an action from a handler. Pass ``result=REFUSED`` or ``FAILED`` when it did not happen.

    Fork feature (action log): the result. Handlers that return or raise an error without calling this get a refused
    or failed row from ``guard`` instead.
    """
    if user is None:
        user = request["user"].name if request["user"] is not None else ""
    if result != DONE:
        request["logged_unfinished"] = True
    request.app["engine"].record(user, action, peer=request.remote or "", result=result, **fields)


def _require(request: web.Request, role: str):
    user = request["user"]
    if user is None or not user.allows(role):
        return None
    return user


# Fork feature (action log): filters, choices for the page's lists, and CSV.

def _hours_since(request: web.Request) -> float | None:
    """The time ``hours`` in the query string reaches back to, or None when it is not given."""
    query = request.query
    if not query.get("hours"):
        return None
    try:
        hours = float(query["hours"])
    except ValueError as exc:
        raise ValueError("hours must be a number") from exc
    if not 0 < hours < 1e6:
        raise ValueError("hours must be above zero")
    return time.time() - hours * 3600


def _action_filters(request: web.Request) -> dict:
    """The action log filters in the query string: hours back, user, action, node, result, and search words."""
    query = request.query
    filters: dict = {"query": query.get("q", "")[:200]}
    if query.get("hours"):
        filters["since"] = _hours_since(request)
    for key in ("user", "action", "node", "result"):
        if key in query:
            filters[key] = query[key]
    if filters.get("result") not in (None, *RESULTS):
        raise ValueError(f"result must be one of {', '.join(RESULTS)}")
    return filters


async def actions_list(request: web.Request) -> web.Response:
    if _require(request, "admin") is None:
        return web.json_response({"error": "admin required"}, status=401)
    engine: Engine = request.app["engine"]
    if engine.actions is None:
        return web.json_response({"items": [], "keep_days": 0, "choices": {"users": [], "actions": [], "nodes": []}})
    # Fork feature (action log): filters, and the choices for the page's lists.
    try:
        limit = int(request.query.get("limit", "200"))
        before = float(request.query["before"]) if request.query.get("before") else None
        before_id = int(request.query["before_id"]) if request.query.get("before_id") else None
    except ValueError as exc:
        raise ValueError("limit, before and before_id must be numbers") from exc
    filters = _action_filters(request)
    items = engine.actions.recent(limit, before, before_id, **filters)
    return web.json_response({
        "items": items,
        "keep_days": engine.actions.keep_days,
        "choices": engine.actions.choices(filters.get("since")),
    })


CSV_COLUMNS = ("time", "user", "action", "result", "node", "target", "detail", "from")


def _csv_cell(value: str) -> str:
    """Text a spreadsheet will show as typed rather than run as a formula."""
    return "'" + value if value[:1] in ("=", "+", "-", "@", "\t", "\r") else value


async def actions_csv(request: web.Request) -> web.Response:
    """The action log entries matching the page's filters, as CSV (admins only)."""
    if _require(request, "admin") is None:
        return web.json_response({"error": "admin required"}, status=401)
    engine: Engine = request.app["engine"]
    filters = _action_filters(request)
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(CSV_COLUMNS)
    for row in engine.actions.export(**filters) if engine.actions is not None else []:
        when = datetime.fromtimestamp(row["at"]).astimezone().isoformat(timespec="seconds")
        fields = (row["user"], row["action"], row["result"], row["node"], row["target"], row["detail"], row["peer"])
        writer.writerow([when, *(_csv_cell(value) for value in fields)])
    name = f"sm-elite-action-log-{time.strftime('%Y%m%d-%H%M')}.csv"
    return web.Response(
        text=out.getvalue(),
        content_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"},
    )


async def users_list(request: web.Request) -> web.Response:
    if _require(request, "admin") is None:
        return web.json_response({"error": "admin required"}, status=401)
    return web.json_response({"users": request.app["engine"].auth.list_users()})


async def users_create(request: web.Request) -> web.Response:
    if _require(request, "admin") is None:
        return web.json_response({"error": "admin required"}, status=401)
    body = await _json(request)
    nodes = _nodes_field(body)
    name = str(body.get("username") or "").strip()
    role = str(body.get("role") or "operator")
    request.app["engine"].auth.create_user(name, str(body.get("password") or ""), role, nodes or None)
    _log(request, "add user", target=name, detail=f"{role}, {'nodes ' + ', '.join(map(str, nodes)) if nodes else 'all nodes'}")
    return web.json_response({"ok": True})


def _nodes_field(body: dict) -> list[str] | None:
    nodes = body.get("nodes")
    if isinstance(nodes, str):
        nodes = [part.strip() for part in nodes.split(",") if part.strip()]
    if nodes is not None and not isinstance(nodes, list):
        raise ValueError("node limit must be a list of node numbers")
    return nodes or None


async def users_update(request: web.Request) -> web.Response:
    if _require(request, "admin") is None:
        return web.json_response({"error": "admin required"}, status=401)
    engine: Engine = request.app["engine"]
    name = request.match_info["name"]
    current = engine.auth.get_user(name)
    if current is None:
        return web.json_response({"error": "user was not found"}, status=404)
    body = await _json(request)
    role = str(body.get("role") or current.role)
    nodes = _nodes_field(body) if "nodes" in body else list(current.nodes or []) or None
    admins = [item for item in engine.auth.list_users() if item["role"] == "admin"]
    if current.role == "admin" and role != "admin" and len(admins) == 1:
        return web.json_response({"error": "the last admin must stay an admin"}, status=400)
    password = str(body.get("password") or "")
    keep_token = request["token"] if name == request["user"].name else None
    engine.auth.update_user(name, role, nodes, password, keep_token=keep_token)
    changes = [role, f"nodes {', '.join(map(str, nodes))}" if nodes else "all nodes"]
    if password:
        changes.append("password reset")
    _log(request, "edit user", target=name, detail=", ".join(changes))
    return web.json_response({"ok": True})


async def account_password(request: web.Request) -> web.Response:
    engine: Engine = request.app["engine"]
    user = request["user"]
    if user is None:
        return web.json_response({"error": "login required"}, status=401)
    peer = limit_key(request.remote or "local")  # Fork fix (per-network limits)
    now = time.time()
    if not _reserve_attempt(engine, peer, now):
        return web.json_response({"error": "too many attempts; wait a few minutes"}, status=429)
    body = await _json(request)
    if await engine.auth.verify_async(user.name, str(body.get("current") or "")) is None:
        return web.json_response({"error": "your current password is not right"}, status=403)
    _release_attempt(engine, peer, now)
    engine.auth.set_password(user.name, str(body.get("password") or ""), keep_token=request["token"])
    _log(request, "change password")
    return web.json_response({"ok": True})


async def users_delete(request: web.Request) -> web.Response:
    actor = _require(request, "admin")
    if actor is None:
        return web.json_response({"error": "admin required"}, status=401)
    engine: Engine = request.app["engine"]
    name = request.match_info["name"]
    users = engine.auth.list_users()
    admins = [item for item in users if item["role"] == "admin"]
    if len(admins) == 1 and admins[0]["name"] == name:
        return web.json_response({"error": "the last admin cannot be removed"}, status=400)
    engine.auth.delete_user(name)
    _log(request, "remove user", target=name)
    return web.json_response({"ok": True})


def _favorite_view(engine: Engine, item: Favorite) -> dict:
    row = engine.directory.rows.get(item.node or "", {})
    return {
        "label": item.label,
        "node": item.node,
        "header": item.header,
        "only": None if item.section == "general" else item.section,
        "call": row.get("call", ""),
        "detail": row.get("desc", ""),
        "location": row.get("location", ""),
    }


async def favorites_get(request: web.Request) -> web.Response:
    engine: Engine = request.app["engine"]
    if engine.settings.public == "none" and request["user"] is None:
        return web.json_response({"error": "login required"}, status=401)
    name = request.query.get("file") or engine.favorite_file
    try:
        items = load_file(engine.settings.favorites_dir, name)
    except FileNotFoundError:
        return web.json_response({"error": "favorites file was not found"}, status=404)
    except ValueError as exc:
        return web.json_response({"error": str(exc)}, status=400)
    return web.json_response({
        "file": name,
        "items": [_favorite_view(engine, item) for item in items],
        "stats": {node: engine.hub.activities.get(node) for node in (item.node for item in items if item.node) if node in engine.hub.activities},
    })


async def favorites_add(request: web.Request) -> web.Response:
    if _require(request, "operator") is None:
        return web.json_response({"error": "operator required"}, status=401)
    engine: Engine = request.app["engine"]
    body = await _json(request)
    name = str(body.get("file") or engine.favorite_file)
    try:
        items = load_file(engine.settings.favorites_dir, name)
    except FileNotFoundError:
        items = []
    node = str(body.get("node") or "").strip()
    items = add_favorite(items, node, str(body.get("label") or ""))
    try:
        save_file(engine.settings.favorites_dir, name, items)
    except OSError as exc:
        return web.json_response({"error": f"could not save {name}: {exc.strerror or exc}"}, status=500)
    _log(request, "add favorite", target=node, detail=name)
    return web.json_response({"ok": True})


async def favorites_delete(request: web.Request) -> web.Response:
    if _require(request, "operator") is None:
        return web.json_response({"error": "operator required"}, status=401)
    engine: Engine = request.app["engine"]
    body = await _json(request)
    name = str(body.get("file") or engine.favorite_file)
    try:
        items = load_file(engine.settings.favorites_dir, name)
    except FileNotFoundError:
        return web.json_response({"error": "favorites file was not found"}, status=404)
    node = str(body.get("node") or "").strip()
    items = remove_favorite(items, node)
    save_file(engine.settings.favorites_dir, name, items)
    _log(request, "remove favorite", target=node, detail=name)
    return web.json_response({"ok": True})


async def favorites_watch(request: web.Request) -> web.Response:
    engine: Engine = request.app["engine"]
    if engine.settings.public == "none" and request["user"] is None:
        return web.json_response({"error": "login required"}, status=401)
    body = await _json(request)
    name = str(body.get("file") or "favorites.ini")
    # Validate the name before the scanner follows it.
    try:
        load_file(engine.settings.favorites_dir, name)
    except FileNotFoundError:
        return web.json_response({"error": "favorites file was not found"}, status=404)
    # The scanner is shared by every browser, so only operators may move it.
    if _require(request, "operator") is not None:
        engine.favorite_file = name
    return web.json_response({"ok": True, "file": name, "watching": engine.favorite_file})


async def heard(request: web.Request) -> web.Response:
    engine: Engine = request.app["engine"]
    known = set(engine.settings.monitored_ids())
    asked = [part.strip() for part in request.query.get("nodes", "").split(",") if part.strip()]
    nodes = [node for node in asked if node in known] if asked else sorted(known)
    try:
        limit = int(request.query.get("limit", "50"))
    except ValueError as exc:
        raise ValueError("limit must be a number") from exc
    kerchunks = request.query.get("kerchunks", "yes").strip().lower() not in {"no", "false", "0"}
    return web.json_response(engine.heard(nodes, limit, kerchunks=kerchunks))


async def totals(request: web.Request) -> web.Response:
    """Fork feature (daily totals): sums by day, week, month or year; ``from``/``to`` default to today."""
    engine: Engine = request.app["engine"]
    if engine.daily is None or not engine.settings.history_enabled:
        return web.json_response({"enabled": False})
    today = engine.daily.day(time.time())
    known = engine.settings.display_order()
    asked = [part.strip() for part in request.query.get("nodes", "").split(",") if part.strip()]
    unknown = [node for node in asked if node not in known]
    if unknown:
        raise ValueError(f"unknown node {unknown[0][:20]}")
    found = engine.daily.range(
        request.query.get("from", today),
        request.query.get("to", request.query.get("from", today)),
        request.query.get("by", "day"),
        [node for node in known if node in asked] if asked else known,
    )
    return web.json_response({"enabled": True, "timezone": engine.settings.timezone or _local_zone(), "today": today, **found})


# Fork feature (connection history): public like Last heard, but only operators and admins get IP addresses
# and ISPs, and an operator limited to some nodes only on those nodes' sessions.

SESSION_COLUMNS = (
    "connected", "disconnected", "seconds", "on", "node", "description", "class", "direction", "keyups",
    "talk_seconds",
)


def _session_filters(request: web.Request) -> dict:
    """The connection history filters: hours back, node it's on, class, active or ended, and search words."""
    engine: Engine = request.app["engine"]
    query = request.query
    filters: dict = {"query": query.get("q", "")[:200], "private": _sees_private(request)}
    if query.get("hours"):
        filters["since"] = _hours_since(request)
    if query.get("node"):
        if query["node"] not in engine.settings.monitored_ids():
            raise ValueError(f"unknown node {query['node'][:20]}")
        filters["node"] = query["node"]
    if query.get("class"):
        if query["class"] not in SESSION_CLASSES:
            raise ValueError(f"class must be one of {', '.join(SESSION_CLASSES)}")
        filters["cls"] = query["class"]
    if query.get("state"):
        if query["state"] not in SESSION_STATES:
            raise ValueError(f"state must be one of {', '.join(SESSION_STATES)}")
        filters["state"] = query["state"]
    return filters


def _sees_private(request: web.Request) -> SessionPrivate:
    """Whose IP and ISP the user sees: every session's, those on the nodes they may command, or none."""
    user = _require(request, "operator")
    if user is None:
        return False
    if user.allows("admin") or user.nodes is None:
        return True
    return frozenset(user.nodes)


async def sessions_list(request: web.Request) -> web.Response:
    """Fork feature (connection history): matching sessions, with IP addresses only for those who may see them."""
    engine: Engine = request.app["engine"]
    if engine.sessions is None:
        return web.json_response({"enabled": False, "items": []})
    try:
        limit = int(request.query.get("limit", "500"))
    except ValueError as exc:
        raise ValueError("limit must be a number") from exc
    filters = _session_filters(request)
    private = filters["private"]
    store = engine.session_store
    payload = {
        "enabled": True,
        "keep_days": store.keep_days,
        "private": bool(private),
        "total": store.count(**filters),
        "items": [public_view(item, private) for item in store.find(limit, **filters)],
    }
    if private:
        # Fork feature (ISP lookup): whether there is a database, for the ISP column and DB-IP's credit.
        isp = engine.sessions.isp
        payload["isp"] = isp is not None and isp.available()
    return web.json_response(payload)


async def sessions_csv(request: web.Request) -> web.Response:
    """Fork feature (connection history): every matching session as CSV, private fields as for the list."""
    engine: Engine = request.app["engine"]
    if engine.sessions is None:
        return web.json_response({"error": "connection history is off"}, status=404)
    filters = _session_filters(request)
    private = filters["private"]
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(SESSION_COLUMNS + (SESSION_PRIVATE if private else ()))

    def stamp(value: float | None) -> str:
        return "Active" if value is None else datetime.fromtimestamp(value).astimezone().isoformat(timespec="seconds")

    for item in engine.session_store.export(**filters):
        item = public_view(item, private)
        texts = (item["node"], item["remote"], item["desc"], item["class"], item["direction"])
        row = [stamp(item["connected"]), stamp(item["disconnected"]), item["seconds"], *(_csv_cell(text) for text in texts),
               item["keyups"], item["talk_seconds"]]
        writer.writerow(row + [_csv_cell(item.get(key) or "") for key in SESSION_PRIVATE if private])
    name = f"sm-elite-connections-{time.strftime('%Y%m%d-%H%M')}.csv"
    return web.Response(
        text=out.getvalue(),
        content_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"},
    )


def _local_zone() -> str:
    return datetime.now().astimezone().tzname() or ""


async def directory_search(request: web.Request) -> web.Response:
    if _require(request, "viewer") is None:
        raise web.HTTPUnauthorized(
            text=json.dumps({"error": "login required"}),
            content_type="application/json",
        )
    engine: Engine = request.app["engine"]
    query = request.query.get("q", "").strip()[:64]
    try:
        limit = max(1, min(int(request.query.get("limit", "25")), 100))
    except ValueError as exc:
        raise ValueError("limit must be a number") from exc
    if len(query) < 2:
        return web.json_response({"query": query, "items": [], "total": 0})
    rows = engine.directory.rows
    items, total = search_directory(rows, query, limit)
    for item in items:
        override = engine.settings.overrides.get(item["node"])
        if override:
            item["desc"] = override
    if len(query) >= 4 and NODE_RE.fullmatch(query) and query not in rows:
        items.insert(0, {"node": query, "call": "", "desc": engine.describe(query), "location": ""})
        total += 1
    return web.json_response({"query": query, "items": items, "total": total})


def _access_node(request: web.Request, local: str, role: str):
    """The user, when they hold ``role`` and may control ``local``."""
    engine: Engine = request.app["engine"]
    user = _require(request, role)
    if user is None:
        raise web.HTTPUnauthorized(text=json.dumps({"error": f"{role} required"}), content_type="application/json")
    if local not in engine.settings.monitored_ids() or not user.can_command(local):
        raise web.HTTPForbidden(text=json.dumps({"error": "not allowed on this node"}), content_type="application/json")
    return user


async def access_get(request: web.Request) -> web.Response:
    engine: Engine = request.app["engine"]
    local = request.query.get("node", "").strip()
    _access_node(request, local, "operator")
    lists = await engine.access_lists(local)
    return web.json_response({"node": local, "allow": lists["allowlist"], "deny": lists["denylist"]})


async def access_post(request: web.Request) -> web.Response:
    engine: Engine = request.app["engine"]
    body = await _json(request)
    local = str(body.get("node") or "").strip()
    _access_node(request, local, "admin")
    remote = str(body.get("target") or "").strip()
    which = str(body.get("list") or "")
    add = str(body.get("action") or "add") == "add"
    if add and remote == local:
        raise ValueError("a node cannot be listed against itself")
    comment = str(body.get("comment") or "")
    await engine.access_change(local, which, remote, comment, add)
    # Fork feature (action log): the same name a refusal is logged by.
    _log(request, _access_label(body), node=local, target=remote, detail=comment if add else "")
    detail = ""
    if add and which.startswith("deny") and body.get("disconnect"):
        linked = {str(conn.get("node")) for conn in (engine.hub.snapshots.get(local) or {}).get("conns", [])}
        if remote in linked:
            detail = await engine.run_command(action_command("disconnect", local, remote), local)
            _log(request, "disconnect", node=local, target=remote, detail="denied while linked")
    lists = await engine.access_lists(local)
    return web.json_response({"node": local, "allow": lists["allowlist"], "deny": lists["denylist"], "detail": detail})


async def sounds_get(request: web.Request) -> web.Response:
    engine: Engine = request.app["engine"]
    user = _require(request, "operator")
    if user is None:
        raise web.HTTPUnauthorized(text=json.dumps({"error": "operator required"}), content_type="application/json")
    # Fork feature (Advanced drawer): built up, so a hub can say the root helper is off.
    reply = {
        "tts": engine.sounds.tts_ready(),
        "voices": engine.sounds.voices(),
        "library": engine.sounds.library(),
        "max_chars": engine.sounds.max_chars,
        "can_save": user.allows("admin"),
        "can_upload": user.allows("admin") and engine.sounds.upload_ready(),
        "max_upload_mb": MAX_UPLOAD_BYTES // (1024 * 1024),
    }
    if engine.settings.has_roles() and user.allows("admin"):
        # Fork feature (Advanced drawer): a hub may run without the root helper
        # ([admin] enabled = no), so the hub menu's Announce offers only what plays.
        helper = engine.admin.enabled and await engine.admin.check()
        reply.update(helper=helper, can_save=helper, can_upload=helper and reply["can_upload"])
    return web.json_response(reply)


async def sounds_speak(request: web.Request) -> web.Response:
    engine: Engine = request.app["engine"]
    body = await _json(request)
    local = str(body.get("node") or "").strip()
    user = _access_node(request, local, "operator")
    scope = str(body.get("scope") or "local")
    if scope not in SCOPES:
        raise ValueError("pick where to play it")
    text = str(body.get("text") or "")
    polite = _polite(body)
    path, seconds = await engine.sounds.speak(text, str(body.get("voice") or ""))
    played = await engine.play_sound(local, path, scope, user.name, polite=polite, label="speech")
    _log(request, "speak", node=local, target=SCOPE_LABELS.get(scope, scope), detail=_waiting_note(text, played))
    return web.json_response({"ok": True, "seconds": seconds, "waiting": not played})


def _polite(body: dict) -> bool:
    mode = str(body.get("mode") or "priority")
    if mode not in ("polite", "priority"):
        raise ValueError("pick polite or priority")
    return mode == "polite"


def _waiting_note(detail: str, played: bool) -> str:
    return detail if played else f"{detail} · waiting for the node to clear"


async def sounds_play(request: web.Request) -> web.Response:
    engine: Engine = request.app["engine"]
    body = await _json(request)
    local = str(body.get("node") or "").strip()
    user = _access_node(request, local, "operator")
    name = str(body.get("name") or "")
    scope = str(body.get("scope") or "local")
    polite = _polite(body)
    path = engine.sounds.resolve(name)
    played = await engine.play_sound(local, path, scope, user.name, polite=polite, label=name)
    _log(request, "play sound", node=local, target=SCOPE_LABELS.get(scope, scope), detail=_waiting_note(name, played))
    return web.json_response({"ok": True, "waiting": not played})


async def sounds_save(request: web.Request) -> web.Response:
    engine: Engine = request.app["engine"]
    if _require(request, "admin") is None:
        raise web.HTTPForbidden(text=json.dumps({"error": "admin required"}), content_type="application/json")
    body = await _json(request)
    entry = await engine.sounds.save(
        str(body.get("name") or "").strip(), str(body.get("text") or ""), str(body.get("voice") or ""),
    )
    log.warning("sound: %s saved %s", request["user"].name, entry["name"])
    _log(request, "save sound", target=entry["name"], detail=str(body.get("text") or ""))
    return web.json_response({"saved": entry, "library": engine.sounds.library()})


async def sounds_upload(request: web.Request) -> web.Response:
    engine: Engine = request.app["engine"]
    if _require(request, "admin") is None:
        raise web.HTTPForbidden(text=json.dumps({"error": "admin required"}), content_type="application/json")
    if not request.content_type.startswith("multipart/"):
        raise ValueError("send the sound as a file upload")
    reader = await request.multipart()
    name, filename, data = "", "", b""
    while (part := await reader.next()) is not None:
        if not isinstance(part, BodyPartReader):
            continue
        limit = MAX_UPLOAD_BYTES if part.name == "file" else 256
        chunks, size = [], 0
        while chunk := await part.read_chunk(65536):
            size += len(chunk)
            if size > limit:
                raise ValueError(f"keep uploads under {MAX_UPLOAD_BYTES // (1024 * 1024)} MB" if part.name == "file" else "form field is too long")
            chunks.append(chunk)
        if part.name == "file":
            filename, data = part.filename or "", b"".join(chunks)
        elif part.name == "name":
            name = b"".join(chunks).decode("utf-8", errors="replace").strip().lower()
    entry = await engine.sounds.upload(name, filename, data)
    original = "".join(ch for ch in filename if ch.isprintable())[:100]
    log.warning("sound: %s uploaded %s", request["user"].name, entry["name"])
    _log(request, "upload sound", target=entry["name"], detail=original)
    return web.json_response({"saved": entry, "library": engine.sounds.library()})


async def sounds_delete(request: web.Request) -> web.Response:
    engine: Engine = request.app["engine"]
    if _require(request, "admin") is None:
        raise web.HTTPForbidden(text=json.dumps({"error": "admin required"}), content_type="application/json")
    body = await _json(request)
    name = str(body.get("name") or "")
    await engine.sounds.delete(name)
    log.warning("sound: %s deleted %s", request["user"].name, name)
    _log(request, "delete sound", target=name)
    return web.json_response({"library": engine.sounds.library()})


async def dvswitch_get(request: web.Request) -> web.Response:
    engine: Engine = request.app["engine"]
    local = request.query.get("node", "").strip()
    user = _access_node(request, local, "operator")
    view = engine.dvswitch.view(local)
    view["can_restart"] = user.allows("admin") and engine.admin.enabled
    return web.json_response(view)


async def dvswitch_mode(request: web.Request) -> web.Response:
    engine: Engine = request.app["engine"]
    body = await _json(request)
    local = str(body.get("node") or "").strip()
    user = _access_node(request, local, "operator")
    mode = str(body.get("mode") or "")
    status = await engine.dvswitch.set_mode(local, mode, user.name)
    _log(request, "dvswitch mode", node=local, target=mode)
    return web.json_response({"status": status})


async def dvswitch_tune(request: web.Request) -> web.Response:
    engine: Engine = request.app["engine"]
    body = await _json(request)
    local = str(body.get("node") or "").strip()
    user = _access_node(request, local, "operator")
    index = body.get("id")
    if index is not None and (isinstance(index, bool) or not isinstance(index, int)):
        raise ValueError("pick a talkgroup from the list")
    mode = str(body.get("mode") or "")
    status = await engine.dvswitch.tune(local, mode, user.name, index=index, custom=str(body.get("custom") or ""))
    _log(request, "dvswitch tune", node=local, target=str(status.get("tune") or body.get("custom") or ""), detail=mode)
    return web.json_response({"status": status})


async def dvswitch_restart(request: web.Request) -> web.Response:
    engine: Engine = request.app["engine"]
    body = await _json(request)
    local = str(body.get("node") or "").strip()
    user = _access_node(request, local, "admin")
    if not engine.admin.enabled:
        raise web.HTTPForbidden(text=json.dumps({"error": "admin tools are turned off"}), content_type="application/json")
    log.warning("dvswitch: %s restarted the bridge services", user.name)
    if engine.settings.demo:
        detail = "demo: bridge restart skipped"
    else:
        detail = await engine.admin.run_helper(["bridge-restart"])
    _log(request, "dvswitch restart", node=local, detail=detail)
    return web.json_response({"detail": detail})


async def system_info(request: web.Request) -> web.Response:
    engine: Engine = request.app["engine"]
    if _require(request, "operator") is None:
        raise web.HTTPUnauthorized(text=json.dumps({"error": "operator required"}), content_type="application/json")
    nodes = engine.settings.monitored_ids()

    async def asterisk(command: str) -> str:
        if not nodes:
            return ""
        try:
            return await engine.run_command(command, nodes[0])
        except AmiError as exc:
            return f"unavailable: {exc}"

    addresses, services, packages, version, uptime = await asyncio.gather(
        sysinfo.addresses(),
        sysinfo.services(engine.settings.system_services),
        sysinfo.packages(),
        asterisk("core show version"),
        asterisk("core show uptime"),
    )
    return web.json_response({
        **sysinfo.host_facts(),
        "addresses": addresses,
        "services": services,
        "packages": packages,
        "asterisk": {"version": version, "uptime": uptime},
        "nodes": nodes,
    })


async def system_database(request: web.Request) -> web.Response:
    engine: Engine = request.app["engine"]
    local = request.query.get("node", "").strip()
    _access_node(request, local, "admin")
    if engine.settings.demo:
        raw = "/denylist/1998/12345 : added from SM-Elite\n/allowlist/1999/2000 : club hub\n/1998/lastconnect : 27339\n3 results found."
    else:
        raw = await engine.run_command("database show", local)
    rows = sysinfo.parse_database(raw)
    return web.json_response({"node": local, "rows": rows})


def _admin(request: web.Request):
    engine: Engine = request.app["engine"]
    user = _require(request, "admin")
    if user is None:
        error = web.HTTPForbidden if request["user"] else web.HTTPUnauthorized
        raise error(text=json.dumps({"error": "admin required"}), content_type="application/json")
    if not engine.admin.enabled:
        raise web.HTTPForbidden(
            text=json.dumps({"error": "admin tools are off; set [admin] enabled = yes in smelite.ini"}),
            content_type="application/json",
        )
    return user


async def _confirm_password(request: web.Request, user, body: dict) -> None:
    engine: Engine = request.app["engine"]
    peer = limit_key(request.remote or "local")  # Fork fix (per-network limits)
    now = time.time()
    if not _reserve_attempt(engine, peer, now):
        raise web.HTTPTooManyRequests(
            text=json.dumps({"error": "too many attempts; wait a few minutes"}), content_type="application/json",
        )
    confirmed = await engine.auth.verify_async(user.name, str(body.get("password") or ""))
    if confirmed is None:
        raise web.HTTPForbidden(text=json.dumps({"error": "password is incorrect"}), content_type="application/json")
    _release_attempt(engine, peer, now)
    # verify_async returns the account as it is now; it may have been demoted meanwhile.
    if not confirmed.allows("admin"):
        raise web.HTTPForbidden(text=json.dumps({"error": "admin required"}), content_type="application/json")


async def admin_info(request: web.Request) -> web.Response:
    engine: Engine = request.app["engine"]
    _admin(request)
    helper_ok = await engine.admin.check()
    return web.json_response({
        "files": engine.admin.files(),
        "helper_ok": helper_ok,
        "helper_paths": {key: str(path) for key, path in (engine.admin.helper_paths or {}).items()},
        "path_problems": engine.admin.path_problems(engine.settings.sounds_dir) if helper_ok else [],
        "log_file": str(engine.admin.log_file),
        "nodes": engine.settings.monitored_ids(),
    })


async def admin_file_get(request: web.Request) -> web.Response:
    _admin(request)
    try:
        return web.json_response(request.app["engine"].admin.read(request.query.get("name", "")))
    except OSError as exc:
        raise ValueError(f"cannot read that file: {exc.strerror}") from exc


async def admin_file_save(request: web.Request) -> web.Response:
    engine: Engine = request.app["engine"]
    user = _admin(request)
    body = await _json(request)
    await _confirm_password(request, user, body)
    name = str(body.get("name") or "")
    backup = await engine.admin.write(name, str(body.get("text") or ""), str(body.get("sha256") or ""), user.name)
    _log(request, "save file", target=name, detail=f"backup {backup}")
    return web.json_response({**engine.admin.read(name), "backup": backup, "applied": await _apply_file(engine, name)})


async def _apply_file(engine: Engine, name: str) -> str:
    """Put an SM-Elite file into effect; the Asterisk files wait for a reload."""
    if name == "asdb.txt":
        if not engine.settings.demo:
            engine.directory.load_files()
        return "Node names are updated."
    if name == "node_info.ini":
        try:
            await engine.admin.node_status()
        except AdminError as exc:
            return f"The status block will update on the next timer run ({exc})."
        return "The status block updates in a few seconds."
    return ""


async def admin_backups(request: web.Request) -> web.Response:
    engine: Engine = request.app["engine"]
    _admin(request)
    name = request.query.get("name", "")
    return web.json_response({"name": name, "backups": await engine.admin.backups(name)})


async def admin_backup_compare(request: web.Request) -> web.Response:
    engine: Engine = request.app["engine"]
    _admin(request)
    return web.json_response(await engine.admin.backup_compare(request.query.get("name", ""), request.query.get("stamp", "")))


async def admin_restore(request: web.Request) -> web.Response:
    engine: Engine = request.app["engine"]
    user = _admin(request)
    body = await _json(request)
    await _confirm_password(request, user, body)
    name = str(body.get("name") or "")
    stamp = str(body.get("stamp") or "")
    backup = await engine.admin.restore(name, stamp, str(body.get("sha256") or ""), user.name)
    _log(request, "restore file", target=name, detail=f"from backup {stamp}")
    return web.json_response({
        **engine.admin.read(name),
        "backup": backup,
        "backups": await engine.admin.backups(name),
        "applied": await _apply_file(engine, name),
    })


async def admin_log(request: web.Request) -> web.Response:
    engine: Engine = request.app["engine"]
    _admin(request)
    try:
        lines = int(request.query.get("lines", "300"))
    except ValueError as exc:
        raise ValueError("lines must be a number") from exc
    return web.json_response({"file": str(engine.admin.log_file), "text": engine.admin.tail_log(lines)})


async def admin_action(request: web.Request) -> web.Response:
    engine: Engine = request.app["engine"]
    user = _admin(request)
    body = await _json(request)
    await _confirm_password(request, user, body)
    action = str(body.get("action") or "")
    if action in POWER_ACTIONS:
        _log(request, ADMIN_ACTION_LABELS[action])
        detail = await engine.admin.power(action, user.name)
    elif action in ASTERISK_ACTIONS:
        local = str(body.get("node") or "").strip() or (engine.settings.monitored_ids() or [""])[0]
        if engine.settings.node_by_id(local) is None:
            raise ValueError("pick a configured node")
        detail = await engine.asterisk_action(action, local, user.name)
        _log(request, ADMIN_ACTION_LABELS[action], node=local)
    else:
        raise ValueError("unknown admin action")
    return web.json_response({"ok": True, "detail": detail})


def _stores(engine: Engine) -> dict:
    found = {
        "smelite.db": engine.auth,
        "schedule.db": engine.schedule,
        "history.db": engine.history,
        "actions.db": engine.actions,
        # Fork feature (daily totals): in the history part.
        "totals.db": engine.totals,
        "sessions.db": engine.session_store,
    }
    return {name: store for name, store in found.items() if store is not None}


async def settings_backup(request: web.Request) -> web.Response:
    engine: Engine = request.app["engine"]
    user = _admin(request)
    body = await _json(request)
    await _confirm_password(request, user, body)
    host = socket.gethostname()
    blob = backup.create(engine.settings.config_dir, _stores(engine), __version__, host)
    _log(request, "download settings backup", detail=f"{len(blob)} bytes")
    name = f"sm-elite-settings-{re.sub(r'[^A-Za-z0-9.-]', '-', host)}-{time.strftime('%Y%m%d-%H%M')}.tar.gz"
    return web.Response(
        body=blob,
        content_type="application/gzip",
        headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"},
    )


async def _backup_upload(request: web.Request) -> tuple[dict, bytes]:
    if not request.content_type.startswith("multipart/"):
        raise ValueError("send the backup as a file upload")
    reader = await request.multipart()
    fields: dict[str, str] = {}
    blob = None
    while (part := await reader.next()) is not None:
        if not isinstance(part, BodyPartReader):
            continue
        limit = backup.MAX_ARCHIVE_BYTES if part.name == "file" else 4096
        chunks, size = [], 0
        while chunk := await part.read_chunk(65536):
            size += len(chunk)
            if size > limit:
                raise ValueError("that file is larger than any settings backup" if part.name == "file" else "form field is too long")
            chunks.append(chunk)
        if part.name == "file":
            blob = b"".join(chunks)
        elif part.name in ("password", "parts"):
            fields[part.name] = b"".join(chunks).decode("utf-8", errors="replace")
    if not blob:
        raise ValueError("choose a backup file")
    return fields, blob


def _tables(engine: Engine) -> dict:
    return {name: store.tables for name, store in _stores(engine).items()}


async def settings_inspect(request: web.Request) -> web.Response:
    engine: Engine = request.app["engine"]
    _admin(request)
    _fields, blob = await _backup_upload(request)
    with backup.read(blob, _tables(engine)) as archive:
        return web.json_response(archive.summary())


async def settings_restore(request: web.Request) -> web.Response:
    engine: Engine = request.app["engine"]
    user = _admin(request)
    fields, blob = await _backup_upload(request)
    await _confirm_password(request, user, fields)
    wanted = {part for part in fields.get("parts", "").split(",") if part}
    if not wanted:
        raise ValueError("pick what to restore")
    if wanted - set(backup.GROUPS):
        raise ValueError("unknown part of a backup")
    stores = _stores(engine)
    restored = []
    with backup.read(blob, _tables(engine)) as archive:
        missing = [backup.GROUPS[group].lower() for group in sorted(wanted - set(archive.groups()))]
        if missing:
            raise ValueError(f"that backup has no {' or '.join(missing)}")
        if "config" in wanted:
            for name, data in sorted(archive.config.items()):
                await engine.admin.write_config(name, data, user.name)
            restored.append(f"{len(archive.config)} config files")
        for name, path in archive.data.items():
            if backup.DATABASES[name] in wanted and name in stores:
                stores[name].restore_from(path)
        if "accounts" in wanted:
            restored.append(f"{archive.users} users and {archive.jobs} scheduled actions")
        if "history" in wanted:
            # Fork feature (daily totals, connection history): recount and reload after a restore.
            restored.append("last heard, daily totals, connection history and the action log")
            await engine.rebuild_totals()
            engine.reload_sessions()
            engine.last_overs.clear()  # Fork feature (not since joining)
        source = f"{archive.manifest.get('host') or 'unknown host'}, {archive.manifest.get('created') or 'unknown date'}"
    _log(request, "restore settings backup", detail=f"from {source}: {', '.join(restored)}")
    restart = await engine.admin.restart_dashboard(user.name) if "config" in wanted else ""
    return web.json_response({
        "ok": True,
        "restored": restored,
        "restart": restart,
        "logged_out": "accounts" in wanted,
    })


def _schedule(engine: Engine):
    if engine.schedule is None:
        raise web.HTTPServiceUnavailable(text=json.dumps({"error": "scheduling is not available"}), content_type="application/json")
    return engine.schedule


async def schedule_get(request: web.Request) -> web.Response:
    engine: Engine = request.app["engine"]
    user = _require(request, "operator")
    if user is None:
        raise web.HTTPUnauthorized(text=json.dumps({"error": "operator required"}), content_type="application/json")
    # Fork feature (node roles): config order once roles are set.
    nodes = [node for node in engine.settings.display_order() if user.can_command(node)]
    now = datetime.now().astimezone()
    return web.json_response({
        "jobs": [job.as_dict() for job in _schedule(engine).jobs() if job.node in nodes or user.allows("admin")],
        "nodes": nodes,
        "actions": [
            # Fork feature (Advanced drawer): only the actions this user may schedule.
            {"id": key, "label": label} for key, label in SCHEDULE_ACTIONS.items()
            if not refuses_advanced(engine.settings, user, key)
        ],
        "commands": [{"label": item.label, "command": item.command} for item in engine.settings.commands],
        "sounds": [entry["name"] for entry in engine.sounds.library()],
        "timezone": now.tzname() or "",
        "now": now.strftime("%H:%M"),
        "weekday": now.weekday(),
        "today": now.strftime("%Y-%m-%d"),
    })


async def _job_from_body(request: web.Request) -> Job:
    """A validated job from the request, owned by the user saving it."""
    engine: Engine = request.app["engine"]
    body = await _json(request)
    node = str(body.get("node") or "").strip()
    user = _access_node(request, node, "operator")
    # Fork feature (Advanced drawer).
    _refuse_advanced(request, user, str(body.get("action") or ""))
    days = body.get("days")
    job = Job(
        node=node,
        action=str(body.get("action") or ""),
        at=str(body.get("at") or "").strip(),
        days=days if isinstance(days, list) else [],
        owner=user.name,
        target=str(body.get("target") or ""),
        permanent=bool(body.get("permanent")),
        sound=str(body.get("sound") or ""),
        scope=str(body.get("scope") or "local"),
        template=str(body.get("template") or ""),
        note=str(body.get("note") or ""),
        date=str(body.get("date") or ""),
    )
    return validate(
        job,
        nodes=engine.settings.monitored_ids(),
        commands={item.command for item in engine.settings.commands},
        sounds={entry["name"] for entry in engine.sounds.library()},
    )


def _job_summary(job: Job) -> str:
    return f"{job.as_dict()['days_label']} {job.at} {SCHEDULE_ACTIONS.get(job.action, job.action).lower()}"


async def schedule_add(request: web.Request) -> web.Response:
    store = _schedule(request.app["engine"])
    job = await _job_from_body(request)
    store.add(job)
    _log(request, "add schedule", node=job.node, target=job.target or job.sound or job.template, detail=_job_summary(job))
    return web.json_response({"job": job.as_dict()})


async def schedule_edit(request: web.Request) -> web.Response:
    engine: Engine = request.app["engine"]
    old = _schedule_job(request)
    job = await _job_from_body(request)
    job.id = old.id
    engine.schedule.update(job)
    _log(request, "edit schedule", node=job.node, target=f"#{job.id}",
         detail=f"was {old.node} {_job_summary(old)}; now {_job_summary(job)}")
    return web.json_response({"job": engine.schedule.get(job.id).as_dict()})


def _schedule_job(request: web.Request):
    engine: Engine = request.app["engine"]
    try:
        job_id = int(request.match_info["id"])
    except ValueError as exc:
        raise ValueError("unknown scheduled action") from exc
    job = _schedule(engine).get(job_id)
    if job is None:
        raise web.HTTPNotFound(text=json.dumps({"error": "that scheduled action is gone"}), content_type="application/json")
    user = _require(request, "operator")
    if user is None or not user.allows("admin"):
        _access_node(request, job.node, "operator")
    return job


async def schedule_update(request: web.Request) -> web.Response:
    engine: Engine = request.app["engine"]
    job = _schedule_job(request)
    # Fork feature (Advanced drawer): a resumed job runs as its owner, so an
    # operator must not resume (or pause) an admin's admin-only job.
    _refuse_advanced(request, request["user"], job.action)
    body = await _json(request)
    enabled = bool(body.get("enabled"))
    engine.schedule.set_enabled(job.id, enabled)
    # Fork feature (action log): the same name a refusal is logged by.
    _log(request, _pause_label(body), node=job.node, target=f"#{job.id}",
         detail=f"{job.as_dict()['days_label']} {job.at}")
    return web.json_response({"job": engine.schedule.get(job.id).as_dict()})


async def schedule_delete(request: web.Request) -> web.Response:
    engine: Engine = request.app["engine"]
    job = _schedule_job(request)
    engine.schedule.delete(job.id)
    _log(request, "remove schedule", node=job.node, target=f"#{job.id}",
         detail=_job_summary(job))
    return web.json_response({"ok": True})


async def schedule_run(request: web.Request) -> web.Response:
    engine: Engine = request.app["engine"]
    job = _schedule_job(request)
    # Fork feature (Advanced drawer).
    _refuse_advanced(request, request["user"], job.action)
    result = await engine.run_scheduled(job, by=request["user"].name, peer=request.remote or "")
    return web.json_response({"result": result, "job": engine.schedule.get(job.id).as_dict()})


def _command_items(settings) -> list[dict]:
    return [{"label": item.label, "command": item.command} for item in settings.commands]


async def commands_list(request: web.Request) -> web.Response:
    # Fork fix (command templates): not for someone who isn't logged in, or a viewer.
    if _require(request, "operator") is None:
        return web.json_response({"error": "operator required"}, status=401)
    engine: Engine = request.app["engine"]
    return web.json_response({"commands": _command_items(engine.settings)})


async def command(request: web.Request) -> web.Response:
    user = _require(request, "operator")
    if user is None:
        return web.json_response({"error": "operator required"}, status=401)
    engine: Engine = request.app["engine"]
    body = await _json(request)
    local = str(body.get("node") or "").strip()
    if local not in engine.settings.monitored_ids() or not user.can_command(local):
        return web.json_response({"error": "not allowed on this node"}, status=403)
    action = str(body.get("action") or "").strip().lower()
    target = str(body.get("target") or "").strip() or None
    # Fork feature (Advanced drawer): admin-only actions on a hub network.
    if refuses_advanced(engine.settings, user, action, disconnect_first=bool(body.get("disconnect_first"))):
        return web.json_response({"error": ADVANCED_REFUSED}, status=403)
    if action == "custom":
        configured = {item.command for item in engine.settings.commands}
        if str(body.get("template") or "") not in configured:
            return web.json_response({"error": "that command is not in commands.ini"}, status=403)
    built = action_command(
        action,
        local,
        target,
        permanent=bool(body.get("permanent")),
        digits=str(body.get("digits") or ""),
        template=str(body.get("template") or "") or None,
    )
    check_command(built)
    if body.get("disconnect_first") and action in {"connect", "monitor", "local_monitor"}:
        current = engine.hub.snapshots.get(local) or {}
        if current.get("conns"):
            drop = action_command("disconnect_all", local)
            refusal = (await engine.run_command(drop, local)).strip()
            # Fork fix (arakasi1/sm-elite#54): linking anyway would stack the new link on the old ones.
            if refusal.startswith("Error: "):
                extra = "permanent" if body.get("permanent") else ""
                _log(request, _command_label(body), node=local, target=target or "",
                     detail=" · ".join(filter(None, [extra, drop, refusal.splitlines()[0]])), result=FAILED)
                detail = f"{refusal}\nDisconnect all was refused, so the old links are still up and {target} was not linked."
                return web.json_response({"ok": True, "command": built, "detail": detail[:4000]})
            _log(request, "disconnect all", node=local, detail=f"before {action.replace('_', ' ')} {target}")
            await asyncio.sleep(0.5)
    detail = await engine.run_command(built, local)
    # Fork feature (action log): the same name a refusal is logged by, and a rejected command logged as failed.
    label = _command_label(body)
    extra = "permanent" if body.get("permanent") and action in {"connect", "monitor", "local_monitor"} else ""
    # Asterisk answers a command it rejects with an "Error: " line, not an AMI error.
    first = detail.strip().splitlines()[0] if detail.strip() else ""
    rejected = first.startswith("Error: ")
    _log(request, label, node=local, target=target or "", detail=" · ".join(filter(None, [extra, built, rejected and first])),
         result=FAILED if rejected else DONE)
    return web.json_response({"ok": True, "command": built, "detail": detail[:4000]})


# Fork feature (Advanced drawer): commands.refuses_advanced decides; this is what a refusal says.
ADVANCED_REFUSED = "admin required: this is in the Advanced drawer"


def _refuse_advanced(request: web.Request, user: User, action: str) -> None:
    """Answer 403 when ``action`` is admin-only on this hub network and ``user`` is not an admin."""
    if refuses_advanced(request.app["engine"].settings, user, action):
        raise web.HTTPForbidden(text=json.dumps({"error": ADVANCED_REFUSED}), content_type="application/json")


# Fork feature (manager verbs): Move, Add, Remove, Disconnect and Undo, only
# when nodes have roles. The planning and the link commands live in verbs.py.

def _verb_user(request: web.Request, node: str) -> User:
    """The operator acting on ``node``; the verbs don't exist without roles."""
    if not request.app["engine"].settings.has_roles():
        raise web.HTTPNotFound(text=json.dumps({"error": "no hub network is configured"}), content_type="application/json")
    return _access_node(request, node, "operator")


async def _run_change(request: web.Request, action: str, user: User, change: Change, confirmed: bool) -> web.Response:
    """Check the user may act on every node the change touches, ask first when it would strand a repeater, then do it."""
    engine: Engine = request.app["engine"]
    if not all(user.can_command(node) for node in change.touches):
        raise web.HTTPForbidden(text=json.dumps({"error": "not allowed on this node"}), content_type="application/json")
    if change.confirm and not confirmed:
        return web.json_response({"ok": False, "confirm": change.confirm})
    outcome = await engine.verbs.carry_out(change, user.name)
    _log(request, action, node=change.node, target=change.target,
         detail=" · ".join(filter(None, [*outcome.commands, outcome.error])), result=DONE if outcome.ok else FAILED)
    return web.json_response({
        "ok": outcome.ok,
        "message": outcome.message,
        "error": outcome.error,
        "commands": outcome.commands,
        "undo": UNDO_SECONDS if outcome.ok and change.undoable else 0,
    })


Handler = Callable[[web.Request], Awaitable[web.StreamResponse]]


def _verb_route(action: str, plan: Callable[[Verbs, dict], Awaitable[Change]]) -> Handler:
    """A POST handler that plans one verb from the request body and carries it out, logged as ``action``."""

    async def handler(request: web.Request) -> web.Response:
        engine: Engine = request.app["engine"]
        body = await _json(request)
        user = _verb_user(request, str(body.get("node") or "").strip())
        change = await plan(engine.verbs, body)
        return await _run_change(request, action, user, change, bool(body.get("confirm")))

    return handler


UNDO = "undo"


async def network_undo(request: web.Request) -> web.Response:
    """Undo the user's last change, after asking when it would leave a repeater in no hub."""
    engine: Engine = request.app["engine"]
    user = _require(request, "operator")
    if not engine.settings.has_roles():
        raise web.HTTPNotFound(text=json.dumps({"error": "no hub network is configured"}), content_type="application/json")
    if user is None:
        raise web.HTTPUnauthorized(text=json.dumps({"error": "operator required"}), content_type="application/json")
    body = await _json(request) if request.body_exists else {}
    change = await engine.verbs.undo(user.name)
    return await _run_change(request, UNDO, user, change, bool(body.get("confirm")))


# Each verb by route: its name in the action log, and how it is planned from the request body.
VERBS: dict[str, tuple[str, Callable[[Verbs, dict], Awaitable[Change]]]] = {
    "move": ("move", lambda verbs, body: verbs.move(body.get("node"), body.get("target"))),
    "add": ("add to hub", lambda verbs, body: verbs.add(body.get("node"), body.get("target"))),
    "remove": ("remove from hub", lambda verbs, body: verbs.remove(body.get("node"), body.get("target"))),
    "disconnect": ("disconnect repeater", lambda verbs, body: verbs.disconnect(body.get("node"))),
}
VERB_ROUTES: dict[str, Handler] = {
    **{f"/api/network/{name}": _verb_route(action, plan) for name, (action, plan) in VERBS.items()},
    "/api/network/undo": network_undo,
}
# The same names for guard, which logs a refused verb under the name a success would have.
VERB_LABELS: dict[Handler, str] = {
    **{VERB_ROUTES[f"/api/network/{name}"]: action for name, (action, _plan) in VERBS.items()},
    network_undo: UNDO,
}

@limited_view.capped  # Fork feature (public limited): live connections per address for someone not logged in.
async def websocket(request: web.Request) -> web.WebSocketResponse:
    engine: Engine = request.app["engine"]
    if engine.settings.public == "none" and request["user"] is None:
        raise web.HTTPUnauthorized(text="login required")
    socket = web.WebSocketResponse(heartbeat=20)
    await socket.prepare(request)
    engine.hub.add(socket, request.transport)
    # Fork feature (public limited): no favorites activity for someone not logged in with limited.
    # Decided once here; logging in reloads the page, which opens a new socket.
    if limited_view.applies(request):
        engine.hub.hide_activities(socket)
    # Fork feature (repeater health): repeaters' health dots follow the header pill's rule.
    if limited_view.may_see_host(request):
        engine.hub.show_host(socket)
    try:
        async for message in socket:
            if message.type != WSMsgType.TEXT:
                if message.type == WSMsgType.ERROR:
                    break
                continue
            try:
                payload = json.loads(message.data)
            except json.JSONDecodeError:
                continue
            if not isinstance(payload, dict):
                continue
            action = payload.get("action")
            if action == "ping":
                await socket.send_json({"type": "pong"})
            elif action == "subscribe":
                known = set(engine.settings.monitored_ids())
                nodes = payload.get("nodes")
                requested = {str(node) for node in nodes if str(node) in known} if isinstance(nodes, list) else set()
                engine.hub.subscribe(socket, requested)
                await engine.hub.replay(socket)
    finally:
        engine.hub.remove(socket)
    return socket


async def _json(request: web.Request) -> dict:
    try:
        body = await request.json()
    except json.JSONDecodeError as exc:
        raise ValueError("request body must be JSON") from exc
    if not isinstance(body, dict):
        raise ValueError("request body must be an object")
    return body


# Fork feature (action log): the names handlers log their actions by, shared with AUDIT_LABELS.

def _access_label(body: dict) -> str:
    list_name = "deny list" if str(body.get("list") or "").startswith("deny") else "allow list"
    return f"{list_name} {'add' if str(body.get('action') or 'add') == 'add' else 'remove'}"


def _command_label(body: dict) -> str:
    action = str(body.get("action") or "").strip().lower()
    return "command" if action == "custom" else action.replace("_", " ") or "command"


def _pause_label(body: dict) -> str:
    return "resume schedule" if body.get("enabled") else "pause schedule"


# What a refused or failed write is called in the action log: the same name
# the handler logs when it succeeds, so the action filter finds both. Routes
# not listed fall back to their handler's name.
AUDIT_LABELS = {
    users_create: "add user",
    users_update: "edit user",
    users_delete: "remove user",
    account_password: "change password",
    site_theme_set: "set site theme",
    site_disconnect_first_set: "set disconnect first default",
    favorites_add: "add favorite",
    favorites_delete: "remove favorite",
    access_post: _access_label,
    admin_file_save: "save file",
    admin_restore: "restore file",
    admin_action: lambda body: ADMIN_ACTION_LABELS.get(str(body.get("action") or ""), "admin action"),
    settings_backup: "download settings backup",
    settings_restore: "restore settings backup",
    sounds_speak: "speak",
    sounds_play: "play sound",
    sounds_save: "save sound",
    sounds_upload: "upload sound",
    sounds_delete: "delete sound",
    dvswitch_mode: "dvswitch mode",
    dvswitch_tune: "dvswitch tune",
    dvswitch_restart: "dvswitch restart",
    schedule_add: "add schedule",
    schedule_edit: "edit schedule",
    schedule_update: _pause_label,
    schedule_delete: "remove schedule",
    schedule_run: "run schedule",
    command: _command_label,
    **VERB_LABELS,
}
# Logins log themselves; the rest are not actions.
UNAUDITED = {login, logout, setup, favorites_watch, settings_inspect}
