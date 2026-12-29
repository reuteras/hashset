#!/bin/bash

[[ -d /data/clamav ]] || mkdir -p /data/clamav
[[ -d /data/output ]] || mkdir -p /data/output
[[ -d /tmp ]] || mkdir -p /tmp

echo "[+] Update apt and install tools"
DEBIAN_FRONTEND=noninteractive apt -qqq update > /dev/null 2>&1
DEBIAN_FRONTEND=noninteractive apt -qqqy install file git p7zip-full pipx sleuthkit > /dev/null 2>&1
pipx ensurepath > /dev/null 2>&1
# shellcheck disable=SC1091
source /root/.bashrc
pipx install uv > /dev/null 2>&1
uv tool install cvdupdate > /dev/null 2>&1

cd /data || exit 1
STATUS=0

echo "[+] Run script for ClamAV"
./clamav.sh || STATUS="$?"

echo "[+] Run script for Windows"
./generate-windows-hash-set.sh || STATUS="$?"

if [[ "${STATUS}" -ne 0 ]]; then
    echo "[-] One or more hash set generators failed" >&2
    exit "${STATUS}"
fi

echo "[+] Done"
