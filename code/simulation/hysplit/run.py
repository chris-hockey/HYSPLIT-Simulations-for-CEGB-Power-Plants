"""
`HYSPLITRun` is a class of object that represents one HYSPLIT concentration
simulation: one plant emitting over one financial year, 00Z 1 April `year_maj`
to 00Z 1 April `year_maj + 1`.

`HYSPLITRun` is constructed from a `PlantYear` plus an optional sensible heat
`heat_w` (watts) and an optional `member_tag` (e.g. "k4") that suffixes the
run directory and output filenames to keep ensemble members apart. From these,
it derives the run directory, the cdump and NetCDF output paths, the emission
duration `emit_hrs` (8760hr, or 8784hr when the FY spans a leap February) and
the total duration `run_hrs = emit_hrs + TAIL_HRS`, the tail letting the final
particle cohort clear the domain.

The release is continuous at unit rate (1.0 mass/hr) for the whole FY;
concentrations are averaged every `SAMPLE_HRS` (24 h), giving ~368 daily-mean
records in one cdump (365 emission days plus the tail), which is converted to
NetCDF (.nc).

`_write_control()` writes CONTROL: start time, source location and stack
height, run duration, the ~13 monthly ERA5 ARL met files (declared as "1 grid,
n files", raising the per-grid cap from 12 to 128), the output concentration
grid, and the sampling schedule.

`_write_setup_cfg()` writes the SETUP.CFG namelist (particle counts,
dispersion options) and ASCDATA.CFG. Boundary-layer stability is derived from
the wind and temperature profiles (KBLS=2) since ERA5 provides surface fluxes
only as accumulations. When `heat_w` is not None it adds `PLRISE = 1` and
`EFILE = 'EMITIMES'`.

`_write_emitimes()` (only when `heat_w` is not None) writes one FY-long
release record at the physical stack height carrying `heat_w`, so HYSPLIT
applies Briggs plume rise on top of the stack; the CONTROL emission rate and
duration are zeroed so the two mechanisms do not double-count. `heat_w = None`
is the baseline: emission from CONTROL at stack height with no plume rise.
`heat_w = 0.0` is the equivalent zero-rise member via EMITIMES (k1).

`execute()` writes the config files, runs `hycs_std`, verifies the log
contains "Complete Hysplit", and converts the cdump to NetCDF with `con2cdf4`.
Idempotent: returns immediately if a non-empty NetCDF already exists.

`hycs_std` (the dispersion model itself) and `con2cdf4` (the binary-cdump to
NetCDF converter) are both executables from the HYSPLIT installation, found in
`paths.py` as 'HYCS_STD' and 'CON2CDF4'.

`chem=True` replaces the passive tracer with sulphur dioxide and sulphate. SO2
is released at unit rate, deposits, and converts to SO4 at `CONV_RATE` per hour
(ICHEM=2, both species on one particle, rate written to CHEMRATE.TXT); SO4
deposits as a fine particle. Removal and conversion are first-order, so
concentrations stay linear in the emission rate and the unit release is still
scaled afterwards. The cdump then holds two fields, per unit SO2 emission. Wet
deposition reads precipitation, so these runs take their meteorology from
`ARL_TP1_DIR`.

Author: Christopher Hockey
chrishockey2@gmail.com
August 2026
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from .paths import (
    ARL_DIR,
    ARL_TP1_DIR,
    BDYFILES_DIR,
    CON2CDF4,
    CONV_MASS,
    CONV_RATE,
    GRID_CENTRE,
    GRID_SPACING,
    GRID_SPAN,
    HYCS_STD,
    MAXPAR,
    NUMPAR,
    OUTPUT_HT_M,
    RUNS_DIR,
    SAMPLE_HRS,
    TAIL_HRS,
)
from .plant import PlantYear

# HYSPLIT compilation limit for the 1-grid-N-files CONTROL format.
_MAX_FILES_PER_GRID = 128


@dataclass(frozen=True)
class Pollutant:
    """
    One CONTROL pollutant: identifier, unit emission rate, and the three
    deposition lines that differ by species (HYSPLIT User's Guide S314, lines
    27-29). The defaults switch all deposition off.

    `particle`: diameter (um), density (g/cc), shape; any zero means a gas.
    `dry`: deposition velocity (m/s), molecular weight (g/mol), surface
           reactivity ratio, diffusivity ratio, effective Henry's constant. A
           zero velocity with the other fields set selects the resistance
           method.
    `wet`: actual Henry's constant (M/atm, gases), in-cloud and below-cloud
           scavenging coefficients (1/s, particles).
    """
    name: str
    rate: float
    particle: str = "0.0 0.0 0.0"
    dry: str = "0.0 0.0 0.0 0.0 0.0"
    wet: str = "0.0 0.0 0.0"


TRACER = Pollutant("TEST", 1.0)

# Gas. Dry deposition by the resistance method (Wesely 1989) and wet removal
# by Henry's law, with the SO2 values of Chai et al. (2023, ACP 23, 12907).
SO2 = Pollutant(
    "SO2", 1.0,
    dry="0.0 64.0 0.0 1.9 1.0E+05",
    wet="1.24 0.0 0.0",
)

# Fine particle formed from SO2, never emitted: 0.5 um, 1.8 g/cc. The explicit
# 0.001 m/s deposition velocity replaces the Stokes settling velocity (S314);
# wet scavenging is the guide's suggested 8.0E-05 1/s in and below cloud.
SO4 = Pollutant(
    "SO4", 0.0,
    particle="0.5 1.8 1.0",
    dry="0.001 0.0 0.0 0.0 0.0",
    wet="0.0 8.0E-05 8.0E-05",
)


# ==============================================================================

def _arl_filename(year: int, month: int) -> str:
    return f"era5_{year}_{month:02d}.arl"


def _fy_bounds(year_maj: int) -> tuple[datetime, datetime]:
    """Financial year as 1 Apr year_maj 00Z, 1 Apr year_maj+1 00Z."""
    return datetime(year_maj, 4, 1), datetime(year_maj + 1, 4, 1)


def _fy_emit_hours(year_maj: int) -> int:
    """Hours in the FY (8760, or 8784 if spanning a leap Feb)."""
    start, end = _fy_bounds(year_maj)
    return int((end - start).total_seconds() // 3600)


def _months_covering(start: datetime, hours: int) -> list[tuple[int, int]]:
    """
    (year, month) pairs for each calendar month touched by [start, start+hours].
    """
    end = start + timedelta(hours=hours)
    months: list[tuple[int, int]] = []
    cur = start.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    while cur <= end:
        months.append((cur.year, cur.month))
        if cur.month == 12:
            cur = cur.replace(year=cur.year + 1, month=1)
        else:
            cur = cur.replace(month=cur.month + 1)
    return months


@dataclass
class HYSPLITRun:
    """
    One HYSPLIT concentration simulation covering a full Apr-Mar financial
    year.

    Emits continuously at unit rate from 00Z on 1 April
    `plant_year.year_maj` through 00Z on 1 April `plant_year.year_maj + 1`,
    then tracks `TAIL_HRS` more hours. Produces one cdump file with ~368
    daily-mean concentration records, covering emission plus tail.

    `heat_w`: sensible heat in watts (None = baseline, no EMITIMES/plume rise).
    `member_tag`: path suffix identifying the ensemble member, e.g. "k4" (useful
                  when doing the ensemble exercise).
    `chem`: simulate SO2 and SO4 with deposition and first-order conversion
            instead of the passive tracer.
    `conv_rate`: fraction of SO2 converted to SO4 per hour (chemistry runs).
    `species`: the two chemistry pollutants, emitted first and product second.
               The default carries the production deposition settings; pass
               modified copies to vary them.
    """
    plant_year: PlantYear
    heat_w:     float | None = None
    member_tag: str | None = None
    runs_dir:   Path = RUNS_DIR   # output root for this run's directory
    chem:       bool = False
    conv_rate:  float = CONV_RATE
    species:    tuple[Pollutant, Pollutant] = (SO2, SO4)
    cdump_path: Path = field(init=False, repr=False)
    nc_path:    Path = field(init=False, repr=False)
    run_dir:    Path = field(init=False, repr=False)
    emit_hrs:   int = field(init=False, repr=False)
    run_hrs:    int = field(init=False, repr=False)

    def __post_init__(self) -> None:
        py = self.plant_year
        self.emit_hrs = _fy_emit_hours(py.year_maj)
        self.run_hrs = self.emit_hrs + TAIL_HRS

        suffix = f"_{self.member_tag}" if self.member_tag else ""
        self.run_dir = self.runs_dir / f"{py.plant_id}_{py.year_maj}{suffix}"
        base = f"cdump_{py.plant_id}_{py.year_maj}{suffix}"
        self.cdump_path = self.run_dir / base
        self.nc_path = self.cdump_path.with_suffix(".nc")

    @property
    def _use_emitimes(self) -> bool:
        # A heat value (including 0.0) means emit via EMITIMES with plume rise
        # active; None means release from stack height (a value of 0.0 also does
        # this).
        return self.heat_w is not None

    @property
    def pollutants(self) -> tuple[Pollutant, ...]:
        # CONTROL order; CHEMRATE.TXT converts the first into the second.
        return self.species if self.chem else (TRACER,)

    # config writers:
    def _write_setup_cfg(self) -> None:
        """
        SETUP.CFG namelist and ASCDATA.CFG; adds plume-rise keys if heated.
        """
        lines = [
            "&SETUP",
            f"NUMPAR = {NUMPAR},",
            f"MAXPAR = {MAXPAR},",
            "INITD = 0,",
            "KHMAX = 9999,",
            "DELT = 0.0,",
            "KDEF = 0,",
            "KBLS = 2,",    # Stability from wind/temperature profiles rather
                            # than surface fluxes, which ERA5 provides only as
                            # accumulations and which era52arl does not carry
                            # into the ARL files.
        ]
        if self.chem:
            # Linear species 1 -> 2 conversion with both species carried on
            # the same particle; HYSPLIT reads the rate from CHEMRATE.TXT.
            lines += ["ICHEM = 2,", "MAXDIM = 2,"]
            (self.run_dir / "CHEMRATE.TXT").write_text(
                f"1 2 {self.conv_rate} {CONV_MASS}\n"
            )
        if self._use_emitimes:
            # Briggs plume rise, driven by the EMITIMES Heat column.
            lines += ["PLRISE = 1,", "EFILE = 'EMITIMES',"]
        lines.append("/")   # single closing slash, AFTER PLRISE/EFILE
        (self.run_dir / "SETUP.CFG").write_text("\n".join(lines) + "\n")

        if not BDYFILES_DIR.is_dir():
            raise FileNotFoundError(f"bdyfiles not found at {BDYFILES_DIR}")

        (self.run_dir / "ASCDATA.CFG").write_text(
            "-90.0  -180.0  lat/lon of lower left corner (last record in file)\n"
            "1.0     1.0    lat/lon spacing in degrees between data points\n"
            "180     360    lat/lon number of data points\n"
            "2              default land use category\n"
            "0.2            default roughness length (meters)\n"
            f"'{BDYFILES_DIR}/' directory location of data files\n"
        )

    def _write_emitimes(self) -> None:
        """
        Continuous unit-rate release for the whole FY, carrying sensible heat.

        One source -> one data record per pollutant, in CONTROL order. `Hgt` is
        the physical stack height (Briggs rise is added on top); `Rate` is the
        pollutant's unit mass rate (1.0, or 0.0 for SO4, which only forms in
        the air) so mass is injected into the buoyant plume; `Heat` is in watts.
        The release duration is packed as HHmm (hours then two-digit minutes),
        and the cycle-header duration covers the full run (emission + tail) so
        the cycle never expires mid-simulation.
        """
        py = self.plant_year
        start, _ = _fy_bounds(py.year_maj)
        yy, mm, dd, hh = start.year, start.month, start.day, start.hour

        dur_hhmm = f"{self.emit_hrs:d}00"  # e.g. 8760 h -> "876000"
        cycle_valid_hrs = self.run_hrs     # covers emission + 72hr tail at end
        # of year
        lines = [
            "YYYY MM DD HH    DURATION(HHHH) #RECORDS",
            "YYYY MM DD HH MM DURATION(HHMM) LAT LON HGT(m) RATE(/h) AREA(m2) HEAT(W)",
            f"{yy:04d} {mm:02d} {dd:02d} {hh:02d} {cycle_valid_hrs:d} "
            f"{len(self.pollutants)}",
        ]
        lines += [
            f"{yy:04d} {mm:02d} {dd:02d} {hh:02d} 00 {dur_hhmm} "
            f"{py.lat:.4f} {py.lon:.4f} {py.stack_ht_m:.1f} "
            f"{p.rate} 0.0 {self.heat_w:.1f}"
            for p in self.pollutants
        ]
        (self.run_dir / "EMITIMES").write_text("\n".join(lines) + "\n")

    def _write_control(self) -> None:
        """
        CONTROL: source, met files, concentration grid and sampling.

        Raises `RuntimeError` if the FY needs more ARL files than HYSPLIT's
        per-grid compilation limit allows.
        """
        py = self.plant_year
        start, _ = _fy_bounds(py.year_maj)
        yy, mm, dd, hh = start.year % 100, start.month, start.day, start.hour

        months = _months_covering(start, self.run_hrs)
        n_files = len(months)

        # An FY run needs ~13 ARL files; the default (one-number) CONTROL
        # format caps at 12, producing "DEFGRID limit" at runtime. The two-
        # number form declares "1 grid, n_files files" and raises the
        # per-grid cap to 128. All files share the same ARL_DIR, but the
        # format still requires one (dir, filename) pair per file.
        if n_files > _MAX_FILES_PER_GRID:
            raise RuntimeError(
                f"{n_files} ARL files needed for FY{py.year_maj}, "
                f"exceeds HYSPLIT compilation limit of "
                f"{_MAX_FILES_PER_GRID} per grid."
            )
        grid_header = f"1 {n_files}"
        arl_dir = ARL_TP1_DIR if self.chem else ARL_DIR
        if self.chem and not arl_dir.is_dir():
            raise FileNotFoundError(
                f"{arl_dir} not found; build it with 3_convert_arl.sh and "
                "configs/era52arl_8lev_tp1.cfg (see the script header)."
            )
        met_block = "\n".join(
            f"{arl_dir}/\n{_arl_filename(y, m)}"
            for y, m in months
        )

        # With EMITIMES, the CONTROL emission rate AND duration are zeroed so
        # the two mechanisms do not double-count; the EMITIMES record supplies
        # the actual (unit) release. Baseline runs emit from CONTROL directly.
        emit_dur = "0" if self._use_emitimes else f"{self.emit_hrs}"
        pollutant_block = [
            line
            for p in self.pollutants
            for line in (
                p.name,
                "0.0" if self._use_emitimes else f"{p.rate}",  # emission rate
                emit_dur,                                      # release hours
                f"{yy:02d} {mm:02d} {dd:02d} {hh:02d} 00",     # emission start
            )
        ]
        # one definition per pollutant, in the same order (S314)
        deposition_block = [
            line
            for p in self.pollutants
            for line in (p.particle, p.dry, p.wet, "0.0", "0.0")
        ]

        lines = [
            f"{yy:02d} {mm:02d} {dd:02d} {hh:02d}",
            "1",
            f"{py.lat} {py.lon} {py.stack_ht_m}",
            f"{self.run_hrs}",
            "0",
            "10000.0",
            grid_header,
            met_block,
            f"{len(self.pollutants)}",
            *pollutant_block,
            "1",
            f"{GRID_CENTRE[0]} {GRID_CENTRE[1]}",
            f"{GRID_SPACING[0]} {GRID_SPACING[1]}",
            f"{GRID_SPAN[0]} {GRID_SPAN[1]}",
            f"{self.run_dir}/",
            self.cdump_path.name,
            "1",
            f"{OUTPUT_HT_M}",
            "00 00 00 00 00",                         # sample start = sim start
            "00 00 00 00 00",                         # sample stop  = sim end
            f"00 {SAMPLE_HRS:02d} 00",                # daily averages
            f"{len(self.pollutants)}",
            *deposition_block,
        ]
        (self.run_dir / "CONTROL").write_text("\n".join(lines) + "\n")

    # execution:
    def execute(self) -> None:
        """
        Write config files, run hycs_std, and convert cdump to NetCDF.
        Idempotent: returns immediately if the NetCDF already exists
        and is non-empty.

        Raises `RuntimeError` if the HYSPLIT log does not report
        "Complete Hysplit", or if `con2cdf4` exits non-zero.
        """
        if self.nc_path.exists() and self.nc_path.stat().st_size > 0:
            return

        self.run_dir.mkdir(parents=True, exist_ok=True)
        self._write_setup_cfg()
        self._write_control()
        if self._use_emitimes:
            self._write_emitimes()

        log_path = self.run_dir / "run.log"
        with open(log_path, "w") as log:
            subprocess.run(
                [str(HYCS_STD)],
                cwd=self.run_dir,
                stdout=log,
                stderr=log,
            )

        if "Complete Hysplit" not in log_path.read_text():
            raise RuntimeError(
                f"HYSPLIT failed for {self.tag}\n"
                f"Check log: {log_path}"
            )

        try:
            subprocess.run(
                [str(CON2CDF4), str(self.cdump_path), str(self.nc_path)],
                check=True,
                capture_output=True,
            )
        except subprocess.CalledProcessError as e:
            raise RuntimeError(
                f"con2cdf4 failed for {self.tag}\n"
                f"Check log: {log_path}"
            ) from e

    @property
    def tag(self) -> str:
        py = self.plant_year
        yy_next = (py.year_maj + 1) % 100
        member = f" [{self.member_tag}]" if self.member_tag else ""
        return f"{py.plant_id} FY{py.year_maj}/{yy_next:02d}{member}"
