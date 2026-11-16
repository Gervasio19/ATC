# Game Design — Prototype

## Current traffic-flow presentation

The approach workstation shows a live arrival order with approximate runway ETA and any sequencing delay. The prototype uses a coarse wake-category matrix, estimated constant-speed time to the field and larger spacing when visibility drops. Tower view shows the same arrival order beside runway occupancy. This gives the player an actionable picture; the model is an estimate and does not claim real-world separation standards.

## Product direction

The player is an air traffic controller. The primary play surface is a radar display with flight strips, clearances, radio/readback history, and safety alerts. The current slice represents an approach controller working a morning arrival/departure bank for VVTS.

## Current player loop

1. Observe aircraft targets, labels, assigned levels and strips.
2. Select a track on radar or its strip.
3. Issue heading, altitude or speed instructions.
4. Watch the simulated aircraft respond and readback appear.
5. Monitor predicted closest-point separation and manage the evolving traffic picture.

## Intended full game

Single airport, ARR/DEP and FIR positions should have distinct ownership, tasks, coordination and traffic sources. Arcade, Standard and Realistic presets should vary assistance and workflow complexity while using the same underlying simulation. Route following and vectors should coexist. Scheduled traffic and dynamic supplemental traffic should be data-driven.

## Prototype simplifications

The current sample uses synthetic radar coordinates and illustrative flights, deterministic turns/climbs, basic text phraseology, sampled conflict alerts, and initial single-airport taxi/hold-short/takeoff/landing workflows. It does not yet model full taxiway/runway capacity, SIDs/STARs, voice, or adjacent-controller handoff.
