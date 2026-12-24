set -eu

package=c833be48abfa16bc19c4966ec93e289ff1ce5d2f1476cad3a57bd105378cd15c
image=7d93682be37cf6ed46699f6fff546b80bf133cf8ec342c2d04bc23387f78bc34
mirror=https://deb.debian.org/debian/pool/main/b/busybox/busybox-static_1.37.0-6+b9_arm64.deb
snapshot=https://snapshot.debian.org/file/6d31276d7d9ae8fd1fd27b9b368bef89e7677d62

verify() {
    printf '%s  %s\n' "$1" "$2" | shasum -a 256 -c -
}

if [ -f build/busybox ]; then
    verify "$image" build/busybox
    exit 0
fi

mkdir -p build
work=$(mktemp -d build/busybox.XXXXXXXX)
trap 'rm -rf "$work"' 0
trap 'exit 1' HUP INT TERM

download() {
    curl -q --fail --silent --show-error --location --proto '=https' \
        --retry 2 --max-time 60 --output "$work/package.deb" "$1"
}

download "$mirror" || download "$snapshot"
verify "$package" "$work/package.deb"
ar p "$work/package.deb" data.tar.xz > "$work/data.tar.xz"
binary=$work/busybox
tar -xOf "$work/data.tar.xz" ./usr/bin/busybox > "$binary"
verify "$image" "$binary"
chmod 0644 "$binary"
mv "$binary" build/busybox
