"""Hybrid ILS guidance: real ILS from sourced navigation data, or simulated ILS from validated runway geometry.

Two providers, never mixed:

  * REAL      an `navigation.IlsRecord` for the runway end that passes validation (source given, localizer
              frequency in the ILS band on a localizer channel, localizer course within 5 degrees of the
              runway's true heading, glide-slope angle and threshold crossing height plausible where given,
              runway end usable). Every parameter is the record's own; nothing is filled in. A record
              without a glide slope (or without a threshold crossing height) gives localizer guidance only.
  * SIMULATED for a runway end with no real record, generated from the validated runway geometry: the
              localizer course is the runway's true heading, the localizer reference sits at the far end
              of the runway, the glide path starts at the threshold crossing height and rises at the
              configured simulated angle. The angle, crossing height, ranges and display scaling come from
              `simulated_ils` in data/gameplay_profiles.json: simulation settings, not aviation data. A
              simulated ILS has no frequency.

Selection (select_provider) for one runway end:
  1. a real record exists: REAL if it passes validation; a record without source information is
     ILS UNVERIFIED (LEGACY); otherwise UNAVAILABLE with the reason. Neither is used for guidance, and
     neither ever falls back to a simulated ILS;
  2. no real record: SIMULATED if the runway geometry passed validation, otherwise UNAVAILABLE.
Schematic (legacy) runways, used by sessions restored from older saves and by OMDB Approach, keep the
original gameplay "ILS" phraseology; their ILS is presented as ILS UNVERIFIED (LEGACY), never as real or
simulated (PositionSession.ils_selection).

Geometry: positions are world NM (the radar's projection); `along` is the distance from the threshold
along the final approach (positive before the threshold), `offset` the cross-track distance (positive to
the right of the approach course). Heights are feet above the threshold: the layouts carry no threshold
elevations, so the game's altitudes on final are treated as heights above the runway, as the existing
approach logic does.
  * localizer deviation (deg) = atan2(offset, along + d_loc), d_loc = distance from the threshold to the
    localizer reference (the far end of the runway);
  * glide path height (ft) = TCH + tan(angle) * along_ft; its origin, where the height is zero, lies
    TCH / tan(angle) beyond the threshold (abeam the touchdown zone), so the angular glide-path deviation
    is atan2(height, along_ft + TCH / tan(angle)) - angle, consistent with the height deviation.

Capture and tracking (IlsTrack.update, every second) are evaluated only when auto-follow is engaged:
  * localizer capture: within localizer coverage, heading within the maximum intercept angle of the course,
    converging on the course, and within the turn lead (the cross-track distance a standard-rate turn onto
    the course needs from the present intercept angle; at most a full-scale deflection). Being near the
    centreline is not enough.
  * glide-path capture: within glide-path coverage (azimuth, range, elevation sector), heading within 90
    degrees of the course, and the glide path within the capture window (from below, or at most a small
    angle above): no capture that would need a steep descent.
  The two are evaluated independently; the aircraft follows laterally only after localizer capture and
  vertically only after glide-path capture.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from atc.navigation import IlsRecord

NM_FT = 6076.12
REAL, SIMULATED, UNAVAILABLE, LEGACY = "real", "simulated", "unavailable", "legacy"
LABELS = {REAL: "REAL ILS", SIMULATED: "SIMULATED ILS", UNAVAILABLE: "ILS UNAVAILABLE",
          LEGACY: "ILS UNVERIFIED (LEGACY)"}

MODES = ("guidance", "auto", "disengaged")
STATES = ("unavailable", "available", "armed", "loc_captured", "gs_captured", "tracking", "disengaged", "lost")
STATE_TEXT = {"unavailable": "unavailable", "available": "guidance only", "armed": "auto-follow armed",
              "loc_captured": "localizer captured", "gs_captured": "glide path captured",
              "tracking": "tracking localizer and glide path", "disengaged": "auto-follow disengaged",
              "lost": "guidance lost"}


@dataclass(frozen=True)
class SimulatedIlsConfig:
    """Simulation settings for simulated ILS and for ILS capture (data/gameplay_profiles.json)."""
    glide_slope_deg: float
    threshold_crossing_height_ft: float
    localizer_range_nm: float
    localizer_sector_deg: float
    localizer_wide_range_nm: float
    localizer_wide_sector_deg: float
    glide_range_nm: float
    glide_sector_deg: float
    loc_dot_deg: float
    gs_dot_deg: float
    loc_full_scale_dots: float
    max_intercept_deg: float
    gs_capture_above_deg: float
    gs_capture_below_deg: float
    turn_rate_deg_s: float
    decision_height_ft: float
    lost_after_s: int

    @classmethod
    def from_profile(cls, raw: dict) -> "SimulatedIlsConfig":
        values = {}
        for name in cls.__dataclass_fields__:
            value = raw.get(name)
            if type(value) not in (int, float) or not value > 0:
                raise ValueError(f"simulated_ils.{name} must be a positive number.")
            values[name] = int(value) if name == "lost_after_s" else float(value)
        if not 1.0 <= values["glide_slope_deg"] <= 6.0:
            raise ValueError("simulated_ils.glide_slope_deg must lie between 1 and 6 degrees.")
        return cls(**values)


@dataclass(frozen=True)
class IlsGuidance:
    """One runway end's guidance, from exactly one provider."""
    provider: str                       # REAL | SIMULATED
    runway_end: str
    course_deg: float                   # localizer course (true)
    threshold: tuple                    # (x, y) world NM
    localizer_distance_nm: float        # threshold to the localizer reference
    glide_slope_deg: float | None       # None: localizer only
    threshold_crossing_height_ft: float | None
    frequency_mhz: float | None         # real records only
    source: str

    @property
    def label(self) -> str:
        return LABELS[self.provider]

    @property
    def has_glide_path(self) -> bool:
        return self.glide_slope_deg is not None and self.threshold_crossing_height_ft is not None

    def deviations(self, along_nm: float, offset_nm: float, height_ft: float, config: SimulatedIlsConfig) -> dict:
        """Localizer and glide-path deviations of an aircraft at (along, offset) and `height_ft` above the
        threshold. Signs: offset/localizer positive right of course; glide path positive above."""
        loc_range = math.hypot(along_nm + self.localizer_distance_nm, offset_nm)
        loc_deg = math.degrees(math.atan2(offset_nm, along_nm + self.localizer_distance_nm))
        in_loc = along_nm + self.localizer_distance_nm > 0 and (
            (abs(loc_deg) <= config.localizer_sector_deg and loc_range <= config.localizer_range_nm)
            or (abs(loc_deg) <= config.localizer_wide_sector_deg and loc_range <= config.localizer_wide_range_nm))
        result = {"along_nm": along_nm, "offset_nm": offset_nm, "loc_deg": loc_deg,
                  "loc_dots": loc_deg / config.loc_dot_deg, "in_localizer": in_loc,
                  "glide_path_ft": None, "gs_dev_ft": None, "gs_deg": None, "gs_dots": None, "in_glide_path": False}
        if self.has_glide_path:
            angle = math.radians(self.glide_slope_deg)
            tch = self.threshold_crossing_height_ft
            path = tch + math.tan(angle) * along_nm * NM_FT
            origin_ft = along_nm * NM_FT + tch / math.tan(angle)          # distance to the glide-path origin
            elevation = math.degrees(math.atan2(height_ft, origin_ft)) if origin_ft > 0 else 90.0
            gs_deg = elevation - self.glide_slope_deg
            in_gs = (along_nm > 0 and abs(loc_deg) <= config.glide_sector_deg
                     and origin_ft / NM_FT <= config.glide_range_nm
                     and 0.45 * self.glide_slope_deg <= elevation <= 1.75 * self.glide_slope_deg)
            result.update({"glide_path_ft": path, "gs_dev_ft": height_ft - path, "gs_deg": gs_deg,
                           "gs_dots": gs_deg / config.gs_dot_deg, "in_glide_path": in_gs})
        return result


