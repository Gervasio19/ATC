"""Author the estimated (unverified) aviation content layer.

This script is the editable source for content that is NOT backed by a cited,
dated document: additional aircraft variants, the wider airline list, estimated
fleet mixes and estimated route networks. Everything it writes is labelled as an
estimate in the data itself. Rows carrying a cited source in
``data/airline_fleets.json`` are preserved untouched.

Run:  python tools/author_estimated_content.py
"""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
AS_OF = "2025"
EST = "estimated_public_knowledge"

# --------------------------------------------------------------------------- aircraft
# id, manufacturer, family, model, generation, icao, category, wake, cruise, approach,
# climb, descent, range, typical_alt, rwy_len, rwy_width, span, length, ground_class
NEW_VARIANTS = [
    ("A220-100", "Airbus", "A220", "A220-100", "BD-500", "BCS1", "narrowbody", "M", 447, 127, 2500, 1800, 3450, 39000, 5500, 98, 35.1, 35.0, "C"),
    ("A220-300", "Airbus", "A220", "A220-300", "BD-500", "BCS3", "narrowbody", "M", 447, 130, 2400, 1800, 3400, 39000, 6200, 98, 35.1, 38.7, "C"),
    ("A330-200F", "Airbus", "A330", "A330-200F", "ceo freighter", "A332", "cargo", "H", 470, 145, 1600, 1550, 4000, 37000, 8800, 148, 60.3, 58.8, "E"),
    ("A300-600F", "Airbus", "A300", "A300-600RF", "freighter", "A306", "cargo", "H", 450, 140, 1700, 1600, 2650, 35000, 8000, 148, 44.8, 54.1, "D"),
    ("A321-200P2F", "Airbus", "A320", "A321-200P2F", "ceo converted freighter", "A321", "cargo", "M", 447, 140, 1900, 1700, 2300, 35000, 7400, 148, 34.1, 44.5, "C"),
    ("B717-200", "Boeing", "717", "717-200", "MD-95", "B712", "narrowbody", "M", 438, 130, 2300, 1800, 2060, 35000, 6000, 98, 28.4, 37.8, "C"),
    ("B737-800BCF", "Boeing", "737", "737-800BCF", "NG converted freighter", "B738", "cargo", "M", 447, 135, 2300, 1800, 2000, 37000, 7000, 148, 35.8, 39.5, "C"),
    ("B747-400", "Boeing", "747", "747-400", "400", "B744", "widebody", "H", 490, 155, 1450, 1500, 7260, 37000, 10500, 148, 64.4, 70.7, "E"),
    ("B747-8I", "Boeing", "747", "747-8 Intercontinental", "8", "B748", "widebody", "H", 493, 155, 1500, 1500, 7730, 39000, 10500, 148, 68.4, 76.3, "F"),
    ("B757-200", "Boeing", "757", "757-200", "200", "B752", "narrowbody", "M", 458, 135, 2300, 1800, 3900, 38000, 6500, 148, 38.0, 47.3, "D"),
    ("B757-300", "Boeing", "757", "757-300", "300", "B753", "narrowbody", "M", 458, 142, 2000, 1750, 3400, 38000, 7800, 148, 38.0, 54.4, "D"),
    ("B757-200F", "Boeing", "757", "757-200F", "freighter", "B752", "cargo", "M", 458, 135, 2200, 1800, 3150, 38000, 6800, 148, 38.0, 47.3, "D"),
    ("B767-300ER", "Boeing", "767", "767-300ER", "300ER", "B763", "widebody", "H", 459, 145, 1900, 1700, 5980, 37000, 8500, 148, 47.6, 54.9, "D"),
    ("B767-400ER", "Boeing", "767", "767-400ER", "400ER", "B764", "widebody", "H", 459, 150, 1700, 1650, 5625, 37000, 9500, 148, 51.9, 61.4, "D"),
    ("B767-300F", "Boeing", "767", "767-300F", "freighter", "B763", "cargo", "H", 459, 145, 1800, 1700, 3255, 37000, 8700, 148, 47.6, 54.9, "D"),
    ("B777-200", "Boeing", "777", "777-200", "200", "B772", "widebody", "H", 490, 140, 1700, 1550, 5240, 39000, 8500, 148, 60.9, 63.7, "E"),
    ("B777-300", "Boeing", "777", "777-300", "300", "B773", "widebody", "H", 490, 150, 1500, 1500, 6005, 37000, 10500, 148, 60.9, 73.9, "E"),
    ("MD-11F", "McDonnell Douglas", "MD-11", "MD-11F", "freighter", "MD11", "cargo", "H", 480, 160, 1500, 1500, 3600, 35000, 10000, 148, 51.7, 61.2, "D"),
    ("E170", "Embraer", "E-Jet", "E170", "E1", "E170", "regional_jet", "M", 430, 122, 2500, 1800, 2150, 37000, 5400, 98, 26.0, 29.9, "C"),
    ("E175", "Embraer", "E-Jet", "E175", "E1", "E75L", "regional_jet", "M", 430, 124, 2400, 1800, 2200, 37000, 5800, 98, 28.7, 31.7, "C"),
    ("E195-E1", "Embraer", "E-Jet", "E195", "E1", "E195", "regional_jet", "M", 447, 128, 2200, 1750, 2300, 37000, 6800, 98, 28.7, 38.7, "C"),
    ("E145", "Embraer", "ERJ", "ERJ-145", "ERJ", "E145", "regional_jet", "M", 420, 125, 2300, 1800, 1550, 37000, 6000, 98, 20.0, 29.9, "B"),
    ("CRJ-700", "Bombardier", "CRJ", "CRJ700", "NextGen", "CRJ7", "regional_jet", "M", 447, 127, 2500, 1800, 1400, 41000, 5500, 98, 23.2, 32.5, "C"),
    ("ATR42-600", "ATR", "ATR 42", "ATR 42-600", "600", "AT46", "turboprop", "M", 290, 100, 1300, 1300, 720, 25000, 3800, 98, 24.6, 22.7, "C"),
    ("ATR72-500", "ATR", "ATR 72", "ATR 72-500", "500", "AT75", "turboprop", "M", 270, 105, 1150, 1300, 890, 25000, 4600, 98, 27.1, 27.2, "C"),
    ("DHC8-Q300", "De Havilland Canada", "Dash 8", "Dash 8-300", "Q300", "DH8C", "turboprop", "M", 285, 100, 1500, 1400, 925, 25000, 4000, 98, 27.4, 25.7, "C"),
    ("C919", "COMAC", "C919", "C919", "baseline", "C919", "narrowbody", "M", 450, 135, 2200, 1800, 2200, 39000, 7200, 148, 35.8, 38.9, "C"),
    ("ARJ21-700", "COMAC", "ARJ21", "ARJ21-700 (C909)", "700", "AJ27", "regional_jet", "M", 430, 130, 2200, 1800, 1200, 39000, 6200, 98, 27.3, 33.5, "C"),
]

# Estimated certified/operational ceilings by ICAO type (feet).
CEILINGS = {
    "A319": 39800, "A320": 39800, "A20N": 39800, "A321": 39800, "A21N": 39800, "BCS1": 41000, "BCS3": 41000,
    "A332": 41450, "A333": 41450, "A338": 41450, "A339": 41450, "A359": 43100, "A35K": 41450, "A343": 41450,
    "A346": 41450, "A388": 43000, "A306": 40000, "B712": 37000, "B737": 41000, "B738": 41000, "B739": 41000,
    "B38M": 41000, "B39M": 41000, "B744": 45000, "B748": 43100, "B752": 42000, "B753": 42000, "B763": 43100,
    "B764": 43100, "B772": 43100, "B773": 43100, "B77L": 43100, "B77W": 43100, "B788": 43100, "B789": 43100,
    "B78X": 41100, "MD11": 43000, "E170": 41000, "E75L": 41000, "E190": 41000, "E195": 41000, "E290": 41000,
    "E295": 41000, "E145": 37000, "CRJ7": 41000, "CRJ9": 41000, "AT46": 25000, "AT75": 25000, "AT76": 25000,
    "DH8C": 25000, "DH8D": 27000, "C919": 39800, "AJ27": 39000, "C172": 14000, "PC12": 30000, "CL35": 45000,
    "GLF6": 51000, "C56X": 45000, "B190": 25000, "AN12": 33500,
}

