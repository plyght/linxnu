set -eu
mkdir -p build/roots
file=build/roots/alpine.tar.gz
sha=36091efacd083c1cf5a8c837272530bff4fc72db1fbfdef559f52de0d890bca4
if [ ! -f "$file" ]; then
    tmp=$(mktemp build/roots/download.XXXXXXXX)
    trap 'rm -f "$tmp"' 0
    trap 'exit 1' HUP INT TERM
    curl -q -fsSL --proto '=https' --max-time 90 --retry 2 \
        https://dl-cdn.alpinelinux.org/alpine/v3.22/releases/aarch64/alpine-minirootfs-3.22.8-aarch64.tar.gz -o "$tmp"
    printf '%s  %s\n' "$sha" "$tmp" | shasum -a 256 -c -
    mv "$tmp" "$file"
fi
printf '%s  %s\n' "$sha" "$file" | shasum -a 256 -c -
