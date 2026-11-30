# ref_ecoregions

ETL for the EPA Level III ecoregions of the conterminous US (shapefile without state boundaries).
Source and documentation: https://www.epa.gov/eco-research/level-iii-and-iv-ecoregions-continental-united-states

`etl.py` downloads the data, adds a `geoconnex_pid` property
(`https://geoconnex.us/ref/ecoregions/level_3/<US_L3CODE>`), dissolves the source polygon pieces into one MultiPolygon
feature per `geoconnex_pid` (85 features), reprojects from EPSG:5070 to EPSG:4326 (lon/lat), and writes a GeoPackage.
`Shape_Leng` (m) and `Shape_Area` (m²) are recomputed from the dissolved geometry in EPSG:5070. The output is read back
and checked (`uv run etl.py --check-only output/us_eco_l3.gpkg`); the run fails if any check does not pass.

```
uv run etl.py -o output/us_eco_l3.gpkg
```

Run it in CI via **Actions → Ecoregions ETL → Run workflow**. The GeoPackage is always uploaded as a workflow artifact.
To publish it, enter a release tag (e.g. `v1.0.0`); the GeoPackage is then attached to a GitHub Release, available at
`https://github.com/<owner>/<repo>/releases/latest/download/us_eco_l3.gpkg`.
