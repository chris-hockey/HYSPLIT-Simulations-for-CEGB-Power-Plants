"""
SO2 emission of each plant in a financial year, from fuel input and coal
sulphur content.

`so2_emissions()` returns one row per plant of a fuel category:

    coal burned (t)  = fuel input (GJ) / calorific value (GJ/t)
    SO2 emitted (t)  = coal burned x sulphur share x 2 x (1 - share in ash)

A plant burns the coal of the NCB region supplying its CEGB division
(`NCB_REGION`); divisions with no coalfield of their own take the CEGB average.
Calorific value and sulphur content by NCB region are read from `SULPHUR_PATH`.
The calorific value is net; fuel input derived from a thermal efficiency on a
gross basis overstates tonnage by roughly 4 percent.

The chemistry simulations release SO2 at a unit rate per hour, so their output
is scaled by `so2_ug_per_hr`, the annual emission spread evenly over the hours
of the financial year, to give concentrations in µg/m³.

Author: Christopher Hockey
chrishockey2@gmail.com
December 2026
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd

from .paths import PANEL_PATH, SULPHUR_PATH


# ==============================================================================

# NCB region supplying each CEGB division. Divisions absent from the map have
# no coalfield of their own (nt, st, sd and wd in FY1981/82) and take
# `DEFAULT_REGION`.
NCB_REGION = {
    "yd": "Yorkshire",
    "emd": "North Midlands",
    "wmd": "South Midlands",
    "nd": "North Eastern",
    "nw": "Western",
    "swd": "South Wales",
}
DEFAULT_REGION = "CEGB Average"

ASH_SHARE = 0.05         # share of sulphur retained in ash (assumed)
SO2_PER_S = 2.0          # molecular weight of SO2 / atomic weight of S, 64 / 32
GJ_PER_GWH = 3600.0
UG_PER_T = 1e12


# ==============================================================================

def so2_emissions(
    year_maj: int,
    fuel_cat: str = "coal",
    panel_path: Path = PANEL_PATH,
    sulphur_path: Path = SULPHUR_PATH,
) -> pd.DataFrame:
    """
    One row per `fuel_cat` plant operating in `year_maj`, sorted by plant_id:
    plant_id, plant_name, division, fuel_input_gwh, ncb_region, cv_gj_per_t,
    sulphur_pct, coal_t, so2_t, so2_ug_per_hr.

    Raises `ValueError` if no plant qualifies or an assigned NCB region has no
    row in the sulphur table.
    """
    panel = pd.read_csv(panel_path)
    plants = (
        panel[(panel["year_maj"] == year_maj) & (panel["fuel_cat"] == fuel_cat)]
        [["plant_id", "plant_name", "division", "fuel_input_gwh"]]
        .drop_duplicates(subset=["plant_id"])
        .sort_values("plant_id")
        .reset_index(drop=True)
    )
    if plants.empty:
        raise ValueError(f"no {fuel_cat} plants in FY{year_maj} in {panel_path}")

    sulphur = pd.read_csv(
        sulphur_path, header=0,
        names=["ncb_region", "cv_gj_per_t", "sulphur_pct"],
    ).dropna()

    plants["ncb_region"] = (
        plants["division"].map(NCB_REGION).fillna(DEFAULT_REGION)
    )
    plants = plants.merge(sulphur, on="ncb_region", how="left", validate="m:1")
    if plants["sulphur_pct"].isna().any():
        missing = sorted(
            plants.loc[plants["sulphur_pct"].isna(), "ncb_region"].unique()
        )
        raise ValueError(
            f"no row in {Path(sulphur_path).name} for NCB regions {missing}"
        )

    fy_hours = 24 * len(
        pd.date_range(f"{year_maj}-04-01", f"{year_maj + 1}-03-31", freq="D")
    )
    plants["coal_t"] = (
        plants["fuel_input_gwh"] * GJ_PER_GWH / plants["cv_gj_per_t"]
    )
    plants["so2_t"] = (
        plants["coal_t"] * plants["sulphur_pct"] / 100
        * SO2_PER_S * (1 - ASH_SHARE)
    )
    plants["so2_ug_per_hr"] = plants["so2_t"] * UG_PER_T / fy_hours
    return plants
