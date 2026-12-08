#!/usr/bin/env python3
"""Fetch Solcast solar forecasts and update the static solar page data."""

import json
import os
import re
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo


SITES = {
    "Wall panel": "7dd4-5eac-c6ad-ce91",
    "Roof panels": "a4fe-41af-a2cf-9447",
}
SCALE = {"Wall panel": 0.5, "Roof panels": 1.0}
HOURS_AHEAD = 72
TZ = ZoneInfo("Europe/London")

BATTERY_WH = 3000
EFFICIENCY = 0.90
START_HOUR = 8
END_HOUR = 13
BASELOAD_START_HOUR = 7
BASELOAD_W = 200
OBSTRUCTION_HOURS = 3
OBSTRUCTION_CLEAR_HOUR = 10
SCENARIOS = [
    ("Baseload only", BASELOAD_W),
    ("Heat pump running", 800),
]
OUT_DIR = Path("docs")


def fetch(resource_id, api_key):
    import requests

    response = requests.get(
        f"https://api.solcast.com.au/rooftop_sites/{resource_id}/forecasts",
        params={"hours": HOURS_AHEAD, "format": "json"},
        headers={"Authorization": f"Bearer {api_key}"},
        timeout=30,
    )
    if not response.ok:
        message = (
            f"Solcast returned HTTP {response.status_code} "
            f"for resource {resource_id}: {response.text[:300]}"
        )
        if response.status_code in (429, 403):
            raise RuntimeError(message)
        sys.exit(message)
    return response.json()["forecasts"]


def parse_end(value):
    return datetime.fromisoformat(value[:19]).replace(tzinfo=timezone.utc)


def build_slots():
    slots = defaultdict(dict)
    api_key = os.environ.get("SOLCAST_API_KEY")
    if not api_key:
        sys.exit("Missing secret/env var SOLCAST_API_KEY")
    for name, resource_id in SITES.items():
        for forecast in fetch(resource_id, api_key):
            minutes = int(forecast.get("period", "PT30M").strip("PTM") or 30)
            start = (
                parse_end(forecast["period_end"]) - timedelta(minutes=minutes)
            ).astimezone(TZ)
            estimate = forecast["pv_estimate"]
            k = 1000 * SCALE.get(name, 1.0)
            slots[start][name] = {
                "est": estimate * k,
                "p10": forecast.get("pv_estimate10", estimate) * k,
            }
    return slots


def slot_total(slot, key):
    return sum(panel[key] for panel in slot.values())


def obstruction_window(slots):
    if not slots:
        return None
    first_positive = min(
        (time for time, slot in slots.items() if slot_total(slot, "est") > 0),
        default=None,
    )
    if first_positive is None:
        return None
    obstruction_start = datetime(
        first_positive.year,
        first_positive.month,
        first_positive.day,
        first_positive.hour,
        tzinfo=TZ,
    )
    obstruction_end = min(
        obstruction_start + timedelta(hours=OBSTRUCTION_HOURS),
        obstruction_start.replace(hour=OBSTRUCTION_CLEAR_HOUR),
    )
    if obstruction_end <= obstruction_start:
        return None
    return obstruction_start, obstruction_end


def is_obstructed(time, obstruction):
    return obstruction is not None and obstruction[0] <= time < obstruction[1]


def expected_kwh(slots, obstruction):
    return round(
        sum(
            slot_total(slot, "est") * 0.5
            for time, slot in slots.items()
            if not is_obstructed(time, obstruction)
        ) / 1000,
        2,
    )


def hourly(slots, day):
    rows = []
    for hour in range(24):
        points = [slot for time, slot in slots.items()
                  if time.date() == day and time.hour == hour]
        if not points:
            continue
        row = {"hour": f"{hour:02d}:00"}
        for name in SITES:
            row[name] = round(
                sum(point.get(name, {}).get("est", 0) for point in points) / len(points)
            )
        row["total"] = round(
            sum(slot_total(point, "est") for point in points) / len(points)
        )
        if row["total"] > 0 or START_HOUR <= hour < END_HOUR:
            rows.append(row)
    return rows


def simulate(solar_w, load_w):
    energy = BATTERY_WH
    for index, solar in enumerate(solar_w):
        load = load_w[index] if isinstance(load_w, list) else load_w
        net = load - solar
        if net > 0:
            draw = net / EFFICIENCY * 0.5
            if draw > energy + 1e-9 or (
                index < len(solar_w) - 1 and draw >= energy - 1e-9
            ):
                elapsed = (index + min(1, energy / draw)) * 0.5
                time = datetime.min + timedelta(
                    hours=BASELOAD_START_HOUR + elapsed
                )
                return {
                    "empty": True,
                    "hours": round(elapsed, 2),
                    "empty_at": time.strftime("%H:%M"),
                }
            energy = max(0, energy - draw)
        else:
            energy = min(
                BATTERY_WH,
                energy + (-net) * 0.5 * EFFICIENCY,
            )
    return {
        "empty": False,
        "hours": END_HOUR - BASELOAD_START_HOUR,
        "remaining_pct": round(100 * energy / BATTERY_WH),
    }


