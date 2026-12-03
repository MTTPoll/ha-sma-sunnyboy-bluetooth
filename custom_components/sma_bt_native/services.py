"""Services to read and import the yield history stored in the inverter."""

from __future__ import annotations

import asyncio
from datetime import date, datetime, time, timedelta, timezone

import voluptuous as vol

from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.models import (
    StatisticData,
    StatisticMeanType,
    StatisticMetaData,
)
from homeassistant.components.recorder.statistics import (
    async_import_statistics,
    get_metadata,
    statistics_during_period,
)
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util

from .const import DOMAIN, SENSOR_AC_POWER, SENSOR_ENERGY_TOTAL
from .history import (
    complete_days,
    daily_hours,
    daily_totals,
    five_minute_hours,
    month_starts,
    plan_rows,
    yearly_yield,
)
from .protocol import ARCHIVE_DAY, ARCHIVE_MONTH, SMAResponseError

SERVICE_READ_ARCHIVE = "read_archive"
SERVICE_IMPORT_HISTORY = "import_history"

SCHEMA = vol.Schema(
    {
        vol.Required("date"): cv.date,
        vol.Required("resolution", default="month"): vol.In(["day", "month"]),
    }
)

IMPORT_SCHEMA = vol.Schema(
    {
        vol.Required("start_date", default=date(2010, 12, 1)): cv.date,
        vol.Required("dry_run", default=True): cv.boolean,
        # Only look at the last days, for a regular gap filling automation.
        vol.Optional("days"): vol.All(vol.Coerce(int), vol.Range(min=1, max=3650)),
    }
)

# The inverter keeps 5 minute values for a limited time only.
MAX_FIVE_MINUTE_DAYS = 200


def _month_range(day: date) -> tuple[int, int]:
    """Return the query window for the daily values of a month."""
    noon = datetime.combine(day.replace(day=1), time(12), dt_util.DEFAULT_TIME_ZONE)
    return (
        int((noon - timedelta(days=2)).timestamp()),
        int((noon + timedelta(days=32)).timestamp()),
    )


async def _read_archive_retry(hass: HomeAssistant, client, command, start, end):
    """Read the archive; retry because the Bluetooth socket may still be busy."""
    for attempt in range(3):
        try:
            return await hass.async_add_executor_job(
                client.read_archive, command, start, end
            )
        except SMAResponseError as err:
            if err.code == 0x15:  # no data for this period
                return []
            error = err
        except Exception as err:
            error = err
        await asyncio.sleep(5 * (attempt + 1))
    raise error


async def _read_five_minutes(hass, client, first: date, failed: list) -> list:
    """Read 5 minute values backwards from today until the inverter has none."""
    records = []
    empty = 0
    day = dt_util.now().date()
    first = max(first, day - timedelta(days=MAX_FIVE_MINUTE_DAYS))

    while day >= first and empty < 7 and len(failed) < 3:
        midnight = int(
            datetime.combine(day, time(), dt_util.DEFAULT_TIME_ZONE).timestamp()
        )
        try:
            found = await _read_archive_retry(
                hass, client, ARCHIVE_DAY, midnight - 600, midnight + 86100
            )
            records.extend(found)
            empty = 0 if found else empty + 1
        except Exception as err:
            failed.append(f"{day}: {err}")
        day -= timedelta(days=1)
        await asyncio.sleep(0.3)

    return records


async def _statistics(hass: HomeAssistant, statistic_id: str, types: set) -> list:
    return (
        await get_instance(hass).async_add_executor_job(
            statistics_during_period,
            hass,
            datetime(2000, 1, 1, tzinfo=timezone.utc),
            None,
            {statistic_id},
            "hour",
            None,
            types,
        )
    ).get(statistic_id, [])


async def _check_unit(hass: HomeAssistant, statistic_id: str, unit: str) -> None:
    metadata = await get_instance(hass).async_add_executor_job(
        lambda: get_metadata(hass, statistic_ids={statistic_id})
    )
    if statistic_id in metadata:
        found = metadata[statistic_id][1]["unit_of_measurement"]
        if found != unit:
            raise HomeAssistantError(
                f"Statistics of {statistic_id} use {found}, not {unit}"
            )


