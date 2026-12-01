"""
Ten SO2 and SO4 simulations that test the chemistry set-up before the full
coal-fleet run (`chem_run.py`), using the shared batch runner in
`hysplit.batch`.

Three are baseline runs, identical to what `chem_run.py` would produce, so they
are written to `CHEM_RUNS_DIR` and that script later skips them: the test plant
and two other large plants in different regions. The other seven repeat the
test plant with one setting changed each (`VARIANTS`), written to
`CHEM_SENS_RUNS_DIR` under the variant's tag:

    c005, c020   conversion of SO2 to SO4 at 0.5 and 2 percent per hour
                 (baseline 1 percent)
    k1, k3       plume-rise members either side of the selected one (k1 is no
                 rise)
    nodep        conversion on, all deposition off: SO2 + SO4 / 1.5 must then
                 reproduce the passive tracer
    dryonly      wet deposition off
    vd008        SO2 dry deposition at a fixed 0.008 m/s instead of the
                 resistance method

All ten run in parallel. One CSV row per run is appended to
`CHEM_SENS_LOG_PATH` (`logs/`). Status is OK (ran), SKIPPED (NetCDF already
existed), or FAIL. Idempotent via `HYSPLITRun.execute()`. The runs are read by
`analysis/chem_runs/2_chem_sensitivity.py`, which imports `build_runs()`.

Requires the precipitation-corrected meteorology in `ARL_TP1_DIR` (see the
header of `3_convert_arl.sh`).

Author: Christopher Hockey
chrishockey2@gmail.com
December 2026
"""

from __future__ import annotations

import time
from dataclasses import replace
from pathlib import Path

import pandas as pd

from hysplit import SO2, SO4, HYSPLITRun, PlantYear, Pollutant
from hysplit.batch import run_batch
from hysplit.paths import (
    CHEM_RUNS_DIR,
    CHEM_SENS_LOG_PATH,
    CHEM_SENS_RUNS_DIR,
    CONV_RATE,
    PANEL_PATH,
)

# ==============================================================================

MAX_WORKERS = 10
YEAR_MAJ = 1981     # financial year 1 Apr 1981 - 31 Mar 1982

TEST_PLANT = "nwnw58"                                 # Fiddler's Ferry
BASELINE_PLANTS = (TEST_PLANT, "swsd18", "mdemd15")   # + Didcot, Ratcliffe-on-Soar

_NO_WET = "0.0 0.0 0.0"

# tag -> the settings that differ from the baseline run of the test plant
VARIANTS = {
    "c005": {"conv_rate": 0.005},
    "c020": {"conv_rate": 0.02},
    "k1": {"heat_col": "heat_w_k1"},
    "k3": {"heat_col": "heat_w_k3"},
    "nodep": {"species": (Pollutant("SO2", 1.0), Pollutant("SO4", 0.0))},
    "dryonly": {"species": (replace(SO2, wet=_NO_WET), replace(SO4, wet=_NO_WET))},
    "vd008": {"species": (replace(SO2, dry="0.008 0.0 0.0 0.0 0.0"), SO4)},
}

LOG_FIELDS = [
    "timestamp",
    "batch_id",
    "hostname",
    "plant_id",
    "year_maj",
    "member_tag",
    "heat_w",
    "conv_rate",
    "status",
    "duration_seconds",
    "nc_path",
    "error_type",
    "error_msg",
]


# ==============================================================================
# run list
# ==============================================================================

def build_runs(panel_path: Path = PANEL_PATH) -> list[HYSPLITRun]:
    """
    The ten runs: a baseline for each of `BASELINE_PLANTS` (no member tag),
    then one run of `TEST_PLANT` per entry of `VARIANTS` (tagged).

    Raises `ValueError` if a plant is not in the panel for `YEAR_MAJ`, and
    `KeyError` if the panel lacks a heat column a variant names.
    """
    panel = pd.read_csv(panel_path)
    heat = panel[panel["year_maj"] == YEAR_MAJ].set_index("plant_id")

    runs = [
        HYSPLITRun(
            plant_year=PlantYear.from_panel(pid, YEAR_MAJ, panel_path),
            heat_w=float(heat.loc[pid, "heat_w"]),
            runs_dir=CHEM_RUNS_DIR,
            chem=True,
        )
        for pid in BASELINE_PLANTS
    ]
    test_plant = PlantYear.from_panel(TEST_PLANT, YEAR_MAJ, panel_path)
    runs += [
        HYSPLITRun(
            plant_year=test_plant,
            heat_w=float(heat.loc[TEST_PLANT, v.get("heat_col", "heat_w")]),
            member_tag=tag,
            runs_dir=CHEM_SENS_RUNS_DIR,
            chem=True,
            conv_rate=v.get("conv_rate", CONV_RATE),
            species=v.get("species", (SO2, SO4)),
        )
        for tag, v in VARIANTS.items()
    ]
    return runs


# ==============================================================================
# worker
# ==============================================================================

def _run_one(run: HYSPLITRun) -> dict:
    """
    Execute one run and return a dict of log fields. Status is "OK", "SKIPPED"
    or "FAIL".

    Never raises: any exception is caught and recorded as a FAIL row so a single
    bad run does not abort the batch.
    """
    t0 = time.time()
    base = {
        "plant_id": run.plant_year.plant_id,
        "year_maj": run.plant_year.year_maj,
        "member_tag": run.member_tag or "baseline",
        "heat_w": run.heat_w, "conv_rate": run.conv_rate,
        "nc_path": "", "error_type": "", "error_msg": "",
    }
    try:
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
    return f"{r['plant_id']:<10} {r['member_tag']}"


# ==============================================================================

if __name__ == "__main__":
    jobs = [(run,) for run in build_runs()]
    run_batch(jobs, _run_one, LOG_FIELDS, CHEM_SENS_LOG_PATH, _describe,
              MAX_WORKERS)
