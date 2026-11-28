#!/bin/sh
# Finder double-click on macOS. On Linux run ./Linkgent.command.
set -eu
lg_root=$(CDPATH= cd -P "$(dirname "$0")" && pwd -P)
for lg_python in python3 /opt/homebrew/bin/python3 /usr/local/bin/python3 python; do
    lg_found=$(command -v "$lg_python" 2>/dev/null) || continue
    if [ "$(uname -s)" = Darwin ] && [ "$lg_found" = /usr/bin/python3 ] && ! xcode-select -p >/dev/null 2>&1; then
        continue
    fi
    if "$lg_found" -I -c 'import sqlite3, sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then
        exec "$lg_found" -I "$lg_root/linkgent/entry.py" studio "$@"
    fi
done

case "$(uname -s)-$(uname -m)" in
  Darwin-arm64) lg_target=aarch64-apple-darwin; lg_hash=e419bf07533bdbf48795fc793601c834dd79db57a8c49ce8e25cfe3a8639958d ;;
  Darwin-x86_64) lg_target=x86_64-apple-darwin; lg_hash=153e03197588204c04fc4c81cc4bafbfa4280222a385e4ee36a87aeec0ae63b4 ;;
  Linux-x86_64) lg_target=x86_64-unknown-linux-gnu; lg_hash=bf65ac1a0af10f92c522d91ac096c7c0a39657647b155577e7836c2cbbb4526c ;;
  Linux-aarch64) lg_target=aarch64-unknown-linux-gnu; lg_hash=14590f644805a6234ffe071154340669e38137f38e60aa9629690119704107d2 ;;
  *) echo "Please install Python 3.11+ with sqlite3 and reopen Linkgent." >&2; exit 1 ;;
esac
umask 077
if [ "$(uname -s)" = Darwin ]; then lg_runtime="$HOME/Library/Application Support/Linkgent/runtime"; else lg_runtime="${XDG_DATA_HOME:-$HOME/.local/share}/linkgent/runtime"; fi
lg_uv="$lg_runtime/uv-0.13.10-$lg_target"
if [ "${1-}" = --stop ] && [ ! -x "$lg_uv" ]; then echo "Cannot find the local Python runtime used by Linkgent." >&2; exit 1; fi
mkdir -p "$lg_runtime"
if [ ! -x "$lg_uv" ]; then
    echo "Preparing Linkgent's private Python runtime (first launch only)..." >&2
    lg_tmp=$(mktemp -d "$lg_runtime/download.XXXXXX")
    trap 'rm -rf "$lg_tmp"' EXIT HUP INT TERM
    curl --fail --location --retry 2 --proto '=https' --proto-redir '=https' \
        "https://github.com/astral-sh/uv/releases/download/0.13.10/uv-$lg_target.tar.gz" -o "$lg_tmp/uv.tgz"
    if command -v shasum >/dev/null 2>&1; then lg_actual=$(shasum -a 256 "$lg_tmp/uv.tgz"); else lg_actual=$(sha256sum "$lg_tmp/uv.tgz"); fi
    [ "${lg_actual%% *}" = "$lg_hash" ] || { echo "Runtime download checksum mismatch." >&2; exit 1; }
    tar -xOzf "$lg_tmp/uv.tgz" "uv-$lg_target/uv" > "$lg_tmp/uv"
    chmod 700 "$lg_tmp/uv"
    mv "$lg_tmp/uv" "$lg_uv"
    rm -rf "$lg_tmp"
    trap - EXIT HUP INT TERM
fi
export UV_PYTHON_INSTALL_DIR="$lg_runtime/python" UV_CACHE_DIR="$lg_runtime/cache" UV_NO_CONFIG=1
if ! lg_python=$("$lg_uv" python find --managed-python 3.12 2>/dev/null); then
    if [ "${1-}" = --stop ]; then echo "Cannot find the local Python runtime used by Linkgent." >&2; exit 1; fi
    "$lg_uv" python install --no-bin --no-registry 3.12
    lg_python=$("$lg_uv" python find --managed-python 3.12)
fi
exec "$lg_python" -I "$lg_root/linkgent/entry.py" studio "$@"
