#!/usr/bin/env python3
"""Build a static daily energy-usage and weather page from Octopus data."""

import json
import os
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import requests


BASE_URL = "https://api.octopus.energy"
OUT_DIR = Path("docs")
TZ = ZoneInfo("Europe/London")
HISTORY_DAYS = 730
GAS_CALORIFIC_VALUE_MJ_M3 = float(
    os.environ.get("GAS_CALORIFIC_VALUE_MJ_M3", "39.0")
)
GAS_VOLUME_CORRECTION = 1.02264
MJ_PER_KWH = 3.6


def octopus_get(path_or_url, api_key, **kwargs):
    url = path_or_url if path_or_url.startswith("http") else f"{BASE_URL}{path_or_url}"
    response = requests.get(
        url,
        auth=(api_key, ""),
        timeout=30,
        **kwargs,
    )
    response.raise_for_status()
    return response.json()


def select_property(account):
    properties = [
        prop
        for prop in account.get("properties", [])
        if prop.get("electricity_meter_points") or prop.get("gas_meter_points")
    ]
    if not account.get("properties"):
        raise RuntimeError("The Octopus account has no properties")
    for prop in properties:
        if not prop.get("moved_out_at"):
            return prop
    if properties:
        return properties[0]
    raise RuntimeError("No electricity or gas meter points found on the Octopus account")


def select_meter(point):
    meters = point.get("meters", [])
    if not meters:
        return None
    return next((meter for meter in meters if meter.get("is_active")), meters[-1])


def fetch_consumption(path, api_key, period_from, period_to):
    daily = defaultdict(float)
    url = f"{BASE_URL}{path}/consumption/"
    params = {
        "period_from": period_from.isoformat(),
        "period_to": period_to.isoformat(),
        "group_by": "day",
        "page_size": 100,
    }
    while url:
        payload = octopus_get(url, api_key, params=params)
        for result in payload.get("results", []):
            start = datetime.fromisoformat(result["interval_start"].replace("Z", "+00:00"))
            local_day = start.astimezone(TZ).date().isoformat()
            daily[local_day] += float(result["consumption"])
        url = payload.get("next")
        params = None
    return dict(daily)


def fetch_meter_usage(prop, api_key, period_from, period_to):
    electricity = defaultdict(float)
    gas = defaultdict(float)

    for point in prop.get("electricity_meter_points", []):
        if point.get("is_export"):
            continue
        meter = select_meter(point)
        if not meter:
            continue
        values = fetch_consumption(
            f"/v1/electricity-meter-points/{point['mpan']}/meters/{meter['serial_number']}",
            api_key,
            period_from,
            period_to,
        )
        for day, value in values.items():
            electricity[day] += value

    for point in prop.get("gas_meter_points", []):
        meter = select_meter(point)
        if not meter:
            continue
        values = fetch_consumption(
            f"/v1/gas-meter-points/{point['mprn']}/meters/{meter['serial_number']}",
            api_key,
            period_from,
            period_to,
        )
        for day, value in values.items():
            gas[day] += value

    return dict(electricity), dict(gas)


def fetch_coordinates(postcode):
    response = requests.get(
        f"https://api.postcodes.io/postcodes/{postcode}",
        timeout=30,
    )
    response.raise_for_status()
    payload = response.json().get("result", {})
    latitude = payload.get("latitude")
    longitude = payload.get("longitude")
    if latitude is None or longitude is None:
        raise RuntimeError("Could not look up the postcode for weather data")
    return latitude, longitude


def fetch_weather(latitude, longitude, start_day, end_day):
    response = requests.get(
        "https://archive-api.open-meteo.com/v1/archive",
        params={
            "latitude": latitude,
            "longitude": longitude,
            "daily": "temperature_2m_mean,sunshine_duration",
            "timezone": "Europe/London",
            "start_date": start_day.isoformat(),
            "end_date": end_day.isoformat(),
        },
        timeout=60,
    )
    response.raise_for_status()
    daily = response.json().get("daily", {})
    days = daily.get("time", [])
    temperatures = daily.get("temperature_2m_mean") or [None] * len(days)
    sunshine = daily.get("sunshine_duration") or [None] * len(days)
    temperature_by_day, sunshine_by_day = {}, {}
    for day, temperature, seconds in zip(days, temperatures, sunshine):
        if not start_day.isoformat() <= day <= end_day.isoformat():
            continue
        temperature_by_day[day] = temperature
        sunshine_by_day[day] = None if seconds is None else round(seconds / 3600, 2)
    return temperature_by_day, sunshine_by_day


