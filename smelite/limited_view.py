"""Fork feature (public limited): what someone who isn't logged in may receive.

``[server] public`` decides only what someone who isn't logged in gets:
``read`` everything a viewer sees, ``none`` nothing but the login screen, and
``limited`` the live network and its activity without the facts about running
the site (operator tags, the root-helper flag, setup state, host facts) or its
records (connection history, favorites and their activity). Roles decide what
logged-in people get, the same under every value.

The RX level meter's ``rx_level`` messages are live activity, like the RX lamp,
so ``limited`` sends them to everyone (arakasi1/sm-elite#36). Repeaters' health
dots are host facts: the socket sends them only where ``may_see_host`` allows,
like the header pill (arakasi1/sm-elite#49). The live view's ``last_over``,
when each quiet hub link's node last talked on the hub, comes from Last heard,
which ``limited`` keeps open, so it goes to everyone (arakasi1/sm-elite#73).

Link classes (``class``: Club, Partner, Linked, Member or Visitor, from
``link_class``) on the socket's snapshots and in Last heard show how the
network is used, so
``limited`` sends them to everyone too (arakasi1/sm-elite#72). Membership isn't
a login. A Partner class names no group: operator tags stay trimmed. The site
tag (``[site] site_tag`` on our own hubs and repeaters) names the site that
publishes the page, like its title, so ``limited`` keeps it (arakasi1/sm-elite#78).
A Linked link's count of the nodes behind it (``linked``) is live activity
like the card's own "N linked", so it goes to everyone too (arakasi1/sm-elite#79).
Today's counters (``today``, in the startup data and on the socket) are the
tiles' and hub cards' figures, each repeater's On air time among them, so
``limited`` keeps them too (arakasi1/sm-elite#68).
Nets (``nets``, ``net_seconds`` and ``net_minutes`` in the daily totals,
``today`` and the Stats page) are counts like the QSOs they are split from, so
they go to everyone too (arakasi1/sm-elite#71).

Upstream's handlers ask the questions here through small edits marked
``Fork feature (public limited)``. Everything is trimmed on the server: what
the page doesn't show is still published if it is sent. The live connection's
handler is wrapped by ``capped`` so one client can't tie up the hub; an IPv6
client counts per /64 (``limit_key``, arakasi1/sm-elite#64).
"""

from __future__ import annotations

import functools
from collections import Counter
from collections.abc import Awaitable, Callable
from typing import Any

from aiohttp import web

from .limit_key import limit_key

# Bootstrap keys about how the site is set up, not about the network.
SITE_KEYS = ("admin_tools", "needs_setup", "setup_code_file")
# Connection history and favorites: refused, not trimmed, so the answer can't tell whether they exist.
LOGIN_PATHS = frozenset({"/api/sessions", "/api/sessions.csv", "/api/favorites", "/api/favorites/watch"})

# Live connections one client (an IPv4 address or IPv6 /64) may hold without logging in: a few tabs, not a hub's
# worth of polling.
SOCKETS_PER_ADDRESS = 10


def applies(request: web.Request) -> bool:
    """True when this request gets the limited view: public = limited and nobody is logged in."""
    return request.app["engine"].settings.public == "limited" and request["user"] is None


def needs_login(request: web.Request) -> bool:
    """True when the limited view refuses this call with "login required": connection history and favorites."""
    return request.path in LOGIN_PATHS and applies(request)


def may_see_host(request: web.Request) -> bool:
    """Whether the health check may carry the host's facts (load, temperature, disk, uptime).

    Logged-in users always may; someone who isn't logged in only with public = read.
    """
    return request["user"] is not None or request.app["engine"].settings.public == "read"


def may_see_activity(request: web.Request) -> bool:
    """Whether the startup data may carry the network's activity (today's counters).

    Logged-in users always may. With public = none, someone who isn't logged in
    reads the startup data only for the login screen, so never; with read or
    limited, yes, as the socket sends it. Any other value is never, so a new
    one fails closed until it is added here.
    """
    return request["user"] is not None or request.app["engine"].settings.public in ("read", "limited")


def trim_bootstrap(request: web.Request, reply: dict[str, Any]) -> dict[str, Any]:
    """The page's startup data in the limited view: no operator tags or setup facts, history off, no favorites files."""
    if not applies(request):
        return reply
    for key in SITE_KEYS:
        reply.pop(key, None)
    reply["sessions"] = False
    reply["favorites"] = []
    for node in reply["nodes"]:
        node.pop("operator", None)  # a node's site_tag stays: it names this site, not a partner
    return reply


def _held_sockets(engine: Any) -> Counter[str]:
    """Live connections held per client (``limit_key``) by people who aren't logged in, kept on the engine so each app
    counts its own."""
    held = getattr(engine, "limited_sockets", None)
    if held is None:
        held = engine.limited_sockets = Counter()
    return held


def capped(handler: Callable[[web.Request], Awaitable[web.StreamResponse]]) -> Callable[[web.Request], Awaitable[web.StreamResponse]]:
    """Wrap the live connection's handler: in the limited view, each client holds at most SOCKETS_PER_ADDRESS.

    The client is the address after trusted-proxy handling, counted by
    ``limit_key``: an IPv6 address by its /64. A connection past the cap gets a
    429 before the upgrade, so nothing is logged as an error. The slot is taken
    before the upgrade and freed however the handler ends.
    """
    @functools.wraps(handler)
    async def wrapper(request: web.Request) -> web.StreamResponse:
        if not applies(request):
            return await handler(request)
        held = _held_sockets(request.app["engine"])
        client = limit_key(request.remote or "")
        if held[client] >= SOCKETS_PER_ADDRESS:
            return web.json_response({"error": "too many live connections from this address; log in for more"}, status=429)
        held[client] += 1
        try:
            return await handler(request)
        finally:
            held[client] -= 1
            if held[client] <= 0:
                del held[client]
    return wrapper
