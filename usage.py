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
FORECAST_DAYS = 7
# Usage before the heating system changed is not comparable, so it is not used for training.
HEATING_CHANGE_DATE = "2025-09-15"
RECENT_DAYS = 7
USAGE_REFRESH_DAYS = 7
MIN_TRAINING_DAYS = 30
BACKTEST_DAYS = 90
BACKTEST_REFIT_DAYS = 7
HEATING_BASES_C = list(range(8, 21))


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
        try:
            payload = octopus_get(url, api_key, params=params)
        except requests.HTTPError as exc:
            if exc.response is not None and exc.response.status_code == 410:
                print(f"::warning::Octopus API ended the pagination window early for {path}; stopping fetch.")
                break
            raise
        for result in payload.get("results", []):
            start = datetime.fromisoformat(result["interval_start"].replace("Z", "+00:00"))
            local_day = start.astimezone(TZ).date().isoformat()
            daily[local_day] += float(result["consumption"])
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
                print(f"::warning::Octopus API ended the pagination window early for {path}; stopping fetch.")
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
    saved_days = [
        date.fromisoformat(row["date"])
        for row in existing_rows
        if row.get("date")
    ]
    if not saved_days:
        return history_start, end_day
    last_saved_day = max(saved_days)
    start_day = max(
        min(last_saved_day, end_day) - timedelta(days=USAGE_REFRESH_DAYS - 1),
        history_start,
    )
    return start_day, end_day


def ensure_usage_history(existing_rows, end_day):
    if not existing_rows:
        return [], False
    saved_days = [date.fromisoformat(row["date"]) for row in existing_rows if row.get("date")]
    if not saved_days:
        return [], False
    last_saved_day = max(saved_days)
    return existing_rows, last_saved_day >= end_day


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


def fetch_meter_intervals(prop, api_key, period_from, period_to):
    electricity = defaultdict(float)
    gas = defaultdict(float)

    for point in prop.get("electricity_meter_points", []):
        if point.get("is_export"):
            continue
        meter = select_meter(point)
        if not meter:
            continue
        values = fetch_consumption_intervals(
            f"/v1/electricity-meter-points/{point['mpan']}/meters/{meter['serial_number']}",
            api_key,
            period_from,
            period_to,
        )
        for start, value in values.items():
            electricity[start] += value

    for point in prop.get("gas_meter_points", []):
        meter = select_meter(point)
        if not meter:
            continue
        values = fetch_consumption_intervals(
            f"/v1/gas-meter-points/{point['mprn']}/meters/{meter['serial_number']}",
            api_key,
            period_from,
            period_to,
        )
        for start, value in values.items():
            gas[start] += value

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


def fetch_weather_forecast(latitude, longitude, days=FORECAST_DAYS):
    response = requests.get(
        "https://api.open-meteo.com/v1/forecast",
        params={
            "latitude": latitude,
            "longitude": longitude,
            "daily": "temperature_2m_mean,temperature_2m_max,temperature_2m_min,sunshine_duration",
            "timezone": "Europe/London",
            "forecast_days": days,
        },
        timeout=30,
    )
    response.raise_for_status()
    daily = response.json().get("daily", {})
    count = len(daily.get("time", []))
    column = lambda name: daily.get(name) or [None] * count
    forecast = []
    for day, mean, high, low, seconds in zip(
        daily.get("time", []),
        column("temperature_2m_mean"),
        column("temperature_2m_max"),
        column("temperature_2m_min"),
        column("sunshine_duration"),
    ):
        if mean is None and high is not None and low is not None:
            mean = (high + low) / 2
        forecast.append({
            "date": day,
            "temperature_c": None if mean is None else round(mean, 1),
            "sunshine_hours": None if seconds is None else round(seconds / 3600, 2),
        })
    return forecast


def solve_least_squares(features, targets):
    size = len(features[0])
    matrix = [
        [sum(row[i] * row[j] for row in features) for j in range(size)]
        + [sum(row[i] * target for row, target in zip(features, targets))]
        for i in range(size)
    ]
    for col in range(size):
        pivot = max(range(col, size), key=lambda r: abs(matrix[r][col]))
        matrix[col], matrix[pivot] = matrix[pivot], matrix[col]
        if abs(matrix[col][col]) < 1e-12:
            return None
        for r in range(size):
            if r != col:
                factor = matrix[r][col] / matrix[col][col]
                matrix[r] = [a - factor * b for a, b in zip(matrix[r], matrix[col])]
    return [matrix[i][size] / matrix[i][i] for i in range(size)]