def _utc(hour: int) -> datetime:
    return datetime.fromtimestamp(hour, timezone.utc)


async def _import_history(hass: HomeAssistant, call: ServiceCall) -> dict:
    entry_id, coordinator = next(iter(hass.data.get(DOMAIN, {}).items()), (None, None))
    if coordinator is None:
        raise HomeAssistantError("No SMA inverter is configured")

    registry = er.async_get(hass)
    energy_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{entry_id}_{SENSOR_ENERGY_TOTAL}"
    )
    if energy_id is None:
        raise HomeAssistantError("The SMA Energy Total sensor does not exist")
    power_id = registry.async_get_entity_id(
        "sensor", DOMAIN, f"{entry_id}_{SENSOR_AC_POWER}"
    )

    await _check_unit(hass, energy_id, "kWh")
    existing = {
        int(row["start"]): (row["state"], row["sum"])
        for row in await _statistics(hass, energy_id, {"state", "sum"})
        if row.get("state") is not None and row.get("sum") is not None
    }
    if not existing:
        raise HomeAssistantError(
            f"{energy_id} has no statistics yet. Let it record for some hours first."
        )

    dry_run = call.data["dry_run"]
    zone = dt_util.DEFAULT_TIME_ZONE
    today = dt_util.now().date()
    first = call.data["start_date"]
    if "days" in call.data:
        first = today - timedelta(days=call.data["days"])
    client = coordinator.sma_client
    failed: list[str] = []

    daily_records = []
    for month in month_starts(first, today):
        try:
            daily_records.extend(
                await _read_archive_retry(
                    hass, client, ARCHIVE_MONTH, *_month_range(month)
                )
            )
        except Exception as err:
            failed.append(f"{month:%Y-%m}: {err}")
            if len(failed) >= 3:
                break
        await asyncio.sleep(0.3)

    # The month queries cover whole months. Read the 5 minute values for the same
    # period, otherwise days before `first` only get one value at the day's end.
    five_records = await _read_five_minutes(
        hass, client, first.replace(day=1) - timedelta(days=2), failed
    )

    # A missing period would show up as one huge value, so never import an
    # incomplete history.
    if failed and not dry_run:
        raise HomeAssistantError(f"Nothing imported, reading failed: {failed}")

    totals = daily_totals(daily_records, zone)
    five_energy, five_power = five_minute_hours(five_records)
    fine_days = complete_days(five_energy, zone)

    def _day(hour):
        return datetime.fromtimestamp(hour, zone).date()

    five_energy = {h: v for h, v in five_energy.items() if _day(h) in fine_days}
    five_power = {h: v for h, v in five_power.items() if _day(h) in fine_days}
    # Never put a daily value into a day which already has finer statistics.
    skip = fine_days | {_day(hour) for hour in existing}
    targets = {**daily_hours(totals, zone, skip), **five_energy}

    # Leave the running and the previous hour to the recorder.
    before = int(dt_util.utcnow().timestamp()) // 3600 * 3600 - 3600
    rows = plan_rows(targets, existing, before)

    # Home Assistant counts the oldest statistic from zero, so a negative sum
    # there would show up as a huge negative yield. Shift all sums so that the
    # oldest one is zero.
    sums = {hour: total_sum for hour, (_state, total_sum) in existing.items()}
    sums.update({hour: total_sum for hour, _state, total_sum, _old in rows})
    oldest = min(sums)
    shift = round(-sums[oldest], 3)

    # AC power: fill missing hours and hours where Home Assistant was clearly
    # not connected.
    power_rows = []
    if power_id and five_power:
        await _check_unit(hass, power_id, "W")
        known = {
            int(row["start"])
            for row in await _statistics(hass, power_id, {"mean"})
            if row.get("mean") is not None
        }
        stale = {r[0] for r in rows if r[3] is not None and r[1] - r[3] > 0.5}
        power_rows = [
            (hour, values)
            for hour, values in sorted(five_power.items())
            if hour < before and (hour not in known or hour in stale)
        ]

    if rows and not dry_run:
        async_import_statistics(
            hass,
            StatisticMetaData(
                mean_type=StatisticMeanType.NONE,
                has_sum=True,
                name=None,
                source="recorder",
                statistic_id=energy_id,
                unit_class="energy",
                unit_of_measurement="kWh",
            ),
            [
                StatisticData(start=_utc(hour), state=state, sum=total_sum)
                for hour, state, total_sum, _old in rows
            ],
        )

    if abs(shift) > 0.001 and not dry_run:
        # Queued after the import; also adjusts the short term statistics, so
        # the recorder continues from the shifted sum.
        get_instance(hass).async_adjust_statistics(
            energy_id, _utc(oldest), shift, "kWh"
        )

    if power_rows and not dry_run:
        async_import_statistics(
            hass,
            StatisticMetaData(
                mean_type=StatisticMeanType.ARITHMETIC,
                has_sum=False,
                name=None,
                source="recorder",
                statistic_id=power_id,
                unit_class="power",
                unit_of_measurement="W",
            ),
            [
                StatisticData(start=_utc(hour), mean=mean, min=low, max=high)
                for hour, (mean, low, high) in power_rows
            ],
        )

    def _local(hour):
        return dt_util.as_local(_utc(hour)).isoformat()

    def _show(row):
        return {"time": _local(row[0]), "state_kwh": row[1], "sum_kwh": row[2]}

    return {
        "dry_run": dry_run,
        "energy_rows": len(rows),
        "energy_rows_missing": sum(r[3] is None for r in rows),
        "energy_rows_corrected": sum(r[3] is not None for r in rows),
        "power_rows": len(power_rows),
        "sum_shift_kwh": shift,
        "daily_values_from": totals[0][0].isoformat() if totals else None,
        "hourly_values_from": _local(min(five_energy)) if five_energy else None,
        "first_rows": [_show(row) for row in rows[:3]],
        "last_rows": [_show(row) for row in rows[-3:]],
        "yield_per_year_kwh": yearly_yield(totals),
        "failed": failed,
    }


