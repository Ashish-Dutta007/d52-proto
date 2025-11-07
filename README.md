
# D5-2 Prototype (Leaflet + Flask)

Minimal prototype to:
- View a small subset of climate indicator polygons (e.g., CWBPT Change).
- Draw an AOI and export area-weighted stats + clipped features with provenance.

## Quick Start

1. Put your 216-row shapefile (or GeoPackage/GeoJSON) in the project root as `climate_subset.shp`
   (or set `D52_DATA_PATH` to your file path). Ensure it has:
   `id_1km, Month, Period, Metric, Member, proj_value, obs_value, Change, geometry`.

2. Create a venv and install requirements:
```bash
python -m venv .venv
source .venv/bin/activate   # on Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

3. Run the app:
```bash
export D52_DATA_PATH=./climate_subset.shp
export D52_OUTPUT_DIR=./data/outputs
python app.py
# open http://localhost:8000
```

## Notes
- CRS: The app reprojects your data to EPSG:4326 for the API. Make sure your source dataset has a valid CRS set.
- Guardrails are minimal (AOI bbox check). Extend with proper area checks in projected CRS if needed.
- This prototype uses vector polygons for 2–3 layers. When you scale up, publish rasters as COGs via TiTiler or ImageServer and just swap the front-end layer type.
- You can add more layers by editing `/api/layers` and adding filters on `/api/features`.
