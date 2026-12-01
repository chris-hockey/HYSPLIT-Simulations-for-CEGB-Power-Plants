"""
Assign the ten sensitivity simulations of `simulation/chem_sensitivity.py` to
every pollution monitoring station at monthly intervals.

For each run it takes the monthly mean of SO2 and SO4 at the 0.05° grid cell
containing each monitoring station and scales it by the plant's SO2 emission
rate (`hysplit.emissions`), giving the plant's contribution in µg/m³. If the
plume-rise ensemble still holds the test plant's passive-tracer run at the
selected member, that run is added as `passive`, scaled the same way, with no
SO4.

Writes `data/final/chem_sensitivity_<year>.csv`, one row per run, station and
month: `run` ("baseline", a variant tag, or "passive"), `plant_id`,
`station_id`, `month_of_year`, the station's distance from the plant in `km`,
`sim_so2_ugm3`, `sim_so4_ugm3`, and the station's coordinates and observed
monthly SO2.

Logs two summaries. The first is the annual mean simulated SO2 of each run by
distance band from its plant, beside observed SO2 at the same stations. The
second is the mass check on the `nodep` run: with deposition off, SO2 plus SO4
divided by the conversion mass factor is the SO2 that would be present with no
chemistry, so it should equal the passive tracer.

Stops if any of the ten runs is missing.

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

from chem_sensitivity import TEST_PLANT, YEAR_MAJ, build_runs  # noqa: E402
from hysplit.emissions import so2_emissions  # noqa: E402
from hysplit.paths import CONV_MASS, ENSEMBLE_RUNS_DIR, PANEL_PATH  # noqa: E402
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

DISTANCE_BANDS_KM = [0, 10, 20, 40, 80, 160]
EARTH_RADIUS_KM = 6371.0


def distance_km(lat0: float, lon0: float, lats: np.ndarray, lons: np.ndarray) -> np.ndarray:
    """Great-circle (haversine) distance from one point to each (lat, lon)."""
    lat0, lon0, lats, lons = map(np.radians, (lat0, lon0, lats, lons))
    a = (
        np.sin((lats - lat0) / 2) ** 2
        + np.cos(lat0) * np.cos(lats) * np.sin((lons - lon0) / 2) ** 2
    )
    return 2 * EARTH_RADIUS_KM * np.arcsin(np.sqrt(a))


# ==============================================================================
# runs, emission rates and stations
# ==============================================================================

runs = build_runs()
not_run = [r.nc_path.name for r in runs if not r.nc_path.is_file()]
if not_run:
    raise FileNotFoundError(
        f"{len(not_run)} of {len(runs)} runs have no cdump; run "
        f"chem_sensitivity.py first. Missing: {not_run}"
    )

so2_ug_per_hr = so2_emissions(YEAR_MAJ).set_index("plant_id")["so2_ug_per_hr"]

obs = pd.read_csv(POLLUTION_DATA)
obs = obs.loc[obs["year_maj"] == YEAR_MAJ, [
    "station_id", "lon", "lat", "month_of_year",
    "monthly_mean_so2_ugm3", "monthly_cov_so2",
]]

st = (
    obs[["station_id", "lon", "lat"]]
    .drop_duplicates("station_id")
    .sort_values("station_id")
    .reset_index(drop=True)
)
lons, lats = st["lon"].to_numpy(), st["lat"].to_numpy()
n_st = len(st)


def station_frame(run_label, plant, so2, so4) -> pd.DataFrame:
    """Long frame for one run from (12, n_st) arrays of ug/m3."""
    return pd.DataFrame({
        "run": run_label,
        "plant_id": plant.plant_id,
        "station_id": np.repeat(st["station_id"].to_numpy(), 12),
        "month_of_year": np.tile(np.arange(1, 13), n_st),
        "km": np.repeat(distance_km(plant.lat, plant.lon, lats, lons), 12),
        # station-major, matching the station_id / month_of_year layout above
        "sim_so2_ugm3": so2.T.reshape(-1),
        "sim_so4_ugm3": so4.T.reshape(-1),
    })


# ==============================================================================
# monthly mean of each species at each station's grid cell, run by run
# ==============================================================================

frames = []
for run in runs:
    plant = run.plant_year
    rate = so2_ug_per_hr[plant.plant_id]
    so2, so4 = (
        rate * monthly_station_means(run.nc_path, YEAR_MAJ, sp, lons, lats)
        for sp in ("SO2", "SO4")
    )
    frames.append(station_frame(run.member_tag or "baseline", plant, so2, so4))
    log.info("%s %s", plant.plant_id, run.member_tag or "baseline")

# passive tracer of the test plant at the selected plume-rise member, if the
# ensemble run is still on disk
panel = pd.read_csv(PANEL_PATH)
row = panel[(panel["plant_id"] == TEST_PLANT) & (panel["year_maj"] == YEAR_MAJ)].iloc[0]
member = next(
    c.removeprefix("heat_w_") for c in panel.columns
    if c.startswith("heat_w_k") and np.isclose(row[c], row["heat_w"])
)
stem = f"{TEST_PLANT}_{YEAR_MAJ}_{member}"
passive_nc = ENSEMBLE_RUNS_DIR / stem / f"cdump_{stem}.nc"
if passive_nc.is_file():
    passive = so2_ug_per_hr[TEST_PLANT] * monthly_station_means(
        passive_nc, YEAR_MAJ, "TEST", lons, lats
    )
    frames.append(station_frame(
        "passive", runs[0].plant_year, passive, np.full_like(passive, np.nan)
    ))
    log.info("%s passive (%s)", TEST_PLANT, member)
else:
    log.warning("no passive run at %s; mass check skipped", passive_nc)

sens = pd.concat(frames, ignore_index=True).merge(
    obs, on=["station_id", "month_of_year"], how="left", validate="m:1"
)


# ==============================================================================
# summaries
# ==============================================================================

annual = (
    sens.groupby(["plant_id", "run", "station_id"], sort=False)
    .agg(km=("km", "first"), sim_so2=("sim_so2_ugm3", "mean"),
         sim_so4=("sim_so4_ugm3", "mean"), obs_so2=("monthly_mean_so2_ugm3", "mean"))
    .reset_index()
)
annual["band_km"] = pd.cut(annual["km"], DISTANCE_BANDS_KM)

by_band = annual.pivot_table(
    index=["plant_id", "run"], columns="band_km", values="sim_so2",
    aggfunc="mean", observed=True, sort=False,
)
observed = annual[annual["run"] == "baseline"].pivot_table(
    index="plant_id", columns="band_km", values="obs_so2",
    aggfunc="mean", observed=True, sort=False,
)
by_band, observed = (t[sorted(t.columns)] for t in (by_band, observed))
log.info("annual mean simulated SO2 (ug/m3) by distance from the plant:\n%s",
         by_band.round(3).to_string())
log.info("annual mean observed SO2 (ug/m3) at the same stations:\n%s",
         observed.round(1).to_string())

if "passive" in set(annual["run"]):
    test = annual[annual["plant_id"] == TEST_PLANT]
    nodep = test[test["run"] == "nodep"].set_index("station_id")
    tracer = test[test["run"] == "passive"].set_index("station_id")
    keep = (tracer["km"] <= DISTANCE_BANDS_KM[-1]) & (tracer["sim_so2"] > 0)
    ratio = (
        (nodep["sim_so2"] + nodep["sim_so4"] / CONV_MASS) / tracer["sim_so2"]
    )[keep]
    log.info(
        "mass check, nodep (SO2 + SO4 / %.1f) / passive at %d stations within "
        "%d km: median %.4f, 5th-95th percentile %.4f-%.4f",
        CONV_MASS, len(ratio), DISTANCE_BANDS_KM[-1],
        ratio.median(), ratio.quantile(0.05), ratio.quantile(0.95),
    )


# ==============================================================================
# save
# ==============================================================================

OUT_DIR.mkdir(parents=True, exist_ok=True)
out_path = OUT_DIR / f"chem_sensitivity_{YEAR_MAJ}.csv"
sens.to_csv(out_path, index=False)
log.info("saved %s  (%d rows, %d cols)", out_path.name, len(sens), sens.shape[1])