def mean(values):
    return sum(values) / len(values)


def has_reading(row, field):
    return None not in (row.get("temperature_c"), row.get("sunshine_hours"), row.get(field))


def recent_window(by_date, last_day, field):
    """Return the RECENT_DAYS rows ending on last_day, or None if any are unusable."""
    window = [
        by_date.get((last_day - timedelta(days=offset)).isoformat())
        for offset in range(RECENT_DAYS)
    ]
    if not all(window) or not all(has_reading(row, field) for row in window):
        return None
    if window[-1]["date"] < HEATING_CHANGE_DATE:
        return None
    return window


def weather_change(weather, window, base_c):
    heating = lambda temperature: max(0.0, base_c - temperature)
    return [
        heating(weather["temperature_c"]) - mean([heating(r["temperature_c"]) for r in window]),
        weather["sunshine_hours"] - mean([r["sunshine_hours"] for r in window]),
    ]


def training_pairs(rows, field, horizon, latest_known):
    """Pair each past day with the 7 days that would have been known `horizon` days before."""
    by_date = {row["date"]: row for row in rows}
    pairs = []
    for row in rows:
        if not HEATING_CHANGE_DATE <= row["date"] <= latest_known or not has_reading(row, field):
            continue
        window = recent_window(by_date, date.fromisoformat(row["date"]) - timedelta(days=horizon), field)
        if window:
            pairs.append((row, window))
    return pairs


def fit_weather_adjustment(pairs, field):
    """Fit use - recent average = b * heating-degree change + c * sunshine change.

    The heating base temperature is chosen by search.
    """
    if len(pairs) < MIN_TRAINING_DAYS:
        return None
    best = None
    for base in HEATING_BASES_C:
        features = [weather_change(row, window, base) for row, window in pairs]
        targets = [row[field] - mean([r[field] for r in window]) for row, window in pairs]
        coefficients = solve_least_squares(features, targets)
        if coefficients is None:
            continue
        squared = sum(
            (sum(c * x for c, x in zip(coefficients, feature)) - target) ** 2
            for feature, target in zip(features, targets)
        )
        if best is None or squared < best[0]:
            best = (squared, base, coefficients)
    if best is None:
        return None
    _, base, (per_degree, per_sun_hour) = best
    return {"base_c": base, "per_heating_degree": round(per_degree, 3),
            "per_sunshine_hour": round(per_sun_hour, 3), "training_days": len(pairs)}


def predict_usage(model, weather, window, field):
    recent = mean([row[field] for row in window])
    if model is None or weather.get("temperature_c") is None or weather.get("sunshine_hours") is None:
        return round(recent, 1)
    change = weather_change(weather, window, model["base_c"])
    adjustment = model["per_heating_degree"] * change[0] + model["per_sunshine_hour"] * change[1]
    return round(max(0.0, recent + adjustment), 1)


def backtest(rows, field, horizon):
    """Replay the last BACKTEST_DAYS, using only data available before each day."""
    by_date = {row["date"]: row for row in rows}
    model, fitted_to = None, None
    model_errors, recent_errors = [], []
    for row in rows[-BACKTEST_DAYS:]:
        if not has_reading(row, field):
            continue
        latest_known = date.fromisoformat(row["date"]) - timedelta(days=horizon)
        window = recent_window(by_date, latest_known, field)
        if window is None:
            continue
        if fitted_to is None or (latest_known - fitted_to).days >= BACKTEST_REFIT_DAYS:
            model = fit_weather_adjustment(
                training_pairs(rows, field, horizon, latest_known.isoformat()), field
            )
            fitted_to = latest_known
        model_errors.append(abs(predict_usage(model, row, window, field) - row[field]))
        recent_errors.append(abs(mean([r[field] for r in window]) - row[field]))
    if not model_errors:
        return None
    return {
        "days": len(model_errors),
        "typical_error_kwh": round(mean(model_errors), 1),
        "recent_average_error_kwh": round(mean(recent_errors), 1),
    }


