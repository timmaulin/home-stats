# home-stats

The site has three GitHub Pages views:

- `docs/index.html`: solar forecast and battery estimates.
- `docs/usage.html`: Octopus electricity and gas use, plotted in kWh with local
  average daily temperature and hours of sunshine.
- `docs/predictions.html`: saved predictions compared with actual usage as it arrives.

Each usage update appends timestamped future-day forecasts to
`docs/prediction-history.json`. These snapshots are never overwritten by later
forecasts, actual readings or model changes. Tracking starts when this feature
is deployed; the seven-day reconstruction described below is explicitly marked. The tracker defaults
to the forecast saved the day before each usage day, using the latest run on
that day if there were several. You can compare other calendar-day lead times
separately. Actuals come from `usage-data.json`, so delayed readings and later
corrections appear automatically. Missing actuals remain pending and are
excluded from error statistics; total energy requires both fuels. The tracker
reports observed prediction errors, distinct from the model's backtest estimates.

The tracker shows seven reconstructed day-before predictions alongside saved
forecasts in the same graph, table and combined accuracy scores, with a note
whenever reconstructed days are included. Genuine saved forecasts take priority
if both sources cover the same day and lead time.
`python usage.py --backfill-predictions` generates them from saved data, retraining
the same model for each day using only usage through three days before the target
(a day-before prediction with a two-day meter delay). These use recorded weather,
not the original weather forecast, so they omit weather forecast error. Simulated
issue times and reconstruction provenance are explicitly marked. Existing
predictions are never replaced; rerunning does not duplicate past entries.

To enable the usage page, add these repository Actions secrets:

- `OCTOPUS_API_KEY`: an Octopus API key from the account developer settings.
- `OCTOPUS_ACCOUNT_NUMBER`: the account number shown in the Octopus account.

The scheduled workflow reads the account's first property with meter points.
It uses that property's postcode for Open-Meteo temperature and sunshine
data. Octopus and
weather calls run in GitHub Actions; credentials are not included in the
published page. The workflow runs nightly, downloads the latest 730 complete
days (two years) from Octopus and Open-Meteo, and merges them with previously
saved days. It therefore builds an increasing history rather than replacing
older data. Weather is re-downloaded for every saved day, so new weather
measures are backfilled across the whole history.

On the usage page, select **Last 14 months** to see a full year and the
surrounding months. The summary cards below the chart compare with the same
dates last year by default; switch to **Compare with previous period** if
preferred. Year-on-year comparisons
are hidden for a metric if either period has missing readings, or if the
selected period includes 29 February (which has no matching date).

The usage export also stores raw Octopus 30-minute electricity and gas readings
in `usage-data.json`. The first successful run backfills up to the existing
730-day history window; later runs refresh the latest seven days and preserve
older intervals.

The usage page also shows a conservative overnight heat-pump advisory. It
compares 04:00–07:00 runs against whether gas was used between 07:00 and 09:00
on nights within 3 °C of the next forecast temperature. A complete all-night
trial requires at least 3 kWh from 00:00–04:00 and at least 1 kWh from
04:00–07:00. Until five complete trials are recorded, all-night stays
experimental and is suggested below the coldest successful 04:00–07:00
temperature minus 1 °C. The advisory is observational and never controls the
boiler or heat pump.

Electricity is displayed in kWh. Gas is returned by Octopus in m³ and converted
to estimated kWh using the standard UK formula: `m³ × 1.02264 × 39.0 ÷ 3.6`.
Set the optional `GAS_CALORIFIC_VALUE_MJ_M3` repository variable if you want
to use a different calorific value. Because this repository is public, the
generated daily usage totals are public too; do not enable the usage page if
those values are private.

The solar forecast's daily kWh excludes up to three full hours starting at
the first positive Solcast reading in the morning, but shade always ends at
10:00 (houses block the low sun until then). Grey chart bars overlap that
assumed shade period. Change `OBSTRUCTION_HOURS` or `OBSTRUCTION_CLEAR_HOUR`
in `solar.py` to tune it.

The solar page also predicts the day's home electricity import and gas use.
`usage.py` starts from each fuel's average over the latest 7 days of readings.
It then adjusts that average for how the Open-Meteo forecast temperature and
sunshine differ from that week:
`use = 7-day average + b × change in heating degrees + c × change in sunshine hours`.
Heating degrees are `max(0, base − temperature)`; the base temperature is
chosen by search. A separate adjustment is fitted for each lead time, using
only days since the heating change (`HEATING_CHANGE_DATE`, September 2025).
Each nightly run replays the last 90 days, using only data that would have
been available beforehand. The page shows that typical error next to the
plain 7-day average error, so you can see whether the weather adjustment
improves it.

The battery model starts full at 07:00 with a 200 W baseload. The solar page's
battery card shows the time to start the heat pump, in 15-minute steps from
07:00: the earliest start at which the battery still lasts until 13:00 with the
heat pump on at 800 W until then. Any start after 07:00 is shown as 0% left at
13:00 (the battery is used up); a 07:00 start shows the actual % left. The
baseload and heat pump assumptions sit beside it and can be edited. Solar
supplies the load first, and any surplus can recharge the battery.

For each 15-minute slot:

`draw = max(0, load - solar) / 0.90 * 0.25`
`battery_change = -draw` for battery use, or
`battery_change = (solar - load) * 0.90 * 0.25` for charging

Thus 200 W for 1 hour draws 0.11 kWh from the battery. 800 W for 1 hour draws
0.44 kWh if there is no solar. The page tries each 15-minute start and picks the
earliest one that never empties the battery before 13:00.
