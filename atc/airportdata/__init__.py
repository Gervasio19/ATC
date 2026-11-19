"""Airport surface layout data: OSM import, topology construction, validation and the layout file format.

Qt-free. `overpass` fetches raw data (developer tool only), `build` turns it into an operational
topology while recording every inferred element, `validate` classifies the result, and `schema`
defines, versions and loads the layout files shipped in data/airports/.
"""
