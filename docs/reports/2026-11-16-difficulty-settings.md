# Phase Report — Difficulty and Conflict Alert Settings

## Implemented

- Arcade, Standard and Realistic profiles set horizontal alert distance, vertical alert distance and predictive look-ahead.
- Custom allows those three values to be adjusted independently from the left controller rail.
- Forecast severity uses the selected alert thresholds; conflict projection uses the configured horizon.
- Save schema v6 stores profile and values; schema versions 1–5 migrate to Standard settings.

## Validation

- 28 unit tests pass, including custom bounds and save/load preservation.
- `compileall` and an offscreen Qt workflow covering preset changes and a custom value edit passed.
- Windows onedir package rebuilt; the packaged executable stayed running for a five-second startup check and contained nine data files.

## Limits

Difficulty currently changes conflict alerting only. Communication complexity, pilot autonomy/error rate and procedural assistance are not yet governed by these profiles. Prediction still assumes constant heading and simplified bounded vertical rates.