# --------------------------------------------------------------------------- airlines
# icao, iata, name, radiotelephony, country, region, business_model, hubs
AIRLINES = [
    ("HVN", "VN", "Vietnam Airlines", "VIETNAM AIRLINES", "VN", "Southeast Asia", "full_service", ["VVTS", "VVNB"]),
    ("VJC", "VJ", "VietJet Air", "VIETJET", "VN", "Southeast Asia", "low_cost", ["VVTS", "VVNB"]),
    ("SIA", "SQ", "Singapore Airlines", "SINGAPORE", "SG", "Southeast Asia", "full_service", ["WSSS"]),
    ("TGW", "TR", "Scoot", "SCOOTER", "SG", "Southeast Asia", "low_cost_subsidiary", ["WSSS"]),
    ("THA", "TG", "Thai Airways International", "THAI", "TH", "Southeast Asia", "full_service", ["VTBS"]),
    ("AXM", "AK", "AirAsia", "RED CAP", "MY", "Southeast Asia", "low_cost", ["WMKK"]),
    ("MAS", "MH", "Malaysia Airlines", "MALAYSIAN", "MY", "Southeast Asia", "full_service", ["WMKK"]),
    ("GIA", "GA", "Garuda Indonesia", "INDONESIA", "ID", "Southeast Asia", "full_service", ["WIII", "WADD"]),
    ("CEB", "5J", "Cebu Pacific", "CEBU", "PH", "Southeast Asia", "low_cost", ["RPLL"]),
    ("PAL", "PR", "Philippine Airlines", "PHILIPPINE", "PH", "Southeast Asia", "full_service", ["RPLL"]),
    ("ANA", "NH", "All Nippon Airways", "ALL NIPPON", "JP", "East Asia", "full_service", ["RJTT", "RJAA"]),
    ("JAL", "JL", "Japan Airlines", "JAPANAIR", "JP", "East Asia", "full_service", ["RJTT", "RJAA"]),
    ("KAL", "KE", "Korean Air", "KOREANAIR", "KR", "East Asia", "full_service", ["RKSI"]),
    ("CPA", "CX", "Cathay Pacific", "CATHAY", "HK", "East Asia", "full_service", ["VHHH"]),
    ("CCA", "CA", "Air China", "AIR CHINA", "CN", "East Asia", "full_service", ["ZBAA"]),
    ("CSN", "CZ", "China Southern Airlines", "CHINA SOUTHERN", "CN", "East Asia", "full_service", ["ZGGG", "ZGSZ"]),
    ("EVA", "BR", "EVA Air", "EVA", "TW", "East Asia", "full_service", ["RCTP"]),
    ("AIC", "AI", "Air India", "AIRINDIA", "IN", "South Asia", "full_service", ["VIDP", "VABB"]),
    ("IGO", "6E", "IndiGo", "IFLY", "IN", "South Asia", "low_cost", ["VIDP", "VABB", "VECC"]),
    ("UAE", "EK", "Emirates", "EMIRATES", "AE", "Middle East", "full_service", ["OMDB"]),
    ("QTR", "QR", "Qatar Airways", "QATARI", "QA", "Middle East", "full_service", ["OTHH"]),
    ("ETD", "EY", "Etihad Airways", "ETIHAD", "AE", "Middle East", "full_service", ["OMAA"]),
    ("SVA", "SV", "Saudia", "SAUDIA", "SA", "Middle East", "full_service", ["OEJN", "OERK"]),
    ("THY", "TK", "Turkish Airlines", "TURKISH", "TR", "Middle East", "full_service", ["LTFM"]),
    ("DLH", "LH", "Lufthansa", "LUFTHANSA", "DE", "Europe", "full_service", ["EDDF", "EDDM"]),
    ("BAW", "BA", "British Airways", "SPEEDBIRD", "GB", "Europe", "full_service", ["EGLL"]),
    ("AFR", "AF", "Air France", "AIRFRANS", "FR", "Europe", "full_service", ["LFPG"]),
    ("KLM", "KL", "KLM Royal Dutch Airlines", "KLM", "NL", "Europe", "full_service", ["EHAM"]),
    ("SWR", "LX", "Swiss International Air Lines", "SWISS", "CH", "Europe", "full_service", ["LSZH", "LSGG"]),
    ("RYR", "FR", "Ryanair", "RYANAIR", "IE", "Europe", "low_cost", ["EIDW", "EGSS"]),
    ("EZY", "U2", "easyJet", "EASY", "GB", "Europe", "low_cost", ["EGKK", "EGGW"]),
    ("WZZ", "W6", "Wizz Air", "WIZZ AIR", "HU", "Europe", "low_cost", ["LHBP", "LROP", "EPWA"]),
    ("LDA", "LW", "Lauda Europe", "LAUDA EUROPE", "MT", "Europe", "wet_lease_subsidiary", ["LMML"]),
    ("DAL", "DL", "Delta Air Lines", "DELTA", "US", "North America", "full_service", ["KATL", "KJFK", "KMSP", "KDTW"]),
    ("UAL", "UA", "United Airlines", "UNITED", "US", "North America", "full_service", ["KORD", "KEWR", "KSFO", "KIAD", "KIAH", "KDEN", "KLAX"]),
    ("AAL", "AA", "American Airlines", "AMERICAN", "US", "North America", "full_service", ["KDFW", "KCLT", "KMIA", "KJFK", "KPHL", "KORD", "KPHX"]),
    ("SWA", "WN", "Southwest Airlines", "SOUTHWEST", "US", "North America", "low_cost", ["KATL", "KBWI", "KMDW", "KDAL"]),
    ("JBU", "B6", "JetBlue", "JETBLUE", "US", "North America", "low_cost", ["KJFK", "KBOS"]),
    ("ACA", "AC", "Air Canada", "AIR CANADA", "CA", "North America", "full_service", ["CYYZ", "CYVR", "CYUL"]),
    ("SKW", "OO", "SkyWest Airlines", "SKYWEST", "US", "North America", "regional_capacity_purchase", ["KATL", "KORD", "KDEN", "KSLC", "KMSP", "KDTW"]),
    ("QFA", "QF", "Qantas Airways", "QANTAS", "AU", "Oceania", "full_service", ["YSSY", "YMML", "YBBN", "YPPH"]),
    ("JST", "JQ", "Jetstar Airways", "JETSTAR", "AU", "Oceania", "low_cost_subsidiary", ["YSSY", "YMML", "YBBN"]),
    ("ANZ", "NZ", "Air New Zealand", "NEW ZEALAND", "NZ", "Oceania", "full_service", ["NZAA", "NZWN", "NZCH"]),
    ("ETH", "ET", "Ethiopian Airlines", "ETHIOPIAN", "ET", "Africa", "full_service", ["HAAB"]),
    ("SAA", "SA", "South African Airways", "SPRINGBOK", "ZA", "Africa", "full_service", ["FAOR", "FACT"]),
    ("MSR", "MS", "EgyptAir", "EGYPTAIR", "EG", "Africa", "full_service", ["HECA"]),
    ("KQA", "KQ", "Kenya Airways", "KENYA", "KE", "Africa", "full_service", ["HKJK"]),
    ("TAM", "JJ", "LATAM Airlines Brasil", "TAM", "BR", "South America", "full_service", ["SBGR", "SBSP"]),
    ("GLO", "G3", "GOL Linhas Aereas", "GOL", "BR", "South America", "low_cost", ["SBGR", "SBSP", "SBGL"]),
    ("AZU", "AD", "Azul Linhas Aereas", "AZUL", "BR", "South America", "low_cost", ["SBKP", "SBGR", "SBCF"]),
    ("AVA", "AV", "Avianca", "AVIANCA", "CO", "South America", "full_service", ["SKBO"]),
    ("FDX", "FX", "FedEx Express", "FEDEX", "US", "North America", "cargo", ["KMEM", "PANC", "ZGGG", "LFPG", "OMDB"]),
    ("UPS", "5X", "UPS Airlines", "UPS", "US", "North America", "cargo", ["KSDF", "PANC", "ZGSZ", "EDDK"]),
    ("CLX", "CV", "Cargolux", "CARGOLUX", "LU", "Europe", "cargo", ["ELLX"]),
    ("GTI", "5Y", "Atlas Air", "GIANT", "US", "North America", "cargo_acmi", ["PANC", "KMIA", "VHHH", "EDDF"]),
]

AIRLINE_NOTES = {
    "TGW": "Wholly owned low-cost subsidiary of Singapore Airlines; modelled as its own operating carrier.",
    "LDA": "Wet-lease operator flying for the Ryanair group. Kept as a distinct carrier and excluded from generated traffic until its allocation is confirmed.",
    "SKW": "Regional capacity-purchase operator. Flights are operated with the SkyWest callsign on behalf of Delta, United and American; marketing brands are not modelled.",
    "JST": "Low-cost subsidiary of Qantas; modelled as its own operating carrier.",
    "GTI": "ACMI/charter cargo operator. Customer-specific flying is represented generically under the Atlas callsign.",
}
OPERATES_FOR = {"SKW": ["DAL", "UAL", "AAL"], "LDA": ["RYR"]}

# Airlines whose fleets already carry cited rows in airline_fleets.json: no estimated rows are added for them.
CITED_FLEET_OPERATORS = {"HVN", "VJC", "SIA", "UAE", "RYR", "THA"}

