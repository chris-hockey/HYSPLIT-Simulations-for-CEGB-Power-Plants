"""
Assign simulated SO2 and SO4 from one plant to every pollution monitoring
station at monthly intervals: Chadderton B, FY1981/82.

Reads the chemistry cdump written by `simulation/chem_run.py`, maps each
monitoring station to the 0.05° grid cell containing it, and takes the monthly
mean of each species at that cell. The simulation releases SO2 at a unit rate,
so both fields are per unit SO2 emission and are scaled here by the plant's
SO2 emission rate to give concentrations in µg/m³.

The emission rate follows from the plant-year's fuel input and the sulphur
content of its coal:

    coal burned (t)  = fuel input (GJ) / calorific value (GJ/t)
    SO2 emitted (t)  = coal burned x sulphur share x 2 x (1 - share in ash)

spread evenly over the hours of the financial year. Coal is assigned the
calorific value and sulphur content of the NCB region supplying the plant's
CEGB region. The calorific value is net; fuel input derived from a thermal
efficiency on a gross basis overstates tonnage by roughly 4 percent.

The result is merged onto the observed monthly SO2 and black smoke panel
(`data/raw/smokeso2_monthly.csv`) and written to
`data/final/chem_stations_<plant>_<year>.csv`, one row per station-month, with
the simulated plant contribution in `sim_so2_ugm3` and `sim_so4_ugm3`.
Stations outside the simulation grid are left missing.

Author: Christopher Hockey
chrishockey2@gmail.com
November 2026
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

import numpy as np
import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(PROJECT_ROOT / "code" / "simulation"))

from hysplit.paths import CHEM_RUNS_DIR, PANEL_PATH  # noqa: E402
from hysplit.stations import load_daily_grid, map_points_to_cells  # noqa: E402

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger(__name__)


# ==============================================================================

POLLUTION_DATA = PROJECT_ROOT / "data" / "raw" / "smokeso2_monthly.csv"
OUT_DIR = PROJECT_ROOT / "data" / "final"

PLANT_ID = "nwnw15"  # Chadderton B
YEAR_MAJ = 1981
SPECIES = ("SO2", "SO4")

# Coal of the NCB Western region, assigned to plants of the CEGB North West
# region (CEGB region-by-sulphur table).
CV_GJ_PER_T = 23.9       # net calorific value
SULPHUR_SHARE = 0.016    # sulphur by mass
ASH_SHARE = 0.05         # share of sulphur retained in ash (assumed)

SO2_PER_S = 2.0          # molecular weight of SO2 / atomic weight of S, 64 / 32
GJ_PER_GWH = 3600.0
UG_PER_T = 1e12


# ==============================================================================
# SO2 emission rate
# ==============================================================================

panel = pd.read_csv(PANEL_PATH)
row = panel[(panel["plant_id"] == PLANT_ID) & (panel["year_maj"] == YEAR_MAJ)]
if len(row) != 1:
    raise ValueError(
        f"expected one panel row for {PLANT_ID} FY{YEAR_MAJ}, found {len(row)}"
    )
fuel_input_gwh = float(row["fuel_input_gwh"].iloc[0])

fy_days = pd.date_range(f"{YEAR_MAJ}-04-01", f"{YEAR_MAJ + 1}-03-31", freq="D")
days_in_month = np.bincount(fy_days.month.values - 1, minlength=12)

coal_t = fuel_input_gwh * GJ_PER_GWH / CV_GJ_PER_T
so2_t = coal_t * SULPHUR_SHARE * SO2_PER_S * (1 - ASH_SHARE)
so2_ug_per_hr = so2_t * UG_PER_T / (24 * len(fy_days))
log.info(
    "%s FY%d: %.1f GWh fuel input, %.0f t coal, %.0f t SO2 (%.1f kg/h)",
    PLANT_ID, YEAR_MAJ, fuel_input_gwh, coal_t, so2_t, so2_ug_per_hr / 1e9,
)


# ==============================================================================
# monthly mean of each species at each station's grid cell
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

cdump = (
    CHEM_RUNS_DIR
    / f"{PLANT_ID}_{YEAR_MAJ}"
    / f"cdump_{PLANT_ID}_{YEAR_MAJ}.nc"
)

monthly = pd.DataFrame({
    "station_id": np.repeat(st["station_id"].to_numpy(), 12),
    "year_maj": YEAR_MAJ,
    "month_of_year": np.tile(np.arange(1, 13), n_st),
})

for species in SPECIES:
    da = load_daily_grid(cdump, YEAR_MAJ, species)
    if da.sizes["date"] != len(fy_days):
        raise ValueError(
            f"{species}: {da.sizes['date']} daily records in {cdump.name}, "
            f"expected {len(fy_days)}"
        )

    lat_idx, lon_idx, in_domain = map_points_to_cells(
        st["lon"].to_numpy(), st["lat"].to_numpy(),
        da["latitude"].values, da["longitude"].values,
    )
    samp = da.values[:, lat_idx, lon_idx]  # (days, station)
    np.clip(samp, 0.0, None, out=samp)     # drop negatives

    mrow = pd.DatetimeIndex(da["date"].values).month.values - 1
    mmean = np.zeros((12, n_st))
    np.add.at(mmean, mrow, samp)
    mmean /= days_in_month[:, None]
    mmean[:, ~in_domain] = np.nan

    # station-major, matching the station_id / month_of_year layout above
    monthly[f"sim_{species.lower()}_ugm3"] = (
        so2_ug_per_hr * mmean
    ).T.reshape(-1)
    log.info(
        "%s: %d/%d stations inside domain, annual mean at the highest "
        "station %.3g ug/m3",
        species, int(in_domain.sum()), n_st,
        so2_ug_per_hr * np.nanmax(
            np.average(mmean, axis=0, weights=days_in_month)
        ),
    )


# ==============================================================================
# left join onto the pollution panel
# ==============================================================================

merged = obs.merge(
    monthly, on=["station_id", "year_maj", "month_of_year"],
    how="left", validate="m:1",
)

OUT_DIR.mkdir(parents=True, exist_ok=True)
out_path = OUT_DIR / f"chem_stations_{PLANT_ID}_{YEAR_MAJ}.csv"
merged.to_csv(out_path, index=False)
log.info("saved %s  (%d rows, %d cols)",
         out_path.name, len(merged), merged.shape[1])
