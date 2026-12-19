"""
Parallel runner for the HEAT plume-rise ensemble, using the shared batch runner
in `hysplit.batch`.

Crosses every coal-fired and oil-fired plant operating in each calibration
financial year (`ENSEMBLE_YEARS`, 1977/78 to 1981/82) with the ensemble
members, running one HYSPLIT simulation per (plant, year, member). Sensible
heat is read from the panel's precomputed `heat_w_k1..k10` columns and passed
to `AnnualKernel`. The k grids are set in `1_pp_cleaning.py`: member n uses
the nth coal value for a coal-fired plant and the nth oil value for an
oil-fired plant.

Kernels are written under `ENSEMBLE_ROOT`, keeping the ensemble in its own
subtree. One CSV row per job is appended to `ENSEMBLE_LOG_PATH` (`logs/`):

    timestamp, batch_id, hostname, plant_id, year_maj, fuel_cat, member_tag,
    heat_w, status, duration_seconds, kernel_path, error_type, error_msg

Status is OK / SKIPPED (kernel existed) / FAIL. Failures do not abort the batch.
Idempotent via `AnnualKernel.already_done()`.

Author: Christopher Hockey
chrishockey2@gmail.com
December 2026
"""

from __future__ import annotations

import time
from pathlib import Path

import pandas as pd

from hysplit import AnnualKernel, PlantYear
from hysplit.batch import run_batch
from hysplit.paths import (
    ENSEMBLE_LOG_PATH,
    ENSEMBLE_ROOT,
    ENSEMBLE_YEARS,
    PANEL_PATH,
)

# ==============================================================================

# Run in parallel across 10 cores (change for your own machine)
MAX_WORKERS = 10
N_JOBS = None  # Specify a number for a test of N jobs, None for full run

LOG_FIELDS = [
    "timestamp",
    "batch_id",
    "hostname",
    "plant_id",
    "year_maj",
    "fuel_cat",
    "member_tag",
    "heat_w",
    "status",
    "duration_seconds",
    "kernel_path",
    "error_type",
    "error_msg",
]


# ==============================================================================
# job list
# ==============================================================================

def _heat_cols(df: pd.DataFrame) -> list[str]:
    """
    Panel heat columns ordered heat_w_k1, heat_w_k2, ... Sorted on the
    trailing integer rather than lexically, so k10 follows k9.
    """
    return sorted(
        (c for c in df.columns if c.startswith("heat_w_k")),
        key=lambda c: int(c.rsplit("k", 1)[1]),
    )


def _ensemble_panel(panel_path: Path = PANEL_PATH) -> pd.DataFrame:
    """
    One row per plant operating in each calibration year, sorted by
    (year_maj, plant_id) for determinism.

    Raises `RuntimeError` if the panel has no heat columns, if a calibration
    year is absent from the panel, or if any heat value is missing.
    """
    df = pd.read_csv(panel_path)
    hcols = _heat_cols(df)
    if not hcols:
        raise RuntimeError(
            f"no heat_w_k* columns in {panel_path}; rebuild the panel "
            "(1_pp_cleaning.py, 2_stack_pred.py) before running."
        )

    sub = (
        df[df["year_maj"].isin(ENSEMBLE_YEARS)]
        .drop_duplicates(subset=["plant_id", "year_maj"])
        .sort_values(["year_maj", "plant_id"])
    )

    absent = sorted(set(ENSEMBLE_YEARS) - set(sub["year_maj"]))
    if absent:
        raise RuntimeError(f"no panel rows for calibration years {absent}")

    if sub[hcols].isna().any().any():
        n_bad = int(sub[hcols].isna().any(axis=1).sum())
        raise RuntimeError(
            f"{n_bad} plant-years have a missing ensemble heat value; these "
            "would be written into EMITIMES as 'nan'."
        )
    return sub


def build_jobs(
    panel_path: Path = PANEL_PATH,
) -> list[tuple[str, int, str, int, float]]:
    """
    (plant_id, year_maj, fuel_cat, member_number, heat_w) for every plant
    operating in each calibration year crossed with every heat_w_k* column.
    member_number is 1-based to match the k1..k10 columns and tags.
    """
    sub = _ensemble_panel(panel_path)
    hcols = _heat_cols(sub)

    jobs: list[tuple[str, int, str, int, float]] = []
    for _, row in sub.iterrows():
        for k, col in enumerate(hcols, start=1):
            jobs.append((
                str(row["plant_id"]),
                int(row["year_maj"]),
                str(row["fuel_cat"]),
                k,
                float(row[col]),
            ))
    return jobs


def summarise_jobs(jobs: list[tuple[str, int, str, int, float]]) -> str:
    """
    Plant counts by calibration year and fuel, with the member and job
    totals, for a check against the expected ensemble size before launch.
    """
    df = pd.DataFrame(
        jobs, columns=["plant_id", "year_maj", "fuel_cat", "member", "heat_w"]
    )
    n_members = df["member"].nunique()
    plants = (
        df.drop_duplicates(subset=["plant_id", "year_maj"])
        .groupby(["year_maj", "fuel_cat"])
        .size()
        .unstack(fill_value=0)
    )
    plants["total"] = plants.sum(axis=1)
    return (
        f"plants per calibration year:\n{plants.to_string()}\n"
        f"{int(plants['total'].sum())} plant-years x {n_members} members "
        f"= {len(jobs)} jobs"
    )


# ==============================================================================
# worker
# ==============================================================================

def _run_one(
    plant_id: str, year_maj: int, fuel_cat: str, k_num: int, heat_w: float
) -> dict:
    """
    Run one (plant, year, member) kernel and return a dict of log fields.

    Never raises: any exception is caught and recorded as a FAIL row so a
    single bad plant-year does not abort the batch.
    """
    t0 = time.time()
    tag = f"k{k_num}"
    base = {
        "plant_id": plant_id, "year_maj": year_maj, "fuel_cat": fuel_cat,
        "member_tag": tag, "heat_w": heat_w, "kernel_path": "",
        "error_type": "", "error_msg": "",
    }
    try:
        py = PlantYear.from_panel(plant_id=plant_id, year_maj=year_maj)
        ak = AnnualKernel(
            plant_year=py, heat_w=heat_w, member_tag=tag, out_root=ENSEMBLE_ROOT
        )
        was_done = ak.already_done()
        out = ak.execute()
        base.update(status="SKIPPED" if was_done else "OK",
                    kernel_path=str(out))
    except Exception as e:                # noqa: BLE001 - log, do not abort batch
        base.update(status="FAIL", error_type=type(
            e).__name__, error_msg=str(e))
    base["duration_seconds"] = time.time() - t0
    return base


def _describe(r: dict) -> str:
    """One-line identity for the progress and failure lines."""
    return f"{r['plant_id']:<10} FY{r['year_maj']} {r['member_tag']}"


# ==============================================================================

if __name__ == "__main__":
    all_jobs = build_jobs()
    print(summarise_jobs(all_jobs))
    print(f"output: {ENSEMBLE_ROOT}\n")

    jobs = all_jobs if N_JOBS is None else all_jobs[:N_JOBS]
    run_batch(jobs, _run_one, LOG_FIELDS,
              ENSEMBLE_LOG_PATH, _describe, MAX_WORKERS)
