import unittest
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch

from usage import (
    TZ,
    archive_predictions,
    reconstruct_predictions,
    build_daily_data,
    build_usage_forecast,
    build_overnight_advisory,
    fetch_consumption,
    fetch_consumption_intervals,
    fetch_weather,
    fetch_weather_forecast,
    fit_weather_adjustment,
    training_pairs,
    gas_m3_to_kwh,
    history_bounds,
    merge_history,
    merge_intervals,
    interval_fetch_window,
    select_meter,
    select_property,
    usage_fetch_window,
    weather_start_day,
)


class UsageTest(unittest.TestCase):
    @patch("usage.build_usage_forecast")
    def test_historical_replay_excludes_future_usage_and_keeps_saved_predictions(self, build):
        rows = self.synthetic_history()
        def forecast(available, weather):
            return {
                "method": "test", "latest_reading": {}, "training_from": "2025-09-15",
                "days": [{**weather[0], "electricity_kwh": 5, "gas_kwh": 10}],
            }
        build.side_effect = forecast
        existing = [{"date": rows[-1]["date"], "issued_at": "2026-01-27T21:02:00+00:00",
                     "electricity_kwh": 99}]
        result = reconstruct_predictions(existing, rows, date.fromisoformat(rows[-1]["date"]))
        self.assertEqual(len(result), 7)
        self.assertIn(existing[0], result)
        self.assertEqual(sum(bool(row.get("reconstructed")) for row in result), 6)
        for call in build.call_args_list:
            available, weather = call.args
            cutoff = date.fromisoformat(weather[0]["date"]) - timedelta(days=3)
            self.assertTrue(all(row["date"] <= cutoff.isoformat() for row in available))
        self.assertEqual(reconstruct_predictions(result, rows, date.fromisoformat(rows[-1]["date"])), result)

    def test_prediction_archive_freezes_only_future_predictions_and_retains_reruns(self):
        forecast = {
            "method": "test", "latest_reading": {"gas": "2026-11-28"},
            "training_from": "2025-09-15",
            "days": [
                {"date": "2026-11-30", "electricity_kwh": 10, "gas_kwh": 20},
                {"date": "2026-12-01", "electricity_kwh": 0, "gas_kwh": 20},
                {"date": "2026-12-02", "electricity_kwh": None, "gas_kwh": None},
            ],
        }
        issued = datetime(2026, 11, 30, 21, tzinfo=TZ)
        saved = archive_predictions([], forecast, issued)
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0]["date"], "2026-12-01")
        forecast["days"][1]["gas_kwh"] = 30
        self.assertEqual(archive_predictions(saved, forecast, issued)[0]["gas_kwh"], 20)
        rerun = archive_predictions(saved, forecast, issued + timedelta(minutes=5))
        self.assertEqual([r["gas_kwh"] for r in rerun], [30])
        self.assertEqual(archive_predictions(rerun, None, issued), rerun)

    def test_prediction_archive_uses_london_day_at_summer_midnight(self):
        issued = datetime(2026, 6, 1, 23, 30, tzinfo=timezone.utc)
        forecast = {
            "method": "test", "latest_reading": {}, "training_from": "2025-09-15",
            "days": [{"date": "2026-06-02", "electricity_kwh": 5}],
        }
        self.assertEqual(archive_predictions([], forecast, issued), [])

    def test_history_window_is_two_years(self):
        start, end = history_bounds(date(2026, 11, 24))
        self.assertEqual(start, date(2024, 11, 25))
        self.assertEqual(end, date(2026, 11, 24))

    def test_usage_fetch_window_starts_after_last_saved_day(self):
        end = date(2026, 11, 24)
        rows = [{"date": "2026-11-20"}, {"date": "2026-11-21"}]
        self.assertEqual(usage_fetch_window(rows, end), (date(2026, 11, 15), end))

    def test_usage_fetch_window_refreshes_complete_history(self):
        end = date(2026, 11, 24)
        rows = [{"date": "2026-11-23"}, {"date": "2026-11-24"}]
        self.assertEqual(usage_fetch_window(rows, end), (date(2026, 11, 18), end))

    @patch("usage.octopus_get")
    def test_consumption_fetches_all_pages(self, get):
        get.side_effect = [
            {"results": [{"interval_start": "2026-11-24T00:00:00Z", "consumption": 3}], "next": "https://api.octopus.energy/next"},
            {"results": [{"interval_start": "2024-11-25T00:00:00Z", "consumption": 2}], "next": None},
        ]
        start = datetime(2024, 11, 25, tzinfo=timezone.utc)
        end = datetime(2026, 11, 25, tzinfo=timezone.utc)
        result = fetch_consumption("/meter", "key", start, end)
        self.assertEqual(result, {"2026-11-24": 3, "2024-11-25": 2})
        self.assertEqual(get.call_args_list[0].kwargs["params"]["period_from"], start.isoformat())
        self.assertIsNone(get.call_args_list[1].kwargs["params"])

    @patch("usage.octopus_get")
    def test_consumption_intervals_preserve_local_start_times(self, get):
        get.return_value = {
            "results": [{
                "interval_start": "2026-11-24T04:30:00Z",
                "consumption": 0.25,
            }],
            "next": None,
        }
        start = datetime(2024, 11, 25, tzinfo=timezone.utc)
        end = datetime(2026, 11, 25, tzinfo=timezone.utc)
        result = fetch_consumption_intervals("/meter", "key", start, end)
        self.assertEqual(result, {"2026-11-24T04:30:00+00:00": 0.25})
        self.assertNotIn("group_by", get.call_args.kwargs["params"])

    def test_interval_history_backfills_missing_data_and_merges_refreshes(self):
        end = date(2026, 11, 24)
        self.assertEqual(
            interval_fetch_window({}, end),
            (date(2024, 11, 25), end),
        )
        existing = {
            "electricity_kwh": [["2026-11-20T04:30:00+00:00", 0.2]],
            "gas_m3": [["2026-11-20T04:30:00+00:00", 0.1]],
        }
        self.assertEqual(
            interval_fetch_window(existing, end),
            (date(2026, 11, 14), end),
        )
        refreshed = {
            "electricity_kwh": [["2026-11-20T04:30:00+00:00", 0.3]],
            "gas_m3": [["2026-11-21T07:00:00+00:00", 0.4]],
        }
        merged = merge_intervals(existing, refreshed)
        self.assertEqual(
            merged["electricity_kwh"],
            [["2026-11-20T04:30:00+00:00", 0.3]],
        )
        self.assertEqual(
            merged["gas_m3"],
            [
                ["2026-11-20T04:30:00+00:00", 0.1],
                ["2026-11-21T07:00:00+00:00", 0.4],
            ],
        )

    def test_overnight_advisory_recommends_heat_pump_for_comparable_nights(self):
        intervals = {
            "electricity_kwh": [],
            "gas_m3": [],
        }
        rows = []
        for day in range(1, 11):
            date_text = f"2026-11-{day:02d}"
            intervals["electricity_kwh"].append([f"{date_text}T04:30:00+00:00", 1.0])
            intervals["gas_m3"].append([
                f"{date_text}T07:30:00+00:00",
                0.02 if day <= 8 else 0.2,
            ])
            rows.append({"date": date_text, "temperature_c": 5.0})

        advisory = build_overnight_advisory(
            intervals,
            rows,
            [{"date": "2026-11-25", "temperature_c": 5.0}],
        )
        self.assertEqual(advisory["recommendation"], "Run the heat pump 04:00-07:00")
        self.assertEqual(advisory["comparable_nights"], 10)
        self.assertEqual(advisory["likely_without_boiler_pct"], 80)
        self.assertEqual(advisory["comparable_dates"], [
            "2026-11-01", "2026-11-02", "2026-11-03", "2026-11-04",
            "2026-11-05", "2026-11-06", "2026-11-07", "2026-11-08",
            "2026-11-09", "2026-11-10",
        ])

    def test_overnight_advisory_requires_comparable_history(self):
        advisory = build_overnight_advisory(
            {
                "electricity_kwh": [["2026-11-24T04:30:00+00:00", 1.0]],
                "gas_m3": [["2026-11-24T07:30:00+00:00", 0.2]],
            },
            [{"date": "2026-11-24", "temperature_c": 5.0}],
            [{"date": "2026-11-25", "temperature_c": 5.0}],
        )
        self.assertEqual(advisory["recommendation"], "Not enough comparable nights")

    def test_overnight_advisory_suggests_all_night_trial_below_threshold(self):
        intervals = {"electricity_kwh": [], "gas_m3": []}
        rows = []
        for day in range(1, 5):
            date_text = f"2026-11-{day:02d}"
            for hour in (0, 1, 2, 3):
                intervals["electricity_kwh"].append([
                    f"{date_text}T{hour:02d}:30:00+00:00", 1.0,
                ])
            for hour in (4, 5, 6):
                intervals["electricity_kwh"].append([
                    f"{date_text}T{hour:02d}:30:00+00:00", 1.0,
                ])
            intervals["gas_m3"].append([
                f"{date_text}T07:30:00+00:00", 0.02,
            ])
            rows.append({"date": date_text, "temperature_c": 5.0})

        advisory = build_overnight_advisory(
            intervals,
            rows,
            [{"date": "2026-11-25", "temperature_c": 3.0}],
        )
        self.assertEqual(advisory["recommendation"], "Trial heat pump 00:00-07:00")
        self.assertEqual(advisory["all_night_experiment"]["trial_threshold_c"], 4.0)
        self.assertTrue(advisory["all_night_experiment"]["requires_confirmation"])

    def test_overnight_advisory_compares_all_night_strategy(self):
        intervals = {"electricity_kwh": [], "gas_m3": []}
        rows = []
        for day in range(1, 11):
            date_text = f"2026-11-{day:02d}"
            for hour in (0, 1, 2, 3, 4, 5, 6):
                intervals["electricity_kwh"].append([
                    f"{date_text}T{hour:02d}:30:00+00:00", 1.0,
                ])
            intervals["gas_m3"].append([
                f"{date_text}T07:30:00+00:00", 0.02,
            ])
            rows.append({"date": date_text, "temperature_c": 5.0})

        advisory = build_overnight_advisory(
            intervals,
            rows,
            [{"date": "2026-11-25", "temperature_c": 5.0}],
        )
        all_night = advisory["strategies"]["all_night"]
        self.assertEqual(all_night["comparable_nights"], 10)
        self.assertEqual(all_night["likely_without_boiler_pct"], 100)
        self.assertEqual(advisory["all_night_experiment"]["observation_count"], 10)
        self.assertEqual(advisory["all_night_experiment"]["successful_nights"], 10)
        self.assertEqual(advisory["all_night_experiment"]["trial_threshold_c"], 4.0)
        self.assertEqual(advisory["recommendation"], "Consider heat pump 00:00-07:00")

    @patch("usage.requests.get")
    def test_weather_archive_requests_full_date_range(self, get):
        get.return_value.json.return_value = {"daily": {
            "time": ["2024-11-25", "2026-11-24"],
            "temperature_2m_mean": [5.0, 7.0],
            "sunshine_duration": [9000, None],
        }}
        temperatures, sunshine = fetch_weather(51.5, -0.1, date(2024, 11, 25), date(2026, 11, 24))
        self.assertEqual(temperatures, {"2024-11-25": 5.0, "2026-11-24": 7.0})
        self.assertEqual(sunshine, {"2024-11-25": 2.5, "2026-11-24": None})
        self.assertIn("sunshine_duration", get.call_args.kwargs["params"]["daily"])
        self.assertEqual(get.call_args.args[0], "https://archive-api.open-meteo.com/v1/archive")
        self.assertEqual(get.call_args.kwargs["params"]["start_date"], "2024-11-25")
        self.assertEqual(get.call_args.kwargs["params"]["end_date"], "2026-11-24")

    def test_weather_backfills_all_saved_history(self):
        start = weather_start_day([{"date": "2023-05-01"}], date(2024, 11, 25))
        self.assertEqual(start, date(2023, 5, 1))
        self.assertEqual(weather_start_day([], date(2024, 11, 25)), date(2024, 11, 25))

    def test_weather_backfill_keeps_saved_usage(self):
        refreshed = build_daily_data(
            date(2026, 1, 1), date(2026, 1, 1), {}, {}, {"2026-01-01": 4}, {"2026-01-01": 3.5}
        )
        rows = merge_history([{"date": "2026-01-01", "electricity_kwh": 5}], refreshed)
        self.assertEqual(rows[0]["electricity_kwh"], 5)
        self.assertEqual(rows[0]["sunshine_hours"], 3.5)

    def synthetic_history(self, days=120):
        rows = []
        start = date(2025, 10, 1)
        for i in range(days):
            temperature, sunshine = (i * 7) % 17 - 2, (i * 3) % 8
            rows.append({
                "date": (start + timedelta(days=i)).isoformat(),
                "temperature_c": temperature, "sunshine_hours": sunshine,
                "gas_kwh": 5 + 2 * max(0, 12 - temperature),
                "electricity_kwh": 8 - 0.5 * sunshine,
            })
        return rows

    def test_prediction_adjusts_recent_average_for_weather_change(self):
        rows = self.synthetic_history()
        model = fit_weather_adjustment(training_pairs(rows, "gas_kwh", 2, rows[-1]["date"]), "gas_kwh")
        self.assertEqual(model["base_c"], 12)
        self.assertAlmostEqual(model["per_heating_degree"], 2, places=2)
        forecast = build_usage_forecast(rows, [
            {"date": "2026-01-30", "temperature_c": 2, "sunshine_hours": 4},
            {"date": "2026-01-31", "temperature_c": None, "sunshine_hours": None},
        ])
        first, second = forecast["days"]
        self.assertEqual(first["days_ahead"], 2)
        self.assertEqual(first["gas_kwh"], 25)
        self.assertEqual(first["electricity_kwh"], 6)
        self.assertEqual(first["total_kwh"], 31)
        accuracy = first["gas_accuracy"]
        self.assertLess(accuracy["typical_error_kwh"], accuracy["recent_average_error_kwh"] / 2)
        # Without a weather forecast, fall back to the plain recent average.
        self.assertEqual(second["gas_kwh"], second["gas_recent_average_kwh"])

    def test_prediction_ignores_usage_before_heating_change(self):
        rows = self.synthetic_history()
        for row in rows:
            row["date"] = date.fromisoformat(row["date"]).replace(year=2024).isoformat()
        self.assertEqual(training_pairs(rows, "gas_kwh", 2, "2026-01-01"), [])

    @patch("usage.requests.get")
    def test_weather_forecast_falls_back_to_max_min_temperature(self, get):
        get.return_value.json.return_value = {"daily": {
            "time": ["2026-12-01"], "temperature_2m_max": [8.0],
            "temperature_2m_min": [2.0], "sunshine_duration": [7200],
        }}
        self.assertEqual(fetch_weather_forecast(51.5, -0.1), [
            {"date": "2026-12-01", "temperature_c": 5.0, "sunshine_hours": 2.0}
        ])

    def test_selects_first_property_with_meters(self):
        account = {
            "properties": [
                {"postcode": "AA1 1AA"},
                {
                    "postcode": "BB2 2BB",
                    "moved_out_at": "2025-01-01",
                    "gas_meter_points": [{"mprn": "old"}],
                },
                {"postcode": "CC3 3CC", "gas_meter_points": [{"mprn": "current"}]},
            ]
        }
        self.assertEqual(select_property(account)["postcode"], "CC3 3CC")

    def test_prefers_active_meter(self):
        point = {
            "meters": [
                {"serial_number": "old", "is_active": False},
                {"serial_number": "current", "is_active": True},
            ]
        }
        self.assertEqual(select_meter(point)["serial_number"], "current")

    def test_keeps_missing_readings_distinct_from_zero(self):
        rows = build_daily_data(
            date(2026, 1, 1),
            date(2026, 1, 2),
            {"2026-01-01": 0},
            {},
            {"2026-01-01": 8.5},
        )
        self.assertEqual(rows[0]["electricity_kwh"], 0)
        self.assertIsNone(rows[0]["gas_kwh"])
        self.assertIsNone(rows[1]["electricity_kwh"])

    def test_converts_gas_volume_to_estimated_kwh(self):
        self.assertAlmostEqual(gas_m3_to_kwh(1), 11.079, places=3)

    def test_new_downloads_extend_and_refresh_history(self):
        rows = merge_history(
            [{"date": "2026-01-01", "electricity_kwh": 5}],
            [
                {"date": "2026-01-01", "electricity_kwh": 6},
                {"date": "2026-01-02", "electricity_kwh": 7},
            ],
        )
        self.assertEqual([row["electricity_kwh"] for row in rows], [6, 7])

    def test_missing_refresh_does_not_erase_saved_reading(self):
        rows = merge_history(
            [{"date": "2026-01-01", "electricity_kwh": 5, "gas_kwh": 11}],
            [{"date": "2026-01-01", "electricity_kwh": None, "gas_kwh": 12}],
        )
        self.assertEqual(rows[0]["electricity_kwh"], 5)
        self.assertEqual(rows[0]["gas_kwh"], 12)

    def test_migrates_saved_gas_volume_to_kwh(self):
        rows = merge_history(
            [{"date": "2026-01-01", "gas_m3": 1}],
            [],
        )
        self.assertEqual(rows[0]["gas_kwh"], 11.079)
        self.assertNotIn("gas_m3", rows[0])


if __name__ == "__main__":
    unittest.main()
