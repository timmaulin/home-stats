# home-stats

A small static GitHub Pages dashboard with two views:

- `docs/index.html`: solar forecast and battery heat-pump timing.
- `docs/usage.html`: past gas, electricity, temperature and sunshine, plus an
  overnight heat-pump comparison.

The scheduled workflow refreshes solar and Octopus usage data nightly.

## Octopus usage

Add these GitHub Actions secrets:

- `OCTOPUS_API_KEY`
- `OCTOPUS_ACCOUNT_NUMBER`

The optional `GAS_CALORIFIC_VALUE_MJ_M3` repository variable defaults to `39.0`.
Gas meter readings in m³ are converted to kWh using:

`m³ × 1.02264 × calorific value ÷ 3.6`

Daily usage and 30-minute interval history are retained for up to 730 days.
Weather is downloaded from Open-Meteo for the saved usage period.

## Overnight heat-pump model

The overnight check compares 04:00–07:00 and complete 00:00–07:00 heat-pump
periods with gas used from 00:00–12:00.

“Substantial gas use” is currently more than 5 kWh before midday. The model
finds nights within 3 °C of the next forecast temperature, then reports whether
those nights avoided substantial morning gas use. It recommends **4am to 7am**
when that shorter period has enough evidence, or **from midnight** when the
complete overnight period performs better. Recommendations require at least
five comparable nights and at least 70% avoiding more than 5 kWh of gas before
midday.

This is a historical comparison, not a boiler control system.