# --------------------------------------------------------------------------- estimated fleets
FLEETS = {
    "TGW": {"A320-200": 15, "A320neo": 6, "A321neo": 9, "B787-8": 10, "B787-9": 13, "E190-E2": 5},
    "AXM": {"A320-200": 65, "A320neo": 30, "A321neo": 5},
    "MAS": {"B737-800": 40, "B737-8": 8, "A330-300": 15, "A330-200": 6, "A330-900": 3, "A350-900": 7},
    "GIA": {"B737-800": 40, "A330-300": 15, "A330-200": 5, "A330-900": 5, "B777-300ER": 8},
    "CEB": {"A320-200": 15, "A320neo": 12, "A321-200": 7, "A321neo": 22, "A330-900": 9},
    "PAL": {"A321-200": 18, "A321neo": 6, "A330-300": 11, "A350-900": 2, "B777-300ER": 10},
    "ANA": {"B787-8": 34, "B787-9": 44, "B787-10": 8, "B777-300ER": 13, "B777-200ER": 8, "B767-300ER": 15,
            "A320neo": 11, "A321neo": 22, "A321-200": 4, "B737-800": 39},
    "JAL": {"A350-900": 16, "A350-1000": 8, "B787-8": 23, "B787-9": 22, "B777-300ER": 12, "B767-300ER": 27, "B737-800": 42},
    "KAL": {"B777-300ER": 25, "B787-9": 14, "B787-10": 8, "A330-300": 20, "A330-200": 5, "A380-800": 7, "B747-8I": 9,
            "B737-900ER": 6, "B737-8": 5, "A321neo": 15, "A220-300": 10, "B777-200ER": 6, "B747-8F": 7, "B777F": 12},
    "CPA": {"A350-900": 30, "A350-1000": 18, "A330-300": 39, "B777-300ER": 38, "B777-300": 17, "A321neo": 16,
            "B747-8F": 14, "B747-400F": 6},
    "CCA": {"B737-800": 90, "B737-8": 30, "A320-200": 35, "A320neo": 45, "A321-200": 60, "A321neo": 35, "A319-100": 28,
            "A330-200": 20, "A330-300": 28, "A350-900": 30, "B777-300ER": 28, "B787-9": 14, "B747-8I": 7, "C919": 5,
            "ARJ21-700": 30},
    "CSN": {"A320-200": 100, "A320neo": 60, "A321-200": 95, "A321neo": 70, "A319-100": 10, "B737-800": 150,
            "B737-8": 40, "A330-300": 26, "A330-200": 10, "A350-900": 20, "B777-300ER": 15, "B787-8": 10, "B787-9": 18,
            "ARJ21-700": 35, "C919": 5, "B777F": 17},
    "EVA": {"B777-300ER": 34, "B787-9": 4, "B787-10": 13, "A330-300": 9, "A321-200": 16, "B777F": 9},
    "AIC": {"A320neo": 90, "A321neo": 20, "A319-100": 6, "A321-200": 13, "B787-8": 26, "B787-9": 7, "B777-300ER": 19,
            "B777-200LR": 8, "A350-900": 6},
    "IGO": {"A320neo": 190, "A320-200": 20, "A321neo": 140, "ATR72-600": 45, "A321-200P2F": 3},
    "QTR": {"A350-900": 34, "A350-1000": 24, "B777-300ER": 57, "B777-200LR": 7, "B787-8": 30, "B787-9": 19,
            "A380-800": 8, "A330-200": 3, "A330-300": 7, "A320-200": 28, "B737-8": 9, "B777F": 28},
    "ETD": {"A350-1000": 5, "B787-9": 33, "B787-10": 10, "B777-300ER": 9, "A380-800": 6, "A320-200": 17, "A321-200": 9,
            "B777F": 5},
    "SVA": {"A320-200": 37, "A321-200": 15, "A321neo": 15, "A330-300": 32, "B777-300ER": 35, "B787-9": 13, "B787-10": 8},
    "THY": {"A320-200": 10, "A321-200": 60, "A321neo": 70, "A319-100": 6, "B737-800": 40, "B737-900ER": 15,
            "B737-8": 30, "B737-9": 5, "A330-200": 13, "A330-300": 37, "A350-900": 25, "B777-300ER": 34, "B787-9": 23,
            "B777F": 8, "A330-200F": 10},
    "DLH": {"A319-100": 20, "A320-200": 40, "A320neo": 35, "A321-200": 50, "A321neo": 20, "A330-300": 10,
            "A340-300": 15, "A340-600": 10, "A350-900": 28, "A380-800": 8, "B747-400": 8, "B747-8I": 19, "B787-9": 10},
    "BAW": {"A319-100": 28, "A320-200": 60, "A320neo": 25, "A321-200": 12, "A321neo": 15, "A350-1000": 18,
            "A380-800": 12, "B777-200ER": 43, "B777-300ER": 16, "B787-8": 12, "B787-9": 18, "B787-10": 11},
    "AFR": {"A220-300": 40, "A319-100": 10, "A320-200": 35, "A321-200": 15, "A330-200": 12, "A350-900": 35,
            "B777-200ER": 18, "B777-300ER": 43, "B787-9": 10},
    "KLM": {"B737-700": 6, "B737-800": 31, "A321neo": 8, "A330-200": 6, "A330-300": 5, "B777-200ER": 15,
            "B777-300ER": 16, "B787-9": 13, "B787-10": 10},
    "SWR": {"A220-100": 9, "A220-300": 21, "A320-200": 12, "A320neo": 8, "A321-200": 6, "A321neo": 4, "A330-300": 14,
            "A340-300": 4, "B777-300ER": 12},
    "EZY": {"A319-100": 80, "A320-200": 160, "A320neo": 70, "A321neo": 20},
    "WZZ": {"A320-200": 30, "A321-200": 40, "A321neo": 130},
    "DAL": {"A220-100": 45, "A220-300": 30, "A319-100": 57, "A320-200": 50, "A321-200": 127, "A321neo": 70,
            "A330-200": 11, "A330-300": 31, "A330-900": 35, "A350-900": 35, "B717-200": 80, "B737-800": 77,
            "B737-900ER": 163, "B757-200": 95, "B757-300": 16, "B767-300ER": 40, "B767-400ER": 21},
    "UAL": {"A319-100": 80, "A320-200": 75, "A321neo": 30, "B737-700": 40, "B737-800": 141, "B737-900ER": 136,
            "B737-8": 120, "B737-9": 110, "B757-200": 40, "B757-300": 21, "B767-300ER": 37, "B767-400ER": 16,
            "B777-200": 19, "B777-200ER": 55, "B777-300ER": 22, "B787-8": 12, "B787-9": 45, "B787-10": 21},
    "AAL": {"A319-100": 133, "A320-200": 48, "A321-200": 218, "A321neo": 80, "B737-800": 303, "B737-8": 70,
            "B777-200ER": 47, "B777-300ER": 20, "B787-8": 37, "B787-9": 30},
    "SWA": {"B737-700": 340, "B737-800": 205, "B737-8": 260},
    "JBU": {"A320-200": 130, "A321-200": 63, "A321neo": 35, "A220-300": 45},
    "ACA": {"A220-300": 35, "A320-200": 18, "A321-200": 15, "A330-300": 20, "B737-8": 45, "B777-200LR": 6,
            "B777-300ER": 19, "B787-8": 8, "B787-9": 32},
    "SKW": {"CRJ-700": 100, "CRJ-900": 40, "E175": 260},
    "QFA": {"B737-800": 75, "A330-200": 16, "A330-300": 10, "B787-9": 14, "A380-800": 10},
    "JST": {"A320-200": 50, "A321-200": 6, "A321neo": 18, "B787-8": 11},
    "ANZ": {"A320-200": 17, "A320neo": 6, "A321neo": 12, "B777-300ER": 9, "B787-9": 14, "ATR72-600": 29, "DHC8-Q300": 23},
    "ETH": {"B737-800": 17, "B737-8": 17, "B737-700": 8, "B787-8": 19, "B787-9": 10, "A350-900": 20, "A350-1000": 4,
            "B777-200LR": 6, "B777-300ER": 4, "DHC8-Q400": 30, "B777F": 10},
    "SAA": {"A320-200": 12, "A330-300": 4, "A340-300": 2},
    "MSR": {"A320neo": 8, "A321neo": 7, "B737-800": 29, "A330-200": 4, "A330-300": 4, "B777-300ER": 6, "B787-9": 8},
    "KQA": {"B737-800": 8, "B787-8": 9, "E190-E1": 13},
    "TAM": {"A319-100": 20, "A320-200": 60, "A320neo": 25, "A321-200": 30, "A321neo": 10, "B777-300ER": 10, "B787-9": 4},
    "GLO": {"B737-700": 15, "B737-800": 80, "B737-8": 50},
    "AZU": {"A320neo": 50, "A321neo": 25, "E195-E1": 30, "E195-E2": 30, "ATR72-600": 38, "A330-200": 7, "A330-900": 6},
    "AVA": {"A320-200": 70, "A320neo": 40, "A319-100": 10, "B787-8": 15},
    "FDX": {"B767-300F": 135, "B777F": 57, "B757-200F": 90, "MD-11F": 30, "A300-600F": 60},
    "UPS": {"B767-300F": 90, "B757-200F": 75, "B747-8F": 30, "B747-400F": 11, "MD-11F": 28, "A300-600F": 52},
    "CLX": {"B747-8F": 14, "B747-400F": 16},
    "GTI": {"B747-400F": 35, "B747-8F": 14, "B777F": 10, "B767-300F": 20},
}

# --------------------------------------------------------------------------- estimated networks
# base airport -> destinations served from it. Pairs are flown in both directions.
EUROPE_CORE = ("EGCC EGPH EIDW LFMN EBBR EDDM EDDB EDDH EDDL LSZH LSGG LOWW LIRF LIMC LEMD LEBL LEMG LPPT "
               "EKCH ESSA ENGM EFHK EPWA LKPR LHBP LGAV LROP LTFM")
