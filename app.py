import os, json, uuid
from datetime import datetime, timezone

from flask import Flask, jsonify, request, send_from_directory
from flask_cors import CORS

import geopandas as gpd
import pandas as pd
import pyarrow.dataset as ds
from shapely.geometry import shape, Point
from shapely.ops import transform as shp_transform
from pyproj import Transformer, CRS
from shapely.geometry import box
from functools import lru_cache
from flask_compress import Compress
# -------------------- CONFIG --------------------
FACTS_DIR  = os.environ.get("FACTS_DIR",  "./data/facts_catalog")  
GRID_FILE  = os.environ.get("GRID_FILE",  "./data/grid.parquet")   
OUTPUT_DIR = os.environ.get("OUTPUT_DIR", "./data/outputs")
WEB_EPSG   = 4326  # WGS84 for web
AREA_LIMIT_M2 = 200_000_000  # 200 km²
# ------------------------------------------------

app = Flask(__name__, static_url_path="/static", static_folder="static")
Compress(app)

# Lazy singletons 
_grid = None
_dset = None

_grid_web = None
_grid_sindex = None

LC_FRACTIONS = os.environ.get("LC_FRACTIONS", "./data/landcover_fractions.parquet")
_lc = None
_lc_classes = None

def get_lc():
    """Load small table: id_1km, lc_code, lc_name, frac (0..1)."""
    global _lc, _lc_classes
    if _lc is None:
        df = pd.read_parquet(LC_FRACTIONS)
        # normalize types / cache class list
        df["lc_code"] = df["lc_code"].astype(int)
        df["frac"]    = df["frac"].astype(float)
        _lc = df
        _lc_classes = (
            df[["lc_code","lc_name"]]
            .drop_duplicates()
            .sort_values("lc_code")
            .to_dict(orient="records")
        )
    return _lc, _lc_classes


def get_grid_web():
    global _grid_web, _grid_sindex
    if _grid_web is not None:
        return _grid_web, _grid_sindex

    g = gpd.read_parquet(GRID_FILE)

    # Set CRS if missing (simple bounds heuristic)
    if g.crs is None:
        xmin, ymin, xmax, ymax = g.total_bounds
        g.set_crs(27700 if max(map(abs, [xmin, xmax, ymin, ymax])) > 360 else 4326, inplace=True)

    # Reproject once to web CRS
    if g.crs.to_epsg() != WEB_EPSG:
        g = g.to_crs(WEB_EPSG)

    _grid_web = g[["id_1km", "geometry"]].copy()
    try:
        _grid_sindex = _grid_web.sindex
    except Exception:
        _grid_sindex = None

    return _grid_web, _grid_sindex


@lru_cache(maxsize=256)
def slice_facts(metric, period, month, member):
    dset = get_dset()
    filt = (ds.field("Metric")==metric) & (ds.field("Period")==period) & (ds.field("Month")==month)
    cols = ["id_1km","Change"]
    if member:
        filt = filt & (ds.field("Member")==member)
        cols.append("Member")
    tbl = dset.to_table(columns=cols, filter=filt)
    df  = tbl.to_pandas()
    if df.empty: return df
    if not member:
        df = df.groupby("id_1km", as_index=False)["Change"].mean()
    return df
def get_grid():
    global _grid
    if _grid is None:
        _grid = gpd.read_parquet(GRID_FILE)  # ['id_1km','geometry']
        if _grid.crs is None:
            _grid.set_crs(27700, inplace=True)
        print("GRID CRS:", _grid.crs)
    return _grid


def get_dset():
    global _dset
    if _dset is None:
        _dset = ds.dataset(FACTS_DIR, format="parquet", partitioning="hive")
    return _dset

@app.route("/")
def index():
    return app.send_static_file("index.html")

@app.route("/api/layers", methods=["GET"])
def layers():
    return jsonify([
        {"id":"cwbpt_change_2020_2049","title":"CWBPT Change (2020–2049)","metric":"CWBPT","period":"2020-2049","property":"Change","units":"mm","method":"PT"},
        {"id":"cwbpt_change_2050_2079","title":"CWBPT Change (2050–2079)","metric":"CWBPT","period":"2050-2079","property":"Change","units":"mm","method":"PT"}
    ])


