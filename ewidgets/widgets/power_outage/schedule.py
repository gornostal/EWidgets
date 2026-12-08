"""Scrapes a queue's power-outage schedule from bezsvitla.com.ua. Everything
here blocks, so it runs on a worker thread.

The site renders each queue's day server-side and embeds it as JSON on the
countdown element, quotes HTML-escaped:

    <div data-bz-schedule-countdown data-schedule-date="2026-11-26"
         data-schedule-tomorrow="[…]"
         data-schedule-intervals="[{"from":"00:00","to":"08:00","state":"ON"}, …]">

Tomorrow's schedule, once published, is in data-schedule-tomorrow or on the
queue's /grafik-na-zavtra page, in the same form. Times are Kyiv time.

The queue page is [power] url= in ewidgets.conf (Zakarpattia, queue 3.2 by
default). Ported from the kitchen assistant's src/server/power.ts.
"""

import html
import json
import re
import time
import urllib.request
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from gi.repository import GLib

from ... import config

DEFAULT_URL = "https://bezsvitla.com.ua/zakarpatska-oblast/cherha-3-2"
HTTP_TIMEOUT_S = 15
SCHEDULE_TZ = ZoneInfo("Europe/Kyiv")
# The site answers a bare client with 403.
USER_AGENT = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36"
CACHE_PATH = Path(GLib.get_user_cache_dir()) / "ewidgets" / "power.json"
TIME_RE = re.compile(r"^([01]\d|2[0-4]):[0-5]\d$")


@dataclass
class Interval:
    start: float  # Unix time
    end: float  # Unix time, exclusive
    on: bool


@dataclass
class Schedule:
    intervals: list[Interval]  # today, plus tomorrow once published, in time order
    fetched_at: float


def schedule_url() -> str:
    return config.get_string("power", "url", DEFAULT_URL)


def _get_html(url: str) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept-Language": "uk,en;q=0.8"})
    with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT_S) as response:
        return response.read().decode()


def _attr(page: str, name: str) -> str | None:
    match = re.search(rf'\bdata-schedule-{name}="([^"]*)"', page)
    return html.unescape(match[1]) if match else None


def _kyiv_time(day: date, hhmm: str) -> float:
    """Unix time of `day` at `hhmm` Kyiv time; "24:00" is the next midnight."""
    hours, minutes = map(int, hhmm.split(":"))
    if hours == 24:
        day, hours = day + timedelta(days=1), 0
    return datetime(day.year, day.month, day.day, hours, minutes, tzinfo=SCHEDULE_TZ).timestamp()


def _intervals(day: date, raw: Any) -> list[Interval]:
    if not isinstance(raw, list):
        raise ValueError("intervals are not a list")
    intervals = []
    for entry in raw:
        start, end = entry.get("from", ""), entry.get("to", "")
        if not TIME_RE.match(start) or not TIME_RE.match(end):
            raise ValueError(f"bad interval times {entry}")
        state = str(entry.get("state")).upper()
        if state not in ("ON", "OFF"):
            raise ValueError(f"unknown state {entry.get('state')!r}")
        interval = Interval(_kyiv_time(day, start), _kyiv_time(day, end), state == "ON")
        if interval.end <= interval.start:
            raise ValueError(f"empty interval {start}–{end}")
        intervals.append(interval)
    return intervals


def _parse_page(page: str) -> tuple[date, list[Interval]] | None:
    """The day's schedule on a queue page, or None if it has none (tomorrow not published yet)."""
    raw = _attr(page, "intervals")
    if raw is None:
        return None
    day = date.fromisoformat(_attr(page, "date") or "")
    return day, _intervals(day, json.loads(raw))


def fetch_schedule() -> Schedule:
    url = schedule_url()
    page = _get_html(url)
    today = _parse_page(page)
    if not today:
        raise ValueError("no schedule found on the page")
    day, intervals = today
    tomorrow = day + timedelta(days=1)

    # Tomorrow is a bonus: without it the bar shows "unknown" past midnight.
    try:
        inline = json.loads(_attr(page, "tomorrow") or "[]")
        if isinstance(inline, list) and inline:
            intervals += _intervals(tomorrow, inline)
        elif (next_page := _parse_page(_get_html(url.rstrip("/") + "/grafik-na-zavtra"))) and next_page[0] == tomorrow:
            intervals += next_page[1]
    except Exception as e:  # noqa: BLE001 - today's schedule is still worth showing
        print(f"ewidgets: couldn't read tomorrow's power schedule: {e}")
    return Schedule(intervals, time.time())


def load_cache() -> Schedule | None:
    try:
        data = json.loads(CACHE_PATH.read_text())
        return Schedule([Interval(**i) for i in data["intervals"]], data["fetched_at"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def save_cache(schedule: Schedule) -> None:
    try:
        CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        CACHE_PATH.write_text(json.dumps(asdict(schedule)))
    except OSError:
        pass
