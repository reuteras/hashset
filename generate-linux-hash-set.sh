#!/bin/bash

CONF="$(dirname "$0")/conf"

function usage() {
    echo "$0 <dist> <dist version>"
    echo ""
    echo "Possible values, from the files in ${CONF}:"
    for file in "${CONF}"/*_*.conf; do
        name="$(basename "${file}" .conf)"
        echo "${name%%_*} ${name#*_}"
    done
    echo ""
    echo "Set MIRROR to use another mirror, for example:"
    echo "MIRROR=http://se.archive.ubuntu.com/ubuntu $0 ubuntu 2404"
    exit 1
}

if [[ "$#" -ne "2" ]]; then
    usage
fi

CURRENT_NAME="${1}_${2}"

if [[ ! -f "${CONF}/${CURRENT_NAME}.conf" ]]; then
    echo "No configuration available for ${1} ${2}"
    usage
fi

for tool in hfind python3 zstd; do
    if ! command -v "${tool}" > /dev/null; then
        echo "${tool} is not installed. Install dependencies with:"
        echo "Linux: sudo apt install -y python3 sleuthkit zstd"
        echo "macOS with brew: brew install python sleuthkit zstd"
        exit 1
    fi
done

STATE="$(pwd)/state/${CURRENT_NAME}"
OUTPUT="$(pwd)/output"
RESULT="${OUTPUT}/${CURRENT_NAME}-md5"
# md5 for empty file
EMPTY="d41d8cd98f00b204e9800998ecf8427e"
# Sort by bytes, which is faster and the same on all systems
export LC_ALL=C

mkdir -p "${STATE}" "${OUTPUT}" || exit 1

if [[ ! -e "${RESULT}" ]]; then
    # The hash set is gone so all packages must be read again
    rm -f "${STATE}/done"
elif [[ ! -e "${STATE}/done" ]]; then
    # Made by the old apt-mirror version, where 2204 had hashes from 20.04
    echo "[+] Keep hash set from older version as ${RESULT}.old"
    mv "${RESULT}" "${RESULT}.old" || exit 1
fi

"$(dirname "$0")/deb-md5sums.py" --mirror "${MIRROR:-}" "${CONF}/${CURRENT_NAME}.conf" "${STATE}"
STATUS="$?"
# 3 means that some packages failed. Use the rest and return the error at the end.
[[ "${STATUS}" -ne "0" && "${STATUS}" -ne "3" ]] && exit "${STATUS}"

if [[ -s "${STATE}/pending.md5" ]]; then
    echo "[+] Sort hashes"
    FILES=("${STATE}/pending.md5")
    [[ -e "${RESULT}" ]] && FILES+=("${RESULT}")
    # Sort in the output directory since /tmp can be too small
    grep -hv "^${EMPTY}" "${FILES[@]}" | sort -u -T "${OUTPUT}" > "${RESULT}.tmp"
    # grep returns 1 if there are no lines left, and more on errors
    PIPE=("${PIPESTATUS[@]}")
    [[ "${PIPE[0]}" -gt "1" || "${PIPE[1]}" -ne "0" ]] && exit 1
    mv "${RESULT}.tmp" "${RESULT}" || exit 1
    rm -f "${RESULT}"-*idx*
fi

# The hashes are saved, so mark the packages as done
cat "${STATE}/pending.done" >> "${STATE}/done" || exit 1
rm -f "${STATE}/pending.done" "${STATE}/pending.md5"

if [[ ! -e "${RESULT}-md5.idx" ]]; then
    echo "[+] Create index file for Autopsy"
    hfind -i md5sum "${RESULT}" || exit 1
fi

exit "${STATUS}"
