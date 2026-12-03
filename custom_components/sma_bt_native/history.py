"""Turn the archive of the inverter into hourly statistics rows.

Free of Home Assistant imports so that it can be tested on its own.
"""

from __future__ import annotations

from bisect import bisect_right
from datetime import date, datetime, time, timedelta, tzinfo


def month_starts(first: date, last: date) -> list[date]:
    """Return the first day of every month from first to last."""
    months = []
    month = first.replace(day=1)
    while month <= last:
        months.append(month)
        month = (month + timedelta(days=32)).replace(day=1)
    return months


def daily_totals(records: list[tuple[int, int]], zone: tzinfo) -> list[tuple[date, float]]:
    """Return (day, total kWh at the start of that day), sorted and cleaned.

    The archive record of day D holds the meter reading before D started. Its
    timestamp is local standard time midnight (01:00 during summer time).
    Overlapping month queries produce duplicates. Readings that are zero or
    lower than an earlier one are dropped.
    """
    by_day: dict[date, float] = {}
    for timestamp, total_wh in records:
        by_day[datetime.fromtimestamp(timestamp, zone).date()] = total_wh / 1000

    totals = []
    highest = 0.0
    for day in sorted(by_day):
        total = by_day[day]
        if total > 0 and total >= highest:
            totals.append((day, total))
            highest = total
    return totals


def daily_hours(
    totals: list[tuple[date, float]], zone: tzinfo, skip: set[date] = frozenset()
) -> dict[int, float]:
    """Return {hour start: kWh at the end of that hour} from daily readings.

    The reading taken before day D is the production up to the end of the day
    before. The time of day is unknown, so it is booked at noon of that day.
    Days in `skip` have finer data and are left out.
    """
    hours = {}
    for day, total in totals:
        produced = day - timedelta(days=1)
        if produced not in skip:
            noon = datetime.combine(produced, time(12), zone)
            hours[int(noon.timestamp()) // 3600 * 3600] = total
    return hours


def complete_days(hours: dict[int, float], zone: tzinfo) -> set[date]:
    """Return the days whose 5 minute values start in the early morning.

    Partly stored days would clash with the daily value booked at noon.
    """
    return {
        moment.date()
        for moment in (datetime.fromtimestamp(hour, zone) for hour in hours)
        if moment.hour <= 6
    }


def five_minute_hours(
    records: list[tuple[int, int]],
) -> tuple[dict[int, float], dict[int, tuple[float, float, float]]]:
    """Return hourly meter readings and AC power from 5 minute records.

    The first result is {hour start: kWh at the end of the hour}, the second
    {hour start: (mean, min, max) power in W}.
    """
    energy: dict[int, float] = {}
    power: dict[int, list[float]] = {}
    previous = None

    for timestamp, total_wh in sorted(set(records)):
        if total_wh <= 0 or (previous and total_wh < previous[1]):
            continue

        # A record on the full hour closes the previous hour.
        hour = (timestamp - 1) // 3600 * 3600
        energy[hour] = total_wh / 1000

        if previous and 0 < timestamp - previous[0] <= 600:
            watt = (total_wh - previous[1]) * 3600 / (timestamp - previous[0])
            power.setdefault(hour, []).append(watt)

        previous = (timestamp, total_wh)

    return energy, {
        hour: (round(sum(v) / len(v), 1), round(min(v), 1), round(max(v), 1))
        for hour, v in power.items()
    }


def plan_rows(
    targets: dict[int, float],
    existing: dict[int, tuple[float, float]],
    before: int,
    tolerance: float = 0.02,
) -> list[tuple[int, float, float, float | None]]:
    """Select the hours to write as (hour start, state, sum, old state).

    An hour is written if it is missing, or if its recorded reading is behind
    the inverter (Home Assistant was not connected and kept the old value).
    `existing` maps hour start to (state, sum) and must not be empty. The sum
    offset is taken from the closest earlier statistic, so the rows join up.
    """
    hours = sorted(existing)
    rows = []

    for hour in sorted(targets):
        if hour >= before:
            continue

        total = targets[hour]
        old = existing.get(hour)

        if old and total - old[0] <= tolerance:
            continue

        index = bisect_right(hours, hour - 1)
        state, total_sum = existing[hours[max(index - 1, 0)]]
        rows.append(
            (hour, total, round(total + total_sum - state, 3), old[0] if old else None)
        )

    return rows


def yearly_yield(totals: list[tuple[date, float]]) -> dict[str, float]:
    """Return the production per year, for checking a dry run."""
    years: dict[str, float] = {}
    for (day, total), (_, next_total) in zip(totals, totals[1:]):
        key = str(day.year)
        years[key] = years.get(key, 0.0) + next_total - total
    return {key: round(value, 1) for key, value in years.items()}
