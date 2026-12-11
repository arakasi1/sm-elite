"""Fork feature (public limited): what someone who isn't logged in may receive.

``[server] public`` decides only what someone who isn't logged in gets:
``read`` everything a viewer sees, ``none`` nothing but the login screen, and
``limited`` the live network and its activity without the facts about running
the site (operator tags, the root-helper flag, setup state, host facts). Roles
decide what logged-in people get, the same under every value.

Upstream's handlers ask the questions here through small edits marked
``Fork feature (public limited)``. Everything is trimmed on the server: what
the page doesn't show is still published if it is sent.
"""

from __future__ import annotations

from typing import Any

from aiohttp import web

# Bootstrap keys about how the site is set up, not about the network.
SITE_KEYS = ("admin_tools", "needs_setup", "setup_code_file")


def applies(request: web.Request) -> bool:
    """True when this request gets the limited view: public = limited and nobody is logged in."""
    return request.app["engine"].settings.public == "limited" and request["user"] is None


def may_see_host(request: web.Request) -> bool:
    """Whether the health check may carry the host's facts (load, temperature, disk, uptime).

    Logged-in users always may; someone who isn't logged in only with public = read.
    """
    return request["user"] is not None or request.app["engine"].settings.public == "read"


def trim_bootstrap(request: web.Request, reply: dict[str, Any]) -> dict[str, Any]:
    """The page's startup data, without each node's operator tag and the site's setup facts in the limited view."""
    if not applies(request):
        return reply
    for key in SITE_KEYS:
        reply.pop(key, None)
    for node in reply["nodes"]:
        node.pop("operator", None)
    return reply