def build_usage_forecast(rows, weather_forecast):
    """Predict each fuel from its last 7 days, adjusted for the forecast weather change."""
    by_date = {row["date"]: row for row in rows}
    fuels = {"electricity": "electricity_kwh", "gas": "gas_kwh"}
    latest = {
        fuel: max((row["date"] for row in rows if has_reading(row, field)), default=None)
        for fuel, field in fuels.items()
    }
    cache = {}
    days = []
    for weather in weather_forecast:
        day = {**weather}
        for fuel, field in fuels.items():
            day[f"{fuel}_kwh"] = None
            if latest[fuel] is None:
                continue
            last_day = date.fromisoformat(latest[fuel])
            horizon = (date.fromisoformat(weather["date"]) - last_day).days
            window = recent_window(by_date, last_day, field)
            if horizon < 1 or window is None:
                continue
            if (fuel, horizon) not in cache:
                cache[fuel, horizon] = (
                    fit_weather_adjustment(training_pairs(rows, field, horizon, latest[fuel]), field),
                    backtest(rows, field, horizon),
                )
            model, accuracy = cache[fuel, horizon]
            day[f"{fuel}_kwh"] = predict_usage(model, weather, window, field)
            day[f"{fuel}_recent_average_kwh"] = round(mean([r[field] for r in window]), 1)
            day[f"{fuel}_accuracy"] = accuracy
            day["days_ahead"] = horizon
        day["total_kwh"] = (
            None if day["electricity_kwh"] is None or day["gas_kwh"] is None
            else round(day["electricity_kwh"] + day["gas_kwh"], 1)
        )
        days.append(day)
    return {
        "method": "7-day average adjusted for forecast temperature and sunshine change",
        "latest_reading": latest,
        "training_from": HEATING_CHANGE_DATE,
        "days": days,
    }


