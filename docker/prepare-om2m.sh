#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
BUILD="$ROOT/.om2m-build"

IN_SRC="${IN_SRC:-$HOME/gitlab/om2m/org.eclipse.om2m.site.in-cse/target/products/in-cse/linux/gtk/x86_64}"
MN_SRC="${MN_SRC:-$HOME/gitlab/lab8/mncse}"

copy_cse() {
    local src="$1"
    local dst="$2"

    test -f "$src/start.sh"
    test -f "$src/configuration/config.ini"

    mkdir -p "$dst"

    tar -C "$src" \
        --exclude='./database' \
        --exclude='./log.out' \
        --exclude='./configuration/org.eclipse.osgi' \
        -cf - . | tar -C "$dst" -xf -
}

copy_cse "$IN_SRC" "$BUILD/in-cse"
copy_cse "$MN_SRC" "$BUILD/mn-cse"

# IN-CSE: Docker internal address
sed -i \
    's/^org.eclipse.om2m.cseBaseAddress=.*/org.eclipse.om2m.cseBaseAddress=in-cse/' \
    "$BUILD/in-cse/configuration/config.ini"

# MN-CSE: Docker internal address
sed -i \
    's/^org.eclipse.om2m.cseBaseAddress=.*/org.eclipse.om2m.cseBaseAddress=mn-cse/' \
    "$BUILD/mn-cse/configuration/config.ini"

# MN-CSE registers to IN-CSE through Docker network
sed -i \
    's/^org.eclipse.om2m.remoteCseAddress=.*/org.eclipse.om2m.remoteCseAddress=in-cse/' \
    "$BUILD/mn-cse/configuration/config.ini"

sed -i \
    's/^org.eclipse.om2m.remoteCsePort=.*/org.eclipse.om2m.remoteCsePort=8080/' \
    "$BUILD/mn-cse/configuration/config.ini"

echo "[OK] IN-CSE and MN-CSE build contexts prepared."
