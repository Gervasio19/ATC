"""Runtime airport surface: the shipped layout files as a routable model in world coordinates.

Qt-free. `surface` loads a layout produced by atc.airportdata (the offline importer) into world NM
coordinates, keeping every status, provenance and approximation flag. `routing` finds safe taxi routes
on it; `safety` re-checks a finished route independently of the router. Rendering and gameplay use the
same AirportSurface object, so what is drawn is what aircraft taxi on.
"""