def build_overnight_advisory(intervals, rows, weather_forecast):
    """Compare all-night and 04:00-07:00 heat-pump patterns with 07:00 boiler use."""
    if not weather_forecast:
        return None

    electric_intervals = intervals.get("electricity_kwh", []) if intervals else []
    gas_intervals = intervals.get("gas_m3", []) if intervals else []
    if not electric_intervals or not gas_intervals:
        return None

    pre_morning_by_date = defaultdict(float)
    all_night_by_date = defaultdict(float)
    morning_by_date = defaultdict(float)
    morning_gas_by_date = defaultdict(float)
    for start, value in electric_intervals:
        local = datetime.fromisoformat(start).astimezone(TZ)
        day = local.date().isoformat()
        if 0 <= local.hour < 4:
            pre_morning_by_date[day] += value
        if 4 <= local.hour < 7:
            morning_by_date[day] += value
    for start, value in gas_intervals:
        local = datetime.fromisoformat(start).astimezone(TZ)
        if 7 <= local.hour < 9:
            morning_gas_by_date[local.date().isoformat()] += value

    temperatures = {
        row["date"]: row.get("temperature_c")
        for row in rows
        if row.get("temperature_c") is not None
    }
    target = weather_forecast[0]
    target_temperature = target.get("temperature_c")
    if target_temperature is None:
        return None

    morning_success_temperatures = [
        temperatures[day]
        for day, morning_kwh in morning_by_date.items()
        if morning_kwh >= 1.0
        and day in temperatures
        and morning_gas_by_date[day] < 0.1
    ]
    for day, morning_kwh in morning_by_date.items():
        if pre_morning_by_date[day] >= 3.0 and morning_kwh >= 1.0:
            all_night_by_date[day] = pre_morning_by_date[day] + morning_kwh

    all_night_observations = [
        {
            "day": day,
            "temperature": temperatures[day],
            "overnight_kwh": overnight_kwh,
            "boiler_used": morning_gas_by_date[day] >= 0.1,
        }
        for day, overnight_kwh in all_night_by_date.items()
        if day in temperatures
    ]
    trial_threshold_c = None
    if morning_success_temperatures:
        trial_threshold_c = round((min(morning_success_temperatures) - 1.0) * 2) / 2

    def strategy(mode):
        by_date = morning_by_date if mode == "morning" else all_night_by_date
        minimum_kwh = 1.0 if mode == "morning" else 4.0
        comparable = []
        all_observations = []
        for day, overnight_kwh in by_date.items():
            if overnight_kwh < minimum_kwh or day not in temperatures:
                continue
            observation = {
                "day": day,
                "temperature": temperatures[day],
                "overnight_kwh": overnight_kwh,
                "boiler_used": morning_gas_by_date[day] >= 0.1,
            }
            all_observations.append(observation)
            distance = abs(temperatures[day] - target_temperature)
            if distance <= 3:
                comparable.append({
                    "day": day,
                    "distance": distance,
                    "overnight_kwh": overnight_kwh,
                    "boiler_used": morning_gas_by_date[day] >= 0.1,
                })
        comparable.sort(key=lambda item: item["distance"])
        comparable = comparable[:12]
        if not comparable:
            return None
        without_boiler = sum(not item["boiler_used"] for item in comparable)
        likely_pct = round(100 * without_boiler / len(comparable))
        result = {
            "comparable_nights": len(comparable),
            "likely_without_boiler_pct": likely_pct,
            "average_overnight_kwh": round(mean([item["overnight_kwh"] for item in comparable]), 2),
            "comparable_dates": sorted({item["day"] for item in comparable}),
        }
        if mode == "all_night" and len(all_observations) >= 5:
            successful_temperatures = [
                item["temperature"]
                for item in all_observations
                if not item["boiler_used"]
            ]
            if len(successful_temperatures) >= 5:
                result["observed_success_limit_c"] = round(
                    max(successful_temperatures), 1
                )
                result["successful_nights"] = len(successful_temperatures)
        return result

    strategies = {
        "morning": strategy("morning"),
        "all_night": strategy("all_night"),
    }
    morning = strategies["morning"]
    all_night = strategies["all_night"]

    all_night_successes = sum(
        not observation["boiler_used"]
        for observation in all_night_observations
    )
    all_night_experiment = {
        "observation_count": len(all_night_observations),
        "successful_nights": all_night_successes,
        "trial_threshold_c": trial_threshold_c,
        "requires_confirmation": len(all_night_observations) < 5,
    }
    if all_night is not None:
        all_night["experiment"] = all_night_experiment

    if (
        trial_threshold_c is not None
        and target_temperature <= trial_threshold_c
    ):
        recommendation = "Trial heat pump 00:00-07:00"
        detail = (
            f"Forecast is at or below the {trial_threshold_c:.1f} °C trial threshold. "
            f"{len(all_night_observations)} complete all-night trial(s) recorded; "
            "confirmation requires at least five nights with 70% avoiding the 7am boiler."
        )
    elif (
        len(all_night_observations) >= 5
        and all_night_successes * 100 >= len(all_night_observations) * 70
    ):
        recommendation = "Consider heat pump 00:00-07:00"
        detail = (
            f"{round(100 * all_night_successes / len(all_night_observations))}% of "
            f"{len(all_night_observations)} complete all-night trials avoided a 7am boiler run."
        )

    elif morning and morning["comparable_nights"] >= 5:
        likely_pct = morning["likely_without_boiler_pct"]
        if likely_pct >= 70:
            recommendation = "Run the heat pump 04:00-07:00"
            detail = f"{likely_pct}% of comparable mornings avoided a 7am boiler run."
        elif likely_pct <= 30:
            recommendation = "Keep the boiler available"
            detail = f"{100 - likely_pct}% of comparable mornings used gas around 7am."
        else:
            recommendation = "Uncertain"
            detail = f"The comparable mornings split: {likely_pct}% avoided the morning boiler."
    elif all_night and all_night["comparable_nights"] >= 5:
        likely_pct = all_night["likely_without_boiler_pct"]
        recommendation = "Consider heat pump from 00:00" if likely_pct >= 70 else "Keep the boiler available"
        detail = f"{likely_pct}% of comparable all-night periods avoided a 7am boiler run."
    else:
        return {
            "date": target["date"],
            "forecast_temperature_c": round(target_temperature, 1),
            "recommendation": "Not enough comparable nights",
            "detail": "Keep the boiler available until more 30-minute history is collected.",
            "comparable_nights": 0,
            "likely_without_boiler_pct": None,
            "strategies": strategies,
            "all_night_experiment": all_night_experiment,
            "comparable_dates": [],
        }

    return {
        "date": target["date"],
        "forecast_temperature_c": round(target_temperature, 1),
        "recommendation": recommendation,
        "detail": detail,
        "comparable_nights": morning["comparable_nights"] if morning else all_night["comparable_nights"],
        "likely_without_boiler_pct": morning["likely_without_boiler_pct"] if morning else all_night["likely_without_boiler_pct"],
        "strategies": strategies,
        "all_night_experiment": all_night_experiment,
        "comparable_dates": morning["comparable_dates"] if morning else all_night["comparable_dates"],
    }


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


