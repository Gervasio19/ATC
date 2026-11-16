"""Build the local radar world for a playable hub from the bundled airport database.

Runway direction and length are taken from surveyed runway ends. Everything else
(taxi layout, stands, gates, terminal and en-route boundaries) is a schematic
construction for gameplay and is not real airport or airspace geometry.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import math

from atc.aviation_data import AirportDatabase, great_circle_nm, initial_bearing_deg, runway_end_headings
from atc.navigation import Waypoint

OCTANTS = ("NORTH", "NEAST", "EAST", "SEAST", "SOUTH", "SWEST", "WEST", "NWEST")
OCTANT_SPOKEN = {"NORTH": "north", "NEAST": "north-east", "EAST": "east", "SEAST": "south-east",
                 "SOUTH": "south", "SWEST": "south-west", "WEST": "west", "NWEST": "north-west"}
TMA_RADIUS_NM = 40.0
APPROACH_GATE_NM = 32.0
STAND_COUNT = 6
TAXI_SPEED_KT = 30


def octant_for(bearing: float) -> str:
    return OCTANTS[int(((bearing % 360) + 22.5) // 45) % 8]


def unit(heading: float) -> tuple[float, float]:
    angle = math.radians(heading)
    return math.sin(angle), math.cos(angle)


@dataclass
class World:
    icao: str
    name: str
    city: str
    latitude: float
    longitude: float
    elevation_ft: int
    runway_ends: tuple[str, str]
    headings: dict[str, float]
    runway_length_nm: float
    enroute_radius_nm: float
    points: dict[str, Waypoint] = field(default_factory=dict)
    taxi_routes: dict[str, dict] = field(default_factory=dict)
    stands: list[str] = field(default_factory=list)
    neighbours: list[dict] = field(default_factory=list)

    # ------------------------------------------------------------------ geometry
    def project(self, latitude: float, longitude: float) -> tuple[float, float]:
        """Azimuthal-equidistant local position in NM east/north of the airport reference."""
        distance = great_circle_nm(self.latitude, self.longitude, latitude, longitude)
        if distance < 1e-6:
            return 0.0, 0.0
        ux, uy = unit(initial_bearing_deg(self.latitude, self.longitude, latitude, longitude))
        return ux * distance, uy * distance

    def bearing_to(self, latitude: float, longitude: float) -> float:
        return initial_bearing_deg(self.latitude, self.longitude, latitude, longitude)

    def threshold(self, end: str) -> Waypoint:
        return self.points[f"THR_{end}"]

    def opposite(self, end: str) -> str:
        return self.runway_ends[1] if end == self.runway_ends[0] else self.runway_ends[0]

    def final_geometry(self, end: str, x: float, y: float) -> tuple[float, float]:
        """Return (distance before the threshold along final, offset right of the centreline) in NM."""
        threshold = self.threshold(end)
        ux, uy = unit(self.headings[end])
        dx, dy = x - threshold.x, y - threshold.y
        return -(dx * ux + dy * uy), dx * uy - dy * ux

    def final_point(self, end: str, distance_nm: float, offset_nm: float = 0.0) -> tuple[float, float]:
        threshold = self.threshold(end)
        ux, uy = unit(self.headings[end])
        return threshold.x - ux * distance_nm + uy * offset_nm, threshold.y - uy * distance_nm - ux * offset_nm

    def gate(self, bearing: float) -> Waypoint:
        return self.points[octant_for(bearing)]

    def airport_dict(self) -> dict:
        """Airport description in the shape the simulation core expects."""
        low, high = self.runway_ends
        presets = {
            "fair_a": {"wind_direction_deg": round(self.headings[low]) % 360, "wind_speed_kt": 8, "visibility_km": 10,
                       "conditions": "VMC", "precipitation": False},
            "fair_b": {"wind_direction_deg": round(self.headings[high]) % 360, "wind_speed_kt": 7, "visibility_km": 10,
                       "conditions": "VMC", "precipitation": False},
            "rain": {"wind_direction_deg": round(self.headings[low] + 10) % 360, "wind_speed_kt": 14,
                     "visibility_km": 4, "conditions": "RAIN", "precipitation": True},
            "fog": {"wind_direction_deg": round(self.headings[high]) % 360, "wind_speed_kt": 4, "visibility_km": 1.2,
                    "conditions": "FOG", "precipitation": False},
        }
        return {"icao": self.icao, "name": self.name,
                "coordinate_reference": "local NM grid from surveyed runway ends; surface layout schematic",
                "runways_in_use": [low, high], "runway_heading_deg": self.headings[low],
                "runway_length_nm": self.runway_length_nm, "taxi_speed_kt": TAXI_SPEED_KT,
                "taxi_routes": self.taxi_routes, "default_weather_preset": "fair_a",
                "weather_presets": presets, "weather": presets["fair_a"]}


def build_world(database: AirportDatabase, hub: dict) -> World:
    record = database.lookup(hub["icao"])
    if record is None:
        raise ValueError(f"Airport {hub['icao']} is not in the bundled database.")
    surveyed = runway_end_headings(record["runways"])
    runway = next((row for row in record["runways"]
                   if row.get("le_ident") in surveyed and row.get("he_ident") in surveyed and row.get("length_ft")), None)
    if runway is None:
        raise ValueError(f"Airport {hub['icao']} has no runway with surveyed ends.")
    low, high = runway["le_ident"], runway["he_ident"]
    length_nm = runway["length_ft"] / 6076.12
    world = World(icao=hub["icao"], name=record["name"], city=hub["city"], latitude=record["latitude"],
                  longitude=record["longitude"], elevation_ft=int(record.get("elevation_ft") or 0),
                  runway_ends=(low, high), headings={low: surveyed[low], high: surveyed[high]},
                  runway_length_nm=length_nm, enroute_radius_nm=float(hub["enroute_radius_nm"]))
    points = world.points

    def add(name: str, x: float, y: float) -> None:
        points[name] = Waypoint(name, round(x, 3), round(y, 3))

    ux, uy = unit(world.headings[low])      # along the runway, low end towards high end
    px, py = uy, -ux                        # to the right of that direction: the apron side
    half = length_nm / 2
    add(hub["icao"], 0.0, 0.0)
    add(f"THR_{low}", -ux * half, -uy * half)
    add(f"THR_{high}", ux * half, uy * half)
    # Hold-short and runway-exit points sit beside the runway; the parallel taxiway is further out.
    for end, sign in ((low, -1), (high, 1)):
        add(f"HS_{end}", sign * ux * half + px * 0.28, sign * uy * half + py * 0.28)
        add(f"TWY_{end}", sign * ux * half + px * 0.6, sign * uy * half + py * 0.6)
        # Aircraft landing on `end` roll towards the opposite end and vacate about two thirds along.
        add(f"EXIT_{end}", -sign * ux * half * 0.35 + px * 0.28, -sign * uy * half * 0.35 + py * 0.28)
        add(f"TWX_{end}", -sign * ux * half * 0.35 + px * 0.6, -sign * uy * half * 0.35 + py * 0.6)
        # Final approach fix and intermediate fix on the extended centreline.
        for label, distance in (("FAF", 6.0), ("IF", 12.0)):
            add(f"{label}_{end}", sign * ux * (half + distance), sign * uy * (half + distance))
    for index in range(STAND_COUNT):
        along = (index - (STAND_COUNT - 1) / 2) * 0.42
        stand = f"S{index + 1}"
        add(stand, ux * along + px * 1.25, uy * along + py * 1.25)
        add(f"TWS{index + 1}", ux * along + px * 0.6, uy * along + py * 0.6)
        world.stands.append(stand)
        for end in (low, high):
            world.taxi_routes[f"{stand}_TO_HS_{end}"] = {
                "origin": stand, "waypoints": [f"TWS{index + 1}", f"TWY_{end}", f"HS_{end}"],
                "destination_phase": "HOLD SHORT"}
            world.taxi_routes[f"EXIT_{end}_TO_{stand}"] = {
                "origin": f"EXIT_{end}", "waypoints": [f"TWX_{end}", f"TWS{index + 1}", stand],
                "destination_phase": "AT GATE"}
    for index, name in enumerate(OCTANTS):
        gx, gy = unit(index * 45.0)
        add(name, gx * APPROACH_GATE_NM, gy * APPROACH_GATE_NM)
        add(f"T{name}", gx * TMA_RADIUS_NM, gy * TMA_RADIUS_NM)
    for row in database.large_airports_near(world.latitude, world.longitude, world.enroute_radius_nm * 1.15):
        code = row.get("icao") or row["ident"]
        if code == hub["icao"] or row["ident"] == record["ident"]:
            continue
        x, y = world.project(row["latitude"], row["longitude"])
        world.neighbours.append({"icao": code, "name": row["name"], "x": round(x, 2), "y": round(y, 2)})
    return world
