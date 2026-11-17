"""Position sessions: Tower, Approach/Departure and En-route play on any hub.

A session is the shared simulation core configured by a SessionConfig. The selected
position decides which traffic is generated, which aircraft the player owns, which
commands apply, how transfers work and how the session is scored.
"""
from __future__ import annotations

import math
import random

from atc.config import SessionConfig, profiles
from atc.navigation import Waypoint, bearing_to
from atc.simulation import Aircraft, Conflict, Simulation
from atc.traffic import TrafficModel
from atc.traffic_management import _SPACING_NM, ArrivalSlot
from atc.world import OCTANT_SPOKEN, OCTANTS, TAXI_SPEED_KT, TMA_RADIUS_NM, build_world, octant_for, unit

GLIDE_FT_PER_NM = 318.0
STAT_KEYS = ("handled", "landings", "departures", "handoffs", "separation_lost", "conflict_warning", "go_around",
             "late_acceptance", "missed_handoff", "wrong_exit", "spacing", "request_ignored", "readback_missed",
             "lost_aircraft", "wake", "emergencies_handled")
REQUEST_TEXT = {
    "TAXI": "Requests taxi", "TAKEOFF": "Ready for departure", "LANDING": "Needs landing clearance",
    "TAXI_IN": "Vacated, requests taxi to stand", "CLIMB": "Requests higher", "VECTORS": "Requests approach clearance",
}


def angle_difference(a: float, b: float) -> float:
    return abs((a - b + 180) % 360 - 180)


