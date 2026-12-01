#!/bin/bash
#
# Convert monthly ERA5 GRIB files to HYSPLIT's binary ARL format.
#
# Pairs each monthly pressure-level file in data/raw/pressures with its
# geopotential-merged surface file from 2_merge_geopt.sh and runs era52arl
# (HYSPLIT's own conversion tool, included in the HYSPLIT download) using the
# reference config in configs/. Each conversion runs in a temporary working
# directory because era52arl writes fixed-name files to the cwd.
#
# Output: data/final/arl/era5_YYYY_MM.arl, plus a build log and a chk_file
# verification log per month. These are the met input to the simulations.
#
# Three optional environment variables redirect the conversion without
# touching the files above: REF_CFG (era52arl config), FINAL (output
# directory) and MONTHS (glob over YYYY_MM). The chemistry runs need hourly
# precipitation converted at 1.0 instead of 1/6 (TPP1 is a one-hour
# accumulation, as is ERA5 tp), for the months of the run plus its tail:
#
#   REF_CFG=/home/chris/htest/configs/era52arl_8lev_tp1.cfg \
#   FINAL=/home/chris/htest/data/final/arl_tp1 \
#   MONTHS='198[12]_??' bash code/data_processing/era5/3_convert_arl.sh
#
# Author: Christopher Hockey
# chrishockey2@gmail.com
# August 2026

set -euo pipefail
shopt -s nullglob

HYSPLIT_ROOT="/home/chris/opt/hysplit/hysplit.v5.4.2_RHEL9.7_public"
ERA52ARL_BIN="${HYSPLIT_ROOT}/exec/era52arl"

if [ ! -e /home/chris/htest ]; then
    ln -s /home/chris/Documents/cfpp_hysplit/HYSPLIT-Simulations-for-CEGB-Power-Plants /home/chris/htest
fi

RAW_PRESSURE="/home/chris/htest/data/raw/pressures"
MERGED_SINGLES="/home/chris/htest/data/intermediate/singles_merged"
FINAL="${FINAL:-/home/chris/htest/data/final/arl}"
BUILD_DIR="$(dirname "$(realpath "$0")")"
REF_CFG="${REF_CFG:-/home/chris/htest/configs/era52arl_8lev_reference.cfg}"

mkdir -p "$FINAL"

echo "SCRIPT: $(realpath "$0")"
echo "BUILD_DIR: $BUILD_DIR"
echo "REF_CFG: $REF_CFG"
grep -E "numlev|plev|numsfc|sfcarl" "$REF_CFG"

pl_files=("${RAW_PRESSURE}"/era5_pl_${MONTHS:-????_??}.grib)

if [ ${#pl_files[@]} -eq 0 ]; then
    echo "WARNING: no monthly pressure files found in $RAW_PRESSURE"
    exit 1
fi

for pl_path in "${pl_files[@]}"; do
    pl_file="$(basename "$pl_path")"
    year=$(echo "$pl_file" | grep -oP '\d{4}' | head -1)
    month=$(echo "$pl_file" | grep -oP '(?<=_)\d{2}(?=\.grib)')
    a_file="${MERGED_SINGLES}/era5_sfc_an_${year}_${month}_z.grib"
    out_file="${FINAL}/era5_${year}_${month}.arl"
    build_log="${FINAL}/era5_${year}_${month}_build.log"
    chk_log="${FINAL}/era5_${year}_${month}_chk.log"

    if [ ! -f "$a_file" ]; then
        echo "WARNING: no merged surface file for ${year}_${month}, skipping"
        continue
    fi

    echo "=================================================="
    echo "Converting ${year}_${month}"
    echo "PL  : $pl_path"
    echo "AUX : $a_file"
    echo "OUT : $out_file"

    rm -f "$out_file" "$build_log" "$chk_log"

    work_dir="$(mktemp -d /tmp/era52arl_work.XXXXXX)"
    cp "$REF_CFG" "$work_dir/era52arl.cfg"

    (
        cd "$work_dir"
        rm -f ERA52ARL.CFG arldata.cfg

        "$ERA52ARL_BIN" \
            -d"$work_dir/era52arl.cfg" \
            -i"$pl_path" \
            -a"$a_file" \
            -o"$out_file" \
            -v
    ) | tee "$build_log"

    printf "%s\n%s\n" "$FINAL/" "era5_${year}_${month}.arl" \
        | "$HYSPLIT_ROOT/exec/chk_file" \
        | tee "$chk_log"

    rm -rf "$work_dir"
done

echo "Conversion complete."