NETWORKS = {
    "HVN": {
        "VVTS": "VVNB VVDN VVCR VVPQ VVCI VVPB VVVH VVDL VVBM WSSS VTBS WMKK RKSI RJAA RJBB RCTP VHHH ZGGG ZSPD "
                "YSSY YMML EDDF LFPG EGLL WIII RPLL VDPP",
        "VVNB": "VVDN VVCR VVPQ VVPB VVCT VVDL VVBM WSSS VTBS WMKK RKSI RKPK RJAA RJTT RJBB RJFF RJGG RCTP VHHH "
                "ZGGG ZSPD ZBAA EDDF LFPG EGLL YSSY YMML VLVT VDPP VIDP VYYY",
    },
    "VJC": {
        "VVTS": "VVNB VVDN VVCR VVPQ VVCI VVPB VVVH VVDL WSSS VTBS WMKK RKSI RJAA RJBB RCTP VHHH WADD VIDP VABB YSSY YMML",
        "VVNB": "VVDN VVCR VVPQ VVCT VVDL RKSI RKPK RJAA RJBB RCTP VTBS WSSS VIDP VABB",
    },
    "SIA": {
        "WSSS": "VVTS VVNB VVDN VTBS WMKK WMKP WIII WADD WARR RPLL RPVM VHHH RCTP RKSI RJTT RJAA RJBB RJFF ZSPD ZBAA "
                "ZGGG VIDP VABB VOBL VOMM VCBI VRMM VGHS VNKT VYYY VDPP OMDB LTFM YSSY YMML YBBN YPPH NZAA EGLL EDDF "
                "EDDM LFPG EHAM LSZH LIRF LEBL EKCH KJFK KEWR KLAX KSFO KSEA FAOR FACT",
        "EDDF": "KJFK", "RJAA": "KLAX",
    },
    "TGW": {"WSSS": "VVTS VVNB VVDN VTBS VTSP VTCC WMKK WMKP WIII WADD RPLL RPVM VHHH RCTP RKSI RJAA RJBB YSSY YMML "
                    "YPPH ZGGG LGAV EDDB OEJN WBGG VOMM"},
    "THA": {"VTBS": "VVTS VVNB WSSS WMKK WIII WADD RPLL VHHH RCTP RKSI RJAA RJTT RJBB RJFF RJGG RJCC ZBAA ZSPD ZGGG "
                    "ZPPP VIDP VABB VOBL VOMM VECC VCBI VNKT VGHS VYYY VLVT VDPP VTSP VTCC EGLL EDDF EDDM LFPG LSZH "
                    "EKCH ESSA ENGM EBBR LIMC LTFM YSSY YMML YPPH OEJN"},
    "AXM": {"WMKK": "VVTS VVNB VVDN WSSS VTBD VTSP WIII WADD WARR RPLL VHHH VMMC ZGGG ZGSZ ZPPP WMKP WBKK WBGG VOBL "
                    "VOMM VECC VDPP VYYY VCBI"},
    "MAS": {"WMKK": "VVTS VVNB WSSS VTBS VTSP WIII WADD RPLL VHHH RCTP RKSI RJAA RJBB ZBAD ZSPD ZGGG VIDP VABB VOBL "
                    "VOMM VGHS VNKT VCBI EGLL LFPG YSSY YMML YPPH YPAD NZAA OEJN OTHH WMKP WBKK WBGG VDPP VYYY"},
    "GIA": {"WIII": "WSSS WMKK VTBS VHHH RJTT RKSI ZSPD ZGGG YSSY YMML EHAM OEJN WADD WARR",
            "WADD": "WSSS YSSY YMML RJAA"},
    "CEB": {"RPLL": "VVTS VVNB VVDN WSSS VTBS WMKK WIII WADD VHHH RCTP RKSI RJAA RJBB RJFF ZGGG OMDB YSSY YMML RPVM"},
    "PAL": {"RPLL": "VVTS VVNB WSSS VTBS WMKK WIII WADD VHHH RCTP RKSI RKPK RJTT RJAA RJBB RJFF ZBAA ZSPD ZGGG YSSY "
                    "YMML YBBN KLAX KSFO KJFK CYVR CYYZ PHNL OMDB OTHH OERK RPVM"},
    "ANA": {
        "RJTT": "RJOO RJBB RJCC RJFF ROAH RJGG WSSS VTBS VVTS VVNB WMKK WIII RPLL VHHH RCTP RKSS ZBAA ZSPD ZGGG VIDP "
                "VABB YSSY EGLL EDDF EDDM LFPG LOWW LIMC ESSA LTFM KJFK KIAD KORD KLAX KSFO KSEA KIAH CYVR PHNL",
        "RJAA": "WSSS VTBS VVTS WMKK RPLL VHHH ZSPD ZGGG VABB EBBR KLAX KSFO KORD MMMX PHNL YPPH",
    },
    "JAL": {
        "RJTT": "RJOO RJBB RJCC RJFF ROAH WSSS VTBS VVTS VIDP WIII RPLL VHHH RCTP RKSS ZBAA ZSPD ZGGG YSSY EGLL LFPG "
                "EFHK KJFK KORD KDFW KLAX KSFO PHNL OTHH",
        "RJAA": "VVNB VVTS WSSS VTBS WMKK WIII RPLL VHHH RCTP EDDF KBOS KSEA KLAX CYVR YMML VOBL PHNL",
    },
    "KAL": {"RKSI": "VVTS VVNB VVDN VVCR VVPQ WSSS VTBS VTSP VTCC WMKK WIII WADD RPLL RPVM VHHH RCTP RJTT RJAA RJBB "
                    "RJFF RJCC RJGG ROAH ZBAA ZSPD ZGGG ZGSZ VIDP VABB VNKT OMDB LTFM EGLL EDDF LFPG EHAM LSZH LOWW "
                    "LIRF LIMC LEMD LEBL LKPR LHBP KJFK KATL KIAD KBOS KORD KDFW KLAX KSFO KSEA KLAS PHNL CYVR CYYZ "
                    "YSSY YBBN NZAA PANC"},
    "CPA": {"VHHH": "VVTS VVNB WSSS VTBS VTSP WMKK WMKP WIII WADD WARR RPLL RPVM RCTP RCKH RKSI RJTT RJAA RJBB RJFF "
                    "RJCC RJGG ROAH ZBAA ZSPD ZSHC ZSAM VIDP VABB VOBL VOMM VOHS VCBI VNKT VGHS VDPP OMDB OERK LLBG "
                    "EGLL EGCC EDDF EDDM LFPG EHAM LSZH LIRF LIMC LEMD LEBL EBBR KJFK KBOS KORD KDFW KLAX KSFO CYVR "
                    "CYYZ YSSY YMML YBBN YPPH NZAA FAOR PANC"},
    "CCA": {"ZBAA": "VVTS VVNB WSSS VTBS WMKK WIII RPLL VHHH RCTP RKSI RJTT RJAA RJBB ZSPD ZSSS ZGGG ZGSZ ZUUU ZPPP "
                    "ZSHC ZLXY VIDP VABB OMDB OERK LTFM EGLL EGKK EDDF EDDM LFPG EHAM LSZH LOWW LIRF LIMC LEMD LEBL "
                    "ESSA EKCH EPWA LHBP LGAV KJFK KIAD KLAX KSFO CYVR CYUL YSSY YMML NZAA FAOR VYYY"},
    "CSN": {
        "ZGGG": "VVTS VVNB VVDN WSSS VTBS VTSP WMKK WMKP WIII WADD RPLL RCTP RKSI RJTT RJAA RJBB ZBAD ZSPD ZSSS "
                "ZPPP ZSHC ZLXY ZHHH VIDP VGHS VNKT VCBI VRMM OMDB OERK OTHH LTFM EGLL EDDF LFPG EHAM LIRF KJFK KLAX "
                "KSFO CYVR CYYZ YSSY YMML YBBN YPPH YPAD NZAA NZCH HKJK VDPP VLVT VYYY",
        "ZGSZ": "VVTS VVNB WSSS VTBS WMKK ZBAD",
    },
    "EVA": {"RCTP": "VVTS VVNB VVDN WSSS VTBS VTCC WMKK WIII WADD RPLL RPVM VHHH VMMC RKSI RJAA RJBB RJFF RJCC ROAH "
                    "ZSPD ZBAA ZGGG LFPG EDDM LIMC KJFK KORD KIAH KDFW KLAX KSFO KSEA CYVR CYYZ YBBN VDPP"},
    "AIC": {
        "VIDP": "VABB VOBL VOMM VECC VOHS VCBI VNKT VGHS VRMM WSSS VTBS VVTS WMKK VHHH RKSI RJTT ZSPD OMDB OMAA OTHH "
                "OEJN OERK OBBI OKKK OOMS LLBG EGLL EDDF LFPG EHAM LSZH LOWW LIMC EKCH KJFK KEWR KIAD KORD KSFO CYYZ "
                "CYVR YSSY YMML HKJK",
        "VABB": "VOBL VOMM VECC VOHS WSSS VTBS VHHH OMDB OMAA OTHH OEJN EGLL EDDF KJFK KEWR KSFO",
    },
    "IGO": {
        "VIDP": "VABB VOBL VOMM VECC VOHS VCBI VNKT VGHS VRMM WSSS VTBS VTSP WMKK VHHH OMDB OMAA OTHH OEJN OERK OBBI "
                "OKKK OOMS LTFM",
        "VABB": "VOBL VOMM VECC VOHS WSSS VTBS OMDB OMAA OTHH OEJN HKJK LTFM VCBI WIII",
        "VECC": "VVTS VVNB VOBL WSSS VTBS",
    },
    "UAE": {
        "OMDB": "VVNB WSSS VTBS VTSP WMKK WIII WADD RPLL VHHH RCTP RKSI RJTT RJAA RJBB ZBAA ZSPD ZGGG ZGSZ VIDP VABB "
                "VOBL VOMM VECC VOHS VCBI VRMM VGHS OEJN OERK OBBI OKKK OOMS OJAI OLBA LLBG OIIE LTFM EGLL EGKK EGSS "
                "EGCC EGPH EIDW EDDF EDDM EDDH EDDL LFPG LFMN EHAM EBBR LSZH LSGG LOWW LIRF LIMC LEMD LEBL LPPT EKCH "
                "ESSA ENGM EPWA LKPR LHBP LGAV KJFK KEWR KBOS KIAD KMIA KMCO KORD KDFW KIAH KLAX KSFO KSEA CYYZ CYUL "
                "SBGR SBGL YSSY YMML YBBN YPPH YPAD NZAA FAOR FACT FALE HAAB HKJK HECA DNMM DGAA HTDA FLKK FVRG FNLU "
                "FIMP GMMN",
        "VTBS": "VHHH", "YSSY": "NZCH", "LIMC": "KJFK",
    },
    "QTR": {"OTHH": "VVTS VVNB VVDN WSSS VTBS VTSP WMKK WIII WADD RPLL VHHH RKSI RJTT RJAA RJBB ZBAD ZSPD ZGGG ZSHC "
                    "VIDP VABB VOBL VOMM VECC VOHS VCBI VNKT VGHS VRMM OMDB OMAA OEJN OERK OBBI OKKK OOMS OJAI OLBA "
                    "OIIE LTFM EGLL EGKK EGCC EGPH EIDW EDDF EDDM EDDB EDDH EDDL LFPG LFMN EHAM EBBR LSZH LSGG LOWW "
                    "LIRF LIMC LEMD LEBL LEMG LPPT EKCH ESSA ENGM EFHK EPWA LKPR LHBP LGAV LROP KJFK KBOS KIAD KATL "
                    "KMIA KORD KDFW KIAH KDEN KLAX KSFO KSEA CYUL CYYZ SBGR YSSY YMML YBBN YPPH YPAD NZAA FAOR FACT "
                    "FALE HAAB HKJK HECA DNMM HTDA GMMN FLKK FVRG FNLU"},
    "ETD": {"OMAA": "VVNB WSSS VTBS VTSP WMKK WIII WADD RPLL VHHH RKSI RJAA RJBB ZBAD ZSPD VIDP VABB VOBL VOMM VECC "
                    "VOHS VCBI VRMM OEJN OERK OBBI OKKK OOMS OJAI OLBA LLBG LTFM EGLL EGCC EIDW EDDF EDDM EDDL LFPG "
                    "EHAM EBBR LSZH LSGG LOWW LIRF LIMC LEMD LEBL LPPT EKCH EPWA LKPR LGAV KJFK KBOS KIAD KORD KATL "
                    "CYYZ YSSY YMML HECA HKJK FAOR"},
    "SVA": {
        "OEJN": "OERK OMDB OMAA OTHH OBBI OKKK OOMS OJAI OLBA HECA LTFM VIDP VABB VOBL VOMM VOHS VCBI VGHS WSSS VTBS "
                "WMKK WIII RPLL ZGGG ZBAD EGLL EGCC EDDF EDDM LFPG LSGG LIRF LIMC LEMD LEBL EHAM KJFK KIAD KLAX CYYZ "
                "FAOR HAAB HKJK GMMN DNMM",
        "OERK": "OMDB OTHH HECA VIDP VABB EGLL LFPG KJFK RPLL WIII",
    },
    "THY": {"LTFM": "VVTS VVNB WSSS VTBS VTSP WMKK WIII WADD RPLL VHHH RCTP RKSI RJTT RJAA RJBB ZBAA ZSPD ZGGG VIDP "
                    "VABB VCBI VNKT VGHS VRMM OMDB OMAA OTHH OEJN OERK OBBI OKKK OOMS OJAI OLBA LLBG OIIE EGLL EGKK "
                    "EGCC EGPH EIDW EDDF EDDM EDDB EDDH EDDL LFPG LFMN EHAM EBBR LSZH LSGG LOWW LIRF LIMC LEMD LEBL "
                    "LEMG LPPT EKCH ESSA ENGM EFHK EPWA LKPR LHBP LGAV LROP ELLX KJFK KEWR KBOS KIAD KATL KMIA KORD "
                    "KDFW KIAH KDEN KLAX KSFO KSEA KDTW CYUL CYYZ CYVR MMMX MMUN SBGR SAEZ SKBO MPTO SVMI SCEL YSSY "
                    "YMML FAOR FACT FALE HAAB HKJK HECA DNMM DGAA HTDA GMMN FLKK FNLU FMMI FIMP"},
    "DLH": {
        "EDDF": "EGLL LFPG EHAM LEPA OMDB OERK OBBI OKKK OJAI OLBA LLBG OIIE HECA VIDP VABB VOBL VOMM VOHS WSSS VTBS "
                "VHHH RKSI RJTT RJBB ZBAA ZSPD KJFK KEWR KBOS KIAD KATL KMIA KMCO KORD KDFW KIAH KDEN KLAX KSFO KSEA "
                "KDTW CYUL CYYZ CYVR MMMX SBGR SAEZ SKBO FAOR FACT HAAB HKJK DNMM FNLU ELLX " + EUROPE_CORE,
        "EDDM": "EDDF EDDB EDDH EDDL EGLL LFPG EHAM LIRF LEMD LEBL EKCH ESSA LTFM OMDB VIDP VABB VOBL WSSS VTBS VHHH "
                "RKSI RJTT RJBB ZBAA ZSPD KJFK KEWR KBOS KIAD KORD KLAX KSFO KDEN KSEA KCLT KIAH CYYZ CYVR CYUL MMMX "
                "SBGR FAOR FACT",
    },
    "BAW": {
        "EGLL": "LFPG EHAM EDDF LEPA ELLX OMDB OMAA OTHH OEJN OERK OBBI OKKK OJAI LLBG HECA VIDP VABB VOBL VOMM VOHS "
                "VRMM WSSS VTBS WMKK VHHH RJTT ZBAD ZSPD KJFK KEWR KBOS KIAD KATL KMIA KORD KDFW KIAH KDEN KLAX KSFO "
                "KSEA KLAS KPHX KPHL KBNA KAUS KMSY KBWI CYUL CYYZ CYVR MMMX MMUN SBGR SBGL SAEZ SCEL FAOR FACT HKJK "
                "DNMM DGAA " + EUROPE_CORE,
        "WSSS": "YSSY",
    },
    "AFR": {"LFPG": "EGLL EHAM EDDF OMDB OERK OLBA LLBG HECA VIDP VABB VOBL WSSS VTBS VHHH RKSI RJTT RJBB ZBAA ZSPD "
                    "KJFK KEWR KBOS KIAD KATL KMIA KMCO KORD KDFW KIAH KDEN KLAX KSFO KSEA KDTW KMSP KPHX KRDU CYUL "
                    "CYYZ CYVR MMMX MMUN SBGR SBGL SBFZ SBSV SAEZ SCEL SKBO SEQM SPJC MPTO FAOR FACT HKJK DNMM DGAA "
                    "GMMN FNLU FMMI FIMP HTDA " + EUROPE_CORE},
    "KLM": {"EHAM": "EGLL LFPG EDDF OMDB OERK LLBG HECA VIDP VABB VOBL WSSS VTBS WMKK WIII VHHH RCTP RKSI RJAA RJBB "
                    "ZBAA ZSPD KJFK KBOS KIAD KATL KMIA KORD KDFW KIAH KLAX KSFO KSEA KLAS KMSP KAUS CYUL CYYZ CYVR "
                    "MMMX MMUN SBGR SBGL SBFZ SAEZ SCEL SKBO SEQM SPJC MPTO FAOR FACT HKJK DNMM DGAA HTDA " + EUROPE_CORE},
    "SWR": {
        "LSZH": "EGLL EGCC EIDW LFPG LFMN EHAM EBBR EDDF EDDM EDDB EDDH EDDL LOWW LIRF LIMC LEMD LEBL LEMG LEPA LPPT "
                "EKCH ESSA ENGM EFHK EPWA LKPR LHBP LGAV LROP LTFM OMDB LLBG HECA VIDP VABB WSSS VTBS VHHH RKSI RJAA "
                "ZSPD KJFK KEWR KBOS KIAD KMIA KORD KLAX KSFO CYUL CYYZ SBGR SAEZ FAOR HKJK HTDA",
        "LSGG": "EGLL KJFK",
    },
    "RYR": {
        "EIDW": "EGSS EGKK EGCC EGPH EDDB LEMD LEBL LEMG LEPA LIRF LIME LPPT EBCI EKCH EPMO LKPR LHBP LGAV LROP LOWW",
        "EGSS": "EDDB LEMD LEBL LEMG LEPA LIRF LIME LPPT EBCI EKCH EPMO LKPR LHBP LGAV LROP LOWW",
    },
    "EZY": {
        "EGKK": "EGPH EHAM LFPG LFMN EDDB EDDM LSZH LSGG LIRF LIMC LEMD LEBL LEMG LEPA LPPT EKCH LGAV LKPR LHBP",
        "EGGW": "EGPH EHAM LFPG LFMN EDDB LSGG LIMC LEBL LEMG LEPA LPPT LGAV",
    },
    "WZZ": {
        "LHBP": "EGGW EGKK EDDB LIRF LIMC LEMD LEBL LEMG LEPA LPPT EKCH ESSA LGAV LROP EBCI LLBG OMAA",
        "LROP": "EGGW LIRF LIMC LEMD LEBL EDDB EBCI",
        "EPWA": "EGGW LIRF LEBL LEMD EKCH ENGM LGAV LPPT",
    },
    "DAL": {
        "KATL": "KJFK KLGA KEWR KBOS KIAD KDCA KBWI KPHL KMIA KMCO KFLL KTPA KORD KMDW KDFW KIAH KDEN KLAX KSFO KSEA "
                "KLAS KPHX KMSP KDTW KCLT KBNA KMEM KRDU KSAV KCHS KBHM KJAX KMSY KAUS KSLC KSDF PHNL CYYZ CYUL MMMX "
                "MMUN EGLL LFPG EHAM EDDF EDDM LIRF LIMC LEMD LEBL LSZH EIDW EBBR LGAV LPPT RKSI RJTT LLBG SBGR SBGL "
                "SAEZ SCEL SKBO SPJC SEQM MPTO FAOR DNMM DGAA",
        "KJFK": "KBOS KDCA KMIA KMCO KFLL KTPA KORD KDFW KIAH KDEN KLAX KSFO KSEA KLAS KPHX KMSP KDTW KCLT KBNA KRDU "
                "KMSY KAUS KSLC CYYZ MMMX MMUN EGLL EGPH EIDW LFPG LFMN EHAM EBBR EDDF EDDM EDDB LSZH LIRF LIMC LEMD "
                "LEBL LPPT EKCH ESSA LKPR LGAV LLBG SBGR SAEZ SKBO DNMM DGAA",
    },
    "UAL": {
        "KEWR": "EGLL EDDF EDDM LFPG EHAM EBBR LSZH LSGG LIRF LIMC LEMD LEBL LPPT EIDW EGPH EKCH ESSA LGAV EDDB RJTT "
                "VIDP VABB OMDB LLBG FAOR FACT SBGR KATL KORD KIAD KDEN KIAH KSFO KLAX KBOS KMIA KMCO KFLL KTPA KSEA "
                "KLAS KPHX KCLT KBNA KRDU KMSY KAUS CYYZ MMMX MMUN SKBO SPJC",
        "KORD": "KATL EGLL EDDF EDDM LFPG EHAM EBBR LSZH LIRF LEBL EIDW RJTT SBGR KLGA KBOS KDCA KDEN KIAH KSFO KLAX "
                "KSEA KLAS KPHX KMSP KDTW KMCO KMIA CYYZ MMMX MMUN PHNL",
        "KIAD": "KATL EGLL EDDF EDDM LFPG EHAM EBBR LSZH LSGG LIRF LEMD LEBL LPPT EIDW RJTT SBGR OMDB DGAA DNMM KDEN "
                "KSFO KLAX KBOS KMCO",
        "KSFO": "KATL EGLL EDDF EDDM LFPG EHAM LSZH LIRF LEBL RJTT RJAA RJBB RKSI RCTP VHHH ZBAA ZSPD WSSS RPLL VOBL "
                "YSSY YMML YBBN NZAA NZCH KBOS",
        "KLAX": "KATL EGLL RJTT RJAA VHHH ZSPD YSSY YMML NZAA",
        "KIAH": "KATL EGLL EDDF EHAM RJAA YSSY SBGR SBGL SAEZ SCEL SKBO SPJC SEQM MMMX MMUN",
        "KDEN": "KATL EGLL EDDF EDDM LFPG LIRF RJAA",
        "VHHH": "VVTS VTBS", "RJAA": "RPVM",
    },
    "AAL": {
        "KJFK": "KBOS KDCA KMIA KMCO KORD KDFW KCLT KPHX KLAX KSFO KLAS KAUS KRDU KBNA EGLL LFPG LEMD LEBL LIRF LIMC "
                "EIDW LGAV RJTT SBGR SBGL SAEZ MMMX MMUN",
        "KDFW": "KATL EGLL EDDF LFPG LEMD LIRF EIDW RJTT RJAA RKSI ZSPD YBBN NZAA SBGR SAEZ SCEL SKBO SPJC MMMX MMUN",
        "KMIA": "KATL EGLL LFPG LEMD LEBL LIRF SBGR SBGL SBBR SAEZ SCEL SKBO SPJC SEQM MPTO MMMX MMUN SUMU",
        "KCLT": "KATL EGLL EDDF EDDM LFPG LEMD LIRF EIDW",
        "KPHL": "KATL EGLL", "KORD": "KATL EGLL", "KLAX": "KATL EGLL RJTT YSSY", "KPHX": "KATL EGLL",
    },
    "SWA": {
        "KATL": "KBWI KMDW KDAL KHOU KDEN KLAS KPHX KMCO KFLL KTPA KBNA KMSY KAUS KLAX KRDU KJAX KDCA KLGA KPHL",
        "KBWI": "KMCO KFLL KTPA KBOS KMDW KDEN KLAS KBNA KHOU KDAL KMSY KRDU KCHS KJAX",
        "KMDW": "KDCA KLGA KBOS KMCO KDEN KLAS KPHX KHOU KDAL KBNA KMSY KAUS KLAX KSEA",
    },
    "JBU": {
        "KJFK": "KBOS KFLL KMCO KTPA KMIA KLAX KSFO KSEA KLAS KPHX KDEN KAUS KMSY KBNA KRDU KCHS KSAV KJAX KATL KSLC "
                "MMUN EGLL EGKK LFPG EHAM EIDW EGPH LEMD SKBO SPJC",
        "KBOS": "KDCA KFLL KMCO KTPA KMIA KLAX KSFO KSEA KLAS KDEN KATL KRDU KBNA KAUS EGLL EGKK LFPG EHAM EIDW LEMD",
    },
    "ACA": {
        "CYYZ": "CYUL CYVR KLGA KEWR KBOS KIAD KDCA KATL KMIA KMCO KFLL KTPA KORD KDFW KIAH KDEN KLAX KSFO KSEA KLAS "
                "KPHX KMSP KBNA KCLT KPHL KRDU KAUS MMMX MMUN EGLL EGCC EGPH EIDW LFPG EHAM EBBR EDDF EDDM LSZH LSGG "
                "LOWW LIRF LIMC LEMD LEBL LPPT EKCH LGAV LLBG OMDB VIDP VABB RJTT RJAA RKSI VHHH ZSPD SBGR SAEZ SCEL "
                "SKBO SPJC GMMN",
        "CYVR": "CYUL EGLL EDDF RJAA RJBB RKSI VHHH ZSPD ZBAA WSSS VTBS YSSY YBBN NZAA VIDP KLAX KSFO KSEA PHNL RPLL MMMX",
        "CYUL": "EGLL LFPG EDDF EBBR LSGG LIRF LEMD LEBL LPPT LGAV GMMN RJAA RKSI SBGR KLGA KATL VIDP",
    },
    "SKW": {
        "KATL": "KBHM KCHS KSAV KJAX KRDU KBNA KMEM KSDF KMSY",
        "KORD": "KMSP KDTW KBNA KMEM KSDF KCLT", "KDEN": "KSLC KPHX KLAS KAUS",
        "KSLC": "KLAS KPHX KSEA KLAX KSFO", "KMSP": "KDTW KDEN", "KDTW": "KBNA KRDU KDCA",
    },
    "QFA": {
        "YSSY": "YMML YBBN YPPH YPAD YBCS YSCB YBCG NZAA NZWN NZCH NZQN NFFN WSSS VTBS WIII WADD RPLL VHHH RJTT RKSI "
                "VOBL KLAX KSFO KDFW PHNL CYVR SCEL FAOR",
        "YMML": "YBBN YPPH YPAD YSCB NZAA NZWN NZCH NZQN WSSS VHHH RJAA KLAX KDFW VIDP WADD WIII",
        "YPPH": "YBBN YPAD WSSS EGLL LFPG LIRF FAOR NZAA",
        "YBBN": "YPAD YBCS YSCB NZAA WSSS VHHH RJTT KLAX",
        "WSSS": "EGLL", "NZAA": "KJFK",
    },
    "JST": {
        "YSSY": "YMML YBBN YPPH YPAD YBCS YBCG NZAA NZQN WADD PHNL RKSI VTSP",
        "YMML": "YBBN YPPH YPAD YBCS YBCG NZAA NZCH NZQN WADD WSSS VTBS VTSP RJAA",
        "YBBN": "RJAA RJBB RKSI WADD NZAA",
    },
    "ANZ": {
        "NZAA": "NZWN NZCH NZQN YSSY YMML YBBN YPPH YPAD YBCS YBCG NFFN WSSS WADD VHHH RCTP RJAA RKSI ZSPD KLAX KSFO "
                "KIAH KORD KJFK CYVR PHNL",
        "NZWN": "NZCH NZQN YSSY YMML YBBN", "NZCH": "NZQN YSSY YMML YBBN",
    },
    "ETH": {"HAAB": "FAOR FACT HKJK HTDA HECA DNMM DGAA FNLU FLKK FVRG FMMI FYWH FBSK FQMA GMMN OMDB OERK OEJN OBBI "
                    "OKKK OLBA LLBG LTFM VIDP VABB VOBL WSSS VTBS WMKK WIII RPLL VHHH RKSI RJAA ZBAA ZSPD ZGGG EGLL "
                    "EGCC LFPG EDDF EBBR LSZH LSGG LOWW LIRF LIMC LEMD LEBL EKCH ESSA ENGM LGAV KEWR KIAD KATL KORD "
                    "CYYZ SBGR"},
    "SAA": {"FAOR": "FACT FALE FAPE FLKK FVRG FYWH FQMA FNLU HKJK HTDA DNMM DGAA FIMP SBGR YPPH", "FACT": "FALE"},
    "MSR": {"HECA": "OMDB OMAA OTHH OEJN OERK OBBI OKKK OOMS OJAI OLBA LTFM VIDP VABB VTBS RJAA ZBAA ZGGG EGLL EGCC "
                    "EIDW LFPG EHAM EBBR EDDF EDDM EDDB EDDL LSZH LSGG LOWW LIRF LIMC LEMD LEBL EKCH LGAV LHBP KJFK "
                    "KEWR KIAD CYYZ FAOR HAAB HKJK DNMM DGAA GMMN HTDA"},
    "KQA": {"HKJK": "FAOR FACT HAAB HTDA HECA DNMM DGAA FNLU FLKK FVRG FMMI FQMA FIMP OMDB VABB VTBS ZGGG EGLL LFPG "
                    "EHAM KJFK"},
    "TAM": {
        "SBGR": "SBGL SBRJ SBBR SBCF SBPA SBSV SBRF SBCT SBFZ SAEZ SABE SCEL SPJC SKBO SUMU MMMX KJFK KMIA KMCO KBOS "
                "KLAX EGLL LFPG EDDF LEMD LEBL LIRF LIMC LPPT FAOR",
        "SBSP": "SBRJ SBBR SBCF SBPA SBSV SBRF SBCT SBFZ SBGL",
    },
    "GLO": {
        "SBGR": "SBGL SBRJ SBBR SBCF SBPA SBSV SBRF SBCT SBFZ SAEZ SABE SCEL SUMU KMIA KMCO MMUN SKBO",
        "SBSP": "SBRJ SBBR SBCF SBPA SBSV SBCT SBRF", "SBGL": "SBBR SBSV SBRF SBPA SBFZ SAEZ",
    },
    "AZU": {
        "SBKP": "SBRJ SBGL SBBR SBCF SBPA SBSV SBRF SBCT SBFZ KFLL KMCO LPPT LFPO",
        "SBGR": "SBCF SBPA SBRF SBSV SBCT SBRJ SBBR", "SBCF": "SBRJ SBSP SBBR SBSV SBRF",
    },
    "AVA": {"SKBO": "SBGR SBGL SAEZ SCEL SPJC SEQM MPTO SVMI MMMX MMUN KJFK KMIA KMCO KFLL KIAD KLAX EGLL LEMD LEBL CYYZ"},
    "FDX": {
        "KMEM": "KATL KJFK KEWR KBOS KIAD KMIA KMCO KORD KDFW KIAH KDEN KLAX KSFO KSEA KPHX KMSP KDTW KCLT KBNA KRDU "
                "KMSY KAUS KSLC PANC CYYZ MMMX EGSS LFPG EDDK OMDB",
        "PANC": "RJAA RJBB RKSI ZSPD ZGGG VHHH RCTP WSSS",
        "ZGGG": "VVTS VVNB WSSS VTBS WMKK WIII RPLL RCTP RKSI RJAA RJBB YSSY OMDB",
        "LFPG": "EGSS EDDK EDDF LEMD LIMC OMDB", "OMDB": "VABB VIDP WSSS EDDK",
    },
    "UPS": {
        "KSDF": "KATL KJFK KEWR KBOS KPHL KMIA KMCO KORD KDFW KIAH KDEN KLAX KSEA KPHX KMSP KDTW KCLT KBNA KRDU KMSY "
                "KAUS KSLC PANC CYYZ EDDK OMDB",
        "PANC": "RJAA RJBB RKSI ZSPD ZGSZ VHHH RCTP",
        "ZGSZ": "WSSS VTBS WMKK RCTP RKSI RJAA RJBB OMDB VIDP VABB YSSY",
        "EDDK": "KPHL KEWR OMDB VHHH ZGSZ EGNX LFPG LEMD EPWA LTFM VIDP",
    },
    "CLX": {"ELLX": "VVNB VVTS WSSS VTBS WMKK VHHH RCTP RKSI ZSPD ZHCC OMDB OBBI OKKK KJFK KATL KORD KIAH KLAX KMIA "
                    "KSEA PANC MMMX SBKP SKBO SEQM FAOR HKJK VABB EGSS"},
    "GTI": {
        "PANC": "KJFK KATL KORD KLAX KMIA RJAA RKSI ZSPD VHHH ZHCC",
        "KMIA": "SBKP SBGR SKBO SCEL SAEZ SEQM SPJC",
        "VHHH": "OMDB EHAM", "EDDF": "KJFK KATL KORD OMDB VHHH",
    },
}

