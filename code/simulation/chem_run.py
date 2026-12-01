"""
One SO2 and SO4 simulation for a single plant-year: Chadderton B, FY1981/82.

Runs `HYSPLITRun` with `chem=True`: a continuous unit release of SO2 over the
financial year with dry and wet deposition and first-order conversion to SO4,
which deposits as a fine particle. Plume rise uses the plant-year's production
sensible heat (`heat_w`, the calibration-selected coal member). Everything
else, grid, sampling, particle number and release height, is as in the
production runs.

Output is one run directory under `CHEM_RUNS_DIR` holding the daily cdump and
its NetCDF with two fields, SO2 and SO4, each per unit SO2 emission rate. It is
read by `analysis/chem_runs/1_chem_stations.py`. Idempotent via
`HYSPLITRun.execute()`.

Requires the precipitation-corrected meteorology in `ARL_TP1_DIR` (see the
header of `3_convert_arl.sh`).

Author: Christopher Hockey
chrishockey2@gmail.com
November 2026
"""

from __future__ import annotations

import time

import pandas as pd

from hysplit import HYSPLITRun, PlantYear
from hysplit.batch import fmt_duration
from hysplit.paths import CHEM_RUNS_DIR, PANEL_PATH

# ==============================================================================

PLANT_ID = "nwnw15"  # Chadderton B
YEAR_MAJ = 1981      # financial year 1 Apr 1981 - 31 Mar 1982


# ==============================================================================

if __name__ == "__main__":
    panel = pd.read_csv(PANEL_PATH)
    row = panel[(panel["plant_id"] == PLANT_ID) & (panel["year_maj"] == YEAR_MAJ)]
    if len(row) != 1:
        raise ValueError(
            f"expected one panel row for {PLANT_ID} FY{YEAR_MAJ}, "
            f"found {len(row)}"
        )
    heat_w = float(row["heat_w"].iloc[0])

    run = HYSPLITRun(
        plant_year=PlantYear.from_panel(PLANT_ID, YEAR_MAJ),
        heat_w=heat_w,
        runs_dir=CHEM_RUNS_DIR,
        chem=True,
    )
    print(f"--- {run.tag}: SO2 and SO4, heat {heat_w:.3g} W ---")
    t0 = time.time()
    run.execute()
    print(f"complete in {fmt_duration(time.time() - t0)}: {run.nc_path}")
