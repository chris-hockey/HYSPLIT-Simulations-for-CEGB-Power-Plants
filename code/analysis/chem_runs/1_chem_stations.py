"""
Assign simulated SO2 and SO4 from the coal-fired plants of one financial year
to every pollution monitoring station at monthly intervals.

Reads the chemistry cdumps written by `simulation/chem_run.py`, one per plant.
For each plant it takes the monthly mean of each species at the 0.05° grid
cell containing each monitoring station. The simulations release SO2 at a unit
rate, so both fields are per unit SO2 emission; each plant's fields are scaled
by its SO2 emission rate (`hysplit.emissions`) and the plants are summed,
giving concentrations in µg/m³.

Writes two files to `data/final/`:

    chem_emissions_<fuel>_<year>.csv   one row per plant: coal assigned, SO2
    chem_stations_<fuel>_<year>.csv    the observed monthly SO2 and black
                                       smoke panel (`smokeso2_monthly.csv`)
                                       with the simulated contribution of all
                                       plants in `sim_so2_ugm3`, `sim_so4_ugm3`

Stations outside the simulation grid are left missing. Stops if any plant's
cdump is missing, so the sum never silently omits a plant.

Author: Christopher Hockey
chrishockey2@gmail.com
December 2026
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

import numpy as np
import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(PROJECT_ROOT / "code" / "simulation"))

from hysplit.emissions import so2_emissions  # noqa: E402
from hysplit.paths import CHEM_RUNS_DIR  # noqa: E402
from hysplit.stations import monthly_station_means  # noqa: E402

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger(__name__)


# ==============================================================================

POLLUTION_DATA = PROJECT_ROOT / "data" / "raw" / "smokeso2_monthly.csv"
OUT_DIR = PROJECT_ROOT / "data" / "final"

YEAR_MAJ = 1981
FUEL_CAT = "coal"
SPECIES = ("SO2", "SO4")


# ==============================================================================
# SO2 emission rate of each plant
# ==============================================================================

plants = so2_emissions(YEAR_MAJ, FUEL_CAT)

by_region = plants.groupby("ncb_region").agg(
    plants=("plant_id", "size"),
    fuel_input_gwh=("fuel_input_gwh", "sum"),
    so2_kt=("so2_t", lambda s: s.sum() / 1e3),
)
log.info("FY%d %s plants by coal assigned:\n%s",
         YEAR_MAJ, FUEL_CAT, by_region.round(0).to_string())
log.info("%d plants, %.0f GWh fuel input, %.0f kt SO2",
         len(plants), plants["fuel_input_gwh"].sum(), plants["so2_t"].sum() / 1e3)

cdumps = [
    CHEM_RUNS_DIR / f"{pid}_{YEAR_MAJ}" / f"cdump_{pid}_{YEAR_MAJ}.nc"
    for pid in plants["plant_id"]
]
not_run = [p.name for p in cdumps if not p.is_file()]
if not_run:
    raise FileNotFoundError(
        f"{len(not_run)} of {len(plants)} plants have no cdump under "
        f"{CHEM_RUNS_DIR}; run chem_run.py first. Missing: {not_run}"
    )


# ==============================================================================
# monthly mean of each species at each station's grid cell, summed over plants
# ==============================================================================

obs = pd.read_csv(POLLUTION_DATA)
obs = obs.loc[obs["year_maj"] == YEAR_MAJ]

st = (
    obs[["station_id", "lon", "lat"]]
    .drop_duplicates("station_id")
    .sort_values("station_id")
    .reset_index(drop=True)
)
n_st = len(st)

total = {species: np.zeros((12, n_st)) for species in SPECIES}  # ug/m3

for i, (plant, cdump) in enumerate(zip(plants.itertuples(), cdumps), start=1):
    for species in SPECIES:
        total[species] += plant.so2_ug_per_hr * monthly_station_means(
            cdump, YEAR_MAJ, species, st["lon"].to_numpy(), st["lat"].to_numpy()
        )
    log.info("[%d/%d] %s %s", i, len(plants), plant.plant_id, plant.plant_name)

monthly = pd.DataFrame({
    "station_id": np.repeat(st["station_id"].to_numpy(), 12),
    "year_maj": YEAR_MAJ,
    "month_of_year": np.tile(np.arange(1, 13), n_st),
})
for species in SPECIES:
    # station-major, matching the station_id / month_of_year layout above
    monthly[f"sim_{species.lower()}_ugm3"] = total[species].T.reshape(-1)
    annual = monthly.groupby("station_id")[f"sim_{species.lower()}_ugm3"].mean()
    log.info(
        "%s: %d/%d stations inside domain, annual mean ug/m3 across "
        "stations: median %.3g, highest %.3g",
        species, int(annual.notna().sum()), n_st, annual.median(), annual.max(),
    )


# ==============================================================================
# save
# ==============================================================================

OUT_DIR.mkdir(parents=True, exist_ok=True)

emissions_path = OUT_DIR / f"chem_emissions_{FUEL_CAT}_{YEAR_MAJ}.csv"
plants.drop(columns="so2_ug_per_hr").to_csv(emissions_path, index=False)
log.info("saved %s  (%d plants)", emissions_path.name, len(plants))

merged = obs.merge(
    monthly, on=["station_id", "year_maj", "month_of_year"],
    how="left", validate="m:1",
)
out_path = OUT_DIR / f"chem_stations_{FUEL_CAT}_{YEAR_MAJ}.csv"
merged.to_csv(out_path, index=False)
log.info("saved %s  (%d rows, %d cols)",
         out_path.name, len(merged), merged.shape[1])
