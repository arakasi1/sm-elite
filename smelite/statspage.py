"""Stats page (fork feature): a day, week, month or year of daily totals beside the period before it.

Built only on the daily totals (``totals.DailyTotals.range``), so a year costs
a few hundred stored rows, never a scan of Last heard. Weeks run Monday to
Sunday, like the totals. While a period is still running it is shown so far,
and compared with the same stretch of the period before: this week to Thursday
against last week to Thursday, 1-10 December against 1-10 November.
"""

from __future__ import annotations

import calendar
import time
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING

from aiohttp import web

from .sessions import LINKED, VISITOR, MEMBER
from .totals import PERIODS, day_bounds

if TYPE_CHECKING:
    from .config import Settings
    from .monitor import Engine

# The bars inside each period: a single day has no finer grain in the daily totals.
BARS = {"day": "day", "week": "day", "month": "day", "year": "month"}
# Outside talkers: Club and Partner sessions are our own nodes and our partners' hubs and repeaters.
# Fork feature (link classes): an outside node a hub or repeater dialed (a net) talks from outside too.
OUTSIDE = (VISITOR, MEMBER, LINKED)
TALKERS = 10


def stats_on(settings: Settings) -> bool:
    """Whether the page is offered: it needs Last heard, and roles or ``[history] stats_page = yes``."""
    if not settings.history_enabled or settings.stats_page == "no":
        return False
    return settings.stats_page == "yes" or settings.has_roles()


def period_span(period: str, day: date) -> tuple[date, date]:
    """The calendar day, week, month or year holding ``day``."""
    if period == "day":
        return day, day
    if period == "week":
        start = day - timedelta(days=day.weekday())
        return start, start + timedelta(days=6)
    if period == "month":
        return day.replace(day=1), day.replace(day=calendar.monthrange(day.year, day.month)[1])
    if period == "year":
        return date(day.year, 1, 1), date(day.year, 12, 31)
    raise ValueError(f"period must be one of {', '.join(PERIODS)}")


def previous_span(period: str, start: date, end: date) -> tuple[date, date]:
    """The period before ``start``-``end``: whole when that one is whole, else cut to the same stretch."""
    first, last = period_span(period, start - timedelta(days=1))
    if end == period_span(period, start)[1]:
        return first, last
    if period == "week":
        return first, first + (end - start)
    if period == "month":
        return first, first.replace(day=min(end.day, last.day))
    if period == "year":
        return first, min(last, _same_day(end, first.year))
    return first, last


def _same_day(day: date, year: int) -> date:
    """``day`` in another year; 29 February becomes the 28th."""
    return day.replace(year=year, day=min(day.day, calendar.monthrange(year, day.month)[1]))


async def stats_page(request: web.Request) -> web.Response:
    """GET /api/stats?period=day|week|month|year&day=YYYY-MM-DD (default today, in the site's zone)."""
    engine = request.app["engine"]
    daily = engine.daily
    if daily is None or not stats_on(engine.settings):
        return web.json_response({"enabled": False})
    today = date.fromisoformat(daily.day(time.time()))
    period = request.query.get("period", "week")
    try:
        anchor = date.fromisoformat(request.query.get("day", today.isoformat()))
    except ValueError as exc:
        raise ValueError("day must be a day like 2026-12-09") from exc
    if anchor > today:
        raise ValueError("day must not be in the future")
    start, end = period_span(period, anchor)
    shown = min(end, today)
    try:
        before = previous_span(period, start, shown)
    except OverflowError as exc:  # nothing comes before year 1
        raise ValueError("day is too early") from exc
    by = BARS[period]
    current = daily.range(start.isoformat(), shown.isoformat(), by)
    previous = daily.range(before[0].isoformat(), before[1].isoformat(), by)
    # Fork feature (QSOs, nets): what ends a QSO and how long a net lasts, for the page to say; QSOs need hubs.
    quiet = {"qso_quiet_seconds": daily.qso_quiet, "net_minutes": daily.net_minutes} if daily.hubs else {}
    return web.json_response({
        **quiet,
        "enabled": True,
        "timezone": engine.settings.timezone or datetime.now().astimezone().tzname() or "",
        "today": today.isoformat(),
        "period": period,
        "by": by,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "current": current,
        "previous": previous,
        "talkers": _talkers(engine, start, shown),
    })


def _talkers(engine: Engine, first: date, last: date) -> dict:
    """The busiest outside talkers on each hub (every node without roles), from connection history.

    Sessions are counted on the day they connected, like the class counts,
    and are kept only ``keep_days``, so an older period's list may be short.
    """
    if engine.sessions is None:
        return {"enabled": False}
    daily = engine.daily
    since = day_bounds(first.isoformat(), daily.tz)[0]
    until = day_bounds(last.isoformat(), daily.tz)[1]
    store = engine.session_store
    return {
        "enabled": True,
        "keep_days": store.keep_days,
        "nodes": {node: store.talkers(node, since, until, OUTSIDE, TALKERS) for node in daily.hubs or daily.watched},
    }