def async_register_services(hass: HomeAssistant) -> None:
    if hass.services.has_service(DOMAIN, SERVICE_READ_ARCHIVE):
        return

    async def _read_archive(call: ServiceCall) -> dict:
        coordinator = next(iter(hass.data.get(DOMAIN, {}).values()), None)
        if coordinator is None:
            raise HomeAssistantError("No SMA inverter is configured")

        day = call.data["date"]
        zone = dt_util.DEFAULT_TIME_ZONE

        if call.data["resolution"] == "day":
            # 5 minute values of one day.
            midnight = int(datetime.combine(day, time(), zone).timestamp())
            command, start, end = ARCHIVE_DAY, midnight - 600, midnight + 86100
        else:
            # Daily values of one month.
            command = ARCHIVE_MONTH
            start, end = _month_range(day)

        try:
            records = await hass.async_add_executor_job(
                coordinator.sma_client.read_archive, command, start, end
            )
        except Exception as err:
            raise HomeAssistantError(f"Reading the SMA archive failed: {err}") from err

        return {
            "count": len(records),
            "records": [
                {
                    "time": dt_util.as_local(
                        dt_util.utc_from_timestamp(timestamp)
                    ).isoformat(),
                    "total_kwh": total_wh / 1000,
                }
                for timestamp, total_wh in records
            ],
        }

    hass.services.async_register(
        DOMAIN,
        SERVICE_READ_ARCHIVE,
        _read_archive,
        schema=SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )

    lock = asyncio.Lock()

    async def _import(call: ServiceCall) -> dict:
        if lock.locked():
            raise HomeAssistantError("An import is already running")
        async with lock:
            return await _import_history(hass, call)

    hass.services.async_register(
        DOMAIN,
        SERVICE_IMPORT_HISTORY,
        _import,
        schema=IMPORT_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )


def async_remove_services(hass: HomeAssistant) -> None:
    hass.services.async_remove(DOMAIN, SERVICE_READ_ARCHIVE)
    hass.services.async_remove(DOMAIN, SERVICE_IMPORT_HISTORY)
