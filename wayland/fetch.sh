set -eu
root=build/wayland
mkdir -p "$root/lib" "$root/usr/bin" "$root/usr/lib"
work=$(mktemp -d "$root/fetch.XXXXXXXX")
trap 'rm -rf "$work"' 0
trap 'exit 1' HUP INT TERM

fetch() {
    file=$root/$2.apk
    if [ ! -f "$file" ]; then
        curl -q -fsSL --proto '=https' --retry 2 --max-time 90 \
            "https://dl-cdn.alpinelinux.org/alpine/v3.22/$1/aarch64/$2.apk" -o "$work/pkg"
        printf '%s  %s\n' "$3" "$work/pkg" | shasum -a 256 -c -
        mv "$work/pkg" "$file"
    fi
    printf '%s  %s\n' "$3" "$file" | shasum -a 256 -c -
    python3 - "$file" "$4" "$work/elf" <<'PY'
import gzip
import io
import sys
import tarfile
from pathlib import Path

apk, member, target = sys.argv[1:]
data = gzip.decompress(Path(apk).read_bytes())
with tarfile.open(fileobj=io.BytesIO(data), mode="r:", ignore_zeros=True) as archive:
    entry = archive.getmember(member)
    if not entry.isfile():
        raise SystemExit("Expected a regular file")
    Path(target).write_bytes(archive.extractfile(entry).read())
PY
    chmod 700 "$work/elf"
    mv "$work/elf" "$root/$5"
    ln -f "$root/$5" "$root/$6"
}

fetch main musl-1.2.5-r13 d616c430bcbe0bf452b7f6ea2669f2cad14e85644a7599f4f495115d021742ef \
    lib/ld-musl-aarch64.so.1 musl lib/ld-musl-aarch64.so.1
fetch main wayland-libs-client-1.23.1-r3 9481b11de37951462cf26a8309e410346455f67b17f7f2d48f0d2326c522ebee \
    usr/lib/libwayland-client.so.0.23.1 client usr/lib/libwayland-client.so.0
fetch main libffi-3.8.3-r0 15e5b21fb91a80fca9c42101dc8289bc58ce9e176353b8c030f9aac45320575c \
    usr/lib/libffi.so.8.5.3 ffi usr/lib/libffi.so.8
fetch community weston-clients-14.0.2-r1 6abf86b9d6ac0677931a942acd9207c910fb25a2f3ec11ca29cc8e50adf4eb72 \
    usr/bin/weston-simple-shm weston usr/bin/weston-simple-shm
if [ "${1:-}" = egl ]; then
    fetch community weston-clients-14.0.2-r1 6abf86b9d6ac0677931a942acd9207c910fb25a2f3ec11ca29cc8e50adf4eb72 \
        usr/bin/weston-simple-egl triangle usr/bin/weston-simple-egl
    fetch main wayland-libs-egl-1.23.1-r3 dad019588a636c5e7a632db8f62e8d5a2c760da91eef8b75b08ab3842c276875 \
        usr/lib/libwayland-egl.so.1.23.1 window usr/lib/libwayland-egl.so.1
    fetch main wayland-libs-cursor-1.23.1-r3 c12e4c90ea1fa95d51c940d407405685ff25100bd63efabb71cd3dc067e070f6 \
        usr/lib/libwayland-cursor.so.0.23.1 cursor usr/lib/libwayland-cursor.so.0
fi
