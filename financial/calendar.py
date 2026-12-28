"""Pinned exchange schedules. Unknown coverage is never a closed session."""

import json
from datetime import date, timedelta
from pathlib import Path

from desk_history import digest
from financial.engine import iso
from ingestion.reader import check

# Retain previous pins for archived snapshots. A changed schedule requires a new version.
PINS = {
    "TASE-2026-2027-v1": "4dbf5fd95f048effaddbd46b34c5257340493b417b7287f4b7001b67de32d745"
}


def validate(c):
    check(
        isinstance(c, dict) and PINS.get(c.get("version")) == digest(c),
        "calendar_version_mismatch",
    )
    return c


def calendar():
    return validate(json.loads(Path(__file__).with_name("tase.json").read_bytes()))


def status(day, c):
    d = date.fromisoformat(iso(day))
    schedule = c["years"].get(day[:4])
    if not schedule:
        return "UNKNOWN"
    md = day[5:]
    if md in schedule["closed"]:
        return "CLOSED"
    if md in schedule["extra"] or (md >= schedule["first"] and d.weekday() < 5):
        return "OPEN"
    return "CLOSED"


def trading(day, cal=None):
    return status(day, calendar() if cal is None else validate(cal)) == "OPEN"


def previous(day, c):
    validate(c)
    if status(day, c) != "OPEN":
        return None
    d = date.fromisoformat(day)
    while True:
        d -= timedelta(days=1)
        s = status(d.isoformat(), c)
        if s != "CLOSED":
            return d.isoformat() if s == "OPEN" else None


def adjacent(start, end, cal=None):
    return previous(end, calendar() if cal is None else cal) == iso(start)


def sessions(c, start, end):
    validate(c)
    d = date.fromisoformat(iso(start))
    last = date.fromisoformat(iso(end))
    check(d <= last, "calendar_interval")
    days = []
    while d <= last:
        state = status(d.isoformat(), c)
        check(state != "UNKNOWN", "calendar_out_of_range")
        if state == "OPEN":
            days.append(d.isoformat())
        d += timedelta(days=1)
    check(days, "calendar_interval")
    return days
