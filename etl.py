"""ETL for EPA Level III ecoregions of the conterminous United States.

Downloads the "Level III ecoregions (without state boundaries)" shapefile,
adds a ``geoconnex_pid`` property, dissolves the polygon pieces into one
MultiPolygon feature per ``geoconnex_pid``, reprojects from EPSG:5070 to
EPSG:4326 (lon/lat), and writes a GeoPackage.

Dataset documentation:
https://www.epa.gov/eco-research/level-iii-and-iv-ecoregions-continental-united-states

Usage:
    uv run etl.py [-o OUTPUT.gpkg]          # build, then check the output
    uv run etl.py --check-only OUTPUT.gpkg  # only check an existing GeoPackage
"""

import argparse
import sqlite3
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

import geopandas as gpd
import shapely
from shapely.geometry import MultiPolygon, Polygon

SOURCE_URL = (
    "https://dmap-prod-oms-edc.s3.us-east-1.amazonaws.com/ORD/Ecoregions/us/us_eco_l3.zip"
)
ID_FIELD = "US_L3CODE"
PID_FIELD = "geoconnex_pid"
PID_PREFIX = "https://geoconnex.us/ref/ecoregions/level_3/"
LAYER = "us_eco_l3"
SOURCE_EPSG = 5070  # NAD83 / Conus Albers: dissolve and measure here
OUTPUT_EPSG = 4326  # WGS 84 lon/lat (GeoPackage stores x=lon, y=lat, as OGC:CRS84)
EXPECTED_FEATURES = 85

# Per-region attributes: must be identical across all pieces of one PID.
REGION_FIELDS = [
    "US_L3CODE", "US_L3NAME",
    "NA_L3CODE", "NA_L3NAME",
    "NA_L2CODE", "NA_L2NAME",
    "NA_L1CODE", "NA_L1NAME",
    "L3_KEY", "L2_KEY", "L1_KEY",
    PID_FIELD,
]


# Known text variants in the EPA source where pieces of one region disagree on a
# name although the codes agree. Each entry is (column, bad value, good value).
# A fix that no longer matches any row fails the run, so stale entries surface.
ATTRIBUTE_FIXES = [
    ("NA_L2NAME", "UPPER GILA MOUNTAINS (?)", "UPPER GILA MOUNTAINS"),
    ("L2_KEY", "13.1  UPPER GILA MOUNTAINS (?)", "13.1  UPPER GILA MOUNTAINS"),
    ("NA_L3NAME", "Chihuahuan Deserts", "Chihuahuan Desert"),
]


class ValidationError(Exception):
    pass


def download(tmp_dir: Path) -> gpd.GeoDataFrame:
    zip_path = tmp_dir / "us_eco_l3.zip"
    print(f"Downloading {SOURCE_URL}")
    urllib.request.urlretrieve(SOURCE_URL, zip_path)
    with zipfile.ZipFile(zip_path) as zf:
        zf.extractall(tmp_dir)
    shp = next(tmp_dir.rglob("*.shp"))
    return gpd.read_file(shp)