@dataclass(frozen=True)
class IlsSelection:
    """Provider selection for one runway end (observable: kind, guidance and why)."""
    runway_end: str
    kind: str                           # REAL | SIMULATED | UNAVAILABLE
    guidance: IlsGuidance | None
    reason: str

    @property
    def label(self) -> str:
        return LABELS[self.kind]


# ---------------------------------------------------------------------------------------------- validation
def localizer_channel(frequency_mhz: float) -> bool:
    """ILS localizer channels: 108.10-111.95 MHz with an odd tenths digit (50 kHz steps)."""
    if not isinstance(frequency_mhz, (int, float)) or not math.isfinite(frequency_mhz):
        return False
    hundredths = round(frequency_mhz * 100)
    if abs(hundredths - frequency_mhz * 100) > 1e-6 or not 10810 <= hundredths <= 11195 or hundredths % 5:
        return False
    return (hundredths // 10) % 2 == 1


def validate_real(record: IlsRecord, end: str, runway_heading: float | None, usable: bool) -> list[str]:
    """Problems that make a real ILS record unusable ([] when it is valid). Nothing is corrected."""
    problems = []
    if record.runway_end != end:
        problems.append("the record is for another runway end")
    if not str(record.source).strip():
        problems.append("the record has no source")
    if not localizer_channel(record.frequency_mhz):
        problems.append(f"frequency {record.frequency_mhz} MHz is not an ILS localizer channel")
    if runway_heading is None:
        problems.append("the runway end is not in the airport layout")
    elif abs((record.localizer_course_deg - runway_heading + 180.0) % 360.0 - 180.0) > 5.0:
        problems.append(f"localizer course {record.localizer_course_deg:.0f}° does not match the runway heading "
                        f"{runway_heading:.0f}°")
    if record.glide_slope_deg is not None and not 2.0 <= record.glide_slope_deg <= 6.0:
        problems.append(f"glide-slope angle {record.glide_slope_deg}° is implausible")
    if record.threshold_crossing_height_ft is not None and not 20.0 <= record.threshold_crossing_height_ft <= 100.0:
        problems.append(f"threshold crossing height {record.threshold_crossing_height_ft} ft is implausible")
    if runway_heading is not None and not usable:
        problems.append("the runway is not usable on this layout")
    return problems


def geometry_problems(end: str, threshold, opposite, heading: float, length_nm: float, usable: bool) -> list[str]:
    """Why a runway end's geometry cannot carry a simulated ILS ([] when it can): the end must be usable
    (geometry passed validation, arrivals and departures possible), its threshold-to-far-end bearing must
    agree with its true heading within 1 degree, and the runway must be at least 800 m long."""
    problems = []
    if not usable:
        problems.append("runway geometry not validated or end not usable")
    if threshold is None or opposite is None:
        problems.append("runway end position unknown")
        return problems
    bearing = math.degrees(math.atan2(opposite[0] - threshold[0], opposite[1] - threshold[1])) % 360.0
    if abs((bearing - heading + 180.0) % 360.0 - 180.0) > 1.0:
        problems.append(f"runway ends ({bearing:.1f}°) disagree with the runway heading ({heading:.1f}°)")
    if length_nm * 1852.0 < 800.0:
        problems.append("runway shorter than 800 m")
    return problems


def select_provider(end: str, record: IlsRecord | None, *, runway_heading: float | None, usable: bool,
                    threshold, opposite, length_nm: float, config: SimulatedIlsConfig,
                    geometry_available: bool) -> IlsSelection:
    """Real if a valid record exists; an invalid record gives UNAVAILABLE (no fallback); otherwise
    simulated from validated geometry; otherwise UNAVAILABLE."""
    if record is not None:
        problems = validate_real(record, end, runway_heading, usable)
        if not str(record.source).strip():
            return IlsSelection(end, LEGACY, None, "ILS record without source or provenance information: not used")
        if problems:
            return IlsSelection(end, UNAVAILABLE, None, "real ILS record not valid: " + "; ".join(problems))
        has_gs = record.glide_slope_deg is not None and record.threshold_crossing_height_ft is not None
        guidance = IlsGuidance(REAL, end, record.localizer_course_deg, threshold, length_nm,
                               record.glide_slope_deg if has_gs else None,
                               record.threshold_crossing_height_ft if has_gs else None,
                               record.frequency_mhz, record.source)
        reason = "" if has_gs else "localizer only: the record has no glide slope and threshold crossing height"
        return IlsSelection(end, REAL, guidance, reason)
    if not geometry_available:
        return IlsSelection(end, UNAVAILABLE, None, "no validated runway geometry (schematic runway)")
    problems = geometry_problems(end, threshold, opposite, runway_heading or 0.0, length_nm, usable)
    if problems:
        return IlsSelection(end, UNAVAILABLE, None, "; ".join(problems))
    guidance = IlsGuidance(SIMULATED, end, float(runway_heading), threshold, length_nm, config.glide_slope_deg,
                           config.threshold_crossing_height_ft, None,
                           "simulated from the runway geometry (simulation settings, not navigation data)")
    return IlsSelection(end, SIMULATED, guidance, "")


# ---------------------------------------------------------------------------------------------- tracking
@dataclass
class IlsTrack:
    """ILS state of one aircraft (saved). mode: guidance (default), auto (auto-follow engaged) or
    disengaged; loc/gs: captured (auto-follow only)."""
    runway: str
    mode: str = "guidance"
    loc: bool = False
    gs: bool = False
    outside_s: int = 0                   # seconds a captured signal has been invalid
    reason: str = ""                     # why guidance was lost or disengaged

    def state(self, selection: IlsSelection | None) -> str:
        if self.mode == "disengaged":
            return "lost" if self.reason.startswith("lost") else "disengaged"
        if selection is None or selection.kind == UNAVAILABLE:
            return "unavailable"
        if self.mode == "guidance":
            return "available"
        if self.loc and self.gs:
            return "tracking"
        if self.loc:
            return "loc_captured"
        if self.gs:
            return "gs_captured"
        return "armed"

    def to_dict(self) -> dict:
        return {"runway": self.runway, "mode": self.mode, "loc": self.loc, "gs": self.gs,
                "outside_s": self.outside_s, "reason": self.reason}

    @classmethod
    def from_dict(cls, raw) -> "IlsTrack":
        if (not isinstance(raw, dict) or not isinstance(raw.get("runway"), str) or raw.get("mode") not in MODES
                or type(raw.get("loc")) is not bool or type(raw.get("gs")) is not bool
                or type(raw.get("outside_s")) is not int or not 0 <= raw["outside_s"] <= 10**6
                or not isinstance(raw.get("reason"), str) or len(raw["reason"]) > 200):
            raise ValueError("Invalid saved ILS guidance state.")
        return cls(raw["runway"], raw["mode"], raw["loc"], raw["gs"], raw["outside_s"], raw["reason"])


def turn_lead_nm(speed_kt: float, intercept_deg: float, turn_rate_deg_s: float) -> float:
    """Cross-track distance a constant-rate turn needs to roll out on the course from `intercept_deg`."""
    radius = (speed_kt / 3600.0) / math.radians(turn_rate_deg_s)
    return radius * (1.0 - math.cos(math.radians(min(abs(intercept_deg), 90.0))))


def localizer_capture_ok(heading: float, speed_kt: float, guidance: IlsGuidance, dev: dict,
                         config: SimulatedIlsConfig) -> bool:
    """Localizer capture criteria (independent of the glide path)."""
    if not dev["in_localizer"] or dev["along_nm"] <= 0:
        return False
    intercept = (heading - guidance.course_deg + 180.0) % 360.0 - 180.0
    if abs(intercept) > config.max_intercept_deg:
        return False
    offset = dev["offset_nm"]
    # Converging: right of course needs a left intercept (heading below the course), and vice versa.
    if abs(offset) > 0.02 and (offset > 0) == (intercept > 0):
        return False
    if abs(dev["loc_dots"]) > config.loc_full_scale_dots:
        return False
    return abs(offset) <= max(turn_lead_nm(speed_kt, intercept, config.turn_rate_deg_s), 0.05)


def glide_path_capture_ok(heading: float, vertical_trend_ft: float, guidance: IlsGuidance, dev: dict,
                          config: SimulatedIlsConfig) -> bool:
    """Glide-path capture criteria (independent of the localizer)."""
    if not guidance.has_glide_path or not dev["in_glide_path"]:
        return False
    if abs((heading - guidance.course_deg + 180.0) % 360.0 - 180.0) > 90.0:
        return False
    if vertical_trend_ft > 0:
        return False                                     # climbing: no capture
    return -config.gs_capture_below_deg <= dev["gs_deg"] <= config.gs_capture_above_deg
