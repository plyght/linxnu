set -eu
unset ARCH CROSS_COMPILE CC CXX CPPFLAGS CFLAGS LDFLAGS
export LC_ALL=C TZ=UTC SOURCE_DATE_EPOCH=1728172800
mkdir -p "$1"
cd "$1"
out=$(pwd -P)
case "$out" in
    *[!a-zA-Z0-9_./+-]*) echo 'BusyBox build needs a plain directory path' >&2; exit 1 ;;
esac
tmp=$(mktemp -d "$out/work.XXXXXXXX")
trap 'rm -rf "$tmp"' EXIT
trap 'exit 1' HUP INT TERM
sdk=$tmp/sdk
jobs=${JOBS:-4}

fetch() {
    if [ ! -f "$1" ]; then
        curl -q -fsSL --proto '=https' --max-time 180 --retry 3 "$3" -o "$tmp/$1"
        printf '%s  %s\n' "$2" "$tmp/$1" | sha256sum -c -
        mv "$tmp/$1" "$1"
    else
        printf '%s  %s\n' "$2" "$1" | sha256sum -c -
    fi
}

fetch busybox.tar.bz2 3311dff32e746499f4df0d5df04d7eb396382d7e108bb9250e7b519b837043a4 \
    https://deb.debian.org/debian/pool/main/b/busybox/busybox_1.37.0.orig.tar.bz2
fetch musl.tar.gz a9a118bbe84d8764da0ea0d28b3ab3fae8477fc7e4085d90102b8596fc7c75e4 \
    https://deb.debian.org/debian/pool/main/m/musl/musl_1.2.5.orig.tar.gz
fetch rt.tar.xz c12b6e764202c615c1a3af9a13d477846878757ae0e29e5f8979215a6958fffc \
    https://github.com/llvm/llvm-project/releases/download/llvmorg-19.1.7/compiler-rt-19.1.7.src.tar.xz
uapi=/usr/aarch64-linux-gnu/include
if [ ! -f "$uapi/linux/types.h" ]; then
    fetch linux.deb fd77c13fedf057038732ef1c4fc06edd753d08092fd5f92c4629551f1f69870f \
        https://deb.debian.org/debian/pool/main/c/cross-toolchain-base/linux-libc-dev-arm64-cross_6.12.38-1cross1_all.deb
    dpkg-deb -x linux.deb "$tmp/uapi"
    uapi=$tmp/uapi/usr/aarch64-linux-gnu/include
fi
tar -xf busybox.tar.bz2 -C "$tmp"
tar -xf musl.tar.gz -C "$tmp"
tar -xf rt.tar.xz -C "$tmp" compiler-rt-19.1.7.src/lib/builtins

flags='-ffixed-x18 -mno-outline-atomics'
cd "$tmp/musl-1.2.5"
./configure --prefix="$sdk" --target=aarch64-linux-musl --disable-shared \
    CC=aarch64-linux-gnu-gcc CROSS_COMPILE=aarch64-linux-gnu- CFLAGS="-Os -fPIC $flags"
make -s -j"$jobs" install

cd "$tmp/compiler-rt-19.1.7.src/lib/builtins"
aarch64-linux-gnu-gcc -Os -fPIC $flags -fno-builtin -ffreestanding -nostdinc -isystem "$sdk/include" \
    -c multf3.c divtf3.c addtf3.c subtf3.c comparetf2.c extenddftf2.c extendsftf2.c \
    fixtfsi.c fixunstfsi.c floatsitf.c floatunsitf.c trunctfdf2.c fp_mode.c ashlti3.c lshrti3.c
aarch64-linux-gnu-ar rcs "$sdk/lib/libtf.a" ./*.o

cd "$tmp/busybox-1.37.0"
make -s allnoconfig >/dev/null
sed -i -E 's/^# CONFIG_(ASH|ASH_OPTIMIZE_FOR_SIZE|ASH_INTERNAL_GLOB|ASH_ECHO|ASH_PRINTF|ASH_TEST|FEATURE_SH_MATH|FEATURE_SH_MATH_64|ASH_GETOPTS|ASH_CMDCMD|PIE) is not set$/CONFIG_\1=y/' .config
make -s oldconfig </dev/null >/dev/null
make -s -j"$jobs" ARCH=arm64 CROSS_COMPILE=aarch64-linux-gnu- \
    CC="aarch64-linux-gnu-gcc $flags -nostdinc -isystem $sdk/include -idirafter $uapi" \
    CFLAGS_busybox="-nostdlib -static-pie -Wl,--emit-relocs,--no-relax,-Bsymbolic,--gc-sections -L$sdk/lib $sdk/lib/crt1.o" \
    CONFIG_EXTRA_LDLIBS="c tf" busybox_unstripped
aarch64-linux-gnu-objdump -d busybox_unstripped > "$tmp/disassembly"
if grep -E '\b[xw]18\b' "$tmp/disassembly"; then
    echo 'Shell uses the reserved Darwin platform register' >&2
    exit 1
fi
mv busybox_unstripped "$out/ash.elf"
