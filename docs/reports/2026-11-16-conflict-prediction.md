# Phase Report — Predictive Conflict Alerting

## Implemented

- Projects both aircraft on synchronized 15-second samples for up to 12 minutes.
- Applies the aircraft-type vertical rate toward assigned altitude at the same time as the horizontal projection.
- Reports the first projected loss of 5 NM horizontal and 1,000 ft vertical separation, with severity and time to alert.
- Evaluates each aircraft pair, so simultaneous conflicts are visible.

## Validation

- Tests confirm an approaching pair is detected before reaching the separation minimum.
- A regression test confirms current low vertical separation is not combined with a later horizontal crossing when vertical separation is safe at that time.
- All 16 simulation tests pass and the Windows packaged app launches after rebuild.

## Limits

The projection assumes current heading and bounded constant vertical rate between samples. It does not yet forecast future turns, wind, route constraints, uncertainty envelopes or recommend resolution instructions.