def apply_attribute_fixes(gdf: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    gdf = gdf.copy()
    for col, bad, good in ATTRIBUTE_FIXES:
        mask = gdf[col] == bad
        if not mask.any():
            raise ValidationError(f"Attribute fix {col}={bad!r} matched no rows; update ATTRIBUTE_FIXES")
        print(f"Fixing {mask.sum()} rows: {col} {bad!r} -> {good!r}")
        gdf.loc[mask, col] = good
    return gdf


def to_multipolygon(geom) -> MultiPolygon:
    """Return the polygonal part of ``geom`` as a MultiPolygon.

    make_valid/union can yield a Polygon, MultiPolygon or GeometryCollection
    (possibly with stray lines/points); keep only the polygons.
    """
    if isinstance(geom, MultiPolygon):
        return geom
    if isinstance(geom, Polygon):
        return MultiPolygon([geom])
    polys = []
    for part in shapely.get_parts(geom):
        if isinstance(part, Polygon):
            polys.append(part)
        elif isinstance(part, MultiPolygon):
            polys.extend(part.geoms)
    if not polys:
        raise ValidationError(f"No polygonal geometry left after union: {geom.geom_type}")
    return MultiPolygon(polys)


def dissolve(gdf: gpd.GeoDataFrame) -> gpd.GeoDataFrame:
    if gdf.crs is None or gdf.crs.to_epsg() != SOURCE_EPSG:
        raise ValidationError(f"Expected source CRS EPSG:{SOURCE_EPSG}, got {gdf.crs}")
    if gdf[PID_FIELD].isna().any():
        raise ValidationError(f"Source has null {PID_FIELD} values")

    # Region attributes must have exactly one distinct value per PID.
    nunique = gdf.groupby(PID_FIELD)[REGION_FIELDS].nunique(dropna=False)
    conflicts = nunique[(nunique > 1).any(axis=1)]
    if not conflicts.empty:
        cols = {pid: row[row > 1].index.tolist() for pid, row in conflicts.iterrows()}
        raise ValidationError(f"Region attributes differ within a PID: {cols}")

    gdf = gdf.copy()
    gdf["geometry"] = gdf.geometry.make_valid()

    attrs = gdf.groupby(PID_FIELD, sort=True)[REGION_FIELDS].first()
    geoms = gdf.groupby(PID_FIELD, sort=True).geometry.agg(
        lambda s: to_multipolygon(shapely.union_all(s.values))
    )
    out = gpd.GeoDataFrame(
        attrs.reset_index(drop=True),
        geometry=geoms.reindex(attrs.index).values,
        crs=gdf.crs,
    )

    # Shape_Leng / Shape_Area described individual pieces; recompute them for
    # the merged geometry in the equal-area source CRS (EPSG:5070) so the units
    # stay meters / square meters, before reprojecting to lon/lat.
    out["Shape_Leng"] = out.geometry.length
    out["Shape_Area"] = out.geometry.area

    out = out.to_crs(epsg=OUTPUT_EPSG)
    # Reprojection can introduce tiny self-intersections; repair again.
    out["geometry"] = [to_multipolygon(g) for g in out.geometry.make_valid()]
    return out[REGION_FIELDS[:-1] + ["Shape_Leng", "Shape_Area", PID_FIELD, "geometry"]]


def check(path: Path) -> None:
    """Read the GeoPackage back and verify it is one valid MultiPolygon per PID."""
    gdf = gpd.read_file(path, layer=LAYER)
    errors = []
    if len(gdf) != EXPECTED_FEATURES:
        errors.append(f"expected {EXPECTED_FEATURES} rows, got {len(gdf)}")
    if gdf[PID_FIELD].isna().any():
        errors.append(f"{gdf[PID_FIELD].isna().sum()} null {PID_FIELD} values")
    if len(gdf) != gdf[PID_FIELD].nunique():
        errors.append(
            f"{len(gdf)} rows but {gdf[PID_FIELD].nunique()} distinct {PID_FIELD} values"
        )
    types = gdf.geom_type.value_counts(dropna=False).to_dict()
    if set(types) != {"MultiPolygon"}:
        errors.append(f"geometry types are {types}, expected only MultiPolygon")
    if not gdf.is_valid.all():
        errors.append(f"{(~gdf.is_valid).sum()} invalid geometries")
    if gdf.crs is None or gdf.crs.to_epsg() != OUTPUT_EPSG:
        errors.append(f"CRS is {gdf.crs}, expected EPSG:{OUTPUT_EPSG}")
    minx, miny, maxx, maxy = gdf.total_bounds
    if not (-180 <= minx < maxx <= 180 and -90 <= miny < maxy <= 90):
        errors.append(f"bounds {gdf.total_bounds} are not lon/lat")
    with sqlite3.connect(path) as con:
        row = con.execute(
            "SELECT geometry_type_name FROM gpkg_geometry_columns WHERE table_name = ?",
            (LAYER,),
        ).fetchone()
    if row is None or row[0].upper() != "MULTIPOLYGON":
        errors.append(f"gpkg_geometry_columns type is {row and row[0]}, expected MULTIPOLYGON")

    if errors:
        raise ValidationError(f"Check failed for {path}:\n  - " + "\n  - ".join(errors))
    print(f"Check passed: {len(gdf)} valid MultiPolygon features, one per {PID_FIELD}")


def run(output: Path) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        gdf = download(Path(tmp))

    gdf[PID_FIELD] = PID_PREFIX + gdf[ID_FIELD].astype(str)
    print(f"Read {len(gdf)} polygon pieces for {gdf[PID_FIELD].nunique()} PIDs")
    gdf = apply_attribute_fixes(gdf)

    out = dissolve(gdf)
    if len(out) != out[PID_FIELD].nunique():
        raise ValidationError(
            f"{len(out)} rows but {out[PID_FIELD].nunique()} distinct {PID_FIELD} values"
        )

    output.parent.mkdir(parents=True, exist_ok=True)
    output.unlink(missing_ok=True)
    out.to_file(output, layer=LAYER, driver="GPKG", geometry_type="MultiPolygon")
    print(f"Wrote {len(out)} features to {output}")
    check(output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("-o", "--output", type=Path, default=Path("output/us_eco_l3.gpkg"))
    parser.add_argument(
        "--check-only", type=Path, metavar="GPKG", help="only check an existing GeoPackage"
    )
    args = parser.parse_args()
    try:
        if args.check_only:
            check(args.check_only)
        else:
            run(args.output)
    except ValidationError as e:
        sys.exit(f"ERROR: {e}")