# Relative frequency hints for the busiest trunk pairs (unordered). Everything else uses the distance heuristic.
TRUNK_WEIGHTS = {
    ("VVNB", "VVTS"): 10, ("VVDN", "VVTS"): 6, ("VVDN", "VVNB"): 6, ("VVPQ", "VVTS"): 4, ("VVCR", "VVTS"): 3,
    ("RJCC", "RJTT"): 10, ("RJFF", "RJTT"): 10, ("RJOO", "RJTT"): 8, ("ROAH", "RJTT"): 7,
    ("YMML", "YSSY"): 10, ("YBBN", "YSSY"): 8, ("SBRJ", "SBSP"): 10, ("KJFK", "KLAX"): 5, ("KATL", "KMCO"): 5,
    ("KATL", "KLGA"): 5, ("EGLL", "KJFK"): 5, ("VABB", "VIDP"): 10, ("VIDP", "VOBL"): 8, ("FACT", "FAOR"): 10,
    ("FALE", "FAOR"): 6, ("SBGR", "SBRF"): 4, ("SBGR", "SBPA"): 4, ("WMKK", "WSSS"): 8, ("WIII", "WSSS"): 7,
    ("VTBS", "WSSS"): 6, ("VHHH", "RCTP"): 8, ("VHHH", "WSSS"): 5, ("VHHH", "VTBS"): 5, ("OMDB", "OERK"): 5,
    ("OMDB", "VABB"): 5, ("OMDB", "EGLL"): 5, ("EDDF", "EDDB"): 5, ("EDDF", "EDDM"): 4, ("EGLL", "EIDW"): 4,
}

