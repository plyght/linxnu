set -eu
mkdir -p build/glibc
work=$(mktemp -d build/glibc/fetch.XXXXXXXX)
trap 'rm -rf "$work"' 0
trap 'exit 1' HUP INT TERM

download() {
    curl -q -fsSL --proto '=https' --retry 2 --max-time 90 "$1" -o "$work/pkg"
}

fetch() {
    file=build/glibc/${1##*/}
    if [ ! -f "$file" ]; then
        download "https://deb.debian.org/debian/pool/main/$1" ||
            download "https://snapshot.debian.org/file/$3"
        printf '%s  %s\n' "$2" "$work/pkg" | shasum -a 256 -c -
        mv "$work/pkg" "$file"
    fi
    printf '%s  %s\n' "$2" "$file" | shasum -a 256 -c -
    ar -p "$file" data.tar.xz > "$work/data.tar.xz"
}

extract_elf() {
    tar -xOf "$work/data.tar.xz" "./usr/$1" > "$work/elf"
    mv "$work/elf" "build/glibc/$2"
}

fetch g/glibc/libc6_2.41-12+deb13u5_arm64.deb \
    0966fc3da1a26cc57647c68b5736f791b6e7eb498173a7993f63b6c89b4ed4f5 \
    0211eeeed5b5ca90c8c47ed06e22e557a82795d2
extract_elf lib/aarch64-linux-gnu/ld-linux-aarch64.so.1 ld
extract_elf lib/aarch64-linux-gnu/libc.so.6 libc

fetch c/coreutils/coreutils_9.7-3_arm64.deb \
    99b2531e8d16e4f2d3f239ae3cb57913ec1f43764d2d6cd5c69154cbb1e57f3e \
    907c52e0edf6a3c94f256c547e0bbb78fb97caa5
for name in true cat echo uname; do
    extract_elf "bin/$name" "$name"
done

fetch d/dash/dash_0.5.12-12_arm64.deb \
    ce4c8688a1a3ea510186ba95aba74d4c49863094e47e1effc0b602839e840c04 \
    65968266af76d9fb9fd731e64e9d1f5264778817
extract_elf bin/dash dash