def interval_fetch_window(existing_intervals, end_day):
    history_start, _ = history_bounds(end_day)
    if not existing_intervals:
        return history_start, end_day
    saved_starts = [
        start
        for values in existing_intervals.values()
        for start, _ in values
        if start
    ]
    if not saved_starts:
        return history_start, end_day
    last_saved_day = max(
        datetime.fromisoformat(start).astimezone(TZ).date()
        for start in saved_starts
    )
    start_day = max(
        min(last_saved_day, end_day) - timedelta(days=USAGE_REFRESH_DAYS - 1),
        history_start,
    )
    return start_day, end_day


def merge_intervals(existing, refreshed):
    merged = {}
    for fuel in ("electricity_kwh", "gas_m3"):
        by_start = {
            start: value
            for start, value in existing.get(fuel, [])
        }
        for start, value in refreshed.get(fuel, []):
            by_start[start] = value
        merged[fuel] = [[start, round(value, 6)]
                         for start, value in sorted(by_start.items())]
    return merged


def history_bounds(end_day):
    return end_day - timedelta(days=HISTORY_DAYS - 1), end_day


def weather_start_day(existing_rows, start_day):
    saved = [date.fromisoformat(row["date"]) for row in existing_rows if row.get("date")]
    return min([start_day, *saved])


def archive_predictions(existing, forecast, issued_at):
    """Keep the newest snapshot for each target date, while preserving older runs for dates already archived."""
    records = {row["date"]: row for row in existing}
    if forecast:
        for day in forecast["days"]:
            if day["date"] <= issued_at.astimezone(TZ).date().isoformat():
                continue
            if day.get("electricity_kwh") is None and day.get("gas_kwh") is None:
                continue
            record = {
                **day,
                "issued_at": issued_at.isoformat(),
                "method": forecast["method"],
                "latest_reading": forecast["latest_reading"],
                "training_from": forecast["training_from"],
            }
            existing_record = records.get(record["date"])
            if existing_record is None or datetime.fromisoformat(record["issued_at"]) > datetime.fromisoformat(existing_record["issued_at"]):
                records[record["date"]] = record
    return [records[key] for key in sorted(records)]