A380_CAPABLE = sorted(set(
    "WSSS VHHH RJAA RKSI OMDB OMAA OTHH EGLL EGCC EDDF EDDM EDDL LFPG LFMN EHAM LSZH LOWW LEMD LEBL LIRF LIMC "
    "EKCH KJFK KLAX KSFO KIAD KMIA KDFW KIAH KBOS KATL KORD CYYZ MMMX YSSY YMML YBBN YPPH NZAA NZCH FAOR SBGR "
    "VIDP VABB VOBL VTBS WMKK WADD ZBAA ZSPD ZGGG RCTP RJBB OEJN OERK OKKK OBBI OJAI GMMN FIMP PHNL HECA".split()))

# --------------------------------------------------------------------------- playable hubs
HUBS = [
    ("VVTS", "Ho Chi Minh City", "Tan Son Nhat", "Ho Chi Minh", "Ho Chi Minh FIR (VVHM)", 150),
    ("VVNB", "Hanoi", "Noi Bai", "Hanoi", "Hanoi FIR (VVHN)", 150),
    ("WSSS", "Singapore", "Changi", "Singapore", "Singapore FIR (WSJC)", 150),
    ("VTBS", "Bangkok", "Suvarnabhumi", "Bangkok", "Bangkok FIR (VTBB)", 150),
    ("VHHH", "Hong Kong", "Hong Kong", "Hong Kong", "Hong Kong FIR (VHHK)", 130),
    ("RJTT", "Tokyo", "Tokyo", "Tokyo", "Fukuoka FIR (RJJJ) - Tokyo area", 150),
    ("VIDP", "Delhi", "Delhi", "Delhi", "Delhi FIR (VIDF)", 150),
    ("OMDB", "Dubai", "Dubai", "Emirates", "Emirates FIR (OMAE)", 130),
    ("EGLL", "London", "Heathrow", "London", "London FIR (EGTT)", 130),
    ("EDDF", "Frankfurt", "Frankfurt", "Langen", "Langen FIR (EDGG)", 130),
    ("KJFK", "New York", "Kennedy", "New York", "New York Center area (ZNY)", 150),
    ("KATL", "Atlanta", "Atlanta", "Atlanta", "Atlanta Center area (ZTL)", 150),
    ("YSSY", "Sydney", "Sydney", "Melbourne", "Melbourne FIR (YMMM) - Sydney area", 150),
    ("FAOR", "Johannesburg", "Johannesburg", "Johannesburg", "Johannesburg FIR (FAJA)", 150),
    ("SBGR", "Sao Paulo", "Guarulhos", "Sao Paulo", "Sao Paulo en-route area", 150),
]