class PositionSession(Simulation):
    def __init__(self, config: SessionConfig) -> None:
        self.config = config
        self.rules = config.rules()
        data = profiles()
        self.profile = data["positions"][config.position]
        self.scoring = data["scoring"]
        self.hub = config.hub
        self.score = 0
        self.stats = {key: 0 for key in STAT_KEYS}
        self._conflict_state: dict[str, list] = {}
        self._error_readbacks: dict[str, tuple[str, str]] = {}
        self.last_arrival_spawn = -10_000
        self.last_departure_spawn = -10_000
        self.last_departure_wake = ["M", -10_000]
        self.emergency_at = -1
        self.weather_shift_at = -1
        super().__init__(seed=config.seed, game_mode_id=self.profile["legacy_mode"],
                         simulation_date=config.simulation_date)
        self.start_seconds = int(self.rules["start_hour"]) * 3600
        self.clock_suffix = " LT"
        self.set_difficulty("Custom", horizontal_nm=float(self.rules["horizontal_separation_nm"]),
                            vertical_ft=int(self.rules["vertical_separation_ft"]),
                            horizon_min=float(self.rules["prediction_horizon_min"]))
        preset = {"fair": "fair_a" if config.seed % 2 == 0 else "fair_b", "rain": "rain", "fog": "fog"}[config.weather]
        self.set_weather(preset)
        self.traffic = TrafficModel(self, self.world, self.rules, want_overflights=config.position == "enroute")
        rng = random.Random(f"{self.seed}:events:{config.airport}")
        if self.rules["emergencies"] and self.rules["emergencies_per_hour"] > 0:
            self.emergency_at = int(240 + rng.expovariate(self.rules["emergencies_per_hour"] / 3600.0))
        if self.rules["weather_shift"] and config.weather == "fair" and config.position != "enroute":
            self.weather_shift_at = rng.randint(480, 1200)
        self.next_supplemental_seconds = 20
        self._prefill()
        self.log("SYSTEM", "", f"{self.station_name}: position open. {self.runway_text()}", "system")

    # ------------------------------------------------------------------ construction hooks
    def _load_airport(self) -> None:
        self.world = build_world(self.airport_database, self.hub)
        self.airport = self.world.airport_dict()
        self.runway_headings = dict(self.world.headings)
        self.active_runways = [self.world.runway_ends[0]]
        self.navigation_points = dict(self.world.points)

    def _configure_mode(self, game_mode_id: str) -> None:
        if game_mode_id != self.profile["legacy_mode"]:
            raise ValueError("A position session cannot change its operational position.")
        self.game_mode_id = game_mode_id
        self.radar_range_nm = float(self.world.enroute_radius_nm + 20 if self.config.position == "enroute"
                                    else self.profile["radar_range_nm"])
        self.mode_config = {"id": game_mode_id, "name": self.profile["label"], "station": self.config.station_name.upper(),
                            "scenario": None, "radar_range_nm": self.radar_range_nm,
                            "traffic_target": self.rules["traffic_target"],
                            "traffic_maximum": self.rules["traffic_target"] + 6,
                            "responsibility": self.profile["label"].upper()}
        self.scenario = {"traffic": []}

    def change_game_mode(self, game_mode_id: str) -> None:
        raise ValueError("Start a new session from the main menu to change position.")

    def _monitor_sector_transfers(self) -> None:
        return

    @property
    def is_position_session(self) -> bool:
        return True

    @property
    def position(self) -> str:
        return self.config.position

    @property
    def station_name(self) -> str:
        return self.config.station_name

    @property
    def area_radius(self) -> float:
        return {"tower": 14.0, "approach": TMA_RADIUS_NM, "enroute": self.world.enroute_radius_nm}[self.position]

    def wind_phrase(self) -> str:
        return f"{self.weather_state['wind_direction_deg']:03d} degrees {self.weather_state['wind_speed_kt']} knots"

    def runway_text(self) -> str:
        if self.position == "enroute":
            return self.hub["fir_label"]
        return f"Runway {self.active_runways[0]} in use, wind {self.weather['wind']}."

    # ------------------------------------------------------------------ messaging and scoring
    def _pilot(self, plane: Aircraft, text: str, category: str = "radio", *, action: bool = False, delay: int = 0) -> None:
        if delay > 0:
            self.pending_readbacks.append({"due_seconds": self.elapsed_seconds + min(delay, 55),
                                           "callsign": plane.callsign, "text": text, "category": category,
                                           "action": action})
            return
        full = f"{plane.spoken_callsign}, {text}"
        self.log("PILOT", plane.callsign, full, category, action)
        self.emit(category, full, plane.callsign, speak=True, action=action)

    def _coordination(self, plane: Aircraft, text: str, category: str, *, action: bool = False) -> None:
        self.log("COORD", plane.callsign, text, category, action)
        self.emit(category, text, plane.callsign, action=action)

    def _system(self, text: str, category: str = "system", callsign: str = "") -> None:
        self.log("SYSTEM", callsign, text, category)
        self.emit(category, text, callsign)

    def _atc(self, plane: Aircraft, text: str) -> None:
        self.log("ATC", plane.callsign, f"{plane.spoken_callsign}, {text}")

    def _award(self, key: str, callsign: str = "", note: str = "") -> None:
        delta = self.scoring[key]
        if delta < 0:
            delta = round(delta * self.rules["penalty_factor"])
        self.score += delta
        if key in self.stats:
            self.stats[key] += 1
        if delta < 0 and note:
            self._system(f"{note} ({delta})", "penalty", callsign)

    def _handled(self, plane: Aircraft, kind: str) -> None:
        self.stats[kind] += 1
        self._award("handled", plane.callsign)
        if plane.emergency:
            self.stats["emergencies_handled"] += 1
            self.score += self.scoring["emergency_bonus"]

    # ------------------------------------------------------------------ main loop
    def tick(self, seconds: int = 1) -> None:
        if self.paused or self.finished:
            return
        for _ in range(seconds * self.speed_multiplier):
            self.elapsed_seconds += self.STEP_SECONDS
            for plane in list(self.aircraft):
                self._move(plane)
            self._process_readbacks()
            self._coordinate()
            self._pilot_initiative()
            if self.elapsed_seconds % 2 == 0:
                self._monitor_conflicts()
            self._environment()
            self._generate_traffic()
            self._cleanup()
            if self.config.duration_min and self.elapsed_seconds >= self.config.duration_min * 60:
                self.finished = True
                self._system("Session time complete. Open the debrief to review your shift.", "system")
                break

    def _profile_for(self, plane: Aircraft) -> dict:
        """Aircraft descend faster in the upper airspace than the low-level planning figure."""
        profile = super()._profile_for(plane)
        if plane.altitude > 12000:
            profile = {**profile, "descent_ft_min": profile["descent_ft_min"] * 1.5}
        return profile

    def _move(self, plane: Aircraft) -> None:
        if plane.movement_domain == "SURFACE":
            if plane.phase == "TAKEOFF ROLL":
                self._takeoff_roll(plane)
            elif plane.phase == "ROLLOUT":
                self._rollout(plane)
            elif plane.phase == "TAXIING":
                completed = self._navigate(plane)
                plane.heading = plane.assigned_heading
                self._integrate(plane)
                if completed:
                    self._taxi_complete(plane)
            self._record_history(plane)
            return
        if plane.approach_runway:
            self._fly_approach(plane)
        if plane.movement_domain != "AIR":
            self._record_history(plane)
            return
        self._navigate(plane)
        self._integrate(plane)
        if plane.phase == "DEPARTURE" and self.runway_occupied_by == plane.callsign:
            along, _ = self.world.final_geometry(plane.surface_runway, plane.x, plane.y)
            if plane.altitude >= 300 or -along > self.world.runway_length_nm:
                self._release_runway()
        self._record_history(plane)

    # ------------------------------------------------------------------ approach and runway flying
    def _fly_approach(self, plane: Aircraft) -> None:
        runway = plane.approach_runway
        course = self.runway_headings[runway]
        along, offset = self.world.final_geometry(runway, plane.x, plane.y)
        glide = max(0.0, along * GLIDE_FT_PER_NM)
        variant = self.aircraft_variants.get(plane.aircraft_variant_id, {})
        approach_speed = variant.get("approach_speed_kt", 140)
        if not plane.established:
            if (2.5 <= along <= 24 and abs(offset) <= 1.0 and angle_difference(plane.heading, course) <= 60
                    and plane.altitude <= glide + 2500):
                plane.established = True
                plane.phase = "APPROACH"
                plane.navigation_mode = "VECTOR"
                self._pilot(plane, f"established ILS runway {runway}.", "radio")
            return
        plane.assigned_heading = (course - max(-30.0, min(30.0, offset * 25.0))) % 360
        if plane.altitude > glide:
            plane.assigned_altitude = int(glide)
        if along < 3:
            plane.assigned_speed = approach_speed
        elif along < 7:
            plane.assigned_speed = min(plane.assigned_speed or plane.speed, approach_speed + 20)
        elif along < 12:
            plane.assigned_speed = min(plane.assigned_speed or plane.speed, 190)
        if self.position != "tower":
            if along <= 0.1:
                self._remove(plane)
            return
        if plane.control != "OWNED":
            return
        if along <= 0.45:
            blocked = self.runway_occupied_by not in (None, plane.callsign)
            if not plane.landing_cleared or blocked:
                reason = "runway occupied" if blocked else "no landing clearance"
                self._go_around(plane, reason, penalise=True)
                return
        if along <= 0.06:
            threshold = self.world.threshold(runway)
            plane.x, plane.y, plane.altitude = threshold.x, threshold.y, 0
            plane.heading = plane.assigned_heading = course
            plane.movement_domain, plane.phase = "SURFACE", "ROLLOUT"
            plane.navigation_mode, plane.flight_plan, plane.route_index = "VECTOR", [], 0
            plane.landing_cleared = False
            plane.surface_runway, plane.approach_runway, plane.established = runway, "", False
            plane.assigned_altitude = 0
            self.runway_occupied_by = plane.callsign

    def _go_around(self, plane: Aircraft, reason: str, *, penalise: bool) -> None:
        course = self.runway_headings[plane.approach_runway or plane.surface_runway]
        plane.approach_runway, plane.established, plane.landing_cleared = "", False, False
        plane.phase, plane.request = "GO AROUND", ""
        plane.assigned_heading, plane.assigned_altitude, plane.assigned_speed = course, 3000, 200
        plane.navigation_mode = "VECTOR"
        self._pilot(plane, f"going around, {reason}.", "go_around")
        if penalise:
            self._award("go_around", plane.callsign, f"{plane.callsign} went around: {reason}")
        else:
            self.stats["go_around"] += 1

    def _rollout(self, plane: Aircraft) -> None:
        runway = plane.surface_runway
        plane.speed = max(60.0, plane.speed - 3.0)
        ux, uy = unit(self.runway_headings[runway])
        plane.x += ux * plane.speed / 3600.0
        plane.y += uy * plane.speed / 3600.0
        along, _ = self.world.final_geometry(runway, plane.x, plane.y)
        if -along >= self.world.runway_length_nm * 0.675:
            exit_point = self.navigation_points[f"EXIT_{runway}"]
            plane.x, plane.y, plane.speed, plane.assigned_speed = exit_point.x, exit_point.y, 0, 0
            plane.phase, plane.request, plane.request_since = "VACATED", "TAXI_IN", self.elapsed_seconds
            self._release_runway()
            self._handled(plane, "landings")
            self._pilot(plane, f"runway {runway} vacated, request taxi to stand.", "request", action=True)

    def _takeoff_roll(self, plane: Aircraft) -> None:
        variant = self.aircraft_variants.get(plane.aircraft_variant_id, {})
        plane.speed += 3.0 if plane.wake in ("H", "J") else 4.0
        ux, uy = unit(self.runway_headings[plane.surface_runway])
        plane.x += ux * plane.speed / 3600.0
        plane.y += uy * plane.speed / 3600.0
        if plane.speed >= variant.get("approach_speed_kt", 140) + 15:
            plane.movement_domain, plane.phase, plane.arrival = "AIR", "DEPARTURE", False
            plane.assigned_altitude, plane.assigned_speed = 5000, 220
            plane.assigned_heading = self.runway_headings[plane.surface_runway]

    def _taxi_complete(self, plane: Aircraft) -> None:
        plane.speed, plane.assigned_speed = 0, 0
        plane.phase = plane.surface_destination_phase
        plane.request_since = self.elapsed_seconds
        if plane.phase == "HOLD SHORT":
            plane.request = "TAKEOFF"
            self._pilot(plane, f"holding short runway {plane.surface_runway}, ready for departure.", "request", action=True)

    def _release_runway(self) -> None:
        self.runway_occupied_by = None
        self._apply_pending_runways()

    def _on_short_final(self, runway: str, within_nm: float) -> Aircraft | None:
        for plane in self.aircraft:
            if plane.movement_domain == "AIR" and plane.established and plane.approach_runway == runway:
                along, _ = self.world.final_geometry(runway, plane.x, plane.y)
                if along <= within_nm:
                    return plane
        return None

    # ------------------------------------------------------------------ coordination: offers and transfers
    def _distance(self, plane: Aircraft) -> float:
        return math.hypot(plane.x, plane.y)

    @staticmethod
    def _outbound(plane: Aircraft) -> bool:
        vx, vy = plane.velocity()
        return plane.x * vx + plane.y * vy > 0

    def _coordinate(self) -> None:
        radius = self.area_radius
        for plane in list(self.aircraft):
            distance = self._distance(plane)
            if plane.control == "PENDING":
                if self.rules["auto_accept_handoff"]:
                    if self.elapsed_seconds - plane.entered_at >= 4:
                        self._accept(plane)
                    continue
                inside = (distance >= TMA_RADIUS_NM + 14 if self.position == "enroute" and plane.flow == "DEP"
                          else distance <= radius - 3)
                if inside:
                    self._accept(plane)
                    self._award("late_acceptance", plane.callsign,
                                f"{plane.callsign} entered your airspace before you accepted the handoff")
                continue
            if plane.control != "OWNED" or plane.movement_domain != "AIR":
                continue
            if self.position == "tower":
                if plane.phase == "DEPARTURE" and plane.altitude >= 2500:
                    self._transfer(plane, self.hub["departure_name"], kind="departures")
                elif plane.phase == "GO AROUND" and plane.altitude >= 2000:
                    self._transfer(plane, self.hub["approach_name"], kind=None)
                continue
            if self.position == "approach":
                if plane.flow == "ARR":
                    if plane.established:
                        along, _ = self.world.final_geometry(plane.approach_runway, plane.x, plane.y)
                        if along <= 8:
                            self._check_spacing(plane, along)
                            self._transfer(plane, self.hub["tower_name"], kind="handoffs")
                    continue
                if distance >= radius + 4:
                    self._transfer(plane, plane.unit_to, kind="handoffs", missed=not self.rules["auto_transfer"])
                elif self.rules["auto_transfer"] and distance >= radius - 2:
                    self._transfer(plane, plane.unit_to, kind="handoffs")
                continue
            # en-route
            if plane.flow == "ARR":
                if distance <= TMA_RADIUS_NM - 4:
                    self._transfer(plane, plane.unit_to, kind="handoffs", missed=not self.rules["auto_transfer"])
                elif self.rules["auto_transfer"] and distance <= TMA_RADIUS_NM + 2:
                    self._transfer(plane, plane.unit_to, kind="handoffs")
            elif not self._outbound(plane):
                continue        # still flying into the area from its entry point
            elif distance >= radius + 4:
                self._transfer(plane, plane.unit_to, kind="handoffs", missed=not self.rules["auto_transfer"])
            elif self.rules["auto_transfer"] and distance >= radius - 8:
                self._transfer(plane, plane.unit_to, kind="handoffs")

    def _accept(self, plane: Aircraft) -> None:
        plane.control = "OWNED"
        level = self.altitude_phrase(int(round(plane.altitude / 100.0) * 100))
        if plane.flow == "DEP" and self.position == "enroute":
            text = (f"{self.station_name}, passing {level} climbing {self.altitude_phrase(plane.assigned_altitude)}, "
                    f"request {self.altitude_phrase(plane.cruise_altitude)}.")
            plane.request, plane.request_since = f"ALT:{plane.cruise_altitude}", self.elapsed_seconds + 6
            self._pilot(plane, text, "initial_contact", action=True, delay=3 + len(plane.callsign) % 3)
            return
        if abs(plane.assigned_altitude - plane.altitude) > 300:
            verb = "descending" if plane.assigned_altitude < plane.altitude else "climbing"
            state = f"passing {level} {verb} {self.altitude_phrase(plane.assigned_altitude)}"
        else:
            state = f"maintaining {level}"
        self._pilot(plane, f"{self.station_name}, {state}.", "initial_contact", delay=3 + len(plane.callsign) % 3)

    def _exit_quality(self, plane: Aircraft) -> str:
        """Return a problem description if the aircraft is being handed over in the wrong state."""
        if self.position == "approach" and plane.flow == "DEP":
            gate = self.navigation_points.get(plane.exit_fix)
            if gate and angle_difference(bearing_to(0, 0, plane.x, plane.y), bearing_to(0, 0, gate.x, gate.y)) > 25:
                return f"left the terminal area away from exit gate {plane.exit_fix}"
            if plane.altitude < plane.exit_altitude - 1000:
                return f"left the terminal area below {plane.exit_altitude:,} ft"
        if self.position == "enroute":
            if plane.flow == "ARR":
                if plane.altitude > plane.exit_altitude + 2000:
                    return "reached the terminal boundary too high"
            elif plane.exit_fix.startswith("X") and plane.exit_fix[1:].isdigit():
                ux, uy = unit(float(plane.exit_fix[1:]))
                radius = self.world.enroute_radius_nm
                if math.hypot(plane.x - ux * radius, plane.y - uy * radius) > 30:
                    return f"left the area away from its exit point {plane.exit_fix}"
        return ""

    def _transfer(self, plane: Aircraft, unit_name: str, *, kind: str | None, missed: bool = False,
                  manual: bool = False) -> None:
        plane.control, plane.request, plane.pending_error = "RELEASED", "", ""
        plane.unit_to = unit_name or plane.unit_to
        if missed:
            self._award("missed_handoff", plane.callsign, f"{plane.callsign} left your airspace without a handoff")
        problem = self._exit_quality(plane)
        if problem:
            self._award("wrong_exit", plane.callsign, f"{plane.callsign} {problem}")
        if kind:
            self._handled(plane, kind)
        if not manual:
            self._atc(plane, f"contact {plane.unit_to}.")
            self._pilot(plane, f"contact {plane.unit_to}, good day.", "readback", delay=2)
        # Give released aircraft a sensible onward profile so the picture stays coherent.
        if self.position == "tower" and plane.phase == "DEPARTURE":
            plane.assigned_heading = float(plane.exit_fix or plane.assigned_heading)
            plane.assigned_altitude, plane.assigned_speed = 10000, 250
        elif self.position == "approach" and plane.flow == "DEP":
            plane.assigned_altitude = max(plane.assigned_altitude, min(plane.cruise_altitude or 15000, 15000))
            self._resume_plan(plane)
        elif self.position == "enroute" and plane.flow == "ARR":
            plane.assigned_altitude = min(plane.assigned_altitude, 10000)
            self._resume_plan(plane)

    def _check_spacing(self, plane: Aircraft, along: float) -> None:
        ahead = None
        for other in self.aircraft:
            if other is plane or other.approach_runway != plane.approach_runway or not other.established:
                continue
            other_along, _ = self.world.final_geometry(other.approach_runway, other.x, other.y)
            if other_along < along and (ahead is None or other_along > ahead[1]):
                ahead = (other, other_along)
        if ahead is None:
            return
        required = self.rules["horizontal_separation_nm"]
        if self.rules["wake_rules"]:
            required = max(required, _SPACING_NM.get(ahead[0].wake, _SPACING_NM["M"]).get(plane.wake, 3.0))
        gap = along - ahead[1]
        if gap < required - 0.2:
            self._award("spacing", plane.callsign,
                        f"{plane.callsign} handed to Tower {gap:.1f} NM behind {ahead[0].callsign} (needs {required:.1f} NM)")

    # ------------------------------------------------------------------ pilot-initiated calls
    def _pilot_initiative(self) -> None:
        now = self.elapsed_seconds
        for plane in self.aircraft:
            if plane.control != "OWNED":
                continue
            if plane.pending_error and now - plane.request_since >= 90:
                self._award("readback_missed", plane.callsign,
                            f"{plane.callsign} flew an incorrect readback that was not corrected")
                plane.pending_error = ""
            if plane.request and plane.request != "LANDING" and now - plane.request_since >= 150:
                plane.request_since = now
                self._award("request_ignored", plane.callsign, f"{plane.callsign} is still waiting for a reply")
                self._pilot(plane, f"{self.station_name}, still waiting, {self._request_phrase(plane)}.", "request", action=True)
            if plane.request or not self.rules["pilot_requests"] or plane.movement_domain != "AIR" or now % 5:
                continue
            distance = self._distance(plane)
            if self.position == "approach":
                if (plane.flow == "DEP" and plane.altitude < plane.exit_altitude - 500
                        and abs(plane.altitude - plane.assigned_altitude) < 100 and now - plane.entered_at > 60):
                    self._request(plane, "CLIMB", "request higher.")
                elif (plane.flow == "ARR" and not plane.approach_runway and distance < 14
                      and now - plane.entered_at > 60 and plane.phase == "ARRIVAL"):
                    self._request(plane, "VECTORS", "request approach clearance.")
            elif self.position == "enroute" and plane.flow == "ARR":
                to_boundary = distance - TMA_RADIUS_NM
                rate = self._profile_for(plane)["descent_ft_min"]
                needed = max(0.0, plane.altitude - plane.exit_altitude) / rate * plane.speed / 60.0 + 15
                if plane.assigned_altitude > plane.exit_altitude + 2000 and 0 < to_boundary <= needed:
                    self._request(plane, f"ALT:{plane.exit_altitude}", "request descent.")
        if (self.position == "enroute" and self.rules["pilot_requests"] and now % 30 == 0
                and self.rules["requests_per_hour"] > 0):
            rng = random.Random(f"{self.seed}:request:{now}")
            if rng.random() < self.rules["requests_per_hour"] / 120.0:
                candidates = [plane for plane in self.aircraft
                              if plane.control == "OWNED" and plane.flow == "OVF" and not plane.request
                              and abs(plane.altitude - plane.assigned_altitude) < 200
                              and self._distance(plane) < self.area_radius - 40]
                if candidates:
                    plane = rng.choice(candidates)
                    ceiling = self.aircraft_variants[plane.aircraft_variant_id]["service_ceiling_ft"]
                    target = plane.assigned_altitude + (2000 if plane.assigned_altitude + 2000 <= ceiling else -2000)
                    reason = rng.choice(("for a smoother ride", "due to turbulence", "for fuel"))
                    self._request(plane, f"ALT:{target}", f"request {self.altitude_phrase(target)} {reason}.")

    def _request(self, plane: Aircraft, code: str, text: str) -> None:
        plane.request, plane.request_since = code, self.elapsed_seconds
        self._pilot(plane, text, "request", action=True)

    def _request_phrase(self, plane: Aircraft) -> str:
        if plane.request.startswith("ALT:"):
            return f"request {self.altitude_phrase(int(plane.request[4:]))}"
        return REQUEST_TEXT.get(plane.request, "request").lower()

    def request_text(self, plane: Aircraft) -> str:
        if plane.request.startswith("ALT:"):
            return f"Requests {self.altitude_phrase(int(plane.request[4:]))}"
        return REQUEST_TEXT.get(plane.request, "")

    # ------------------------------------------------------------------ environment events
    def _environment(self) -> None:
        now = self.elapsed_seconds
        if now == self.weather_shift_at:
            preset = "fair_b" if self.weather_preset_id == "fair_a" else "fair_a"
            self.set_weather(preset)
            target = (self.pending_runways or self.active_runways)[0]
            self._system(f"Wind shift to {self.weather['wind']}. Runway {target} becomes the runway in use.", "system")
        if self.emergency_at >= 0 and now >= self.emergency_at:
            rng = random.Random(f"{self.seed}:emergency:{now}")
            self.emergency_at = now + int(300 + rng.expovariate(self.rules["emergencies_per_hour"] / 3600.0))
            candidates = [plane for plane in self.aircraft
                          if plane.control == "OWNED" and plane.movement_domain == "AIR" and not plane.emergency
                          and plane.phase not in ("GO AROUND", "FINAL")]
            if not candidates or any(plane.emergency for plane in self.aircraft):
                return
            plane = rng.choice(candidates)
            kind, call, problem = rng.choice((("MAYDAY", "MAYDAY MAYDAY MAYDAY", "engine failure"),
                                              ("PAN", "PAN PAN, PAN PAN, PAN PAN", "medical emergency on board"),
                                              ("PAN", "PAN PAN, PAN PAN, PAN PAN", "low fuel")))
            plane.emergency = kind
            if self.position == "enroute":
                target = max(10000, min(plane.assigned_altitude, 20000))
                plane.request, plane.request_since = f"ALT:{target}", now
                want = f"request immediate descent {self.altitude_phrase(target)}"
            elif plane.flow == "DEP":
                want = "request priority handling"
            else:
                want = "request priority for landing"
            text = f"{call}, {plane.spoken_callsign}, {problem}, {want}."
            self.log("PILOT", plane.callsign, text, "emergency", True)
            self.emit("emergency", text, plane.callsign, speak=True, action=True)

    def _monitor_conflicts(self) -> None:
        now = self.elapsed_seconds
        for conflict in self.conflicts():
            key = "|".join(sorted((conflict.first, conflict.second)))
            actual = conflict.minutes <= 0
            state = self._conflict_state.get(key)
            if state is None:
                self._conflict_state[key] = ["LOSS" if actual else "WARNING", now]
                if actual:
                    self._award("separation_lost", "", f"Separation lost between {conflict.first} and {conflict.second}")
                    self.emit("loss", f"Separation lost: {conflict.first} and {conflict.second}", conflict.first)
                else:
                    self._award("conflict_warning")
                    self.emit("conflict", f"Conflict alert: {conflict.first} and {conflict.second} "
                                          f"in {conflict.minutes:.1f} minutes", conflict.first)
            else:
                if actual and state[0] != "LOSS":
                    state[0] = "LOSS"
                    self._award("separation_lost", "", f"Separation lost between {conflict.first} and {conflict.second}")
                    self.emit("loss", f"Separation lost: {conflict.first} and {conflict.second}", conflict.first)
                state[1] = now
        for key in [key for key, state in self._conflict_state.items() if now - state[1] > 120]:
            del self._conflict_state[key]

    def conflicts(self) -> list[Conflict]:
        """Predicted and current conflicts among traffic that concerns this position."""
        planes = [plane for plane in self.aircraft
                  if plane.movement_domain == "AIR" and plane.altitude >= 700]
        found: list[Conflict] = []
        horizontal_limit = self.settings["horizontal_separation_nm"]
        vertical_limit = self.settings["vertical_separation_ft"]
        for index, first in enumerate(planes):
            first_velocity = first.velocity()
            for second in planes[index + 1:]:
                if first.control != "OWNED" and second.control != "OWNED":
                    continue
                if abs(first.x - second.x) > 80 or abs(first.y - second.y) > 80:
                    continue
                in_trail = (first.established and second.established
                            and first.approach_runway == second.approach_runway)
                if in_trail or "GO AROUND" in (first.phase, second.phase):
                    horizontal = math.hypot(first.x - second.x, first.y - second.y)
                    vertical = int(abs(first.altitude - second.altitude))
                    if horizontal < horizontal_limit * (0.8 if in_trail else 1.0) and vertical < vertical_limit:
                        found.append(Conflict(first.callsign, second.callsign, horizontal, vertical, 0.0, "LOSS"))
                    continue
                conflict = self._predict_pair(first, second, first_velocity, second.velocity())
                if conflict:
                    found.append(conflict)
        return found

    # ------------------------------------------------------------------ traffic generation
    def _spawn_rng(self) -> random.Random:
        self.supplemental_index += 1
        return random.Random(f"{self.seed}:{self.position}:{self.config.airport}:{self.supplemental_index}")

    def _generate_traffic(self) -> None:
        if self.elapsed_seconds < self.next_supplemental_seconds:
            return
        rate = self.rules["flights_per_hour"] * self.rules["traffic_rate"] * self.weather_capacity_factor
        active = sum(1 for plane in self.aircraft if plane.control != "RELEASED")
        if active >= self.mode_config["traffic_maximum"]:
            self.next_supplemental_seconds = self.elapsed_seconds + 30
            return
        plane = self.spawn()
        jitter = random.Random(f"{self.seed}:gap:{self.supplemental_index}").uniform(0.6, 1.4)
        gap = 3600.0 / max(1.0, rate) * jitter
        if active < self.rules["traffic_target"] * 0.5:
            gap *= 0.6      # refill quickly after a quiet spell
        elif active >= self.rules["traffic_target"]:
            gap *= 1.6      # above the density target: thin the flow
        self.next_supplemental_seconds = self.elapsed_seconds + int(max(15, gap if plane else 20))

    def _kind_weights(self) -> dict[str, float]:
        if self.position == "enroute":
            weights = {"overflight": 0.45, "arrival": 0.3, "departure": 0.25}
        else:
            weights = {"arrival": 0.55, "departure": 0.45}
        # A flow backed by only a handful of routes is thinned so those few flights do not dominate.
        return {kind: weight * min(1.0, len(self.traffic.options(kind)) / 40.0)
                for kind, weight in weights.items() if self.traffic.options(kind)}

    def spawn(self, kind: str | None = None, prefill: float | None = None) -> Aircraft | None:
        """Create one flight for this position. `prefill` (0-1) places it part-way through the area."""
        rng = self._spawn_rng()
        weights = self._kind_weights()
        if not weights:
            raise RuntimeError(f"No eligible route data for {self.config.airport}.")
        automatic = kind is None
        if automatic:
            kind = rng.choices(list(weights), weights=list(weights.values()), k=1)[0]
        if self.position == "tower" and prefill is None and automatic:
            # One runway: keep arrivals apart and only add a departure when a stand is free.
            if kind == "arrival" and self.elapsed_seconds - self.last_arrival_spawn < self.rules["arrival_spacing_s"]:
                kind = "departure"
            if kind == "departure" and self._free_stand() is None:
                kind = "arrival"
                if self.elapsed_seconds - self.last_arrival_spawn < self.rules["arrival_spacing_s"]:
                    return None
        if self.position == "approach" and kind == "departure" and prefill is None and automatic:
            if self.elapsed_seconds - self.last_departure_spawn < 80:
                kind = "arrival"
        choice = self.traffic.choose(rng, kind)
        if choice is None:
            return None
        option, variant = choice
        builder = getattr(self, f"_spawn_{self.position}_{kind}")
        plane = builder(rng, option, variant, prefill)
        if plane is None:
            return None
        self.aircraft.append(plane)
        if plane.control == "PENDING":
            self._coordination(plane, f"{plane.unit_from} offers {plane.callsign}, {plane.aircraft_type}, "
                                      f"{plane.origin} to {plane.destination}.", "handoff_request", action=True)
        return plane

    def _prefill(self) -> None:
        count = max(2, round(self.rules["traffic_target"] * 0.6))
        kinds = list(self._kind_weights())
        if not kinds:
            raise RuntimeError(f"No eligible route data for {self.config.airport}.")
        for index in range(count):
            self.spawn(kinds[index % len(kinds)], prefill=(index + 1) / (count + 1))

    def _callsign(self, rng: random.Random, operator: str) -> str:
        used = {plane.callsign for plane in self.aircraft}
        for _ in range(50):
            number = rng.randint(100, 999) if rng.random() < 0.6 else rng.randint(1000, 8999)
            callsign = f"{operator}{number}"
            if callsign not in used:
                return callsign
        return f"{operator}{9000 + self.supplemental_index % 1000}"

    def _aircraft(self, rng: random.Random, option, variant: dict, *, x: float, y: float, heading: float,
                  speed: float, altitude: float, assigned_altitude: int, phase: str, arrival: bool, flow: str,
                  **extra) -> Aircraft:
        airline = self.airlines[option.operator]
        plane = Aircraft(
            callsign=self._callsign(rng, option.operator), airline=airline["name"], aircraft_type=variant["icao_type"],
            origin=option.origin, destination=option.destination, x=x, y=y, heading=heading % 360, speed=speed,
            altitude=altitude, assigned_altitude=assigned_altitude, assigned_heading=heading % 360, phase=phase,
            arrival=arrival, route=f"{option.origin} · {option.destination}", airline_icao=option.operator,
            radiotelephony=airline["radiotelephony"], registration=f"SIM{self.supplemental_index:04d}",
            aircraft_variant_id=variant["id"], surface_runway=self.active_runways[0], flow=flow,
            wake=variant["wake"], entered_at=self.elapsed_seconds)
        for key, value in extra.items():
            setattr(plane, key, value)
        return plane

    # --- tower
    def _free_stand(self) -> str | None:
        for stand in self.world.stands:
            point = self.navigation_points[stand]
            if all(math.hypot(plane.x - point.x, plane.y - point.y) > 0.15 for plane in self.aircraft):
                return stand
        return None

    def _spawn_tower_arrival(self, rng, option, variant, prefill) -> Aircraft | None:
        runway = self.active_runways[0]
        distance = 9.5 if prefill is None else 4.0 + prefill * 6.0
        for other in self.aircraft:
            if other.established and other.approach_runway == runway:
                along, _ = self.world.final_geometry(runway, other.x, other.y)
                if abs(along - distance) < 4.0:
                    return None
        x, y = self.world.final_point(runway, distance)
        plane = self._aircraft(rng, option, variant, x=x, y=y, heading=self.runway_headings[runway], speed=180,
                               altitude=int(distance * GLIDE_FT_PER_NM), assigned_altitude=int(distance * GLIDE_FT_PER_NM),
                               phase="APPROACH", arrival=True, flow="ARR", approach_runway=runway, established=True,
                               assigned_speed=180, request="LANDING", request_since=self.elapsed_seconds,
                               unit_from=self.hub["approach_name"])
        self.last_arrival_spawn = self.elapsed_seconds
        self._pilot(plane, f"{self.station_name}, established ILS runway {runway}, {distance:.0f} miles.",
                    "initial_contact", action=True, delay=0 if prefill is not None else 2)
        return plane

    def _spawn_tower_departure(self, rng, option, variant, prefill) -> Aircraft | None:
        stand = self._free_stand()
        if stand is None:
            return None
        point = self.navigation_points[stand]
        plane = self._aircraft(rng, option, variant, x=point.x, y=point.y,
                               heading=(self.runway_headings[self.world.runway_ends[0]] + 270) % 360, speed=0,
                               altitude=0, assigned_altitude=0, phase="PARKED", arrival=False, flow="DEP",
                               movement_domain="SURFACE", assigned_speed=0, request="TAXI",
                               request_since=self.elapsed_seconds, exit_fix=str(round(option.bearing) % 360),
                               unit_to=self.hub["departure_name"])
        self._pilot(plane, f"{self.station_name}, stand {stand[1:]}, request taxi.", "request", action=True,
                    delay=0 if prefill is not None else 2)
        return plane

    # --- approach
    def _spawn_approach_arrival(self, rng, option, variant, prefill) -> Aircraft | None:
        bearing = (option.bearing + rng.uniform(-6, 6)) % 360
        gate = self.world.gate(bearing)
        hub_point = self.navigation_points[self.world.icao]
        if prefill is None:
            distance, altitude, assigned = TMA_RADIUS_NM + 6.0, rng.choice((11000, 12000, 13000)), 10000
            control, plan = "PENDING", [gate, hub_point]
        else:
            distance = 40.0 - prefill * 22.0
            altitude = assigned = int(round((10000 - prefill * 5000) / 1000.0) * 1000)
            control, plan = "OWNED", [hub_point]
        ux, uy = unit(bearing)
        x, y = ux * distance, uy * distance
        for other in self.aircraft:
            if math.hypot(other.x - x, other.y - y) < 7 and abs(other.altitude - altitude) < 1500:
                if prefill is not None:
                    return None
                altitude += 1000
        self.last_arrival_spawn = self.elapsed_seconds
        return self._aircraft(rng, option, variant, x=x, y=y, heading=bearing + 180, speed=250 if prefill else 270,
                              altitude=altitude, assigned_altitude=assigned, phase="ARRIVAL", arrival=True, flow="ARR",
                              assigned_speed=230 if prefill else 250, flight_plan=plan, navigation_mode="ROUTE",
                              control=control, unit_from=self.hub["control_name"], unit_to=self.hub["tower_name"],
                              exit_fix=gate.identifier)

    def _spawn_approach_departure(self, rng, option, variant, prefill) -> Aircraft | None:
        runway = self.active_runways[0]
        course = self.runway_headings[runway]
        gate = self.world.gate(option.bearing)
        cruise = self._cruise_level(option.bearing, variant, option.distance_nm, rng)
        if prefill is None:
            x, y = self.world.final_point(runway, -(self.world.runway_length_nm + 1.0))
            altitude, assigned, heading, speed = 1500, 5000, course, 190
        else:
            distance = 8.0 + prefill * 22.0
            ux, uy = unit(option.bearing)
            x, y, heading, speed = ux * distance, uy * distance, option.bearing, 250
            altitude = assigned = int(round(min(10000, 4000 + prefill * 8000) / 1000.0) * 1000)
        if any(math.hypot(other.x - x, other.y - y) < 5 and abs(other.altitude - altitude) < 1500
               for other in self.aircraft):
            return None
        routed = prefill is not None or self.rules["auto_departure_route"]
        plane = self._aircraft(rng, option, variant, x=x, y=y, heading=heading, speed=speed, altitude=altitude,
                               assigned_altitude=assigned, phase="DEPARTURE", arrival=False, flow="DEP",
                               assigned_speed=250, flight_plan=[gate], navigation_mode="ROUTE" if routed else "VECTOR",
                               exit_fix=gate.identifier, exit_altitude=10000, cruise_altitude=cruise,
                               unit_from=self.hub["tower_name"], unit_to=self.hub["control_name"])
        self.last_departure_spawn = self.elapsed_seconds
        if prefill is None:
            self._pilot(plane, f"{self.station_name}, passing 1,500 feet climbing 5,000, runway heading.",
                        "initial_contact", delay=2)
        return plane

    # --- en-route
    def _cruise_level(self, track: float, variant: dict, distance_nm: float, rng: random.Random) -> int:
        ceiling = min(variant.get("service_ceiling_ft", 39000), variant["typical_altitude_ft"] + 2000)
        if distance_nm < 350:
            ceiling = min(ceiling, 28000)
        elif distance_nm < 700:
            ceiling = min(ceiling, 34000)
        eastbound = (track % 360) < 180
        levels = [level for level in range(17000 if eastbound else 18000, 42000, 2000) if level <= ceiling]
        if not levels:
            levels = [17000 if eastbound else 18000]
        pool = levels[-int(self.rules["level_pool"]):]
        return rng.choice(pool)

    def _sector_name(self, bearing: float) -> str:
        return f"{self.hub['control_name'].rsplit(' ', 1)[0]} {OCTANT_SPOKEN[octant_for(bearing)]} sector"

    def exit_waypoint(self, name: str) -> Waypoint | None:
        if name.startswith("X") and name[1:].isdigit():
            ux, uy = unit(float(name[1:]))
            radius = self.world.enroute_radius_nm + 14
            return Waypoint(name, round(ux * radius, 2), round(uy * radius, 2))
        return self.navigation_points.get(name)

    def _clear_of_traffic(self, x: float, y: float, altitude: float) -> bool:
        return all(math.hypot(other.x - x, other.y - y) > 12 or abs(other.altitude - altitude) >= 1500
                   for other in self.aircraft)

    def _spawn_enroute_overflight(self, rng, option, variant, prefill) -> Aircraft | None:
        ex, ey = self.world.project(*option.entry)
        xx, xy = self.world.project(*option.exit)
        track = bearing_to(ex, ey, xx, xy)
        exit_bearing = round(bearing_to(0, 0, xx, xy)) % 360
        target = self.exit_waypoint(f"X{exit_bearing:03d}")
        tx, ty = unit(track)
        if prefill is None:
            x, y, control = ex - tx * 16, ey - ty * 16, "PENDING"
        else:
            chord = math.hypot(xx - ex, xy - ey)
            x, y, control = ex + tx * chord * (0.15 + 0.6 * prefill), ey + ty * chord * (0.15 + 0.6 * prefill), "OWNED"
        level = self._cruise_level(track, variant, option.distance_nm, rng)
        if not self._clear_of_traffic(x, y, level):
            return None
        return self._aircraft(rng, option, variant, x=x, y=y, heading=bearing_to(x, y, target.x, target.y),
                              speed=variant["cruise_speed_kt"], altitude=level, assigned_altitude=level,
                              phase="ENROUTE", arrival=False, flow="OVF", flight_plan=[target], navigation_mode="ROUTE",
                              control=control, exit_fix=target.identifier, exit_altitude=level, cruise_altitude=level,
                              unit_from=self._sector_name(bearing_to(0, 0, ex, ey)),
                              unit_to=self._sector_name(exit_bearing))

    def _spawn_enroute_arrival(self, rng, option, variant, prefill) -> Aircraft | None:
        radius = self.world.enroute_radius_nm
        if option.distance_nm < radius + 60:
            return None
        bearing = option.bearing
        ux, uy = unit(bearing)
        level = self._cruise_level(bearing + 180, variant, option.distance_nm, rng)
        if prefill is None:
            distance, control = radius + 16, "PENDING"
        else:
            distance, control = TMA_RADIUS_NM + 25 + (radius - TMA_RADIUS_NM - 35) * (1 - prefill), "OWNED"
        x, y = ux * distance, uy * distance
        if not self._clear_of_traffic(x, y, level):
            return None
        plan = [self.navigation_points[f"T{octant_for(bearing)}"], self.navigation_points[self.world.icao]]
        return self._aircraft(rng, option, variant, x=x, y=y, heading=bearing + 180, speed=variant["cruise_speed_kt"],
                              altitude=level, assigned_altitude=level, phase="ARRIVAL", arrival=True, flow="ARR",
                              flight_plan=[plan[1]], navigation_mode="ROUTE", control=control,
                              exit_fix=plan[0].identifier, exit_altitude=15000, cruise_altitude=level,
                              unit_from=self._sector_name(bearing), unit_to=self.hub["approach_name"])

    def _spawn_enroute_departure(self, rng, option, variant, prefill) -> Aircraft | None:
        radius = self.world.enroute_radius_nm
        if option.distance_nm < radius + 60:
            return None
        bearing = option.bearing
        ux, uy = unit(bearing)
        cruise = self._cruise_level(bearing, variant, option.distance_nm, rng)
        target = self.exit_waypoint(f"X{round(bearing) % 360:03d}")
        if prefill is None:
            distance, altitude, assigned, control = TMA_RADIUS_NM + 1, 13000, 15000, "PENDING"
        else:
            distance = TMA_RADIUS_NM + 20 + (radius - TMA_RADIUS_NM - 40) * prefill
            altitude = assigned = cruise
            control = "OWNED"
        x, y = ux * distance, uy * distance
        if not self._clear_of_traffic(x, y, altitude):
            return None
        return self._aircraft(rng, option, variant, x=x, y=y, heading=bearing, speed=min(300, variant["cruise_speed_kt"]),
                              altitude=altitude, assigned_altitude=assigned, phase="DEPARTURE", arrival=False, flow="DEP",
                              assigned_speed=variant["cruise_speed_kt"], flight_plan=[target], navigation_mode="ROUTE",
                              control=control, exit_fix=target.identifier, exit_altitude=cruise, cruise_altitude=cruise,
                              unit_from=self.hub["approach_name"], unit_to=self._sector_name(bearing))

    # ------------------------------------------------------------------ removal
    def _remove(self, plane: Aircraft) -> None:
        if plane in self.aircraft:
            self.aircraft.remove(plane)
        self.pending_readbacks = [item for item in self.pending_readbacks if item["callsign"] != plane.callsign]
        if self.runway_occupied_by == plane.callsign:
            self._release_runway()

    def _cleanup(self) -> None:
        if self.elapsed_seconds % 3:
            return
        limit = self.radar_range_nm * 1.35 if self.position != "tower" else 24.0
        for plane in list(self.aircraft):
            distance = self._distance(plane)
            if plane.movement_domain == "SURFACE":
                if plane.phase == "AT GATE" and self.elapsed_seconds - plane.request_since > 25:
                    self._remove(plane)
                continue
            if plane.control == "RELEASED":
                gone = distance > limit
                if self.position == "enroute":
                    gone = distance > self.area_radius + 22 or (plane.flow == "ARR" and distance < TMA_RADIUS_NM - 14)
                elif self.position == "approach" and plane.flow == "DEP":
                    gone = distance > self.area_radius + 14
                elif self.position == "tower":
                    gone = distance > 16
                if gone:
                    self._remove(plane)
            elif distance > limit + 10:
                self._award("lost_aircraft", plane.callsign, f"{plane.callsign} left the area without control")
                self._remove(plane)

    # ------------------------------------------------------------------ commands
    def _owned(self, callsign: str) -> Aircraft:
        plane = self._required(callsign)
        if plane.control == "PENDING":
            raise ValueError(f"{callsign} is not on your frequency yet. Accept the handoff first.")
        if plane.control != "OWNED":
            raise ValueError(f"{callsign} has been transferred to {plane.unit_to}.")
        return plane

    def _resolve(self, plane: Aircraft, *prefixes: str) -> None:
        if plane.request and any(plane.request.startswith(prefix) for prefix in prefixes):
            plane.request = ""

    def _maybe_error(self, plane: Aircraft, kind: str, value: int) -> None:
        """Realistic mode: the pilot may read back and fly a wrong value until the instruction is repeated."""
        if plane.pending_error.startswith(kind):
            plane.pending_error = ""        # a repeated instruction is always taken correctly
            return
        if not self.rules["readback_errors"] or plane.emergency:
            return
        rng = random.Random(f"{self.seed}:error:{plane.callsign}:{self.elapsed_seconds}")
        if rng.random() >= self.rules["readback_error_rate"]:
            return
        if kind == "HDG":
            wrong = (value + rng.choice((-30, -20, 20, 30))) % 360
            plane.assigned_heading = wrong
            self._error_readbacks[plane.callsign] = (f"{value:03d}", f"{wrong:03d}")
        else:
            wrong = max(2000, value + rng.choice((-2000, -1000, 1000, 2000)))
            if wrong == value:
                return
            plane.assigned_altitude = wrong
            self._error_readbacks[plane.callsign] = (self.altitude_phrase(value), self.altitude_phrase(wrong))
        plane.pending_error = f"{kind}:{value}"
        plane.request_since = self.elapsed_seconds

    def transmit_clearance(self, callsign: str, text: str) -> None:
        super().transmit_clearance(callsign, text)
        swap = self._error_readbacks.pop(callsign, None)
        if "unable at this time" in text and self.pending_readbacks:
            self.pending_readbacks[-1]["text"] = "roger, maintaining present clearance."
        if swap and self.pending_readbacks:
            item = self.pending_readbacks[-1]
            item["text"] = item["text"].replace(swap[0], swap[1])
            item["category"], item["action"] = "readback_error", True

    def issue_heading(self, callsign: str, heading: int) -> str:
        plane = self._owned(callsign)
        if plane.movement_domain != "AIR":
            raise ValueError("Heading instructions apply to airborne aircraft.")
        if self.position == "tower":
            raise ValueError("Tower does not vector aircraft; hand them to Approach or Departure.")
        text = super().issue_heading(callsign, heading)
        if plane.approach_runway:
            plane.approach_runway, plane.established, plane.phase = "", False, "ARRIVAL"
            text = text[:-1] + ", approach clearance cancelled."
        self._resolve(plane, "VECTORS")
        self._maybe_error(plane, "HDG", heading % 360)
        return text

    def issue_altitude(self, callsign: str, altitude: int) -> str:
        plane = self._owned(callsign)
        if plane.movement_domain != "AIR":
            raise ValueError("Altitude instructions apply to airborne aircraft.")
        ceiling = self.aircraft_variants.get(plane.aircraft_variant_id, {}).get("service_ceiling_ft", 45000)
        if altitude > ceiling:
            raise ValueError(f"{callsign} cannot accept {self.altitude_phrase(altitude)}: above its ceiling.")
        text = super().issue_altitude(callsign, altitude)
        self._resolve(plane, "ALT", "CLIMB")
        self._maybe_error(plane, "ALT", altitude)
        return text

    def issue_speed(self, callsign: str, speed: int) -> str:
        plane = self._owned(callsign)
        low, high = self.speed_limits(plane)
        if not low <= speed <= high:
            raise ValueError(f"{callsign} can fly {low}-{high} knots here.")
        return super().issue_speed(callsign, speed)

    def _planned_route(self, plane: Aircraft) -> list[Waypoint]:
        hub_point = self.navigation_points[self.world.icao]
        if self.position == "approach":
            gate = self.navigation_points.get(plane.exit_fix)
            return [point for point in ((gate, hub_point) if plane.flow == "ARR" else (gate,)) if point]
        if plane.flow == "ARR":
            return [hub_point]
        target = self.exit_waypoint(plane.exit_fix)
        return [target] if target else []

    def _resume_plan(self, plane: Aircraft) -> None:
        plan = self._planned_route(plane)
        if plan:
            plane.flight_plan, plane.route_index, plane.navigation_mode = plan, 0, "ROUTE"

    def follow_route(self, callsign: str) -> str:
        plane = self._owned(callsign)
        plan = self._planned_route(plane)
        if not plan or plane.movement_domain != "AIR":
            raise ValueError(f"{plane.callsign} has no route to resume.")
        if plane.flow == "ARR" and self.position == "approach":
            plan = plan[-1:]
        plane.flight_plan, plane.route_index, plane.navigation_mode = plan, 0, "ROUTE"
        self._maybe_cancel_approach(plane)
        return f"{plane.spoken_callsign}, resume own navigation direct {plan[0].identifier}."

    def _maybe_cancel_approach(self, plane: Aircraft) -> None:
        if plane.approach_runway:
            plane.approach_runway, plane.established, plane.phase = "", False, "ARRIVAL"

    def direct_to(self, callsign: str, waypoint_id: str) -> str:
        plane = self._owned(callsign)
        if plane.movement_domain != "AIR" or self.position == "tower":
            raise ValueError("Direct routing applies to airborne aircraft under radar control.")
        target = self.exit_waypoint(waypoint_id)
        if target is None:
            raise ValueError(f"Unknown navigation fix: {waypoint_id}.")
        plane.flight_plan, plane.route_index, plane.navigation_mode = [target], 0, "ROUTE"
        self._maybe_cancel_approach(plane)
        return f"{plane.spoken_callsign}, proceed direct {target.identifier}."

    def direct_options(self, plane: Aircraft) -> list[str]:
        if self.position == "approach":
            runway = self.active_runways[0]
            options = [f"IF_{runway}", f"FAF_{runway}", *OCTANTS, self.world.icao]
        else:
            options = [f"T{name}" for name in OCTANTS] + [self.world.icao]
        if plane.exit_fix and plane.exit_fix not in options:
            options.insert(0, plane.exit_fix)
        elif plane.exit_fix:
            options.remove(plane.exit_fix)
            options.insert(0, plane.exit_fix)
        return options

    def accept_handoff(self, callsign: str) -> str:
        plane = self._required(callsign)
        if plane.control != "PENDING":
            raise ValueError(f"{callsign} has no pending handoff.")
        self._accept(plane)
        return f"{plane.callsign} accepted from {plane.unit_from}."

    def handoff(self, callsign: str) -> str:
        """Transfer an aircraft to the next unit. Too-early transfers are refused."""
        plane = self._owned(callsign)
        distance = self._distance(plane)
        if self.position == "tower" or plane.movement_domain != "AIR":
            raise ValueError("Tower transfers happen automatically after departure.")
        if self.position == "approach":
            if plane.flow == "ARR":
                raise ValueError("Arrivals transfer to Tower automatically once established on final.")
            if distance < 22 or plane.altitude < 7000:
                raise ValueError(f"{callsign} is too early to hand off: needs 22 NM from the field and 7,000 ft.")
        elif plane.flow == "ARR":
            if distance > TMA_RADIUS_NM + 22:
                raise ValueError(f"{callsign} is too far from the terminal boundary to hand to Approach.")
        elif distance < self.area_radius - 35 or not self._outbound(plane):
            raise ValueError(f"{callsign} is too far from the boundary to hand off.")
        self._transfer(plane, plane.unit_to, kind="handoffs", manual=True)
        return f"{plane.spoken_callsign}, contact {plane.unit_to}, good day."

    def unable(self, callsign: str) -> str:
        plane = self._owned(callsign)
        if not plane.request:
            raise ValueError(f"{callsign} has no open request.")
        plane.request = ""
        return f"{plane.spoken_callsign}, unable at this time, maintain present clearance."

    def clear_approach(self, callsign: str) -> str:
        plane = self._owned(callsign)
        if self.position != "approach" or plane.flow != "ARR" or plane.movement_domain != "AIR":
            raise ValueError("Approach clearance applies to arrivals under Approach control.")
        runway = self.active_runways[0]
        plane.approach_runway, plane.established = runway, False
        self._resolve(plane, "VECTORS")
        return f"{plane.spoken_callsign}, cleared ILS approach runway {runway}."

    def cancel_approach(self, callsign: str) -> str:
        plane = self._owned(callsign)
        if not plane.approach_runway:
            raise ValueError(f"{callsign} has no approach clearance.")
        self._maybe_cancel_approach(plane)
        plane.assigned_altitude = max(plane.assigned_altitude, 3000)
        return f"{plane.spoken_callsign}, cancel approach clearance, maintain {plane.assigned_altitude:,} feet."

    # --- tower commands
    def _nearest_stand(self, plane: Aircraft) -> str:
        return min(self.world.stands, key=lambda name: math.hypot(plane.x - self.navigation_points[name].x,
                                                                    plane.y - self.navigation_points[name].y))

    def taxi_options(self, plane: Aircraft) -> list[str]:
        runway = self.active_runways[0]
        if plane.phase == "PARKED":
            return [f"{self._nearest_stand(plane)}_TO_HS_{runway}"]
        if plane.phase == "VACATED":
            stand = self._free_stand() or self.world.stands[0]
            return [f"EXIT_{plane.surface_runway}_TO_{stand}"]
        if plane.phase == "HOLD SHORT" and plane.surface_runway != runway:
            return [f"HS_{plane.surface_runway}_TO_HS_{runway}"]
        return []

    def issue_taxi(self, callsign: str, route_id: str | None = None) -> str:
        plane = self._owned(callsign)
        options = self.taxi_options(plane) if self.position == "tower" else []
        if not options:
            raise ValueError(f"{plane.callsign} is not waiting for a taxi clearance.")
        route_id = route_id or options[0]
        runway = self.active_runways[0]
        if route_id.startswith("HS_"):
            names = [f"TWY_{plane.surface_runway}", f"TWY_{runway}", f"HS_{runway}"]
            destination_phase = "HOLD SHORT"
        else:
            route = self.airport["taxi_routes"].get(route_id)
            if route is None:
                raise ValueError(f"Unknown taxi route: {route_id}.")
            names, destination_phase = route["waypoints"], route["destination_phase"]
        plane.flight_plan = [self.navigation_points[name] for name in names]
        plane.route_index, plane.navigation_mode = 0, "ROUTE"
        plane.surface_destination_phase, plane.phase = destination_phase, "TAXIING"
        plane.assigned_speed, plane.request = TAXI_SPEED_KT, ""
        if destination_phase == "HOLD SHORT":
            plane.surface_runway = runway
            return f"{plane.spoken_callsign}, taxi to holding point runway {runway}."
        return f"{plane.spoken_callsign}, taxi to stand {names[-1][1:]}."

    def _runway_checks(self, plane: Aircraft, action: str) -> str:
        runway = plane.surface_runway
        if runway not in self.active_runways:
            raise ValueError(f"Runway {runway} is no longer in use. Re-taxi {plane.callsign} to runway {self.active_runways[0]}.")
        if self.runway_occupied_by not in (None, plane.callsign):
            raise ValueError(f"Runway occupied by {self.runway_occupied_by}.")
        if plane.phase != "LINED UP":
            traffic = self._on_short_final(runway, 2.5)
            if traffic is not None:
                raise ValueError(f"Cannot {action}: {traffic.callsign} is on short final.")
        return runway

    def line_up(self, callsign: str) -> str:
        plane = self._owned(callsign)
        if self.position != "tower" or plane.phase != "HOLD SHORT":
            raise ValueError("Line-up requires an aircraft holding short of the runway.")
        runway = self._runway_checks(plane, "line up")
        threshold = self.world.threshold(runway)
        plane.x, plane.y, plane.heading = threshold.x, threshold.y, self.runway_headings[runway]
        plane.assigned_heading, plane.phase, plane.request = plane.heading, "LINED UP", ""
        self.runway_occupied_by = plane.callsign
        return f"{plane.spoken_callsign}, runway {runway}, line up and wait."

    def clear_takeoff(self, callsign: str) -> str:
        plane = self._owned(callsign)
        if self.position != "tower" or plane.phase not in ("HOLD SHORT", "LINED UP"):
            raise ValueError("Take-off clearance requires an aircraft holding short or lined up.")
        runway = self._runway_checks(plane, "clear for take-off")
        if self.rules["wake_rules"]:
            lead_wake, lead_time = self.last_departure_wake
            if lead_wake in ("H", "J") and plane.wake not in ("H", "J") and self.elapsed_seconds - lead_time < 120:
                self._award("wake", plane.callsign,
                            f"{plane.callsign} cleared for take-off less than 2 minutes behind a heavy departure")
        threshold = self.world.threshold(runway)
        plane.x, plane.y, plane.heading = threshold.x, threshold.y, self.runway_headings[runway]
        plane.assigned_heading, plane.phase, plane.request = plane.heading, "TAKEOFF ROLL", ""
        plane.navigation_mode, plane.flight_plan, plane.route_index = "VECTOR", [], 0
        self.runway_occupied_by = plane.callsign
        self.last_departure_wake = [plane.wake, self.elapsed_seconds]
        return f"{plane.spoken_callsign}, wind {self.wind_phrase()}, runway {runway}, cleared for take-off."

    def clear_landing(self, callsign: str) -> str:
        plane = self._owned(callsign)
        if self.position != "tower" or plane.movement_domain != "AIR" or not plane.established:
            raise ValueError("Landing clearance requires an arrival established on final.")
        if plane.landing_cleared:
            raise ValueError(f"{callsign} is already cleared to land.")
        along, _ = self.world.final_geometry(plane.approach_runway, plane.x, plane.y)
        if self.runway_occupied_by not in (None, plane.callsign) and along < 2.0:
            raise ValueError(f"Runway occupied by {self.runway_occupied_by}.")
        plane.landing_cleared, plane.phase, plane.request = True, "FINAL", ""
        return f"{plane.spoken_callsign}, wind {self.wind_phrase()}, runway {plane.approach_runway}, cleared to land."

    def go_around(self, callsign: str) -> str:
        plane = self._owned(callsign)
        if self.position != "tower" or plane.movement_domain != "AIR" or not plane.established:
            raise ValueError("Go-around applies to an arrival on final.")
        runway = plane.approach_runway
        self._go_around(plane, "instructed", penalise=False)
        return f"{plane.spoken_callsign}, go around, climb 3,000 feet, runway heading {runway}."

    # ------------------------------------------------------------------ UI-facing queries
    def controllable(self, plane: Aircraft) -> bool:
        return plane.control == "OWNED"

    def commands_for(self, plane: Aircraft) -> list[str]:
        if plane.control == "PENDING":
            return ["accept"]
        if plane.control != "OWNED":
            return []
        commands: list[str] = []
        if self.position == "tower":
            if plane.movement_domain == "SURFACE":
                if plane.phase in ("PARKED", "VACATED") or (plane.phase == "HOLD SHORT" and self.taxi_options(plane)):
                    commands.append("taxi")
                if plane.phase == "HOLD SHORT":
                    commands += ["lineup", "takeoff"]
                elif plane.phase == "LINED UP":
                    commands.append("takeoff")
            elif plane.established:
                if not plane.landing_cleared:
                    commands.append("land")
                commands.append("go_around")
            return commands
        if plane.movement_domain != "AIR":
            return commands
        commands += ["heading", "altitude", "speed", "direct"]
        if self.position == "approach":
            if plane.flow == "ARR":
                commands.append("cancel_approach" if plane.approach_runway else "approach")
            else:
                commands += ["resume_route", "handoff"]
        else:
            commands += ["resume_route", "handoff"]
        if plane.request:
            commands.append("unable")
        return commands

    def altitude_options(self) -> list[int]:
        if self.position == "tower":
            return [2000, 3000, 4000, 5000, 6000]
        if self.position == "approach":
            return [2000, 3000, 4000, 5000, 6000, 7000, 8000, 9000, 10000, 11000, 12000, 13000, 15000]
        return list(range(10000, 42000, 1000))

    def speed_limits(self, plane: Aircraft) -> tuple[int, int]:
        variant = self.aircraft_variants.get(plane.aircraft_variant_id, {})
        low = int(variant.get("approach_speed_kt", 140)) + 5
        cruise = int(variant.get("cruise_speed_kt", 450))
        if self.position == "enroute":
            return min(low + 80, cruise - 60), cruise + 20
        return low, min(cruise, 250 if plane.altitude < 10000 else 320)

    def attention(self) -> list[tuple[str, str]]:
        items: list[tuple[str, str]] = []
        for plane in self.aircraft:
            if plane.emergency and plane.control != "RELEASED":
                items.append((plane.callsign, f"{plane.emergency} emergency"))
            if plane.control == "PENDING":
                items.append((plane.callsign, f"Handoff from {plane.unit_from}"))
            elif plane.control == "OWNED":
                if plane.pending_error:
                    items.append((plane.callsign, "Incorrect readback: repeat the instruction"))
                if plane.request:
                    items.append((plane.callsign, self.request_text(plane)))
        return items

    def arrival_sequence(self) -> list[ArrivalSlot]:
        """Arrivals ordered by estimated time to the runway (straight-line estimate)."""
        if self.position == "enroute":
            return []
        runway = self.active_runways[0]
        threshold = self.world.threshold(runway)
        rows = []
        for plane in self.aircraft:
            if plane.movement_domain != "AIR" or plane.flow != "ARR" or plane.phase == "GO AROUND":
                continue
            distance = math.hypot(plane.x - threshold.x, plane.y - threshold.y)
            eta = distance / max(120.0, plane.speed) * 60.0
            rows.append((eta, plane))
        rows.sort(key=lambda row: row[0])
        slots, previous = [], None
        for eta, plane in rows[:8]:
            spacing = 0.0
            sequence_eta = eta
            if previous is not None:
                spacing = _SPACING_NM.get(previous[1].wake, _SPACING_NM["M"]).get(plane.wake, 3.0)
                sequence_eta = max(eta, previous[0] + spacing / max(120.0, plane.speed) * 60.0)
            slots.append(ArrivalSlot(plane.callsign, eta, sequence_eta, max(0.0, sequence_eta - eta), plane.wake, spacing))
            previous = (sequence_eta, plane)
        return slots

    def summary(self) -> dict:
        stats = dict(self.stats)
        handled = stats["handled"]
        if handled == 0:
            grade = "-"
        else:
            ratio = self.score / (100.0 * handled)
            grade = ("A" if ratio >= 0.9 and stats["separation_lost"] == 0 else "B" if ratio >= 0.75
                     else "C" if ratio >= 0.5 else "D" if ratio >= 0.25 else "E")
        if self.position == "tower":
            lines = [("Landings", stats["landings"]), ("Departures", stats["departures"]),
                     ("Go-arounds", stats["go_around"]), ("Wake spacing errors", stats["wake"])]
        elif self.position == "approach":
            lines = [("Arrivals and departures handed off", stats["handoffs"]),
                     ("Spacing errors on final", stats["spacing"]), ("Wrong exit gate or level", stats["wrong_exit"]),
                     ("Late handoff acceptances", stats["late_acceptance"])]
        else:
            lines = [("Aircraft handed to the next sector", stats["handoffs"]),
                     ("Missed handoffs", stats["missed_handoff"]), ("Wrong exit point or level", stats["wrong_exit"]),
                     ("Late handoff acceptances", stats["late_acceptance"])]
        lines += [("Separation losses", stats["separation_lost"]), ("Conflict alerts", stats["conflict_warning"]),
                  ("Requests left waiting", stats["request_ignored"]),
                  ("Uncorrected readbacks", stats["readback_missed"]), ("Aircraft lost", stats["lost_aircraft"]),
                  ("Emergencies handled", stats["emergencies_handled"])]
        return {"score": self.score, "stats": stats, "elapsed_seconds": self.elapsed_seconds, "grade": grade,
                "lines": lines, "handled": handled}

    # ------------------------------------------------------------------ persistence
    def snapshot(self) -> dict:
        state = super().snapshot()
        state["next_supplemental_seconds"] = max(self.elapsed_seconds, int(self.next_supplemental_seconds))
        state["session"] = {
            "config": self.config.to_dict(), "score": self.score, "stats": dict(self.stats),
            "conflict_state": {key: list(value) for key, value in self._conflict_state.items()},
            "last_arrival_spawn": self.last_arrival_spawn, "last_departure_spawn": self.last_departure_spawn,
            "last_departure_wake": list(self.last_departure_wake), "emergency_at": self.emergency_at,
            "weather_shift_at": self.weather_shift_at, "finished": self.finished,
        }
        return state

    def validate_session_state(self, raw) -> dict:
        """Check saved session extras without mutating anything; raise ValueError when unusable."""
        if not isinstance(raw, dict):
            raise ValueError("Save file has no position-session state.")
        if raw.get("config") != self.config.to_dict():
            raise ValueError("Saved session configuration does not match this session.")
        stats = raw.get("stats")
        if not isinstance(stats, dict) or any(type(stats.get(key)) is not int or stats[key] < 0 for key in STAT_KEYS):
            raise ValueError("Invalid session statistics.")
        if type(raw.get("score")) is not int or abs(raw["score"]) > 10**9:
            raise ValueError("Invalid session score.")
        conflicts = raw.get("conflict_state")
        if not isinstance(conflicts, dict) or len(conflicts) > 2000 or any(
                not isinstance(key, str) or not isinstance(value, list) or len(value) != 2
                or value[0] not in ("WARNING", "LOSS") or type(value[1]) is not int for key, value in conflicts.items()):
            raise ValueError("Invalid conflict history.")
        for key in ("last_arrival_spawn", "last_departure_spawn", "emergency_at", "weather_shift_at"):
            if type(raw.get(key)) is not int:
                raise ValueError("Invalid session timing state.")
        wake = raw.get("last_departure_wake")
        if (not isinstance(wake, list) or len(wake) != 2 or wake[0] not in ("L", "M", "H", "J")
                or type(wake[1]) is not int or type(raw.get("finished")) is not bool):
            raise ValueError("Invalid session runway state.")
        return raw

    def restore_session_state(self, raw: dict) -> None:
        self.score = raw["score"]
        self.stats = {key: raw["stats"][key] for key in STAT_KEYS}
        self._conflict_state = {key: list(value) for key, value in raw["conflict_state"].items()}
        self.last_arrival_spawn = raw["last_arrival_spawn"]
        self.last_departure_spawn = raw["last_departure_spawn"]
        self.last_departure_wake = list(raw["last_departure_wake"])
        self.emergency_at = raw["emergency_at"]
        self.weather_shift_at = raw["weather_shift_at"]
        self.finished = raw["finished"]
        self.events = []