def battery_time(slot_index):
    return (
        datetime.min
        + timedelta(hours=BASELOAD_START_HOUR, minutes=30 * slot_index)
    ).strftime("%H:%M")


def max_heating_run(solar, load, baseload_w=BASELOAD_W):
    first = (START_HOUR - BASELOAD_START_HOUR) * 2
    for duration in range(len(solar) - first, 0, -1):
        for start in range(first, len(solar) - duration + 1):
            end = start + duration
            loads = (
                [baseload_w] * start
                + [load] * duration
                + [baseload_w] * (len(solar) - end)
            )
            if not simulate(solar, loads)["empty"]:
                return {
                    "hours": duration / 2,
                    "start": battery_time(start),
                    "end": battery_time(end),
                }
    return {"hours": 0}


def battery(slots, day, obstruction, *, has_cloudy=True,
            baseload_w=BASELOAD_W, heat_pump_w=800):
    slot_count = (END_HOUR - BASELOAD_START_HOUR) * 2
    start = datetime(
        day.year, day.month, day.day, BASELOAD_START_HOUR, tzinfo=TZ
    )
    window = [start + timedelta(minutes=30 * index)
              for index in range(slot_count)]
    if any(time not in slots for time in window):
        return None

    def solar_for(key):
        return [
            0 if is_obstructed(time, obstruction)
            else slot_total(slots[time], key)
            for time in window
        ]

    expected_solar = solar_for("est")
    cloudy_solar = solar_for("p10") if has_cloudy else None
    first_increased = (START_HOUR - BASELOAD_START_HOUR) * 2
    scenarios = []
    heating = {}
    for name, load in SCENARIOS:
        scenario_load = baseload_w if load == BASELOAD_W else heat_pump_w
        loads = (
            [baseload_w] * first_increased
            + [scenario_load] * (slot_count - first_increased)
        )
        scenarios.append({
            "name": name,
            "load_w": scenario_load,
            "expected": simulate(expected_solar, loads),
            "cloudy": simulate(cloudy_solar, loads) if has_cloudy else None,
        })
        if scenario_load > baseload_w:
            heating = {
                "expected": max_heating_run(
                    expected_solar, scenario_load, baseload_w
                ),
                "cloudy": (
                    max_heating_run(cloudy_solar, scenario_load, baseload_w)
                    if has_cloudy else None
                ),
            }
    return {"scenarios": scenarios, "heating": heating}


def daily_metrics(slots, day, *, has_cloudy=True):
    obstruction = obstruction_window(slots)
    return {
        "total_kwh": expected_kwh(slots, obstruction),
        "obstruction": (
            {
                "start": obstruction[0].strftime("%H:%M"),
                "end": obstruction[1].strftime("%H:%M"),
            }
            if obstruction else None
        ),
        "battery": battery(slots, day, obstruction, has_cloudy=has_cloudy),
    }


def main():
    try:
        days = defaultdict(dict)
        for time, slot in build_slots().items():
            days[time.date()][time] = slot
    except RuntimeError as exc:
        print(f"::warning::Solcast forecast skipped: {exc}")
        return

    result = []
    for day, slots in sorted(days.items()):
        rows = hourly(slots, day)
        if rows:
            result.append({
                "date": day.isoformat(),
                "label": day.strftime("%a %d %b"),
                "hours": rows,
                **daily_metrics(slots, day),
            })

    data = {
        "updated": datetime.now(TZ).strftime("%a %d %b %Y %H:%M"),
        "battery_wh": BATTERY_WH,
        "baseload_w": BASELOAD_W,
        "heat_pump_w": 800,
        "baseload_start": f"{BASELOAD_START_HOUR:02d}:00",
        "window": f"{START_HOUR:02d}:00-{END_HOUR:02d}:00",
        "panels": list(SITES),
        "days": result,
    }
    OUT_DIR.mkdir(exist_ok=True)
    (OUT_DIR / "data.json").write_text(json.dumps(data, indent=2))

    page_path = OUT_DIR / "index.html"
    page = page_path.read_text()
    page = re.sub(
        r"const D = [^\n]+;",
        "const D = " + json.dumps(data) + ";",
        page,
        count=1,
    )
    page_path.write_text(page)
    print(f"Wrote {len(result)} days to {OUT_DIR}/")


if __name__ == "__main__":
    main()
