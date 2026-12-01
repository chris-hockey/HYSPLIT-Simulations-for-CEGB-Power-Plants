"""
Parallel runner for the SO2 and SO4 simulations of one financial year, using
the shared batch runner in `hysplit.batch`.

Builds the (plant_id, year_maj, heat_w) job list from the CEGB panel: every
plant of fuel category `FUEL_CAT` operating in `YEAR_MAJ`. Each job runs
`HYSPLITRun` with `chem=True`: a continuous unit release of SO2 over the
financial year with dry and wet deposition and first-order conversion to SO4,
which deposits as a fine particle. Plume rise uses the plant-year's production
sensible heat (`heat_w`, the calibration-selected member). Everything else,
grid, sampling, particle number and release height, is as in the production
runs.

Output is one run directory per plant-year under `CHEM_RUNS_DIR`, holding the
daily cdump and its NetCDF with two fields, SO2 and SO4, each per unit SO2
emission rate. They are read by `analysis/chem_runs/1_chem_stations.py`. One
CSV row per job is appended to `CHEM_LOG_PATH` (`logs/`):

    timestamp, batch_id, hostname, plant_id, year_maj, status,
    duration_seconds, nc_path, error_type, error_msg

Status is OK (ran), SKIPPED (NetCDF already existed), or FAIL. Failures do not
abort the batch. Idempotent via `HYSPLITRun.execute()`.

Requires the precipitation-corrected meteorology in `ARL_TP1_DIR` (see the
header of `3_convert_arl.sh`).

Author: Christopher Hockey
chrishockey2@gmail.com
December 2026
"""

from __future__ import annotations

import time
from pathlib import Path

import pandas as pd

from hysplit import HYSPLITRun, PlantYear
from hysplit.batch import run_batch
from hysplit.paths import CHEM_LOG_PATH, CHEM_RUNS_DIR, PANEL_PATH

# ==============================================================================

# Run in parallel across 10 cores (change for your own machine)
MAX_WORKERS = 10
YEAR_MAJ = 1981     # financial year 1 Apr 1981 - 31 Mar 1982
FUEL_CAT = "coal"

LOG_FIELDS = [
    "timestamp",
    "batch_id",
    "hostname",
    "plant_id",
    "year_maj",
    "status",
    "duration_seconds",
    "nc_path",
    "error_type",
    "error_msg",
]


# ==============================================================================
# job list
# ==============================================================================

def build_jobs(panel_path: Path = PANEL_PATH) -> list[tuple[str, int, float]]:
    """
    (plant_id, year_maj, heat_w) for every `FUEL_CAT` plant operating in
    `YEAR_MAJ`, sorted by plant_id for determinism.

    Raises `ValueError` if no plant qualifies or any has a missing heat value.
    """
    df = pd.read_csv(panel_path)
    jobs = (
        df[(df["year_maj"] == YEAR_MAJ) & (df["fuel_cat"] == FUEL_CAT)]
        [["plant_id", "year_maj", "heat_w"]]
        .drop_duplicates(subset=["plant_id"])
        .sort_values("plant_id")
    )
    if jobs.empty:
        raise ValueError(
            f"no {FUEL_CAT} plants in FY{YEAR_MAJ} in {panel_path}"
        )
    if jobs["heat_w"].isna().any():
        n_bad = int(jobs["heat_w"].isna().sum())
        raise ValueError(
            f"{n_bad} plant-years have a missing heat_w; these would be "
            f"written into EMITIMES as 'nan'."
        )
    return [
        (str(pid), int(yr), float(heat))
        for pid, yr, heat in jobs.itertuples(index=False, name=None)
    ]


# ==============================================================================
# worker
# ==============================================================================

def _run_one(plant_id: str, year_maj: int, heat_w: float) -> dict:
    """
    Run one plant-year with chemistry at the given sensible heat (W), returning
    a dict of log fields. Status is "OK", "SKIPPED" or "FAIL".

    Never raises: any exception is caught and recorded as a FAIL row so a single
    bad plant-year does not abort the batch.
    """
    t0 = time.time()
    base = {
        "plant_id": plant_id, "year_maj": year_maj,
        "nc_path": "", "error_type": "", "error_msg": "",
    }
    try:
        run = HYSPLITRun(
            plant_year=PlantYear.from_panel(plant_id, year_maj),
            heat_w=heat_w,
            runs_dir=CHEM_RUNS_DIR,
            chem=True,
        )
        was_done = run.nc_path.exists() and run.nc_path.stat().st_size > 0
        run.execute()
        base.update(status="SKIPPED" if was_done else "OK",
                    nc_path=str(run.nc_path))
    except Exception as e:                # noqa: BLE001 - log, do not abort batch
        base.update(status="FAIL", error_type=type(
            e).__name__, error_msg=str(e))
    base["duration_seconds"] = time.time() - t0
    return base


def _describe(r: dict) -> str:
    """One-line identity for the progress and failure lines."""
    return f"{r['plant_id']:<10} FY{r['year_maj']}"


# ==============================================================================

if __name__ == "__main__":
    jobs = build_jobs()
    print(f"{len(jobs)} {FUEL_CAT} plants in FY{YEAR_MAJ}")
    run_batch(jobs, _run_one, LOG_FIELDS, CHEM_LOG_PATH, _describe, MAX_WORKERS)
