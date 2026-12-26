"""Deadlines that move to the morning at night (decided by the user on 2026-12-19).

Shared by the desk (`assignments`: reply and delivery deadlines) and the stringer kit, which copies this module to
estimate the delivery deadline as soon as it accepts (`deliver_by_estimate`, before the desk confirms). Needs only the
public settings: `active_day_start` (UTC), `active_day_hours`.
"""

from __future__ import annotations

from datetime import UTC, datetime, time, timedelta
from typing import Protocol


class ActiveDay(Protocol):
    active_day_start: time
    active_day_hours: int


def in_active_day(moment: datetime, desk: ActiveDay) -> bool:
    if moment.tzinfo is not None:
        moment = moment.astimezone(UTC)
    for days in (-1, 0):
        start = datetime.combine(moment.date() + timedelta(days=days), desk.active_day_start, tzinfo=moment.tzinfo)
        if start <= moment < start + timedelta(hours=desk.active_day_hours):
            return True
    return False


def night_deadline(start: datetime, length: timedelta, morning_hours: float | None, desk: ActiveDay) -> datetime:
    """`start` + `length`; when the start or that deadline falls outside the active day, not before `morning_hours`
    after the start of the next active day (Iris's offer came at 01:06 Italian time: nobody should have to answer or
    write at night). With the active day from 06:00 UTC: reply by 10:00 UTC and deliver by 12:00 UTC, 11:00 and 13:00
    in Italy in winter."""
    if start.tzinfo is not None:
        start = start.astimezone(UTC)
    normal = start + length
    if morning_hours is None or (in_active_day(start, desk) and in_active_day(normal, desk)):
        return normal
    morning = datetime.combine(start.date(), desk.active_day_start, tzinfo=start.tzinfo)
    while morning <= start:
        morning += timedelta(days=1)
    return max(normal, morning + timedelta(hours=morning_hours))