@app.route("/api/jobs", methods=["POST"])
def jobs():
    """
    Body JSON:
    {
      "aoi_geojson": {Polygon/MultiPolygon OR Leaflet circle Point+radius},
      "metric": "CWBPT",
      "period": "2020-2049",
      "month": 7,
      "member": "01" | null,
      "operation": "zonal_stats"
    }
    """
    payload = request.get_json(force=True)
    aoi_gj = payload.get("aoi_geojson")
    metric = payload.get("metric", "CWBPT")
    period = payload.get("period", "2020-2049")
    month  = payload.get("month", None)
    member = payload.get("member", None)
    operation = payload.get("operation", "zonal_stats")

    if not aoi_gj:
        return jsonify({"error":"AOI_MISSING"}), 400

    # Build AOI geometry (handle Leaflet circle as Point + properties.radius)
    geom_gj = aoi_gj.get("geometry", aoi_gj)
    props   = aoi_gj.get("properties", {}) if isinstance(aoi_gj, dict) else {}
    try:
        geom = shape(geom_gj)
    except Exception as e:
        return jsonify({"error":"AOI_INVALID","detail":str(e)}), 400

    if geom_gj.get("type") == "Point" and "radius" in props:
        radius_m = float(props["radius"])
        to_3857 = Transformer.from_crs(CRS.from_epsg(WEB_EPSG), CRS.from_epsg(3857), always_xy=True).transform
        to_4326 = Transformer.from_crs(CRS.from_epsg(3857),    CRS.from_epsg(WEB_EPSG), always_xy=True).transform
        center_3857 = shp_transform(to_3857, geom)
        aoi_3857 = center_3857.buffer(radius_m)
        aoi = shp_transform(to_4326, aoi_3857)
    else:
        aoi = geom

    # Guardrail: check AOI area in m² (project to EPSG:3857 just for area)
    to_3857 = Transformer.from_crs(WEB_EPSG, 3857, always_xy=True).transform
    aoi_3857 = shp_transform(to_3857, aoi)
    aoi_area_m2 = aoi_3857.area
    if aoi_area_m2 > AREA_LIMIT_M2:
        return jsonify({"error":"AOI_TOO_LARGE","area_m2":aoi_area_m2}), 413

    # Slice facts (ensemble by default)
    dset = get_dset()
    filt = (ds.field("Metric")==metric) & (ds.field("Period")==period)
    if month is not None:
        filt = filt & (ds.field("Month")==month)
    if member:
        filt = filt & (ds.field("Member")==member)

    cols = ["id_1km","Change"]
    if member:
        cols.append("Member")
    tbl = dset.to_table(columns=cols, filter=filt)
    df  = tbl.to_pandas()

    if df.empty:
        return jsonify({"error":"NO_FEATURES"}), 404

    # Ensemble mean across members if not requesting a specific member
    if not member and "Member" in df.columns:
        df = df.groupby("id_1km", as_index=False)["Change"].mean()

    # Join to grid, intersect AOI, compute area-weighted stats
    grid = get_grid()[["id_1km","geometry"]]
    g = grid.merge(df, on="id_1km", how="inner")

    if g.empty:
        return jsonify({"error":"NO_MATCHING_IDS"}), 404

    # Work in meters for accurate areas
    g = g.to_crs(3857)
    # Intersection
    inter = g.geometry.intersection(aoi_3857)
    mask = ~inter.is_empty
    if not mask.any():
        return jsonify({"error":"NO_INTERSECTION"}), 404

    areas = inter[mask].area
    vals  = g.loc[mask, "Change"].values
    w     = areas / areas.sum()

    wmean = float((w * vals).sum())
    wmin  = float(pd.Series(vals).min())
    wmax  = float(pd.Series(vals).max())

    # ---- LC breakdown (optional) ----
    lc_codes = payload.get("lc_codes")  # list of ints OR None
    lc, _ = get_lc()
    # per-cell area weight within AOI
    cell = pd.DataFrame({
        "id_1km": g.loc[mask, "id_1km"].astype(int).values,
        "_area":  areas.values,
        "Change": vals
    })
    # join fractions
    cell_lc = cell.merge(lc, on="id_1km", how="left")
    if lc_codes:
        lc_sel = set(int(x) for x in lc_codes if str(x).isdigit())
        cell_lc = cell_lc[cell_lc["lc_code"].isin(lc_sel)]

    if not cell_lc.empty:
        # weights: intersected area × land-cover fraction
        cell_lc["_w"]  = cell_lc["_area"].astype(float) * cell_lc["frac"].astype(float)
        cell_lc["_wx"] = cell_lc["_w"] * cell_lc["Change"].astype(float)

        W = float(cell_lc["_w"].sum())
        if W <= 0:
            lc_rows = []
        else:
            agg = (cell_lc
                .groupby(["lc_code", "lc_name"], as_index=False)
                .agg(w=("_w", "sum"), wx=("_wx", "sum")))

            # % of AOI per class + weighted mean change
            agg = agg[agg["w"] > 0]
            agg["pct_aoi"] = 100.0 * agg["w"] / W
            agg["mean_change_mm"] = (agg["wx"] / agg["w"]).astype(float)

            by_lc = agg[["lc_code", "lc_name", "pct_aoi", "mean_change_mm"]] \
                    .sort_values("pct_aoi", ascending=False)
            lc_rows = by_lc.to_dict(orient="records")
    else:
        lc_rows = []

        # ---------------------------------


    # Write outputs
    job_id  = f"J{uuid.uuid4().hex[:8]}"
    out_dir = os.path.join(OUTPUT_DIR, job_id)
    os.makedirs(out_dir, exist_ok=True)

    # CSV
    csv_path = os.path.join(out_dir, f"{job_id}_stats.csv")
    with open(csv_path, "w", encoding="utf-8") as f:
        f.write("metric,period,month,member,stat,value\n")
        f.write(f"{metric},{period},{month},{member or ''},weighted_mean_change_mm,{wmean:.4f}\n")
        f.write(f"{metric},{period},{month},{member or ''},min_change_mm,{wmin:.4f}\n")
        f.write(f"{metric},{period},{month},{member or ''},max_change_mm,{wmax:.4f}\n")

    # Clipped features (small) back to web CRS
    clipped = g.loc[mask, ["id_1km","Change"]].copy()
    clipped["geometry"] = inter[mask]
    clipped = gpd.GeoDataFrame(clipped, geometry="geometry", crs=3857).to_crs(WEB_EPSG)
    gj = json.loads(clipped.to_json())
    with open(os.path.join(out_dir, f"{job_id}_clipped.geojson"), "w", encoding="utf-8") as f:
        json.dump(gj, f)

    # Provenance
    prov = {
        "dataset": "climate_indicators_1km",
        "metric": metric, "units": "mm", "method": "PT",
        "period": period, "month": month, "member": member or "ensemble_mean",
        "grid": "1km", "crs": f"EPSG:{WEB_EPSG}",
        "operation": operation,
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "aoi_area_m2": aoi_area_m2,
        "feature_count": int(mask.sum())
    }
    with open(os.path.join(out_dir, f"{job_id}_provenance.json"), "w", encoding="utf-8") as f:
        json.dump(prov, f, indent=2)

    return jsonify({
        "job_id": job_id,
        "status": "done",
        "files": {
            "csv": f"/download/{job_id}/{job_id}_stats.csv",
            "geojson": f"/download/{job_id}/{job_id}_clipped.geojson",
            "provenance": f"/download/{job_id}/{job_id}_provenance.json"
        },
        "stats": {
            "weighted_mean_change_mm": wmean,
            "min_change_mm": wmin,
            "max_change_mm": wmax,
            "lc": lc_rows
        }
    })