def screen_networks(variants: dict, assignments: list[dict]) -> tuple[dict, list[dict]]:
    """Keep only pairs that at least one aircraft of the operator's fleet can plausibly fly."""
    import sys
    sys.path.insert(0, str(ROOT))
    from atc.aviation_data import AirportDatabase, great_circle_nm
    from atc.traffic import RANGE_MARGIN, runway_screen

    database = AirportDatabase()
    airports: dict[str, dict | None] = {}

    def airport(code: str):
        if code not in airports:
            airports[code] = database.lookup(code)
        return airports[code]

    fleets: dict[str, list[dict]] = {}
    for row in assignments:
        if row["eligible_for_generation"] and row.get("count"):
            fleets.setdefault(row["airline_icao"], []).append(variants[row["variant_id"]])
    networks: dict[str, dict[str, list[str]]] = {}
    excluded: list[dict] = []
    for airline, bases in NETWORKS.items():
        networks[airline] = {}
        for base, text in bases.items():
            kept = []
            origin = airport(base)
            assert origin is not None, base
            for code in sorted(set(text.split()) - {base}):
                destination = airport(code)
                assert destination is not None, code
                distance = great_circle_nm(origin["latitude"], origin["longitude"],
                                           destination["latitude"], destination["longitude"])
                in_range = [v for v in fleets.get(airline, []) if v["range_nm"] >= distance * RANGE_MARGIN]
                capable = [v for v in in_range if v["category"] != "very_large"
                           and runway_screen(v, origin, distance) and runway_screen(v, destination, distance)]
                if capable:
                    kept.append(code)
                else:
                    excluded.append({"operator": airline, "pair": [base, code], "distance_nm": round(distance),
                                     "reason": "runway" if in_range else "range"})
            networks[airline][base] = kept
    return networks, excluded