def reconstruct_predictions(existing, rows, end_day):
    """Replay seven day-before predictions, assuming readings arrive two days later."""
    records = list(existing)
    by_date = {row["date"]: row for row in rows}
    for offset in range(6, -1, -1):
        target = end_day - timedelta(days=offset)
        if any(row["date"] == target.isoformat() for row in records):
            continue
        weather = by_date.get(target.isoformat())
        if weather is None or weather.get("temperature_c") is None or weather.get("sunshine_hours") is None:
            raise RuntimeError(f"Missing historical weather for {target}")
        issued_day = target - timedelta(days=1)
        latest_known = issued_day - timedelta(days=2)
        available = [row for row in rows if row["date"] <= latest_known.isoformat()]
        forecast = build_usage_forecast(available, [{
            "date": target.isoformat(),
            "temperature_c": weather["temperature_c"],
            "sunshine_hours": weather["sunshine_hours"],
        }])
        issued_at = datetime.combine(issued_day, datetime.min.time(), tzinfo=TZ).replace(hour=21, minute=2)
        replay = archive_predictions([], forecast, issued_at)
        if not replay:
            raise RuntimeError(f"Insufficient prior usage to reconstruct {target}")
        replay[0].update({
            "reconstructed": True,
            "weather_source": "recorded weather, not an archived forecast",
            "reconstructed_at": datetime.now(TZ).isoformat(),
        })
        records.extend(replay)
    return sorted(records, key=lambda row: (row["issued_at"], row["date"]))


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
    history_path = OUT_DIR / "usage-data.json"
    existing_rows = []
    existing_intervals = {}
    if history_path.exists():
        try:
            existing_data = json.loads(history_path.read_text())
            existing_rows = existing_data.get("days", [])
            existing_intervals = existing_data.get("intervals", {})
        except (json.JSONDecodeError, OSError) as exc:
            raise RuntimeError(f"Could not read existing usage history: {exc}") from exc

    fetch_start, fetch_end = usage_fetch_window(existing_rows, end_day)

    period_from = datetime.combine(
        fetch_start, datetime.min.time(), tzinfo=TZ
    ).astimezone(timezone.utc)
    period_to = datetime.combine(
        fetch_end + timedelta(days=1), datetime.min.time(), tzinfo=TZ
    ).astimezone(timezone.utc)

    predictions_path = OUT_DIR / "prediction-history.json"
    existing_predictions = []
    if predictions_path.exists():
        try:
            existing_predictions = json.loads(predictions_path.read_text())["predictions"]
        except (json.JSONDecodeError, OSError, KeyError) as exc:
            raise RuntimeError(f"Could not read prediction history: {exc}") from exc

    electricity, gas = fetch_meter_usage(prop, api_key, period_from, period_to)
    interval_start, interval_end = interval_fetch_window(existing_intervals, end_day)
    interval_period_from = datetime.combine(
        interval_start, datetime.min.time(), tzinfo=TZ
    ).astimezone(timezone.utc)
    interval_period_to = datetime.combine(
        interval_end + timedelta(days=1), datetime.min.time(), tzinfo=TZ
    ).astimezone(timezone.utc)
    electricity_intervals, gas_intervals = fetch_meter_intervals(
        prop, api_key, interval_period_from, interval_period_to
    )
    refreshed_intervals = {
        "electricity_kwh": [
            [start, value] for start, value in sorted(electricity_intervals.items())
        ],
        "gas_m3": [
            [start, value] for start, value in sorted(gas_intervals.items())
        ],
    }
    intervals = merge_intervals(existing_intervals, refreshed_intervals)
    latitude, longitude = fetch_coordinates(prop["postcode"])
    weather_start = weather_start_day(existing_rows, fetch_start)
    temperatures, sunshine = fetch_weather(latitude, longitude, weather_start, fetch_end)
    refreshed_rows = build_daily_data(
        weather_start, fetch_end, electricity, gas, temperatures, sunshine
    )
    rows = merge_history(existing_rows, refreshed_rows)
    weather_forecast = []
    try:
        weather_forecast = fetch_weather_forecast(latitude, longitude)
        forecast = build_usage_forecast(rows, weather_forecast)
    except requests.RequestException as exc:
        print(f"::warning::Usage prediction skipped: weather forecast unavailable ({exc})")
        forecast = None

    advisory = build_overnight_advisory(
        intervals,
        rows,
        weather_forecast,
    )

    data = {
        "updated": datetime.now(TZ).strftime("%a %d %b %Y %H:%M"),
        "gas_conversion": {
            "volume_correction": GAS_VOLUME_CORRECTION,
            "calorific_value_mj_m3": GAS_CALORIFIC_VALUE_MJ_M3,
        },
        "intervals": intervals,
        "days": rows,
    }
    if forecast:
        data["forecast"] = forecast
    if advisory:
        data["overnight_advisory"] = advisory
    OUT_DIR.mkdir(exist_ok=True)
    predictions = archive_predictions(existing_predictions, forecast, datetime.now(TZ))
    predictions_path.write_text(json.dumps({"predictions": predictions}, indent=2) + "\n")
    (OUT_DIR / "usage-data.json").write_text(json.dumps(data, indent=2) + "\n")
    print(f"Wrote {len(rows)} usage days to {OUT_DIR}/usage-data.json")


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backfill-predictions", action="store_true",
                        help="Reconstruct the last seven complete days using saved usage and recorded weather")
    args = parser.parse_args()
    if args.backfill_predictions:
        history_path = OUT_DIR / "prediction-history.json"
        saved = json.loads(history_path.read_text())["predictions"]
        rows = json.loads((OUT_DIR / "usage-data.json").read_text())["days"]
        records = reconstruct_predictions(saved, rows, datetime.now(TZ).date() - timedelta(days=1))
        history_path.write_text(json.dumps({"predictions": records}, indent=2) + "\n")
        print(f"Saved {len(records)} archived and reconstructed predictions")
    else:
        main()
