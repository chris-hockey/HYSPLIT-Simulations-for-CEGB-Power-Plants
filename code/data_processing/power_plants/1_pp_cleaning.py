"""
Clean power plant data to the sample of plants used in HYSPLIT simulations.

Reads the raw CEGB panel (`data/raw/cegb_panel.csv`) and resolves dual-fired
plants to a single fuel category (oil in the 1984/85 strike year if the
secondary fuel is oil, coal otherwise), derives fuel input from electricity
supplied and thermal efficiency, and sets the sensible heat per plant-year
for plume rise (HEAT = k_fuel x capacity_MW x 1e6).

The sample is restricted to `year_maj` 1973 to 1987, coal-fired and oil-fired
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

# First and last `year_maj` simulated: FY1973/74 to FY1987/88.
YEAR_MAJ_RANGE = (1973, 1987)

# Sensible heat as a share of installed capacity, by fuel category.
K_BY_FUEL = {
    "coal": 0.135,
    "oil": 0.150,
}

assert set(K_BY_FUEL) == set(FUELS), (
    "A heat share must be set for every fuel category."
)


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
# construct the HEAT variable
# ==============================================================================

# sensible heat (W) per plant-year, passed to HYSPLIT via EMITIMES:
# HEAT = k_fuel × capacity_MW × 1e6.
cfpp["heat_w"] = (
    cfpp["fuel_cat"].map(K_BY_FUEL) * cfpp["dec_gross_cap_mw_gen"] * 1e6
)


# ==============================================================================
# restrict sample to year_maj 1973 to 1987 and coal and oil only
# ==============================================================================

cfpp_trimmed = (
    cfpp[
        cfpp["year_maj"].between(*YEAR_MAJ_RANGE)
        & cfpp["fuel_cat"].isin(FUELS)
        & (cfpp["fuel_input_gwh"].fillna(0) > 0)
    ]
    .drop_duplicates(subset=["plant_id", "year_maj"])
    .copy()
)

log.info(
    "Sample (year_maj %d to %d, coal and oil only): %d plants, "
    "%d plant-years",
    *YEAR_MAJ_RANGE, cfpp_trimmed["plant_id"].nunique(), len(cfpp_trimmed),
)

no_heat = cfpp_trimmed.loc[cfpp_trimmed["heat_w"].isna(), "plant_id"]
if not no_heat.empty:
    raise ValueError(
        f"{len(no_heat)} retained plant-years have no heat_w (missing "
        f"capacity): {sorted(no_heat.unique())}"
    )


# ==============================================================================
out_path = OUT_DIR / "clean_cegb.csv"
cfpp_trimmed.to_csv(out_path, index=False)
