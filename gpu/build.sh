set -eu
cc=${CC:-cc}
mkdir -p build
set -- -O2 -Wall -Wextra -Werror -Wstrict-prototypes -Wformat=2
"$cc" "$@" -fPIC -ffreestanding -fno-stack-protector -fno-builtin -fno-unwind-tables \
    -fno-asynchronous-unwind-tables -ffixed-x18 -mno-outline-atomics -shared -nostdlib \
    -Wl,--emit-relocs,--no-relax,--build-id=none,-z,noseparate-code,-z,now,-z,max-page-size=16384,-soname,draw.so \
    gpu/draw.c -lEGL -lGLESv2 -o build/draw.so
"$cc" "$@" gpu/main.c -Lbuild -l:draw.so -Wl,-rpath,'$ORIGIN' -o build/gles-linux
python3 -B gpu/imports.py build/draw.so build/draw.s
python3 -B gpu/imports.py build/draw.so build/draw-linux.s --linux
"$cc" "$@" gpu/main.c gpu/bind.c build/draw-linux.s -ldl -o build/gles-rebound
python3 -B tests/gpu.py reject build/draw.so
set --
if [ -n "${GLES_RUNNER:-}" ]; then set -- "$GLES_RUNNER"; fi
export EGL_PLATFORM=surfaceless LIBGL_ALWAYS_SOFTWARE=1 MESA_SHADER_CACHE_DISABLE=true
python3 -B tests/gpu.py reference build/draw.sha256 "$@" build/gles-linux
python3 -B tests/gpu.py rebound build/draw.sha256 "$@" build/gles-rebound
