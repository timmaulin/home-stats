import unittest
from datetime import date, datetime, timedelta, timezone

from usage import (
    GAS_BEFORE_MIDDAY_THRESHOLD_KWH,
    TZ,
    build_overnight_advisory,
    gas_m3_to_kwh,
    history_bounds,
    interval_fetch_window,
    merge_intervals,
    usage_fetch_window,
)


class UsageTest(unittest.TestCase):
    def test_history_window_is_two_years(self):
        start, end = history_bounds(date(2026, 11, 24))
        self.assertEqual(start, date(2024, 11, 25))
        self.assertEqual(end, date(2026, 11, 24))

    def test_usage_fetch_window_refreshes_the_recent_week(self):
        end = date(2026, 11, 24)
        rows = [{"date": "2026-11-23"}, {"date": "2026-11-24"}]
        self.assertEqual(usage_fetch_window(rows, end), (date(2026, 11, 18), end))

    def test_interval_history_merges_refreshes(self):
        existing = {
            "electricity_kwh": [["2026-11-20T04:30:00+00:00", 0.2]],
            "gas_m3": [["2026-11-20T04:30:00+00:00", 0.1]],
        }
        refreshed = {
            "electricity_kwh": [["2026-11-20T04:30:00+00:00", 0.3]],
            "gas_m3": [["2026-11-21T07:00:00+00:00", 0.4]],
        }
        merged = merge_intervals(existing, refreshed)
        self.assertEqual(merged["electricity_kwh"],
                         [["2026-11-20T04:30:00+00:00", 0.3]])
        self.assertEqual(len(merged["gas_m3"]), 2)

    def test_interval_fetch_window_backfills_then_refreshes(self):
        end = date(2026, 11, 24)
        self.assertEqual(interval_fetch_window({}, end),
                         (date(2024, 11, 25), end))
        existing = {
            "electricity_kwh": [["2026-11-20T04:30:00+00:00", 0.2]],
        }
        self.assertEqual(
            interval_fetch_window(existing, end),
            (date(2026, 11, 14), end),
        )

    def test_overnight_model_uses_substantial_gas_before_midday(self):
        intervals = {"electricity_kwh": [], "gas_m3": []}
        rows = []
        for day in range(1, 11):
            date_text = f"2026-11-{day:02d}"
            intervals["electricity_kwh"].append([
                f"{date_text}T04:30:00+00:00", 2.0,
            ])
            gas_m3 = 0.02 if day <= 8 else 0.5
            intervals["gas_m3"].append([
                f"{date_text}T08:30:00+00:00", gas_m3,
            ])
            rows.append({"date": date_text, "temperature_c": 5.0})

        advisory = build_overnight_advisory(
            intervals,
            rows,
            [{"date": "2026-11-25", "temperature_c": 5.0}],
        )
        self.assertEqual(advisory["recommendation"], "Run heat pump 4am to 7am")
        self.assertEqual(advisory["substantial_gas_threshold_kwh"], 5.0)
        self.assertEqual(GAS_BEFORE_MIDDAY_THRESHOLD_KWH, 5.0)

    def test_overnight_model_recommends_midnight_when_midnight_history_is_better(self):
        intervals = {"electricity_kwh": [], "gas_m3": []}
        rows = []
        for day in range(1, 13):
            date_text = f"2026-11-{day:02d}"
            intervals["electricity_kwh"].append([
                f"{date_text}T04:30:00+00:00", 1.0,
            ])
            if day <= 10:
                intervals["electricity_kwh"].extend([
                    [f"{date_text}T01:30:00+00:00", 1.0],
                    [f"{date_text}T02:30:00+00:00", 1.0],
                    [f"{date_text}T03:30:00+00:00", 1.0],
                ])
            intervals["gas_m3"].append([
                f"{date_text}T08:30:00+00:00", 0.02 if day <= 10 or day == 11 else 0.5,
            ])
            rows.append({"date": date_text, "temperature_c": 5.0})
        advisory = build_overnight_advisory(
            intervals,
            rows,
            [{"date": "2026-11-25", "temperature_c": 5.0}],
        )
        self.assertEqual(advisory["recommendation"], "Run heat pump from midnight")

    def test_overnight_model_needs_five_comparable_nights(self):
        intervals = {
            "electricity_kwh": [["2026-11-24T04:30:00+00:00", 2.0]],
            "gas_m3": [["2026-11-24T08:30:00+00:00", 0.2]],
        }
        advisory = build_overnight_advisory(
            intervals,
            [{"date": "2026-11-24", "temperature_c": 5.0}],
            [{"date": "2026-11-25", "temperature_c": 5.0}],
        )
        self.assertEqual(advisory["recommendation"], "Not enough comparable nights")

    def test_gas_volume_conversion(self):
        kwh = gas_m3_to_kwh(1)
        self.assertEqual(kwh, round(1.02264 * 39.0 / 3.6, 3))
