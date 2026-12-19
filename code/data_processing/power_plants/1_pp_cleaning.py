"""
Clean power plant data to the sample of plants used in HYSPLIT simulations.

Reads the raw CEGB panel (`data/raw/cegb_panel.csv`) and resolves dual-fired
plants to a single fuel category (oil in the 1984/85 strike year, coal
otherwise), derives fuel input from electricity supplied and thermal
efficiency, and constructs the ten sensible-heat values per plant-year for
the plume-rise ensemble (HEAT_k = k_fuel x capacity_MW x 1e6, with k grids
co-indexed across coal and oil).

The sample is restricted to `year_maj` 1973 onwards, coal-fired and oil-fired
plants, and plant-years with positive fuel input. Written to
`data/intermediate/clean_cegb.csv`, the input to `2_stack_pred.py`.

Author: Christopher Hockey
chrishockey2@gmail.com
August 2026
"""

import logging
import time
from pathlib import Path

import pandas as pd

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s: %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logging.Formatter.converter = time.localtime
log = logging.getLogger(__name__)


# ==============================================================================

PROJECT_ROOT = Path(__file__).resolve().parents[3]
RAW_DIR = PROJECT_ROOT / "data" / "raw"
OUT_DIR = PROJECT_ROOT / "data" / "intermediate"
OUT_DIR.mkdir(exist_ok=True, parents=True)

FUELS = ["coal", "oil"]

# Fuel-category coefficients for HEAT ensemble runs: sensible heat per MW of
# installed capacity.
K_COAL = (0.015, 0.030, 0.045, 0.060, 0.075, 0.090, 0.105, 0.120, 0.135, 0.150)
K_OIL = (0.0165, 0.033, 0.0495, 0.066, 0.0825, 0.099, 0.1155, 0.132, 0.1485,
         0.165)

assert len(K_COAL) == len(K_OIL), (
    "Fuel grids must be co-indexed (of equal length)."
)

K_BY_FUEL = {
    "coal": K_COAL,
    "oil": K_OIL,
}

# Ensemble member selected per fuel category from the FY1977/78-1981/82
# calibration, indexed to match the `heat_w_k{n}` columns. None until the
# calibration has been run: `heat_w` is then left missing and `sim_run.py`
# refuses to start.
SELECTED_MEMBER = {
    "coal": None,
    "oil": None,
}

assert set(SELECTED_MEMBER) == set(FUELS), (
    "A member must be selected for every fuel category."
)
assert all(
    m is None or 1 <= m <= len(K_COAL) for m in SELECTED_MEMBER.values()
), "Selected members must be None or index into the k grids."


# ==============================================================================

cfpp = pd.read_csv(RAW_DIR / "cegb_panel.csv")
cfpp["fuel_cat"] = cfpp["fuel_cat"].astype(str)


# ==============================================================================
# resolve fuel categories
# ==============================================================================

# treat dual-fired plants as oil in the strike year (1984/85) and coal in all
# other years. A dual-fired plant whose secondary fuel is natural gas has no
# oil to switch to, so it stays coal in the strike year.
mask_strike = (
    cfpp["fuel_cat"].eq("df")
    & cfpp["year_maj"].eq(1984)
    & cfpp["sec_fuel"].eq("oil")
)
n_strike = mask_strike.sum()

if n_strike:
    cfpp.loc[mask_strike, "fuel_cat"] = "oil"
    log.info("Reclassified df->oil (strike 1984/85): %d rows", n_strike)

mask_coal = cfpp["fuel_cat"].eq("df")
n_coal = mask_coal.sum()

n_gas_strike = int((mask_coal & cfpp["year_maj"].eq(1984)).sum())

if n_coal:
    cfpp.loc[mask_coal, "fuel_cat"] = "coal"
    log.info(
        "Reclassified df->coal: %d rows (%d in strike year 1984/85, "
        "gas secondary fuel)", n_coal, n_gas_strike,
    )


# ==============================================================================
# construct plant-year variables
# ==============================================================================

# zero output where efficiency is missing and clamp negative output to zero.
missing_efficiency = (
    cfpp["electricity_supplied_gwh"].notna()
    & cfpp["thermal_efficiency_pct"].isna()
)
cfpp.loc[missing_efficiency, "electricity_supplied_gwh"] = 0

cfpp["electricity_supplied_gwh"] = cfpp["electricity_supplied_gwh"].clip(
    lower=0
)

cfpp = cfpp.rename(
    columns={
        "long": "plant_long",
        "lat": "plant_lat",
        "electricity_supplied_gwh": "gwh_output",
    }
)

cfpp["thermal_efficiency_prop"] = cfpp["thermal_efficiency_pct"] / 100

cfpp["fuel_input_gwh"] = (
    cfpp["gwh_output"] / cfpp["thermal_efficiency_prop"]
).where(
    cfpp["thermal_efficiency_prop"] > 0,
    0.0,
)


# ==============================================================================
# construct HEAT ensemble variables
# ==============================================================================

# sensible heat (W) per plant-year:
# HEAT_k = k_fuel × capacity_MW × 1e6.
for m in range(len(K_COAL)):
    coeff = cfpp["fuel_cat"].map(
        {fuel: grid[m] for fuel, grid in K_BY_FUEL.items()}
    )
    cfpp[f"heat_w_k{m + 1}"] = (
        coeff * cfpp["dec_gross_cap_mw_gen"] * 1e6
    )


# ==============================================================================
# select the production HEAT value
# ==============================================================================

# `heat_w` is the sensible heat passed to HYSPLIT via EMITIMES in the
# production runs: the calibration-selected member of each fuel's k grid.
# taken from the ensemble columns rather than recomputed
cfpp["heat_w"] = float("nan")

for fuel, member in SELECTED_MEMBER.items():
    if member is None:
        log.warning(
            "No member selected for %s: heat_w left missing, so the "
            "production runs cannot start.", fuel,
        )
        continue
    mask = cfpp["fuel_cat"].eq(fuel)
    cfpp.loc[mask, "heat_w"] = cfpp.loc[mask, f"heat_w_k{member}"]
    log.info(
        "Production heat for %s: k%d (k = %s)",
        fuel, member, K_BY_FUEL[fuel][member - 1],
    )


# ==============================================================================
# restrict sample to year_maj 1973 onwards and coal-fired and oil-fired plants
# ==============================================================================

cfpp_trimmed = (
    cfpp[
        (cfpp["year_maj"] >= 1973)
        & cfpp["fuel_cat"].isin(FUELS)
        & (cfpp["fuel_input_gwh"].fillna(0) > 0)
    ]
    .drop_duplicates(subset=["plant_id", "year_maj"])
    .copy()
)

log.info(
    "Plants across sample (year_maj >= 1973, coal and oil only): %d",
    cfpp_trimmed["plant_id"].nunique(),
)

# every retained plant-year needs a heat value for every ensemble member
heat_cols = [f"heat_w_k{m + 1}" for m in range(len(K_COAL))]
n_missing_heat = int(cfpp_trimmed[heat_cols].isna().any(axis=1).sum())
assert n_missing_heat == 0, (
    f"{n_missing_heat} plant-years have a missing ensemble heat value "
    "(check dec_gross_cap_mw_gen)."
)


# ==============================================================================
out_path = OUT_DIR / "clean_cegb.csv"
cfpp_trimmed.to_csv(out_path, index=False)
