"""ETL for EPA Level III ecoregions of the conterminous United States.

Downloads the "Level III ecoregions (without state boundaries)" shapefile,
adds a ``geoconnex_pid`` property, and writes a GeoPackage.

Dataset documentation:
https://www.epa.gov/eco-research/level-iii-and-iv-ecoregions-continental-united-states

Usage:
    uv run etl.py [-o OUTPUT.gpkg]
"""

import argparse
import tempfile
import urllib.request
import zipfile
from pathlib import Path

import geopandas as gpd

SOURCE_URL = (
    "https://dmap-prod-oms-edc.s3.us-east-1.amazonaws.com/ORD/Ecoregions/us/us_eco_l3.zip"
)
ID_FIELD = "US_L3CODE"
PID_PREFIX = "https://geoconnex.us/ecoregions/level_3/"
LAYER = "us_eco_l3"


def run(output: Path) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        zip_path = tmp_dir / "us_eco_l3.zip"
        print(f"Downloading {SOURCE_URL}")
        urllib.request.urlretrieve(SOURCE_URL, zip_path)
        with zipfile.ZipFile(zip_path) as zf:
            zf.extractall(tmp_dir)
        shp = next(tmp_dir.rglob("*.shp"))
        gdf = gpd.read_file(shp)

    # Level III ecoregions are multi-part: several features can share one id.
    gdf["geoconnex_pid"] = PID_PREFIX + gdf[ID_FIELD].astype(str)

    output.parent.mkdir(parents=True, exist_ok=True)
    gdf.to_file(output, layer=LAYER, driver="GPKG")
    print(f"Wrote {len(gdf)} features to {output}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("-o", "--output", type=Path, default=Path("output/us_eco_l3.gpkg"))
    run(parser.parse_args().output)