def build_daily_data(start_day, end_day, electricity, gas, temperatures, sunshine=None):
    sunshine = sunshine or {}
    rows = []
    day = start_day
    while day <= end_day:
        key = day.isoformat()
        rows.append(
            {
                "date": key,
                "electricity_kwh": electricity.get(key),
                "gas_kwh": gas_m3_to_kwh(gas.get(key)),
                "temperature_c": temperatures.get(key),
                "sunshine_hours": sunshine.get(key),
            }
        )
        day += timedelta(days=1)
    return rows


def gas_m3_to_kwh(volume_m3):
    if volume_m3 is None:
        return None
    return round(
        volume_m3
        * GAS_VOLUME_CORRECTION
        * GAS_CALORIFIC_VALUE_MJ_M3
        / MJ_PER_KWH,
        3,
    )


def merge_history(existing_rows, refreshed_rows):
    migrated_rows = []
    for row in existing_rows:
        migrated = dict(row)
        if migrated.get("gas_kwh") is None and migrated.get("gas_m3") is not None:
            migrated["gas_kwh"] = gas_m3_to_kwh(migrated["gas_m3"])
            migrated.pop("gas_m3", None)
        migrated_rows.append(migrated)
    by_date = {row["date"]: row for row in migrated_rows}
    for row in refreshed_rows:
        saved = by_date.setdefault(row["date"], {"date": row["date"]})
        for key, value in row.items():
            if value is not None or key not in saved:
                saved[key] = value
    return [by_date[day] for day in sorted(by_date)]


def history_bounds(end_day):
    return end_day - timedelta(days=HISTORY_DAYS - 1), end_day


def weather_start_day(existing_rows, start_day):
    saved = [date.fromisoformat(row["date"]) for row in existing_rows if row.get("date")]
    return min([start_day, *saved])


def main():
    api_key = os.environ.get("OCTOPUS_API_KEY")
    account_number = os.environ.get("OCTOPUS_ACCOUNT_NUMBER")
    if not api_key or not account_number:
        raise RuntimeError(
            "Set OCTOPUS_API_KEY and OCTOPUS_ACCOUNT_NUMBER in GitHub Actions"
        )

    account = octopus_get(f"/v1/accounts/{account_number}/", api_key)
    prop = select_property(account)
    end_day = datetime.now(TZ).date() - timedelta(days=1)
    start_day, end_day = history_bounds(end_day)
    period_from = datetime.combine(
        start_day, datetime.min.time(), tzinfo=TZ
    ).astimezone(timezone.utc)
    period_to = datetime.combine(
        end_day + timedelta(days=1), datetime.min.time(), tzinfo=TZ
    ).astimezone(timezone.utc)

    history_path = OUT_DIR / "usage-data.json"
    existing_rows = []
    if history_path.exists():
        try:
            existing_rows = json.loads(history_path.read_text()).get("days", [])
        except (json.JSONDecodeError, OSError) as exc:
            raise RuntimeError(f"Could not read existing usage history: {exc}") from exc

    electricity, gas = fetch_meter_usage(prop, api_key, period_from, period_to)
    latitude, longitude = fetch_coordinates(prop["postcode"])
    # Weather covers all saved history, so older days gain new weather fields.
    weather_start = weather_start_day(existing_rows, start_day)
    temperatures, sunshine = fetch_weather(latitude, longitude, weather_start, end_day)
    refreshed_rows = build_daily_data(
        weather_start, end_day, electricity, gas, temperatures, sunshine
    )
    rows = merge_history(existing_rows, refreshed_rows)

    data = {
        "updated": datetime.now(TZ).strftime("%a %d %b %Y %H:%M"),
        "gas_conversion": {
            "volume_correction": GAS_VOLUME_CORRECTION,
            "calorific_value_mj_m3": GAS_CALORIFIC_VALUE_MJ_M3,
        },
        "days": rows,
    }
    OUT_DIR.mkdir(exist_ok=True)
    (OUT_DIR / "usage-data.json").write_text(json.dumps(data, indent=2) + "\n")
    print(f"Wrote {len(rows)} usage days to {OUT_DIR}/usage-data.json")


if __name__ == "__main__":
    main()
