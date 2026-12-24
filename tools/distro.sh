set -eu
mkdir -p build/distro
work=$(mktemp -d build/distro/fetch.XXXXXXXX)
trap 'rm -rf "$work"' 0
trap 'exit 1' HUP INT TERM

fetch() {
    file=build/distro/$1.apk
    if [ ! -f "$file" ]; then
        curl -q -fsSL --proto '=https' --retry 2 --max-time 90 \
            "https://dl-cdn.alpinelinux.org/alpine/v3.22/main/aarch64/$1.apk" -o "$work/pkg"
        printf '%s  %s\n' "$2" "$work/pkg" | shasum -a 256 -c -
        mv "$work/pkg" "$file"
    fi
    printf '%s  %s\n' "$2" "$file" | shasum -a 256 -c -
    python3 - "$file" "$3" "$work/elf" <<'PY'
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
    mv "$work/elf" "build/distro/$4"
}

fetch musl-1.2.5-r13 d616c430bcbe0bf452b7f6ea2669f2cad14e85644a7599f4f495115d021742ef lib/ld-musl-aarch64.so.1 musl
fetch dash-0.5.12-r3 e7103e4daacccabf2372f67e2a0832de07e47f20aac0dcda88356b9d566ef370 usr/bin/dash dash
fetch busybox-1.37.0-r24 8771168337e078615fee25a7133e8198f189659b9d7dbc5960747af1b6a446c7 bin/busybox busybox