@app.route("/download/<job_id>/<path:filename>", methods=["GET"])
def download(job_id, filename):
    folder = os.path.join(OUTPUT_DIR, job_id)
    if not os.path.isdir(folder):
        return jsonify({"error":"NOT_FOUND"}), 404
    return send_from_directory(folder, filename, as_attachment=True)

@app.route("/api/landcover", methods=["GET"])
def landcover():
    _, classes = get_lc()
    return jsonify(classes)

@app.route("/api/features", methods=["GET"])
def features():
    metric = request.args.get("metric", "CWBPT")
    period = request.args.get("period", "2050-2079")
    month  = request.args.get("month", type=int, default=7)
    member = request.args.get("member")
    bbox_q = request.args.get("bbox")
    lc_q   = request.args.get("lc")         # e.g., "1,3,5"
    lct    = request.args.get("lcthresh", type=float, default=0.0)

    df = slice_facts(metric, period, month, member)
    if df.empty:
        return jsonify({"type":"FeatureCollection","features":[]})

    # ---- land cover mask (optional) ----
    if lc_q:
        codes = {int(x) for x in lc_q.split(",") if x.strip().isdigit()}
        if codes:
            lc, _ = get_lc()
            m = lc[lc["lc_code"].isin(codes)].groupby("id_1km")["frac"].sum()
            keep_ids = set(m[m >= lct].index.astype(int))
            if not keep_ids:
                return jsonify({"type":"FeatureCollection","features":[]})
            df = df[df["id_1km"].isin(keep_ids)]
            if df.empty:
                return jsonify({"type":"FeatureCollection","features":[]})
    # ------------------------------------

    grid_web, sindex = get_grid_web()
    if bbox_q:
        try:
            minx, miny, maxx, maxy = map(float, bbox_q.split(","))
            qpoly = box(minx, miny, maxx, maxy)
            idx = list(sindex.intersection(qpoly.bounds))
            grid_sub = grid_web.iloc[idx]
            grid_sub = grid_sub[grid_sub.intersects(qpoly)]
        except Exception:
            grid_sub = grid_web
    else:
        grid_sub = grid_web

    gsub = grid_sub.merge(df, on="id_1km", how="inner")
    if gsub.empty:
        return jsonify({"type":"FeatureCollection","features":[]})

    gsub["Month"]  = month
    gsub["Period"] = period
    return jsonify(json.loads(gsub.to_json()))



if __name__ == "__main__":
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    app.run(host="0.0.0.0", port=8000, debug=True)
