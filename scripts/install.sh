#!/bin/sh
# Run in a subshell so a partial download never starts the installation.
(
    set -eu
    umask 077
    fail() { printf 'Austere: %s\n' "$*" >&2; exit 1; }
    download() {
        curl --proto '=https,file' --proto-redir '=https' -fLsS --retry 2 --connect-timeout 15 "$1" -o "$2" ||
            fail "Download failed. Check your connection and release URL, then retry."
    }

    source_url=${AUSTERE_RELEASE_URL:-https://github.com/wybiacx/Austere/releases/latest/download}
    case "$source_url" in
        https://*|file:///*) ;;
        *) fail "AUSTERE_RELEASE_URL must be an HTTPS or local file URL." ;;
    esac
    tmp=$(mktemp -d "${TMPDIR:-/tmp}/austere.XXXXXXXX")
    trap 'rm -rf "$tmp"' EXIT
    trap 'exit 1' INT HUP TERM
    download "${source_url%/}/austere.sha256" "$tmp/manifest"
    read -r expected wheel < "$tmp/manifest" || fail "Incomplete release manifest."
    printf '%s\n' "$wheel" | grep -Eq '^austere-[0-9]+\.[0-9]+\.[0-9]+-py3-none-any\.whl$' ||
        fail "Invalid wheel name."
    download "${source_url%/}/$wheel" "$tmp/$wheel"
    if command -v sha256sum >/dev/null; then
        actual=$(sha256sum < "$tmp/$wheel")
    else
        actual=$(shasum -a 256 < "$tmp/$wheel")
    fi
    [ "${actual%% *}" = "$expected" ] || fail "Wheel checksum mismatch. Installation stopped."

    if command -v uv >/dev/null; then
        uv_bin=$(command -v uv)
    else
        uv_bin="$HOME/.local/bin/uv"
        if [ ! -x "$uv_bin" ]; then
            download https://astral.sh/uv/0.10.8/install.sh "$tmp/uv.sh"
            UV_INSTALL_DIR="$HOME/.local/bin" UV_NO_MODIFY_PATH=1 sh "$tmp/uv.sh"
        fi
    fi
    "$uv_bin" tool install --no-config --python 3.12 "$tmp/$wheel" ||
        fail "Check access to Python downloads and your package index, then retry."
    bin=$("$uv_bin" tool dir --bin --no-config)
    "$bin/austere" --version
    if [ "$(command -v austere || true)" != "$bin/austere" ]; then
        "$uv_bin" tool update-shell --no-config || printf 'Add %s to PATH.\n' "$bin"
        printf 'Open a new terminal or start now with "%s/austere".\n' "$bin"
    fi
    printf 'Run austere in your project to start.\n'
)