def main() -> None:
    # aircraft
    profile_path = DATA / "aircraft_profiles.json"
    profiles = json.loads(profile_path.read_text(encoding="utf-8"))
    keys = ["id", "manufacturer", "family", "model", "generation", "icao_type", "category", "wake", "cruise_speed_kt",
            "approach_speed_kt", "climb_ft_min", "descent_ft_min", "range_nm", "typical_altitude_ft",
            "minimum_runway_length_ft", "minimum_runway_width_ft", "wingspan_m", "length_m", "ground_class"]
    existing = {row["id"]: row for row in profiles["variants"]}
    for values in NEW_VARIANTS:
        row = dict(zip(keys, values))
        surfaces = ["ASP", "CON", "PEM"]
        ground = row.pop("ground_class")
        existing[row["id"]] = {**row, "allowed_surfaces": surfaces, "ground_class": ground, "data_status": "estimated"}
    for row in existing.values():
        ceiling = CEILINGS.get(row["icao_type"], row["typical_altitude_ft"] + 2000)
        row["service_ceiling_ft"] = max(ceiling, row["typical_altitude_ft"])
    profiles["dataset_metadata"]["schema_version"] = 3
    profiles["dataset_metadata"]["ceiling_note"] = ("service_ceiling_ft is an estimated operational altitude limit "
                                                    "used to cap assigned levels; not certification data.")
    lines = ",\n".join("    " + json.dumps(row, ensure_ascii=False, separators=(",", ":")) for row in existing.values())
    head = json.dumps({"dataset_metadata": profiles["dataset_metadata"]}, ensure_ascii=False, indent=2)[:-2]
    profile_path.write_text(f"{head},\n  \"variants\": [\n{lines}\n  ]\n}}\n", encoding="utf-8")

    # airlines
    airline_rows = []
    for icao, iata, name, rtf, country, region, model, hubs in AIRLINES:
        row = {"icao": icao, "iata": iata, "name": name, "radiotelephony": rtf, "country": country, "region": region,
               "business_model": model, "hubs": hubs, "operator_status": "active"}
        if icao in OPERATES_FOR:
            row["operates_for"] = OPERATES_FOR[icao]
        if icao in AIRLINE_NOTES:
            row["note"] = AIRLINE_NOTES[icao]
        airline_rows.append(row)
    (DATA / "airlines.json").write_text(
        "[\n" + ",\n".join("  " + json.dumps(row, ensure_ascii=False, separators=(",", ":")) for row in airline_rows)
        + "\n]\n", encoding="utf-8")

    # fleets: keep every non-estimated row, replace estimated rows
    fleet_path = DATA / "airline_fleets.json"
    fleets = json.loads(fleet_path.read_text(encoding="utf-8"))
    kept = [row for row in fleets["assignments"] if row.get("source_status") != EST]
    estimated = []
    for airline, mix in FLEETS.items():
        assert airline not in CITED_FLEET_OPERATORS, airline
        for variant, count in mix.items():
            assert variant in existing, (airline, variant)
            estimated.append({"airline_icao": airline, "variant_id": variant, "count": count, "status": "active",
                              "as_of": AS_OF, "source_status": EST, "eligible_for_generation": True})
    fleets["schema_version"] = 2
    fleets["policy"] = ("Two evidence tiers. Rows whose source_status starts with 'verified' carry a cited, dated "
                        "operator document. Rows with source_status 'estimated_public_knowledge' are unverified "
                        "approximations of each airline's mainline fleet mix (rounded counts, about 2025) authored "
                        "for gameplay variety; they are not sourced facts and must not be quoted as such. "
                        "Subsidiary and regional-partner aircraft are not merged into a parent airline.")
    fleets.pop("operators_not_yet_generation_eligible", None)
    fleets["assignments"] = kept + estimated
    body = ",\n".join("    " + json.dumps(row, ensure_ascii=False, separators=(",", ":")) for row in fleets["assignments"])
    header = json.dumps({k: v for k, v in fleets.items() if k != "assignments"}, ensure_ascii=False, indent=2)[:-2]
    fleet_path.write_text(f"{header},\n  \"assignments\": [\n{body}\n  ]\n}}\n", encoding="utf-8")

    # networks
    networks, excluded = screen_networks(existing, fleets["assignments"])
    payload = {
        "schema_version": 1,
        "data_status": EST,
        "note": ("Estimated airline route networks: for each operator, airports believed to be served non-stop from "
                 "each base, authored from general public knowledge (about 2025). Unverified; individual pairs may "
                 "be seasonal, suspended or wrong. Explicit records in airline_routes.json take precedence for the "
                 "pairs they cover. Frequencies are heuristic weights, not schedules."),
        "frequency_rule": "weight = trunk_weights override, else 4 (<500 NM), 3 (<1500 NM), 2 (<3000 NM), 1 (longer).",
        "trunk_weights": [{"pair": list(pair), "weight": weight} for pair, weight in sorted(TRUNK_WEIGHTS.items())],
        "a380_capable_airports": A380_CAPABLE,
        "a380_note": "Estimated list of airports with regular A380 handling; used to gate very large aircraft.",
        "excluded_pairs": excluded,
        "excluded_note": ("Pairs authored in the estimated network but left out because no aircraft in the operator's "
                          "modelled fleet passes the range (distance x 1.1) or runway screen. Typical causes: "
                          "ultra-long-range sub-variants and payload-limited freighter legs that are not modelled, "
                          "and short-runway airports needing special performance approval."),
        "networks": networks,
    }
    text = json.dumps(payload, ensure_ascii=False, indent=1)
    (DATA / "airline_networks.json").write_text(text + "\n", encoding="utf-8")

    hubs = {"note": ("Playable hubs. Station names are descriptive; FIR labels identify the real region the "
                     "simplified circular en-route area is centred in. Boundaries, fixes and taxi layouts are "
                     "synthetic. Runway geometry comes from the bundled OurAirports data."),
            "hubs": [{"icao": icao, "city": city, "tower_name": f"{tower} Tower", "approach_name": f"{unit} Approach",
                      "departure_name": f"{unit} Departure", "control_name": f"{unit} Control", "fir_label": fir,
                      "enroute_radius_nm": radius}
                     for icao, city, tower, unit, fir, radius in HUBS]}
    (DATA / "hubs.json").write_text(json.dumps(hubs, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"variants={len(existing)} airlines={len(airline_rows)} fleet_rows={len(fleets['assignments'])} "
          f"network_operators={len(networks)} hubs={len(HUBS)}")


if __name__ == "__main__":
    main()
