"""
Read a daily cdump and sample it at point receptors.

`map_points_to_cells()` assigns each (lon, lat) point to the output grid cell
containing it. `load_daily_grid()` opens one species of a cdump NetCDF on a
clean calendar-date axis restricted to the financial year.
`monthly_station_means()` combines the two: the monthly mean of one species at
each point's cell.

Both are the functions of `analysis/ensemble_runs/1_ensemble_treatment.py`,
which keeps its own copies; the only change is that the species is an argument
here.

Author: Christopher Hockey
chrishockey2@gmail.com
November 2026
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import xarray as xr

from .paths import SAMPLE_HRS


# ==============================================================================

def map_points_to_cells(
    lons: np.ndarray,
    lats: np.ndarray,
    grid_lats: np.ndarray,
    grid_lons: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """
    Assign each (lon, lat) point to the 0.05° grid cell whose bounding box
    contains it. Returns (lat_idx, lon_idx, in_domain), index arrays into the
    grid's *original* axes (lat axis may be stored descending).
    """
    lats_asc = np.sort(grid_lats)
    lons_asc = np.sort(grid_lons)
    lat_step = float(lats_asc[1] - lats_asc[0])
    lon_step = float(lons_asc[1] - lons_asc[0])
    lat_edges = np.append(lats_asc - lat_step / 2.0,
                          lats_asc[-1] + lat_step / 2.0)
    lon_edges = np.append(lons_asc - lon_step / 2.0,
                          lons_asc[-1] + lon_step / 2.0)

    lat_idx_asc = np.searchsorted(lat_edges, lats, side="right") - 1
    lon_idx_asc = np.searchsorted(lon_edges, lons, side="right") - 1

    in_domain = (
        (lat_idx_asc >= 0) & (lat_idx_asc < len(grid_lats))
        & (lon_idx_asc >= 0) & (lon_idx_asc < len(grid_lons))
    )
    if grid_lats[0] > grid_lats[-1]:                    # descending lat axis
        lat_idx = np.where(in_domain, len(grid_lats) - 1 - lat_idx_asc, 0)
    else:
        lat_idx = np.where(in_domain, lat_idx_asc, 0)
    lon_idx = np.where(in_domain, lon_idx_asc, 0)
    return lat_idx, lon_idx, in_domain


def load_daily_grid(
    cdump_nc: Path,
    year_maj: int,
    species: str,
    sample_hrs: int = SAMPLE_HRS,
) -> xr.DataArray:
    """
    Open a daily cdump and return `species`(date, latitude, longitude) on a
    clean calendar-date axis, restricted to the financial year (the ~72h tail
    is dropped).

    `species` is the CONTROL pollutant identifier. HYSPLIT pads identifiers to
    four characters, so the NetCDF variable is matched on its stripped name.
    HYSPLIT's con2cdf4 tool stamps the window END and CONTROL's 2-digit year
    can put the century wrong, therefore both are corrected.

    Raises `KeyError` if the cdump holds no such species.
    """
    ds = xr.open_dataset(Path(cdump_nc))
    names = {str(v).strip(): v for v in ds.data_vars}
    if species not in names:
        raise KeyError(
            f"no '{species}' in {Path(cdump_nc).name}; "
            f"variables are {sorted(names)}"
        )
    conc = ds[names[species]].isel(levels=0)

    mid = conc["time"] - np.timedelta64(sample_hrs // 2, "h")
    stamped_year = mid.dt.year.values
    year_shift = int(stamped_year.min()) - year_maj
    dates = pd.to_datetime({
        "year":  stamped_year - year_shift,
        "month": mid.dt.month.values,
        "day":   mid.dt.day.values,
    }).values.astype("datetime64[D]")

    conc = conc.rename({"time": "date"}).assign_coords(
        date=("date", dates)).load()
    ds.close()

    start = np.datetime64(f"{year_maj:04d}-04-01")
    end = np.datetime64(f"{year_maj + 1:04d}-04-01")
    keep = (conc["date"].values >= start) & (conc["date"].values < end)
    return conc.isel(date=np.flatnonzero(keep))


def monthly_station_means(
    cdump_nc: Path,
    year_maj: int,
    species: str,
    lons: np.ndarray,
    lats: np.ndarray,
) -> np.ndarray:
    """
    Monthly mean of `species` at the grid cell containing each (lon, lat)
    point, as a (12, n_points) array indexed by calendar month - 1. Negative
    concentrations are set to zero; points outside the grid are NaN.

    Raises `ValueError` if the cdump does not hold one record per day of the
    financial year.
    """
    da = load_daily_grid(cdump_nc, year_maj, species)
    fy_days = pd.date_range(
        f"{year_maj}-04-01", f"{year_maj + 1}-03-31", freq="D"
    )
    if da.sizes["date"] != len(fy_days):
        raise ValueError(
            f"{species}: {da.sizes['date']} daily records in "
            f"{Path(cdump_nc).name}, expected {len(fy_days)}"
        )

    lat_idx, lon_idx, in_domain = map_points_to_cells(
        lons, lats, da["latitude"].values, da["longitude"].values
    )
    samp = da.values[:, lat_idx, lon_idx]  # (days, point)
    np.clip(samp, 0.0, None, out=samp)     # drop negatives

    mmean = np.zeros((12, len(lons)))
    np.add.at(mmean, pd.DatetimeIndex(da["date"].values).month.values - 1, samp)
    mmean /= np.bincount(fy_days.month.values - 1, minlength=12)[:, None]
    mmean[:, ~in_domain] = np.nan
    return mmean
