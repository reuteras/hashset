#!/bin/bash

EMPTY="d41d8cd98f00b204e9800998ecf8427e"
# Directory for databases and output, /data is used in Docker
DATA="${DATA:-/data}"
RESULT="${DATA}/output/ClamAV-md5"

function fail() {
    echo "[-] $1" >&2
    exit 1
}

WORK="$(mktemp -d)" || exit 1
trap 'rm -rf "${WORK}"' EXIT

echo "[+] Configure and update ClamAV cvd"
cvd config set --dbdir "${DATA}/clamav"
cvd update > /dev/null || fail "Could not update the ClamAV databases"

echo "[+] Extract files from ClamAV cvd files"
cd "${WORK}" || exit 1
for name in daily main; do
    7z x "${DATA}/clamav/${name}.cvd" > /dev/null || fail "Could not extract ${name}.cvd"
    tar xf "${name}" || fail "Could not extract ${name}"
done

echo "[+] Extract md5 sums from ClamAV databases"
# The hsb files also have SHA-1 and SHA-256, which can't be in a md5 hash set
awk -F: -v empty="${EMPTY}" 'length($1) == 32 && $1 != empty {print $1}' \
    main.hdb main.hsb daily.hdb daily.hsb > ClamAV-md5 || fail "Could not read the ClamAV databases"
[[ -s ClamAV-md5 ]] || fail "No md5 sums in the ClamAV databases"

# Only replace the old hash set when there is a new one
rm -f "${RESULT}"*
mv ClamAV-md5 "${RESULT}" || exit 1

echo "[+] Create index files from ClamAV databases for Autopsy"
cd "${DATA}/output" || exit 1
hfind -i md5sum ClamAV-md5 > /dev/null || fail "Could not create index"
