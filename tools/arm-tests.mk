ARM_RUN ?= qemu-aarch64
ARM_CC = $(CC) $(A64FLAGS) -static -O2 -Wall -Wextra -Werror
ARM_DELTAS = -Wl,--defsym,_app_delta=_ash_data-_ash_text,--defsym,_ld_delta=_distro_ld_data-_distro_ld
ARM_KERNEL = -Dlinxnu_run=_linxnu_run build/ref-kernel.o
ARM_SESSION = -DDISTRO -DSESSION $(MAC_SH) macos/process.c macos/terminal.c macos/vfs.c macos/exchange.c macos/session.S
ARM_REF = build/ref-kernel.o build/ref-storage.o build/ref-durability.o

.PHONY: arm-programs arm-wayland arm-session arm-glibc
arm-programs: arm-session arm-wayland arm-glibc
build/ref-%.o: build/%.s
	sed 's/@PAGE//g' $< > build/ref-$*.s
	$(CC) $(A64FLAGS) -c build/ref-$*.s -o $@
arm-session: $(ARM_REF) build/distro-index.json
	sh tools/distro.sh
	python3 -B tools/distro.py busybox build/ref-busybox.s --linux
	$(CC) $(A64FLAGS) -c build/ref-busybox.s -o build/ref-busybox.o
	$(ARM_CC) $(ARM_SESSION) build/ref-busybox.o $(ARM_KERNEL) $(ARM_DELTAS) -o build/ref-session
	python3 -B tests/session.py $(ARM_RUN) build/ref-session
	$(ARM_CC) $(ARM_SESSION) $(MAC_VOLUME) build/ref-busybox.o build/ref-storage.o $(ARM_DELTAS) -o build/ref-volume
	python3 -B tests/session.py --volume $(ARM_RUN) build/ref-volume
	$(ARM_CC) -DDISTRO -DLINXNU_DURABILITY $(MAC_SH) $(MAC_VOLUME) build/ref-busybox.o build/ref-durability.o $(ARM_DELTAS) -o build/ref-durability
	python3 -B tests/durability.py $(ARM_RUN) build/ref-durability
arm-wayland: build/ref-kernel.o build/wayland-index.json
	sh wayland/fetch.sh
	python3 -B wayland/load.py build/ref-wayland.s --linux
	$(ARM_CC) -pthread -DHOSTED_WAYLAND wayland/host.c wayland/check.c wayland/server.c macos/address.c macos/ash_entry.S build/ref-wayland.s $(ARM_KERNEL) $(ARM_DELTAS) -Wl,--defsym,_client_delta=_wayland_client_data-_wayland_client,--defsym,_ffi_delta=_wayland_ffi_data-_wayland_ffi -o build/ref-wayland
	python3 -B tests/wayland.py native build/wayland.sha256 $(ARM_RUN) build/ref-wayland
arm-glibc: build/ref-kernel.o build/ref-storage.o build/glibc-index.json
	sh tools/glibc.sh
	@set -e; for name in true cat echo uname dash; do \
		python3 -B tools/glibc.py "$$name" "build/ref-$$name.s" --linux; \
		$(ARM_CC) -DDISTRO -DGLIBC $(MAC_SH) "build/ref-$$name.s" $(ARM_KERNEL) $(ARM_DELTAS) -Wl,--defsym,_libc_delta=_distro_libc_data-_distro_libc -o "build/glibc-$$name"; \
	done
	python3 -B tests/glibc.py $(ARM_RUN)
	$(ARM_CC) -DDISTRO -DGLIBC $(MAC_SH) $(MAC_VOLUME) build/ref-cat.s build/ref-storage.o $(ARM_DELTAS) -Wl,--defsym,_libc_delta=_distro_libc_data-_distro_libc -o build/ref-cat
	python3 -B tests/glibc.py --volume $(ARM_RUN) build/ref-cat

ARM_EGL_DELTAS = $(ARM_DELTAS) -Wl,--defsym,_client_delta=_wayland_client_data-_wayland_client,--defsym,_ffi_delta=_wayland_ffi_data-_wayland_ffi,--defsym,_window_delta=_wayland_window_data-_wayland_window,--defsym,_cursor_delta=_wayland_cursor_data-_wayland_cursor
.PHONY: arm-egl arm-weston-egl-client
arm-weston-egl-client: build/ref-kernel.o build/egl-index.json
	sh wayland/fetch.sh egl
	python3 -B wayland/render.py build/ref-egl-client.s --linux
	$(filter-out -static,$(ARM_CC)) -pthread -ffunction-sections -Wl,--gc-sections -DLINXNU_WESTON_CLIENT $(EGL_COMMON) build/ref-egl-client.s $(ARM_KERNEL) $(ARM_EGL_DELTAS) -ldl -o build/weston-egl-client
arm-egl: build/ref-kernel.o build/egl-index.json
	sh wayland/fetch.sh egl
	python3 -B wayland/render.py build/ref-egl.s --linux
	$(filter-out -static,$(ARM_CC)) -pthread -ffunction-sections -Wl,--gc-sections -DHOSTED_WAYLAND $(EGL_COMMON) wayland/check.c build/ref-egl.s $(ARM_KERNEL) $(ARM_EGL_DELTAS) -ldl -o build/ref-egl
	EGL_PLATFORM=surfaceless LIBGL_ALWAYS_SOFTWARE=1 MESA_SHADER_CACHE_DISABLE=true python3 -B tests/wayland_egl.py hosted build/egl-reference.bin $(ARM_RUN) build/ref-egl
