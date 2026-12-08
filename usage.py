#!/usr/bin/env python3
"""Build the static daily energy usage and overnight heat-pump model."""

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
USAGE_REFRESH_DAYS = 7
GAS_CALORIFIC_VALUE_MJ_M3 = float(
    os.environ.get("GAS_CALORIFIC_VALUE_MJ_M3", "39.0")
)
GAS_VOLUME_CORRECTION = 1.02264
MJ_PER_KWH = 3.6
GAS_BEFORE_MIDDAY_THRESHOLD_KWH = 5.0


def octopus_get(path_or_url, api_key, **kwargs):
    url = path_or_url if path_or_url.startswith("http") else f"{BASE_URL}{path_or_url}"
    response = requests.get(url, auth=(api_key, ""), timeout=30, **kwargs)
    response.raise_for_status()
    return response.json()


def select_property(account):
    properties = [
        prop for prop in account.get("properties", [])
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
        try:
            payload = octopus_get(url, api_key, params=params)
        except requests.HTTPError as exc:
            if exc.response is not None and exc.response.status_code == 410:
                print(f"::warning::Octopus ended pagination early for {path}; stopping fetch.")
                break
            raise
        for result in payload.get("results", []):
            start = datetime.fromisoformat(result["interval_start"].replace("Z", "+00:00"))
            day = start.astimezone(TZ).date().isoformat()
            daily[day] += float(result["consumption"])
        url = payload.get("next")
        params = None
    return dict(daily)


def fetch_consumption_intervals(path, api_key, period_from, period_to):
    intervals = defaultdict(float)
    url = f"{BASE_URL}{path}/consumption/"
    params = {
        "period_from": period_from.isoformat(),
        "period_to": period_to.isoformat(),
        "page_size": 1000,
    }
    while url:
        try:
            payload = octopus_get(url, api_key, params=params)
        except requests.HTTPError as exc:
            if exc.response is not None and exc.response.status_code == 410:
                print(f"::warning::Octopus ended pagination early for {path}; stopping fetch.")
                break
            raise
        for result in payload.get("results", []):
            start = datetime.fromisoformat(
                result["interval_start"].replace("Z", "+00:00")
            ).astimezone(TZ)
            intervals[start.isoformat()] += float(result["consumption"])
        url = payload.get("next")
        params = None
    return dict(intervals)


def usage_fetch_window(existing_rows, end_day):
    history_start, _ = history_bounds(end_day)
    if not existing_rows:
        return history_start, end_day
    saved_days = [date.fromisoformat(row["date"]) for row in existing_rows if row.get("date")]
    if not saved_days:
        return history_start, end_day
    last_saved_day = max(saved_days)
    start_day = max(
        min(last_saved_day, end_day) - timedelta(days=USAGE_REFRESH_DAYS - 1),
        history_start,
    )
    return start_day, end_day


def fetch_meter_usage(prop, api_key, period_from, period_to):
    electricity = defaultdict(float)
    gas = defaultdict(float)
    for point in prop.get("electricity_meter_points", []):
        if point.get("is_export"):
            continue
        meter = select_meter(point)
        if meter:
            values = fetch_consumption(
                f"/v1/electricity-meter-points/{point['mpan']}/meters/{meter['serial_number']}",
                api_key, period_from, period_to,
            )
            for day, value in values.items():
                electricity[day] += value
    for point in prop.get("gas_meter_points", []):
        meter = select_meter(point)
        if meter:
            values = fetch_consumption(
                f"/v1/gas-meter-points/{point['mprn']}/meters/{meter['serial_number']}",
                api_key, period_from, period_to,
            )
            for day, value in values.items():
                gas[day] += value
    return dict(electricity), dict(gas)


def fetch_meter_intervals(prop, api_key, period_from, period_to):
    electricity = defaultdict(float)
    gas = defaultdict(float)
    for point in prop.get("electricity_meter_points", []):
        if point.get("is_export"):
            continue
        meter = select_meter(point)
        if meter:
            values = fetch_consumption_intervals(
                f"/v1/electricity-meter-points/{point['mpan']}/meters/{meter['serial_number']}",
                api_key, period_from, period_to,
            )
            for start, value in values.items():
                electricity[start] += value
    for point in prop.get("gas_meter_points", []):
        meter = select_meter(point)
        if meter:
            values = fetch_consumption_intervals(
                f"/v1/gas-meter-points/{point['mprn']}/meters/{meter['serial_number']}",
                api_key, period_from, period_to,
            )
            for start, value in values.items():
                gas[start] += value
    return dict(electricity), dict(gas)


def fetch_coordinates(postcode):
    response = requests.get(f"https://api.postcodes.io/postcodes/{postcode}", timeout=30)
    response.raise_for_status()
    result = response.json().get("result", {})
    if result.get("latitude") is None or result.get("longitude") is None:
        raise RuntimeError("Could not look up the postcode for weather data")
    return result["latitude"], result["longitude"]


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
    temperature_by_day = {}
    sunshine_by_day = {}
    for day, temperature, seconds in zip(days, temperatures, sunshine):
        if start_day.isoformat() <= day <= end_day.isoformat():
            temperature_by_day[day] = temperature
            sunshine_by_day[day] = None if seconds is None else round(seconds / 3600, 2)
    return temperature_by_day, sunshine_by_day


def gas_m3_to_kwh(volume_m3):
    if volume_m3 is None:
        return None
    return round(
        volume_m3 * GAS_VOLUME_CORRECTION * GAS_CALORIFIC_VALUE_MJ_M3 / MJ_PER_KWH,
        3,
    )


def build_daily_data(start_day, end_day, electricity, gas, temperatures, sunshine=None):
    sunshine = sunshine or {}
    rows = []
    day = start_day
    while day <= end_day:
        key = day.isoformat()
        rows.append({
            "date": key,
            "electricity_kwh": electricity.get(key),
            "gas_kwh": gas_m3_to_kwh(gas.get(key)),
            "temperature_c": temperatures.get(key),
            "sunshine_hours": sunshine.get(key),
        })
        day += timedelta(days=1)
    return rows


def merge_history(existing_rows, refreshed_rows):
    by_date = {row["date"]: dict(row) for row in existing_rows}
    for row in refreshed_rows:
        saved = by_date.setdefault(row["date"], {"date": row["date"]})
        for key, value in row.items():
            if value is not None or key not in saved:
                saved[key] = value
    return [by_date[day] for day in sorted(by_date)]


def interval_fetch_window(existing_intervals, end_day):
    history_start, _ = history_bounds(end_day)
    if not existing_intervals:
        return history_start, end_day
    starts = [
        start
        for values in existing_intervals.values()
        for start, _ in values
        if start
    ]
    if not starts:
        return history_start, end_day
    last_saved_day = max(
        datetime.fromisoformat(start).astimezone(TZ).date()
        for start in starts
    )
    start_day = max(
        min(last_saved_day, end_day) - timedelta(days=USAGE_REFRESH_DAYS - 1),
        history_start,
    )
    return start_day, end_day


def merge_intervals(existing, refreshed):
    merged = {}
    for fuel in ("electricity_kwh", "gas_m3"):
        by_start = {start: value for start, value in existing.get(fuel, [])}
        by_start.update(refreshed.get(fuel, []))
        merged[fuel] = [
            [start, round(value, 6)]
            for start, value in sorted(by_start.items())
        ]
    return merged


def history_bounds(end_day):
    return end_day - timedelta(days=HISTORY_DAYS - 1), end_day


def weather_start_day(existing_rows, start_day):
    saved = [date.fromisoformat(row["date"]) for row in existing_rows if row.get("date")]
    return min([start_day, *saved])


def build_overnight_advisory(intervals, rows, weather_forecast):
    """Choose 04:00-07:00 or 00:00-07:00 heat-pump use from comparable nights."""
    if not weather_forecast:
        return None
    target = weather_forecast[0]
    target_temperature = target.get("temperature_c")
    if target_temperature is None:
        return None

    electric_intervals = intervals.get("electricity_kwh", []) if intervals else []
    gas_intervals = intervals.get("gas_m3", []) if intervals else []
    pre_morning_kwh = defaultdict(float)
    morning_kwh = defaultdict(float)
    gas_before_midday_kwh = defaultdict(float)

    for start, value in electric_intervals:
        local = datetime.fromisoformat(start).astimezone(TZ)
        day = local.date().isoformat()
        if 0 <= local.hour < 4:
            pre_morning_kwh[day] += value
        if 4 <= local.hour < 7:
            morning_kwh[day] += value
    for start, value in gas_intervals:
        local = datetime.fromisoformat(start).astimezone(TZ)
        if 0 <= local.hour < 12:
            day = local.date().isoformat()
            gas_before_midday_kwh[day] += gas_m3_to_kwh(value) or 0.0

    temperatures = {
        row["date"]: row["temperature_c"]
        for row in rows
        if row.get("temperature_c") is not None
    }
    def strategy(mode):
        observations = []
        for day, temperature in temperatures.items():
            if mode == "morning":
                overnight_kwh = morning_kwh[day]
                if overnight_kwh < 1.0:
                    continue
            else:
                overnight_kwh = pre_morning_kwh[day] + morning_kwh[day]
                if pre_morning_kwh[day] < 3.0 or morning_kwh[day] < 1.0:
                    continue
            if abs(temperature - target_temperature) > 3:
                continue
            gas_kwh = gas_before_midday_kwh[day]
            observations.append({
                "date": day,
                "substantial_gas": gas_kwh > GAS_BEFORE_MIDDAY_THRESHOLD_KWH,
            })
        observations.sort(
            key=lambda item: (
                abs(temperatures[item["date"]] - target_temperature),
                item["date"],
            )
        )
        observations = observations[:12]
        if len(observations) < 5:
            return {"comparable_nights": len(observations), "avoided_pct": None}
        avoided_pct = round(
            100 * sum(not item["substantial_gas"] for item in observations)
            / len(observations)
        )
        return {
            "comparable_nights": len(observations),
            "avoided_pct": avoided_pct,
            "comparable_dates": [item["date"] for item in observations],
        }

    morning = strategy("morning")
    all_night = strategy("all_night")

    if (
        all_night["avoided_pct"] is not None
        and all_night["avoided_pct"] >= 70
        and (
            morning["avoided_pct"] is None
            or all_night["avoided_pct"] > morning["avoided_pct"]
        )
    ):
        recommendation = "Run heat pump from midnight"
        comparable_nights = all_night["comparable_nights"]
    elif morning["avoided_pct"] is not None and morning["avoided_pct"] >= 70:
        recommendation = "Run heat pump 4am to 7am"
        comparable_nights = morning["comparable_nights"]
    elif (
        morning["avoided_pct"] is not None
        and morning["avoided_pct"] <= 30
    ) or (
        all_night["avoided_pct"] is not None
        and all_night["avoided_pct"] <= 30
    ):
        recommendation = "Keep boiler available"
        comparable_nights = max(
            morning["comparable_nights"],
            all_night["comparable_nights"],
        )
    else:
        recommendation = "Uncertain"
        comparable_nights = max(
            morning["comparable_nights"],
            all_night["comparable_nights"],
        )

    if comparable_nights < 5:
        recommendation = "Not enough comparable nights"

    return {
        "date": target["date"],
        "forecast_temperature_c": round(target_temperature, 1),
        "recommendation": recommendation,
        "comparable_nights": comparable_nights,
        "substantial_gas_threshold_kwh": GAS_BEFORE_MIDDAY_THRESHOLD_KWH,
    }


def fetch_weather_forecast(latitude, longitude):
    response = requests.get(
        "https://api.open-meteo.com/v1/forecast",
        params={
            "latitude": latitude,
            "longitude": longitude,
            "daily": "temperature_2m_mean",
            "timezone": "Europe/London",
            "forecast_days": 1,
        },
        timeout=30,
    )
    response.raise_for_status()
    daily = response.json().get("daily", {})
    days = daily.get("time", [])
    temperatures = daily.get("temperature_2m_mean") or [None] * len(days)
    return [
        {"date": day, "temperature_c": temperature}
        for day, temperature in zip(days, temperatures)
    ]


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

    existing_rows = []
    existing_intervals = {}
    history_path = OUT_DIR / "usage-data.json"
    if history_path.exists():
        try:
            existing_data = json.loads(history_path.read_text())
            existing_rows = existing_data.get("days", [])
            existing_intervals = existing_data.get("intervals", {})
        except (json.JSONDecodeError, OSError) as exc:
            raise RuntimeError(f"Could not read existing usage history: {exc}") from exc

    fetch_start, fetch_end = usage_fetch_window(existing_rows, end_day)
    period_from = datetime.combine(fetch_start, datetime.min.time(), tzinfo=TZ).astimezone(timezone.utc)
    period_to = datetime.combine(fetch_end + timedelta(days=1), datetime.min.time(), tzinfo=TZ).astimezone(timezone.utc)
    electricity, gas = fetch_meter_usage(prop, api_key, period_from, period_to)

    interval_start, interval_end = interval_fetch_window(existing_intervals, end_day)
    interval_from = datetime.combine(interval_start, datetime.min.time(), tzinfo=TZ).astimezone(timezone.utc)
    interval_to = datetime.combine(interval_end + timedelta(days=1), datetime.min.time(), tzinfo=TZ).astimezone(timezone.utc)
    electricity_intervals, gas_intervals = fetch_meter_intervals(
        prop, api_key, interval_from, interval_to
    )
    intervals = merge_intervals(existing_intervals, {
        "electricity_kwh": [[start, value] for start, value in sorted(electricity_intervals.items())],
        "gas_m3": [[start, value] for start, value in sorted(gas_intervals.items())],
    })

    latitude, longitude = fetch_coordinates(prop["postcode"])
    weather_start = weather_start_day(existing_rows, fetch_start)
    temperatures, sunshine = fetch_weather(latitude, longitude, weather_start, fetch_end)
    refreshed_rows = build_daily_data(
        weather_start, fetch_end, electricity, gas, temperatures, sunshine
    )
    rows = merge_history(existing_rows, refreshed_rows)

    try:
        weather_forecast = fetch_weather_forecast(latitude, longitude)
    except requests.RequestException as exc:
        print(f"::warning::Overnight model skipped: weather forecast unavailable ({exc})")
        weather_forecast = []
    advisory = build_overnight_advisory(intervals, rows, weather_forecast)

    data = {
        "updated": datetime.now(TZ).strftime("%a %d %b %Y %H:%M"),
        "gas_conversion": {
            "volume_correction": GAS_VOLUME_CORRECTION,
            "calorific_value_mj_m3": GAS_CALORIFIC_VALUE_MJ_M3,
        },
        "intervals": intervals,
        "days": rows,
    }
    if advisory:
        data["overnight_advisory"] = advisory

    OUT_DIR.mkdir(exist_ok=True)
    (OUT_DIR / "usage-data.json").write_text(json.dumps(data, indent=2) + "\n")
    print(f"Wrote {len(rows)} usage days to {OUT_DIR}/usage-data.json")


if __name__ == "__main__":
    main()
