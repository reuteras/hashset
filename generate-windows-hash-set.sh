#!/bin/bash

function usage() {
    echo "$0"
    exit 1
}

CURRENT_NAME="VanillaWindowsReference"
EMPTY="d41d8cd98f00b204e9800998ecf8427e"
OUTPUT="$(pwd)/output"

if [[ "$#" -ne "0" ]]; then
    usage
fi

if ! command -v hfind > /dev/null; then
    echo "sleuthkit is not installed. Install with:"
    echo "Linux: sudo apt install -y sleuthkit"
    echo "macOS with brew: brew install sleuthkit"
    exit 1
fi

RESULT="${OUTPUT}/${CURRENT_NAME}-md5"

# Clean
function cleanup() {
    rm -f "${RESULT}.tmp"
}

trap cleanup EXIT
cleanup

echo "[+] Create hash set from VanillaWindowsReference."

if [[ -d "${CURRENT_NAME}" ]]; then
    cd "${CURRENT_NAME}" || exit
    echo "[+] Old checkout of VanillaWindowsReference exits - get updates"
    git pull --quiet || echo "[-] Could not get updates, use the old checkout" >&2
    cd .. || exit
fi

if [[ ! -d "${CURRENT_NAME}" ]]; then
    echo "[+] Clone VanillaWindowsReference repository"
    git clone --quiet --depth 1 https://github.com/AndrewRathbun/VanillaWindowsReference || exit 1
fi

[[ ! -d "${OUTPUT}" ]] && mkdir -p "${OUTPUT}"

find VanillaWindowsReference -type f -name "*.csv" -exec cat {} \; | \
    grep -vE 'C:\\(test\.csv|PsExec_IgnoreThisFile_ResearchTool\.exe)' | \
    cut -d, -f3,9 | tr -d '"' | tr ',' ' ' | \
    grep -E " [a-fA-F0-9]{32}$" | \
    grep -vi "${EMPTY}" | \
    sed -E "s/(.+) ([a-fA-F0-9]{32})$/\2 \1/" | \
    sort -u > "${RESULT}.tmp"

if [[ ! -s "${RESULT}.tmp" ]]; then
    echo "[-] No hashes found, keep the old hash set" >&2
    exit 1
fi

rm -f "${RESULT}"-*idx*
mv "${RESULT}.tmp" "${RESULT}" || exit 1
hfind -i md5sum "${RESULT}"
