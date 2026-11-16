# Game Design — Prototype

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

The current sample uses synthetic radar coordinates and illustrative flights, a simple runway glyph, deterministic turns/climbs, basic text phraseology, and closest-point alerts. It does not yet model taxi routes, runway occupancy, SIDs/STARs, voice, or adjacent-controller handoff.
