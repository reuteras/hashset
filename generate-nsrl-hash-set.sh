#!/bin/bash

function usage() {
    echo "$0 <set>"
    echo "Possible values for set:"
    echo "modern  - applications from 2015 to present"
    echo "legacy  - applications from 2014 and earlier"
    echo "android"
    echo "ios"
    echo ""
    echo "Set NSRL_VERSION to use another version than the latest, for example:"
    echo "NSRL_VERSION=2026.12.1 $0 modern"
    exit 1
}

case "${1}" in
    modern | legacy | android | ios) SET="${1}_minimal" ;;
    *) usage ;;
esac
[[ "$#" -ne "1" ]] && usage

for tool in curl hfind shasum sqlite3 unzip; do
    if ! command -v "${tool}" > /dev/null; then
        echo "${tool} is not installed. Install dependencies with:"
        echo "Linux: sudo apt install -y curl perl sleuthkit sqlite3 unzip"
        echo "macOS with brew: brew install sleuthkit"
        exit 1
    fi
done

PAGE="https://www.nist.gov/itl/ssd/software-quality-group/national-software-reference-library-nsrl/nsrl-download/current-rds"
BASE_URL="https://s3.amazonaws.com/rds.nsrl.nist.gov/RDS"
WORK="$(pwd)/nsrl"
OUTPUT="$(pwd)/output"
DB="${WORK}/${SET}.db"
RESULT="${OUTPUT}/nsrl_${SET}-md5"
# md5 for empty file
EMPTY="d41d8cd98f00b204e9800998ecf8427e"
# Sort by bytes, which is faster and the same on all systems
export LC_ALL=C

function fail() {
    echo "$1" >&2
    exit 1
}

# Download a zip file, continue if there is a partial download, and check it
function download() {
    local name="$1" url expected actual
    url="${BASE_URL}/rds_$(echo "${name}" | cut -d_ -f2)/${name}.zip"
    expected="$(curl -fsSL --retry 5 "${url}.sha" | grep -oE '[0-9a-fA-F]{40}' | tr 'A-F' 'a-f')"
    [[ -z "${expected}" ]] && fail "Could not get checksum for ${name}.zip"
    echo "[+] Download ${name}.zip"
    # curl fails if the file is complete already, so let the checksum decide
    curl -fL --retry 5 -C - --no-progress-meter -o "${WORK}/${name}.zip" "${url}"
    actual="$(shasum -a 1 "${WORK}/${name}.zip" | cut -d' ' -f1)"
    if [[ "${actual}" != "${expected}" ]]; then
        fail "Wrong checksum for ${WORK}/${name}.zip. Run again to continue, or remove the file to start over."
    fi
}

function db_version() {
    [[ -f "${DB}" ]] && sqlite3 "${DB}" "SELECT version FROM VERSION ORDER BY version DESC LIMIT 1;"
}

mkdir -p "${WORK}" "${OUTPUT}" || exit 1

VERSION="${NSRL_VERSION:-}"
if [[ -z "${VERSION}" ]]; then
    VERSION="$(curl -fsSL --retry 5 "${PAGE}" | grep -oE 'rds_[0-9]{4}\.[0-9]{2}\.[0-9]+' | cut -d_ -f2 | sort -u | tail -1)"
    [[ -z "${VERSION}" ]] && fail "Could not find the latest version, set NSRL_VERSION"
fi
echo "[+] Use NSRL RDS version ${VERSION}"

# A full database is published once a year and is followed by deltas. This file
# lists what is needed, in order.
PARTS=()
while read -r part; do
    PARTS+=("${part}")
done < <(curl -fsSL --retry 5 "${BASE_URL}/rds_${VERSION}/dbhashes.txt" | tr -d '\r' |
    grep -oE "[0-9]+\. RDS_[0-9.]+_${SET}(_delta\.sql|\.db)" | sed -E 's/^[0-9]+\. //')
[[ "${PARTS[0]}" != *.db ]] && fail "Could not find what to download for ${SET} version ${VERSION}"

# Find the parts that the local database already has
NEXT=0
CURRENT="$(db_version)"
for i in "${!PARTS[@]}"; do
    [[ -n "${CURRENT}" && "${PARTS[${i}]}" == "RDS_${CURRENT}_"* ]] && NEXT=$((i + 1))
done

# The index shows that the hash set is up to date, so remove it before changes
[[ "${NEXT}" -lt "${#PARTS[@]}" ]] && rm -f "${RESULT}"-*idx*

for ((i = NEXT; i < ${#PARTS[@]}; i++)); do
    name="${PARTS[${i}]%.*}"
    download "${name}"
    if [[ "${i}" -eq "0" ]]; then
        echo "[+] Unpack database"
        rm -f "${DB}"
        unzip -p "${WORK}/${name}.zip" "*/${name}.db" > "${DB}.tmp" || fail "Could not unpack ${name}.zip"
        mv "${DB}.tmp" "${DB}" || exit 1
    else
        echo "[+] Apply ${name}"
        # Each delta is one transaction, so it is applied completely or not at all
        unzip -p "${WORK}/${name}.zip" "*/${name}.sql" | sqlite3 -bail "${DB}" || fail "Could not apply ${name}"
    fi
    [[ "$(db_version)" != "$(echo "${name}" | cut -d_ -f2)" ]] && fail "Wrong version in database after ${name}"
    rm -f "${WORK}/${name}.zip"
done

if [[ "${NEXT}" -eq "${#PARTS[@]}" && -e "${RESULT}-md5.idx" ]]; then
    echo "[+] Hash set is already up to date"
    exit 0
fi

echo "[+] Export and sort hashes"
# Keep one file name for each hash, since many files have a lot of names.
# Sort in the output directory since /tmp can be too small.
sqlite3 -bail -noheader -list "${DB}" \
    "SELECT lower(md5) || '  ' || replace(replace(file_name, char(10), ' '), char(13), ' ') FROM FILE;" |
    grep -av "^${EMPTY}" | sort -u -k1,1 -T "${OUTPUT}" > "${RESULT}.tmp"
PIPE=("${PIPESTATUS[@]}")
[[ "${PIPE[0]}" -ne "0" || "${PIPE[1]}" -ne "0" || "${PIPE[2]}" -ne "0" ]] && fail "Could not export hashes"
rm -f "${RESULT}"-*idx*
mv "${RESULT}.tmp" "${RESULT}" || exit 1

echo "[+] Create index file for Autopsy"
hfind -i md5sum "${RESULT}" || exit 1
