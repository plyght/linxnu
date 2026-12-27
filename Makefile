.DELETE_ON_ERROR:
LKL ?= $(CURDIR)/vendor/linux
CROSS_COMPILE ?= aarch64-linux-gnu-
CC = $(CROSS_COMPILE)gcc
LD = $(CROSS_COMPILE)ld
HOSTCC ?= cc
TARGETFLAGS = -mgeneral-regs-only -mno-outline-atomics -mstrict-align -ffixed-x18 -fno-stack-protector
CFLAGS = -O2 -Wall -Wextra -Werror -ffreestanding -fno-builtin $(TARGETFLAGS) -Icore -I$(LKL)/arch/lkl/include/uapi
OBJS = build/start.o build/elf.o build/main.o build/host.o build/switch.o build/gate.o build/ramfs.o
.PHONY: all linux check test clean
all: build/lab.elf
linux:
	bash tools/build-linux.sh "$(LKL)" "$(CROSS_COMPILE)" "$(TARGETFLAGS)"
build:
	mkdir -p build
build/aurora-boot-init: tests/aurora_boot.c | build
	$(CC) $(A64FLAGS) -static -O2 -Wall -Wextra -Werror -Wformat=2 -Wstrict-prototypes $< -o $@
vpath %.S lab core
vpath %.c lab core
build/%.o: %.c core/host.h core/gate.h | build
	$(CC) $(CFLAGS) -c $< -o $@
build/%.o: %.S | build
	$(CC) $(CFLAGS) -c $< -o $@
build/lab.elf: $(OBJS) $(LKL)/lkl.o lab/layout.ld
	$(LD) -T lab/layout.ld -Map=build/lab.map -o $@ $(OBJS) $(LKL)/lkl.o
check: build/test-image | build
	python3 -B tests/storage.py
	python3 -B tests/attached.py
	$(HOSTCC) -std=c11 -Wall -Wextra -Werror -Icore tests/gate.c core/gate.c -o build/test-gate
	./build/test-gate
	$(HOSTCC) -std=c11 -Wall -Wextra -Werror -Icore tests/ramfs.c core/ramfs.c core/gate.c -o build/test-ramfs
	./build/test-ramfs
	$(HOSTCC) -std=c11 -Wall -Wextra -Werror -Icore tests/svc.c core/gate.c -o build/test-svc
	./build/test-svc
	$(HOSTCC) -std=c11 -Wall -Wextra -Werror -Icore tests/elf.c lab/elf.c -o build/test-elf
	./build/test-elf
	./build/test-image
	$(HOSTCC) -std=c11 -Wall -Wextra -Werror -O2 -pthread -Icore tests/peer.c core/peer.c -o build/test-peer
	./build/test-peer
	$(HOSTCC) -std=gnu11 -O2 -Wall -Wextra -Werror tests/address.c macos/address.c -o build/test-address
	./build/test-address
	$(HOSTCC) -std=c11 -O2 -Wall -Wextra -Werror tests/keyboard.c macos/keyboard.c -o build/test-keyboard
	./build/test-keyboard
test: check build/lab.elf
	python3 tests/boot.py
clean:
	rm -rf build

build/probe.elf: build/probe.o lab/probe.ld
	$(LD) -z max-page-size=16384 -T lab/probe.ld -o $@ $<
build/start.o: build/probe.elf
build/main.o build/elf.o: lab/elf.h

vpath %.c macos
build/payload.elf: build/host.o build/switch.o build/gate.o build/ramfs.o build/hosted.o build/stream.o build/check_stream.o build/fixture.o build/payload.o $(LKL)/lkl.o macos/payload.ld
	$(LD) -pie -Bsymbolic --no-relax --emit-relocs -T macos/payload.ld -o $@ $(filter %.o,$^)
build/hosted.o: lab/probe.S
build/kernel.s: build/payload.elf tools/macho.py build/probe.elf tests/hosted.py
	$(CROSS_COMPILE)objcopy -O binary -j .text build/probe.elf build/linux-probe.bin
	$(CROSS_COMPILE)objcopy -O binary -j .text build/hosted.o build/hosted-probe.bin
	python3 tests/hosted.py
	python3 tools/macho.py $< $@

.PHONY: mac-check mac-display
mac-check: | build
	$(MAC_CC) -DLINXNU_ROOT -DLINXNU_ATTACHED_TEST -fsyntax-only macos/attached.c macos/storage.c
	$(MAC_CC) -DLINXNU_ROOT -DLINXNU_NIRI_ROOT -DLINXNU_ATTACHED_TEST -DLINXNU_DIRECT_TEST -fsyntax-only macos/attached.c macos/storage.c
	$(MAC_CC) $(MEDIA_READER) -fsyntax-only
	$(MAC_CC) $(MEDIA_READER) -DLINXNU_MEDIA_FIXTURE -fsyntax-only
	$(MAC_CC) $(MEDIA_RW_CHECK) -fsyntax-only
	$(MAC_CC) $(MEDIA_RW_CHECK) -DLINXNU_MEDIA_FIXTURE -fsyntax-only macos/media_access.c
	xcrun clang -arch arm64e -O2 -ffreestanding -fno-builtin -Wall -Werror -c core/gate.c -o build/gate-mac.o
	xcrun clang -arch arm64 -mmacosx-version-min=14.0 -fobjc-arc -Wall -Werror -c macos/display.m -o build/display.o
	xcrun clang -arch arm64 -mmacosx-version-min=14.0 -fobjc-arc -Wall -Wextra -Werror -DLINXNU_WINIT -DLINXNU_WINDOW -DWAYLAND_EGL -c macos/desktop.m -o build/desktop-window.o
mac-display: mac-check
	xcrun clang -arch arm64 -mmacosx-version-min=14.0 build/display.o build/kernel.s -framework Cocoa -framework QuartzCore -framework IOSurface -framework Metal -o build/display

# Three emulated cores, two independently linked kernels. No host disk.
PEER_OBJS = build/entry.o build/board.o build/peer.o build/host.o build/switch.o
vpath %.S peer macos
vpath %.c peer
build/board.o build/peer.o: core/peer.h
build/a.elf: BASE=0x40000000
build/b.elf: BASE=0x48000000
build/a.elf build/b.elf: $(PEER_OBJS) $(LKL)/lkl.o peer/layout.ld
	$(LD) -s --defsym=base=$(BASE) -T peer/layout.ld -o $@ $(PEER_OBJS) $(LKL)/lkl.o
build/%.bin: build/%.o
	$(CROSS_COMPILE)objcopy -O binary -j .text $< $@
.PHONY: peers
peers: build/reset.bin build/transfer.bin build/a.elf build/b.elf
	python3 tests/peers.py

build/payload.o: macos/port.h
.PHONY: mac-peers
mac-peers: | build
	xcrun clang -arch arm64 -mmacosx-version-min=14 -O2 -Wall -Wextra -Werror -Icore macos/peers.c core/peer.c build/kernel.s -o build/mac-peers
	./build/mac-peers

.PHONY: busybox terminal shell verify-image
build/test-image: tests/image.c lab/image.c core/host.h | build
	$(HOSTCC) -std=c11 -Wall -Wextra -Werror -Icore tests/image.c lab/image.c -o $@
verify-image: build/test-image busybox
	./build/test-image build/busybox
busybox: | build
	sh tools/busybox.sh
build/terminal-start.o: lab/start.S busybox
	$(CC) $(CFLAGS) -DTERMINAL -c $< -o $@
build/terminal-main.o: lab/main.c lab/elf.h core/host.h | build
	$(CC) $(CFLAGS) -DTERMINAL -c $< -o $@
build/terminal.elf: build/terminal-start.o build/terminal-main.o build/image.o build/terminal.o build/stream.o build/check_stream.o build/host.o build/switch.o $(LKL)/lkl.o lab/layout.ld
	$(LD) -s -T lab/layout.ld -o $@ $(filter %.o,$^)
terminal: verify-image build/terminal.elf
	python3 tests/terminal.py
shell: build/terminal.elf
	python3 tests/terminal.py --interactive

build/ash/ash.elf: tools/build-ash.sh | build
	bash tools/build-ash.sh build/ash
build/ash.s: build/ash/ash.elf tools/ash.py
	python3 tools/ash.py $< $@

.PHONY: mac-shell
mac-shell: | build
	xcrun clang -arch arm64 -mmacosx-version-min=14 -O2 -Wall -Wextra -Werror macos/shell.c macos/address.c macos/ash_entry.S build/ash.s build/kernel.s -o build/native-shell
	otool -L build/native-shell > build/native-libraries.txt
	cat build/native-libraries.txt
	! grep -E '(Hypervisor|Virtualization)\.framework' build/native-libraries.txt
	python3 tests/native_shell.py build/native-shell

include tools/quality.mk

.PHONY: mac-console try-mac
mac-console: mac-display mac-shell
	python3 -c "import subprocess; subprocess.run(['build/display', '--shell-check'], check=True, timeout=45)"
try-mac: mac-console
	./build/display --shell

STORAGE_LKL ?= $(CURDIR)/vendor/linux-storage
.PHONY: linux-storage mac-storage
linux-storage:
	bash tools/build-linux.sh "$(STORAGE_LKL)" "$(CROSS_COMPILE)" "$(TARGETFLAGS)" storage
build/sample.ext4: tools/ext4.py | build
	python3 tools/ext4.py
build/sample.btrfs: tools/btrfs.py | build
	python3 tools/btrfs.py
build/storage-host.o: core/host.c core/host.h $(STORAGE_LKL)/lkl.o | build
	$(CC) $(CFLAGS) -I$(STORAGE_LKL)/arch/lkl/include/uapi -c $< -o $@
build/volume.o: macos/port.h core/volume.h
build/storage.elf: build/storage-host.o build/switch.o build/stream.o build/volume.o $(STORAGE_LKL)/lkl.o macos/payload.ld
	$(LD) -pie -Bsymbolic --no-relax --emit-relocs -T macos/payload.ld -o $@ $(filter %.o,$^)
build/storage.s: build/storage.elf tools/macho.py
	python3 tools/macho.py $< $@ --volume
mac-storage:
	xcrun clang -arch arm64 -mmacosx-version-min=14 -O2 -Wall -Wextra -Werror macos/shell.c macos/address.c macos/ash_entry.S macos/storage.c core/partition.c lab/btrfs.c build/ash.s build/storage.s -o build/storage-test
	python3 -B tests/volumes.py build/storage-test
	python3 -B tests/btrfs.py build/storage-test

.PHONY: distro-index mac-distro canvas mac-canvas
distro-index: | build
	sh tools/distro.sh
	python3 tools/distro.py --index build/distro-index.json
mac-distro:
	sh tools/distro.sh
	@set -e; for name in dash busybox; do \
		python3 tools/distro.py "$$name" "build/$$name.s"; \
		xcrun clang -arch arm64 -mmacosx-version-min=14 -O2 -Wall -Wextra -Werror -DDISTRO macos/shell.c macos/address.c macos/ash_entry.S "build/$$name.s" build/kernel.s -o "build/distro-$$name"; \
		python3 tests/distro.py "build/distro-$$name"; \
	done
.PHONY: cpu-image mac-cpu arm-cpu
build/cpu.elf: tests/cpu.c | build
	$(CC) $(filter-out -mgeneral-regs-only,$(CFLAGS)) -O3 -DLINXNU_CPU_CLIENT -fpie -static -nostdlib -Wl,--emit-relocs,--no-relax,--build-id=none,-z,noseparate-code,-z,max-page-size=16384 $< -o $@
cpu-image: build/cpu.elf
	python3 -B tools/canvas.py $< build/cpu.s
CPU_SOURCES = tests/cpu.c macos/ash_entry.S build/cpu.s
mac-cpu: build/cpu.s
	test "$$(uname -m)" = arm64
	$(MAC_CC) -O3 -DLINXNU_CPU_NATIVE $(CPU_SOURCES) build/kernel.s -o build/cpu
	build/cpu
arm-cpu: build/ref-kernel.o build/cpu.s
	$(ARM_CC) -O3 $(if $(strip $(ARM_RUN)),,$(if $(filter aarch64,$(shell uname -m)),-DLINXNU_CPU_NATIVE)) $(CPU_SOURCES) $(ARM_KERNEL) -o build/ref-cpu
	$(ARM_RUN) build/ref-cpu

build/canvas.elf: graphics/canvas.c core/canvas.h | build
	$(CC) $(CFLAGS) -fpie -static -nostdlib -Wl,--emit-relocs,--no-relax,--build-id=none,-z,noseparate-code,-z,max-page-size=16384 $< -o $@
canvas: build/canvas.elf
	python3 tools/canvas.py $< build/canvas.s
	python3 tests/canvas.py linux $< build/canvas.sha256
mac-canvas:
	xcrun clang -arch arm64 -mmacosx-version-min=14 -O2 -fobjc-arc -DLINXNU_CANVAS -Wall -Werror -Icore macos/display.m macos/canvas_ui.m macos/canvas.c macos/ash_entry.S build/canvas.s build/kernel.s -framework Cocoa -framework QuartzCore -framework IOSurface -framework Metal -o build/canvas-window
	python3 tests/canvas.py native build/canvas.sha256 build/canvas-window --canvas-check

.PHONY: mac-distro-storage
mac-distro-storage: mac-distro
	@set -e; for name in dash busybox; do \
		xcrun clang -arch arm64 -mmacosx-version-min=14 -O2 -Wall -Wextra -Werror -DDISTRO macos/shell.c macos/address.c macos/ash_entry.S macos/storage.c core/partition.c lab/btrfs.c "build/$$name.s" build/storage.s -o "build/volume-$$name"; \
		python3 -B tests/volumes.py "build/volume-$$name"; \
	done

DURABILITY_LKL ?= $(CURDIR)/vendor/linux-durability
MAC_CC = xcrun clang -arch arm64 -mmacosx-version-min=14 -O2 -Wall -Wextra -Werror
MAC_SH = macos/shell.c macos/address.c macos/ash_entry.S
MAC_VOLUME = macos/storage.c core/partition.c lab/btrfs.c
build/desktop-inputs.c: $(wildcard loader/*.py loader/*.json) | build
	python3 -ISB loader/desktop_inputs.py > $@
arm-inspect mac-inspect mac-media-inspect mac-media-fixture-inspect mac-direct mac-check: build/desktop-inputs.c
INSPECT = -DLINXNU_ROOT macos/inspect.c build/desktop-inputs.c $(MAC_VOLUME)
.PHONY: arm-inspect mac-inspect
arm-inspect: build/ref-root.o
	$(ARM_CC) $(INSPECT) build/ref-root.o -o build/ref-inspect
.PHONY: arm-home-layout
arm-home-layout: arm-inspect
	sh tools/roots.sh
	python3 -B tests/split_home.py $(ARM_RUN) build/ref-inspect
mac-inspect:
	$(MAC_CC) $(INSPECT) build/root.s -o build/inspect

.PHONY: mac-media-inspect mac-media-check arm-media-check mac-media-root mac-media-desktop arm-media-ready
.PHONY: mac-media-rw mac-media-rw-check arm-media-rw arm-media-rw-check
.PHONY: mac-media-selected arm-media-selected mac-media-selected-check mac-media-fixture-inspect
.PHONY: mac-partition partition-inputs
MEDIA_SUPPORT = -DLINXNU_MEDIA_READER -Wstrict-prototypes -Wformat=2 macos/attached.c macos/lease.c
MEDIA_READER = $(INSPECT) $(MEDIA_SUPPORT)
SESSION_ROOT = $(BUNDLE_SH) -DLINXNU_NIRI_ROOT -DLINXNU_SESSION_CONFIG macos/assets.c build/session-config.s
MEDIA_ROOT = $(SESSION_ROOT) $(MEDIA_SUPPORT) build/desktop-root.s
MEDIA_FRAMEWORKS = -framework CoreFoundation -framework IOKit -framework DiskArbitration
MEDIA_LIBS = build/root.s $(MEDIA_FRAMEWORKS)
MEDIA_RW_CHECK = $(filter-out %.s %.S,$(MEDIA_ROOT)) -DLINXNU_MEDIA_WRITE -DLINXNU_PERSISTENCE
MEDIA_RW = $(MEDIA_ROOT) -DLINXNU_MEDIA_WRITE -DLINXNU_PERSISTENCE build/persistence.s $(MEDIA_FRAMEWORKS)
selected_adapters = $$(awk '/^Selected GTK icons$$/ { gtk=1 } /^Selected file manager$$/ { fm=1 } /^Selected Nautilus$$/ { files=1 } /^Selected ALSA playback$$/ { pcm=1 } /^Selected Vim timeout$$/ { vim=1 } \
                           END { if (vim) print "-DLINXNU_VIM macos/vim.c"; if (gtk) print "macos/gtk_icons.c"; if (fm) print "-DLINXNU_LIBFM"; if (files) print "-DLINXNU_NAUTILUS"; \
                                 if (fm || files) print "macos/fm_launch.c"; if (pcm) print "macos/pcm.c" }' $(1).log)
MEDIA_COMMANDS = build/media-selected.s $(call selected_adapters,build/media-selected)
MEDIA_SELECTED = $(SESSION_ROOT) $(MEDIA_SUPPORT) $(MEDIA_COMMANDS)
MEDIA_SELECTED_RW = $(MEDIA_SELECTED) -DLINXNU_MEDIA_WRITE -DLINXNU_PERSISTENCE build/persistence.s $(MEDIA_FRAMEWORKS)
.PHONY: mac-media-probe
MEDIA_PROBE = -DLINXNU_ROOT -DLINXNU_MEDIA_PROBE $(MEDIA_SUPPORT) $(MAC_VOLUME) $(MEDIA_FRAMEWORKS)
mac-media-probe: | build
	$(MAC_CC) $(MEDIA_PROBE) -o build/media-probe
mac-media-inspect:
	$(MAC_CC) $(MEDIA_READER) $(MEDIA_LIBS) -o build/media-inspect
partition-inputs:
	python3 -B tools/partition_inputs.py
build/pasteboard: macos/pasteboard.m | build
	$(MAC_CC) -fobjc-arc -framework AppKit $< -o $@
build/playback: macos/playback.m macos/channel.h wayland/server.h | build
	$(MAC_CC) -fobjc-arc -fblocks -framework AVFoundation -framework Foundation $< -o $@
.PHONY: mac-playback-check
mac-playback-check: build/playback
	python3 -ISB -Werror tests/playback.py build/playback
.PHONY: mac-file-promise-check
build/test-file-promise: tests/file_promise.m macos/file_promise.m macos/channel.h wayland/server.h | build
	$(MAC_CC) -fobjc-arc -fblocks tests/file_promise.m -framework Cocoa -o build/test-file-promise
mac-file-promise-check: build/test-file-promise
	./build/test-file-promise
.PHONY: mac-file-drop-check
build/test-file-drop: tests/file_drop.m macos/file_drop.m macos/channel.h wayland/server.h | build
	$(MAC_CC) -fobjc-arc -fblocks tests/file_drop.m -framework Cocoa -o build/test-file-drop
mac-file-drop-check: build/test-file-drop
	./build/test-file-drop
mac-check: mac-playback-check mac-file-promise-check mac-file-drop-check
mac-partition: mac-media-inspect build/pasteboard build/playback
	test -s build/kernel.s && test -s build/persistence.s && test -s build/keymap.xkb
	python3 -B loader/pond.py --fetch
	python3 -B loader/desktop_packages.py
	test -s build/desktop-index.json || python3 -B loader/desktop.py --index
	python3 -B loader/bus.py dbus-daemon
	$(MAC_CC) $(BUS_FLAGS) build/kernel.s build/dbus-daemon.s -o build/dbus-daemon
	python3 -B gpu/angle.py
	python3 -B loader/winit_plan.py > build/winit.log
	python3 -B loader/root_ui.py
	$(MAC_ROOT_WINIT)
	python3 -B loader/qt_egl.py --partition --pond build/pond
	$(MAC_CC) -c build/qt-egl.s -o build/qt-egl.o
	$(MAC_ROOT_POND)
	LINXNU_METAL_UPLOAD=required build/root-winit --check-metal-buffers
	LINXNU_METAL_UPLOAD=required build/root-qs-egl --check-metal-buffers
mac-media-fixture-inspect:
	$(MAC_CC) $(MEDIA_READER) -DLINXNU_MEDIA_FIXTURE $(MEDIA_LIBS) -o build/fixture-inspect
.PHONY: mac-aurora-read mac-aurora-commands
.PHONY: mac-aurora-edit mac-aurora-editor aurora-prepare aurora-readback
aurora-prepare aurora-readback: build/aurora-boot-init
	python3 -B tests/aurora_cycle.py $(@:aurora-%=%)
mac-aurora-edit: mac-media-fixture-inspect
	$(MAC_CC) -Wformat=2 -Wstrict-prototypes -DLINXNU_ROOT -DLINXNU_PERSISTENCE -DLINXNU_SESSION_CONFIG tests/aurora_pending.c $(MAC_VOLUME) build/persistence.s -o build/aurora-pending
	python3 -B tests/aurora_edit.py
AURORA_COMMANDS = $(AURORA_WORK).s $(call selected_adapters,$(AURORA_WORK)/edit)
AURORA_SERVICE = $(subst build/session-config.s,$(AURORA_WORK)/config.s,$(SESSION_ROOT)) $(AURORA_COMMANDS)
mac-aurora-editor:
	test -n "$(AURORA_WORK)" && test -s "$(AURORA_WORK).s" && grep -qx 'Selected Vim timeout' "$(AURORA_WORK)/edit.log"
	$(MAC_CC) $(AURORA_SERVICE) $(MEDIA_SUPPORT) -DLINXNU_MEDIA_FIXTURE -DLINXNU_AURORA_FIXTURE -DLINXNU_MEDIA_WRITE -DLINXNU_PERSISTENCE build/persistence.s $(MEDIA_FRAMEWORKS) -o $(AURORA_WORK)/writer
	$(MAC_CC) $(AURORA_SERVICE) $(MEDIA_SUPPORT) -DLINXNU_MEDIA_FIXTURE $(MEDIA_LIBS) -o $(AURORA_WORK)/observer
	$(MAC_CC) $(SELECTED_FLAGS) $(AURORA_COMMANDS) build/root.s -o $(AURORA_WORK)/terminal
mac-aurora-read: mac-media-fixture-inspect
	python3 -B tests/aurora_partition.py
mac-aurora-commands:
	test -n "$(AURORA_WORK)" && test -s "$(AURORA_WORK)/commands.s"
	$(MAC_CC) $(BUNDLE_SH) -DLINXNU_NIRI_ROOT $(MEDIA_SUPPORT) -DLINXNU_MEDIA_FIXTURE $(AURORA_WORK)/commands.s $(MEDIA_LIBS) -o $(AURORA_WORK)/service
	$(MAC_CC) $(BUNDLE_SH) -DLINXNU_NIRI_ROOT $(AURORA_WORK)/commands.s build/root.s -o $(AURORA_WORK)/client
mac-media-check: mac-media-inspect mac-desktop-root mac-media-fixture-inspect mac-media-probe
	$(MAC_CC) $(MEDIA_PROBE) -DLINXNU_MEDIA_FIXTURE -o build/fixture-probe
	python3 -B tests/partition_reader.py --devices
arm-media-check: arm-desktop-root
	python3 -B tests/partition_reader.py --images $(ARM_RUN) build/ref-inspect
arm-media-ready: arm-desktop-root arm-winit-root arm-quickshell-root
	python3 -B tests/partition_reader.py --readiness $(WINIT_RUN) $(NOTIFICATION_APPS) build/ref-desktop-root
	$(ARM_CC) $(SESSION_ROOT) build/ref-desktop-root.s build/ref-root.o $$(tail -1 build/ref-desktop-root.log) -o build/ref-session-root
	python3 -B tests/session_config.py build/desktop-roots/ext4.img matching $(WINIT_RUN) build/ref-session-root
	python3 -B tests/session_config.py build/desktop-roots/btrfs-16.img matching $(WINIT_RUN) build/ref-session-root
	python3 -B tests/session_config.py --split-user build/desktop-roots/btrfs-split.img $(WINIT_RUN) build/ref-session-root
.PHONY: arm-config-variants
arm-config-variants: arm-media-ready
	python3 -B tests/session_config.py --variants $(WINIT_RUN) build/ref-session-root
mac-media-root: mac-desktop-root mac-quickshell-root
	$(MAC_CC) $(MEDIA_ROOT) $(MEDIA_LIBS) -o build/media-root
mac-media-desktop: mac-media-root mac-media-check mac-workstation
	$(MAC_CC) $(MEDIA_ROOT) -DLINXNU_MEDIA_FIXTURE $(MEDIA_LIBS) -o build/fixture-root
	python3 -B tests/partition_reader.py --readiness $(NOTIFICATION_APPS) build/desktop-root
	python3 -B tests/partition_reader.py --desktop-devices
mac-media-rw: mac-desktop-root mac-quickshell-root
	$(MAC_CC) $(MEDIA_RW) -o build/media-rw
define link_mac_commands
if grep -qx 'Selected graphics EGL' $(1).log; then \
	vk=; if grep -qx 'Selected Vulkan' $(1).log; then python3 -B gpu/moltenvk.py || exit 1; vk='-DLINXNU_VULKAN -Ibuild/vulkan-headers macos/vulkan.c'; fi; \
	$(MAC_CC) -fobjc-arc -Ibuild/angle/include $(EGL_COMMANDS) $$vk $(call selected_adapters,$(1)) gpu/metal.m $(1).s build/root.s -framework Foundation -framework IOSurface -framework Metal -o $(2); \
else \
	$(MAC_CC) $(SELECTED_FLAGS) $(call selected_adapters,$(1)) $(1).s build/root.s -o $(2); \
fi
endef
define link_arm_commands
if grep -qx 'Selected graphics EGL' $(1).log; then \
	vk=; if grep -qx 'Selected Vulkan' $(1).log; then vk='-DLINXNU_VULKAN macos/vulkan.c'; fi; \
	$(filter-out -static,$(ARM_CC)) $(EGL_COMMANDS) $$vk $(call selected_adapters,$(1)) $(1).s build/ref-root.o $$(tail -1 $(1).log) -ldl -o $(2); \
else \
	$(ARM_CC) $(SELECTED_FLAGS) $(call selected_adapters,$(1)) $(1).s build/ref-root.o $$(tail -1 $(1).log) -o $(2); \
fi
endef
mac-media-selected:
	test -s build/media-selected.s && grep -Ex 'Selected graphics (EGL|Wayland)' build/media-selected.log
	@$(call link_mac_commands,build/media-selected,build/media-selected-desktop)
	$(MAC_CC) $(MEDIA_SELECTED) $(MEDIA_LIBS) -o build/media-selected-root
	$(MAC_CC) $(MEDIA_SELECTED_RW) -o build/media-selected-rw
arm-media-selected:
	test -s build/ref-media-selected.s && grep -Ex 'Selected graphics (EGL|Wayland)' build/ref-media-selected.log
	@$(call link_arm_commands,build/ref-media-selected,build/ref-media-selected-desktop)
	$(ARM_CC) $(SESSION_ROOT) $(call selected_adapters,build/ref-media-selected) build/ref-media-selected.s build/ref-root.o $$(tail -1 build/ref-media-selected.log) -o build/ref-media-selected-root
	$(ARM_CC) $(SESSION_ROOT) -DLINXNU_PERSISTENCE $(call selected_adapters,build/ref-media-selected) build/ref-media-selected.s build/ref-persistence.o $$(tail -1 build/ref-media-selected.log) -o build/ref-media-selected-rw
mac-media-rw-check: mac-media-rw mac-media-desktop mac-persistence-writer
	$(MAC_CC) $(MEDIA_RW) -DLINXNU_MEDIA_FIXTURE -o build/fixture-rw
	python3 -B tests/partition_mount.py --devices
mac-media-selected-check: MEDIA_COMMANDS = build/fixture-selected.s
mac-media-selected-check: mac-partition mac-persistence-writer mac-media-fixture-inspect
	python3 -B tests/partition_mount.py --prepare-device
	@$(call link_mac_commands,build/fixture-shell,build/fixture-shell-desktop)
	@$(call link_mac_commands,build/fixture-selected,build/fixture-selected-desktop)
	$(MAC_CC) $(MEDIA_SELECTED_RW) -o build/fixture-selected-internal
	$(MAC_CC) $(MEDIA_SELECTED) -DLINXNU_MEDIA_FIXTURE $(MEDIA_LIBS) -o build/fixture-selected-root
	$(MAC_CC) $(MEDIA_SELECTED_RW) -DLINXNU_MEDIA_FIXTURE -o build/fixture-selected-rw
	python3 -B tests/partition_mount.py --selected-device
arm-media-rw: arm-desktop-root arm-quickshell-root build/ref-persistence.o
	$(ARM_CC) $(SESSION_ROOT) -DLINXNU_PERSISTENCE build/ref-desktop-root.s build/ref-persistence.o $$(tail -1 build/ref-desktop-root.log) -o build/ref-mounted-rw
arm-media-rw-check: arm-media-rw arm-media-ready arm-persistence-writer
	EGL_PLATFORM=surfaceless LIBGL_ALWAYS_SOFTWARE=1 GALLIUM_DRIVER=llvmpipe MESA_SHADER_CACHE_DISABLE=1 python3 -B tests/partition_mount.py --linux $(WINIT_RUN)
MAC_SESSION = -DDISTRO -DSESSION $(MAC_SH) macos/process.c macos/terminal.c macos/vfs.c macos/exchange.c macos/session.S build/busybox.s

.PHONY: linux-durability mac-durability
linux-durability:
	bash tools/build-linux.sh "$(DURABILITY_LKL)" "$(CROSS_COMPILE)" "$(TARGETFLAGS)" durability
build/durability-host.o: core/host.c core/host.h $(DURABILITY_LKL)/lkl.o | build
	$(CC) $(CFLAGS) -I$(DURABILITY_LKL)/arch/lkl/include/uapi -c $< -o $@
build/durability-volume.o: lab/volume.c core/volume.h core/host.h macos/port.h | build
	$(CC) $(CFLAGS) -DLINXNU_DURABILITY -c $< -o $@
build/durability.elf: build/durability-host.o build/switch.o build/stream.o build/durability-volume.o $(DURABILITY_LKL)/lkl.o macos/payload.ld
	$(LD) -pie -Bsymbolic --no-relax --emit-relocs -T macos/payload.ld -o $@ $(filter %.o,$^)
build/durability.s: build/durability.elf tools/macho.py
	python3 tools/macho.py $< $@ --volume
mac-durability: build/busybox.s
	$(MAC_CC) -DLINXNU_DURABILITY -DDISTRO $(MAC_SH) $(MAC_VOLUME) build/busybox.s build/durability.s -o build/durability-test
	python3 -B tests/durability.py build/durability-test

.PHONY: glibc-index mac-glibc mac-session
glibc-index: | build
	sh tools/glibc.sh
	python3 -B tools/glibc.py --index build/glibc-index.json
mac-glibc:
	sh tools/glibc.sh
	@set -e; for name in true cat echo uname dash; do \
		python3 -B tools/glibc.py "$$name" "build/glibc-$$name.s"; \
		$(MAC_CC) -DDISTRO -DGLIBC $(MAC_SH) "build/glibc-$$name.s" build/kernel.s -o "build/glibc-$$name"; \
	done
	python3 -B tests/glibc.py
	$(MAC_CC) -DDISTRO -DGLIBC $(MAC_SH) $(MAC_VOLUME) build/glibc-cat.s build/storage.s -o build/volume-glibc-cat
	python3 -B tests/glibc.py --volume build/volume-glibc-cat
build/busybox.s: tools/distro.py tools/distro.sh build/distro-index.json
	sh tools/distro.sh
	python3 tools/distro.py busybox $@
mac-session: build/busybox.s
	$(MAC_CC) $(MAC_SESSION) build/kernel.s -o build/session
	python3 -B tests/session.py build/session
	$(MAC_CC) $(MAC_SESSION) $(MAC_VOLUME) build/storage.s -o build/volume-session
	python3 -B tests/session.py --volume build/volume-session

.PHONY: wayland mac-wayland
build/wayland-check: wayland/server.c wayland/check.c wayland/server.h wayland/keys.h wayland/slots.h | build
	$(HOSTCC) -O2 -std=gnu11 -Wall -Wextra -Werror wayland/server.c wayland/check.c -o $@
wayland: build/wayland-check
	sh wayland/fetch.sh
	python3 -B wayland/load.py --index build/wayland-index.json
	python3 -B tests/wayland.py wire build/wayland-check
	python3 -B tests/wayland.py linux build/wayland-check build/wayland.sha256
mac-wayland:
	sh wayland/fetch.sh
	python3 -B wayland/load.py build/wayland.s
	$(MAC_CC) -fobjc-arc wayland/host.c wayland/server.c wayland/window.m macos/address.c macos/ash_entry.S build/wayland.s build/kernel.s -framework Cocoa -framework QuartzCore -framework IOSurface -framework Metal -o build/wayland-window
	python3 -B tests/wayland.py native build/wayland.sha256 build/wayland-window --check

include tools/arm-tests.mk

ROOT_LKL ?= $(CURDIR)/vendor/linux-root
PERSISTENCE_LKL ?= $(CURDIR)/vendor/linux-persistence
.PHONY: linux-persistence
linux-persistence:
	bash tools/build-linux.sh "$(PERSISTENCE_LKL)" "$(CROSS_COMPILE)" "$(TARGETFLAGS)" persistence
.PHONY: root-images root-index large-images mac-root arm-root linux-root
linux-root:
	bash tools/build-linux.sh "$(ROOT_LKL)" "$(CROSS_COMPILE)" "$(TARGETFLAGS)" root
build/root-host.o: core/host.c core/host.h $(ROOT_LKL)/lkl.o | build
	$(CC) -I$(ROOT_LKL)/arch/lkl/include/uapi $(CFLAGS) -c $< -o $@
root-images: | build
	sh tools/roots.sh
	python3 -B tools/roots.py --images
large-images: | build
	sh tools/roots.sh
	python3 -B tools/large.py --images
root-index: | build
	sh tools/roots.sh
	python3 -B tools/roots.py --index
build/root.o: lab/root.c core/volume.h core/host.h | build
	$(CC) $(CFLAGS) -DLINXNU_ROOT -c $< -o $@
build/root-volume.o: lab/volume.c core/volume.h core/host.h macos/port.h | build
	$(CC) $(CFLAGS) -DLINXNU_ROOT -c $< -o $@
build/root.elf: build/root-host.o build/switch.o build/stream.o build/root-volume.o build/root.o $(ROOT_LKL)/lkl.o macos/payload.ld
	$(LD) -pie -Bsymbolic --no-relax --emit-relocs -T macos/payload.ld -o $@ $(filter %.o,$^)
build/root.s: build/root.elf tools/macho.py
	python3 tools/macho.py $< $@ --root
build/persistence-host.o: core/host.c core/host.h $(PERSISTENCE_LKL)/lkl.o | build
	$(CC) -I$(PERSISTENCE_LKL)/arch/lkl/include/uapi $(CFLAGS) -c $< -o $@
build/persistence-root.o: lab/root.c core/volume.h core/host.h | build
	$(CC) $(CFLAGS) -DLINXNU_ROOT -DLINXNU_PERSISTENCE -c $< -o $@
build/persistence-volume.o: lab/volume.c core/volume.h core/host.h macos/port.h | build
	$(CC) $(CFLAGS) -DLINXNU_ROOT -DLINXNU_PERSISTENCE -c $< -o $@
build/persistence.elf: build/persistence-host.o build/switch.o build/stream.o build/persistence-volume.o build/persistence-root.o $(PERSISTENCE_LKL)/lkl.o macos/payload.ld
	$(LD) -pie -Bsymbolic --no-relax --emit-relocs -T macos/payload.ld -o $@ $(filter %.o,$^)
build/persistence.s: build/persistence.elf tools/macho.py
	python3 tools/macho.py $< $@ --root
build/roots/program.s: build/root-index.json tools/roots.py tools/distro.py
	sh tools/roots.sh
	python3 -B tools/roots.py $@
mac-root: build/roots/program.s
	python3 -B tools/roots.py --materialize
	$(MAC_CC) -DLINXNU_ROOT $(ARM_SESSION) $(MAC_VOLUME) build/roots/program.s build/root.s -o build/root-shell
	python3 -B tests/root.py build/root-shell
	python3 -B tests/runtime.py alpine build/root-shell
arm-root: build/ref-root.o build/root-index.json
	sh tools/roots.sh
	python3 -B tools/roots.py --materialize
	python3 -B tools/roots.py build/roots/ref.s --linux
	$(ARM_CC) -DLINXNU_ROOT $(ARM_SESSION) $(MAC_VOLUME) build/roots/ref.s build/ref-root.o $(ARM_DELTAS) -o build/ref-root
	python3 -B tests/root.py $(ARM_RUN) build/ref-root
	python3 -B tests/runtime.py alpine $(ARM_RUN) build/ref-root

ARCH_PROGRAMS = dash cat lua gawk
ARCH_FLAGS = -DDISTRO -DGLIBC -DPLAN
.PHONY: arch-index mac-arch arm-arch arch-packages
arch-packages: | build
	python3 -B loader/fetch.py
arch-index: arch-packages
	python3 -B loader/plan.py --index build/arch-index.json
mac-arch: build/arch-index.json arch-packages
	@set -e; for name in $(ARCH_PROGRAMS); do \
		python3 -B loader/plan.py "$$name" "build/arch-$$name.s"; \
		$(MAC_CC) $(ARCH_FLAGS) $(MAC_SH) "build/arch-$$name.s" build/kernel.s -o "build/arch-$$name"; \
	done
	python3 -B tests/loader.py
arm-arch: build/ref-kernel.o build/arch-index.json arch-packages
	@set -e; for name in $(ARCH_PROGRAMS); do \
		python3 -B loader/plan.py "$$name" "build/ref-arch-$$name.s" --linux > "build/ref-arch-$$name.log"; \
		$(ARM_CC) $(ARCH_FLAGS) $(MAC_SH) "build/ref-arch-$$name.s" $(ARM_KERNEL) $$(tail -1 "build/ref-arch-$$name.log") -o "build/arch-$$name"; \
	done
	python3 -B tests/loader.py $(ARM_RUN)

.PHONY: gpu-linux gpu-mac
gpu-linux:
	sh gpu/build.sh
gpu-mac:
	python3 -B gpu/angle.py
	$(MAC_CC) -fobjc-arc -Ibuild/angle/include gpu/bind.c gpu/metal.m build/draw.s -framework Foundation -framework IOSurface -framework Metal -o build/gles-metal
	python3 -B tests/gpu.py metal build/draw.sha256 build/gles-metal

THREADED_SH = -DLINXNU_THREADS -pthread macos/shell.c macos/address.c threads/runtime.c threads/entry.S
BUNDLE_SH = $(ARCH_FLAGS) -DBUNDLE -DSESSION -DLINXNU_ROOT $(THREADED_SH) macos/process.c macos/terminal.c macos/vfs.c macos/cursors.c macos/exchange.c $(MAC_VOLUME)
INSTALLED_IMAGE ?= build/desktop-roots/ext4.img
INSTALLED_PROGRAMS ?=
.PHONY: arm-installed mac-installed
arm-installed: arm-inspect
	python3 -B loader/installed.py --linux --prepare --runner "$(ARM_RUN)" --reader build/ref-inspect "$(INSTALLED_IMAGE)" $(INSTALLED_PROGRAMS) > build/ref-installed.log
	$(ARM_CC) $(BUNDLE_SH) -DLINXNU_NIRI_ROOT build/ref-installed.s build/ref-root.o $$(tail -1 build/ref-installed.log) -o build/ref-installed
mac-installed: mac-inspect
	python3 -B loader/installed.py --prepare "$(INSTALLED_IMAGE)" $(INSTALLED_PROGRAMS)
	$(MAC_CC) $(BUNDLE_SH) -DLINXNU_NIRI_ROOT build/installed.s build/root.s -o build/installed
.PHONY: arch-images mac-arch-root arm-arch-root
arch-images: arch-packages
	python3 -B loader/compose.py --images
mac-arch-root: build/arch-index.json arch-packages
	python3 -B loader/compose.py --materialize
	python3 -B loader/compose.py build/bundle.s
	$(MAC_CC) $(BUNDLE_SH) build/bundle.s build/root.s -o build/arch-root
	python3 -B tests/arch_root.py build/arch-root
	python3 -B tests/runtime.py arch build/arch-root
	python3 -B tests/thread_root.py build/arch-root
	python3 -B tests/pipe_root.py build/arch-root
arm-arch-root: build/ref-root.o build/arch-index.json arch-packages
	python3 -B loader/compose.py --materialize
	python3 -B loader/compose.py build/ref-bundle.s --linux > build/ref-bundle.log
	$(ARM_CC) $(BUNDLE_SH) build/ref-bundle.s build/ref-root.o $$(tail -1 build/ref-bundle.log) -o build/ref-bundle
	python3 -B tests/arch_root.py $(ARM_RUN) build/ref-bundle
	python3 -B tests/runtime.py arch $(ARM_RUN) build/ref-bundle
	python3 -B tests/thread_root.py $(ARM_RUN) build/ref-bundle
	python3 -B tests/pipe_root.py $(ARM_RUN) build/ref-bundle


.PHONY: mac-large arm-large
mac-large: mac-root
	python3 -B tests/large.py --small build/root-shell
arm-large: arm-root
	python3 -B tests/large.py $(ARM_RUN) build/ref-root

THREADS_HOST = -pthread threads/host.c threads/runtime.c threads/entry.S macos/address.c
.PHONY: thread-fixture arm-threads mac-threads native-timers
GUEST_CC = $(CC) $(A64FLAGS) -O2 -Wall -Wextra -Werror -Wformat=2 -Wstrict-prototypes -ffixed-x18 -fstack-protector-strong -fPIE -pie -static-libgcc -pthread -Wl,-z,now,-z,relro,--build-id=none
.PHONY: spawn-fixture arm-spawn-check mac-spawn-check
spawn-fixture: arch-packages
	mkdir -p build/arch-roots
	$(GUEST_CC) threads/spawn_guest.c -o build/arch-roots/spawn-guest.elf
	python3 -B tests/spawn.py --create
arm-spawn-check: arch-packages arm-inspect
	python3 -B tests/spawn.py --materialize
	python3 -B loader/installed.py --linux --prepare --runner "$(ARM_RUN)" --reader build/ref-inspect build/arch-roots/spawn.img bash cat spawn-guest > build/ref-spawn.log
	$(ARM_CC) $(SELECTED_FLAGS) build/ref-installed.s build/ref-root.o $$(tail -1 build/ref-spawn.log) -o build/ref-spawn
	python3 -B tests/spawn.py $(ARM_RUN) build/ref-spawn
mac-spawn-check: arch-packages mac-inspect
	python3 -B tests/spawn.py --materialize
	python3 -B loader/installed.py --prepare build/arch-roots/spawn.img bash cat spawn-guest
	$(MAC_CC) $(SELECTED_FLAGS) build/installed.s build/root.s -o build/spawn
	python3 -B tests/spawn.py build/spawn

thread-fixture: arch-packages
	$(GUEST_CC) threads/guest.c -o build/thread-guest.elf
	python3 -B threads/emit.py --prepare
	python3 -B tests/threads.py --reference $(ARM_RUN)
native-timers: | build
	$(GUEST_CC) threads/guest.c -o build/native-timers
	./build/native-timers timers
arm-threads: build/arch-index.json arch-packages
	python3 -B threads/emit.py build/ref-thread-app.s --linux > build/thread-plan.log
	$(ARM_CC) $(THREADS_HOST) build/ref-thread-app.s $$(tail -1 build/thread-plan.log) -o build/threads
	python3 -B tests/threads.py $(ARM_RUN) build/threads
mac-threads: build/arch-index.json arch-packages
	python3 -B threads/emit.py build/thread-app.s
	$(MAC_CC) $(THREADS_HOST) build/thread-app.s -o build/threads
	python3 -B tests/threads.py build/threads

EGL_COMMON = -DWAYLAND_EGL wayland/host.c wayland/server.c wayland/egl.c gpu/bind.c macos/address.c macos/ash_entry.S
.PHONY: egl-index egl-reference mac-egl mac-weston-egl-client
egl-index: | build
	sh wayland/fetch.sh egl
	python3 -B wayland/render.py --index build/egl-index.json
egl-reference: build/wayland-check
	python3 -B tests/wayland_egl.py linux build/wayland-check build/egl-reference.bin $(EGL_RUNNER)
mac-weston-egl-client: build/egl-index.json
	sh wayland/fetch.sh egl
	python3 -B gpu/angle.py
	python3 -B wayland/render.py build/egl-client.s
	$(MAC_CC) -fobjc-arc -Ibuild/angle/include -DLINXNU_WESTON_CLIENT $(EGL_COMMON) gpu/metal.m build/egl-client.s build/kernel.s -framework Foundation -framework IOSurface -framework Metal -o build/weston-egl-client
mac-egl: build/egl-index.json
	sh wayland/fetch.sh egl
	python3 -B gpu/angle.py
	python3 -B wayland/render.py build/egl.s
	$(MAC_CC) -fobjc-arc -Ibuild/angle/include $(EGL_COMMON) gpu/metal.m gpu/bridge.m wayland/window.m build/egl.s build/kernel.s -framework Cocoa -framework QuartzCore -framework IOSurface -framework Metal -o build/egl-window
	python3 -B tests/wayland_egl.py native build/egl-reference.bin build/egl-window

DESKTOP_FLAGS = $(ARCH_FLAGS) -DLINXNU_DESKTOP $(THREADED_SH) macos/events.c
BUS_FLAGS = $(DESKTOP_FLAGS) -DLINXNU_BUS macos/bus.c
BUS_PROGRAMS = dbus-daemon dbus-send gdbus
BUS_BINARIES = $(addprefix build/,$(BUS_PROGRAMS))
.PHONY: arm-bus mac-bus
arm-bus: build/desktop-index.json desktop-packages build/ref-kernel.o
	@set -e; for program in $(BUS_PROGRAMS); do \
		python3 -B loader/bus.py $$program --linux > build/$$program.log; \
		$(ARM_CC) $(BUS_FLAGS) $(ARM_KERNEL) build/$$program.s $$(tail -1 build/$$program.log) -o build/$$program; \
	done
	python3 -B tests/session_bus.py $(ARM_RUN) $(BUS_BINARIES)
mac-bus: build/desktop-index.json desktop-packages
	test -s build/kernel.s
	@set -e; for program in $(BUS_PROGRAMS); do \
		python3 -B loader/bus.py $$program; \
		$(MAC_CC) $(BUS_FLAGS) build/kernel.s build/$$program.s -o build/$$program; \
	done
	python3 -B tests/session_bus.py $(BUS_BINARIES)
MODULE_FLAGS = $(DESKTOP_FLAGS) -DLINXNU_MODULES
WINIT_FLAGS = $(MODULE_FLAGS) -DLINXNU_WINIT -DLINXNU_TRACE_FAULT -DWAYLAND_EGL macos/winit.c macos/cursors.c macos/assets.c wayland/server.c wayland/egl.c
QT_FILES = -DLINXNU_QT macos/qt_files.c macos/assets.c build/qt-assets.s
ifneq ($(strip $(POND_SOURCE)),)
export POND_SOURCE
QT_FILES += -DLINXNU_POND
POND_FILES = --pond "$$POND_SOURCE"
POND_TEST = --pond
endif
QT_CLIENT = $(MODULE_FLAGS) -DLINXNU_TRACE_FAULT $(QT_FILES) wayland/server.c build/qt.s
ROOT_CLIENT = macos/root_ui.c macos/root_client.c macos/exchange.c core/stream.c
QT_ROOT_FLAGS = $(filter-out macos/assets.c build/qt-assets.s,$(QT_CLIENT)) -DLINXNU_ROOT -DLINXNU_QT_ROOT $(MAC_VOLUME) $(ROOT_CLIENT) build/root-qt.s
WINIT_ROOT_FLAGS = $(filter-out macos/assets.c,$(WINIT_FLAGS)) -DLINXNU_ROOT -DLINXNU_WINIT_ROOT $(MAC_VOLUME) $(ROOT_CLIENT) build/root-ui.s build/winit.s
WINIT_RUN ?= $(ARM_RUN)
WESTON_CLIENT = -DLINXNU_WESTON_CLIENT wayland/host.c wayland/server.c macos/address.c macos/ash_entry.S
.PHONY: module-packages module-index mac-modules arm-modules
module-packages: arch-packages
	python3 -B loader/modules.py --fetch
module-index: module-packages
	python3 -B loader/modules.py --index
	$(GUEST_CC) -Wl,-z,separate-code threads/events_guest.c -o build/events-guest.elf
	$(GUEST_CC) -fPIC -shared -Wl,-z,separate-code,-soname,libevents.so.1 threads/events_guest.c -o build/libevents.so.1
	python3 -B tests/elf_layout.py
	python3 -B threads/emit.py --events --prepare
	python3 -B tests/modules.py reference $(ARM_RUN)
mac-modules: build/arch-index.json build/module-index.json module-packages
	python3 -B loader/modules.py
	$(MAC_CC) $(MODULE_FLAGS) build/modules.s build/kernel.s -o build/modules-lua
	python3 -B threads/emit.py --events build/events.s
	$(MAC_CC) $(MODULE_FLAGS) -DLINXNU_DISPLAY_FIXTURE wayland/server.c build/events.s build/kernel.s -o build/events
	python3 -B tests/modules.py hosted
arm-modules: build/ref-kernel.o build/arch-index.json build/module-index.json module-packages
	python3 -B loader/modules.py --linux > build/modules.log
	$(ARM_CC) $(MODULE_FLAGS) build/modules.s $(ARM_KERNEL) $$(tail -1 build/modules.log) -o build/modules-lua
	python3 -B threads/emit.py --events build/events.s --linux > build/events.log
	$(ARM_CC) $(MODULE_FLAGS) -DLINXNU_DISPLAY_FIXTURE wayland/server.c build/events.s $(ARM_KERNEL) $$(tail -1 build/events.log) -o build/events
	python3 -B tests/modules.py hosted $(ARM_RUN)

DESKTOP_APPS = niri quickshell
.PHONY: desktop-packages desktop-index desktop-reference mac-desktop arm-desktop
desktop-packages: | build
	python3 -B loader/desktop_packages.py
	python3 -B tests/packages.py
desktop-index: desktop-packages
	python3 -B loader/desktop.py --index
	python3 -B tests/pixman.py
desktop-reference: desktop-packages
	python3 -B tests/desktop.py reference $(ARM_RUN)
	python3 -B loader/assets.py --keymap $(ARM_RUN)
	python3 -B tests/assets.py
.PHONY: arm-winit mac-winit arm-weston-client mac-weston-client arm-quickshell mac-quickshell
arm-weston-client: build/ref-kernel.o build/wayland-index.json build/wayland-check
	sh wayland/fetch.sh
	python3 -B wayland/load.py build/ref-wayland.s --linux
	$(ARM_CC) $(WESTON_CLIENT) build/ref-wayland.s $(ARM_KERNEL) $(ARM_DELTAS) -Wl,--defsym,_client_delta=_wayland_client_data-_wayland_client,--defsym,_ffi_delta=_wayland_ffi_data-_wayland_ffi -o build/weston-client
	python3 -B tests/wayland.py standalone build/wayland-check build/wayland.sha256 $(ARM_RUN) build/weston-client
mac-weston-client: build/wayland-index.json
	sh wayland/fetch.sh
	python3 -B wayland/load.py build/wayland.s
	$(MAC_CC) $(WESTON_CLIENT) build/wayland.s build/kernel.s -o build/weston-client
.PHONY: arm-quickshell-plan mac-quickshell-plan
arm-quickshell-plan: build/desktop-index.json desktop-packages
	python3 -B loader/qt.py $(POND_FILES) --linux > build/qt-plan.log
arm-quickshell: build/ref-kernel.o arm-quickshell-plan
	$(ARM_CC) tests/assets.c $(QT_FILES) $(ARM_KERNEL) -o build/test-qt-assets
	$(ARM_RUN) build/test-qt-assets
	$(ARM_CC) tests/qt_files.c $(QT_FILES) $(ARM_KERNEL) -o build/test-qt-files
	$(ARM_RUN) build/test-qt-files
	$(ARM_CC) $(QT_CLIENT) $(ARM_KERNEL) $$(tail -1 build/qt-plan.log) -o build/qs-client
mac-quickshell-plan: build/desktop-index.json desktop-packages
	python3 -B loader/qt.py $(POND_FILES)
mac-quickshell: mac-quickshell-plan
	$(MAC_CC) tests/assets.c $(QT_FILES) build/kernel.s -o build/test-qt-assets
	build/test-qt-assets
	$(MAC_CC) tests/qt_files.c $(QT_FILES) build/kernel.s -o build/test-qt-files
	build/test-qt-files
	$(MAC_CC) $(QT_CLIENT) build/kernel.s -o build/qs-client
QT_EGL_FILES = $(filter-out build/qt-assets.s,$(QT_FILES)) -DLINXNU_QT_EGL build/qt-egl-assets.s
QT_EGL_CLIENT = $(filter-out build/qt.s build/qt-assets.s,$(QT_CLIENT)) -DLINXNU_QT_EGL -DLINXNU_CLIENT_EGL -DWAYLAND_EGL macos/client_egl.c wayland/egl.c build/qt-egl.o build/qt-egl-assets.s
QT_EGL_ROOT = $(filter-out macos/assets.c build/qt-egl-assets.s,$(QT_EGL_CLIENT)) -DLINXNU_ROOT -DLINXNU_QT_ROOT $(MAC_VOLUME) $(ROOT_CLIENT) build/root-qt-egl.s
MAC_ROOT_POND = $(MAC_CC) -fobjc-arc -Ibuild/angle/include -Wstrict-prototypes -Wformat=2 $(filter-out -DLINXNU_POND,$(QT_EGL_ROOT)) -DLINXNU_POND gpu/metal.m build/root.s -framework Foundation -framework IOSurface -framework Metal -o build/root-qs-egl
MAC_ROOT_WINIT = $(MAC_CC) -fobjc-arc -Ibuild/angle/include $(WINIT_ROOT_FLAGS) -DLINXNU_WINDOW macos/desktop.m macos/keyboard.c gpu/metal.m gpu/bridge.m build/root.s -framework Cocoa -framework QuartzCore -framework IOSurface -framework Metal -o build/root-winit
.PHONY: arm-quickshell-egl mac-quickshell-egl
arm-quickshell-egl: arm-winit
	test -n "$$POND_SOURCE"
	python3 -B loader/qt_egl.py --pond "$$POND_SOURCE" --linux > build/qt-egl-plan.log
	python3 -B tests/qt_controls.py
	$(ARM_CC) tests/qt_files.c $(QT_EGL_FILES) $(ARM_KERNEL) -o build/test-qt-egl-files
	$(ARM_RUN) build/test-qt-egl-files
	$(CC) $(A64FLAGS) -c build/qt-egl.s -o build/qt-egl.o
	$(filter-out -static,$(ARM_CC)) -Wstrict-prototypes -Wformat=2 $(QT_EGL_CLIENT) $(ARM_KERNEL) $$(tail -1 build/qt-egl-plan.log) -ldl -o build/qs-egl
	EGL_PLATFORM=surfaceless LIBGL_ALWAYS_SOFTWARE=1 GALLIUM_DRIVER=softpipe MESA_SHADER_CACHE_DISABLE=1 python3 -B tests/qt_egl.py linux $(WINIT_RUN) build/winit build/qs-egl
	EGL_PLATFORM=surfaceless LIBGL_ALWAYS_SOFTWARE=1 GALLIUM_DRIVER=softpipe MESA_SHADER_CACHE_DISABLE=1 python3 -B tests/pond_map.py $(WINIT_RUN) build/winit build/qs-egl build/weston-client
mac-quickshell-egl: mac-winit
	test -n "$$POND_SOURCE"
	python3 -B loader/qt_egl.py --pond "$$POND_SOURCE"
	python3 -B tests/qt_controls.py
	$(MAC_CC) tests/qt_files.c $(QT_EGL_FILES) build/kernel.s -o build/test-qt-egl-files
	build/test-qt-egl-files
	$(MAC_CC) -c build/qt-egl.s -o build/qt-egl.o
	$(MAC_CC) -fobjc-arc -Ibuild/angle/include -Wstrict-prototypes -Wformat=2 $(QT_EGL_CLIENT) gpu/metal.m build/kernel.s -framework Foundation -framework IOSurface -framework Metal -o build/qs-egl
	python3 -B tests/qt_egl.py metal build/winit build/qs-egl
	python3 -B tests/pond_map.py build/winit build/qs-egl build/weston-client

.PHONY: arm-quickshell-egl-root mac-quickshell-egl-root
arm-quickshell-egl-root: arm-quickshell-egl arm-winit-root arm-desktop-root
	$(filter-out -static,$(ARM_CC)) -Wstrict-prototypes -Wformat=2 $(QT_EGL_ROOT) build/ref-root.o $$(tail -1 build/qt-egl-plan.log) -ldl -o build/root-qs-egl
	LINXNU_QT_TRANSFER=verify LINXNU_METAL_UPLOAD=verify EGL_PLATFORM=surfaceless LIBGL_ALWAYS_SOFTWARE=1 GALLIUM_DRIVER=softpipe MESA_SHADER_CACHE_DISABLE=1 python3 -B tests/qt_egl.py linux --root build/desktop-roots/ext4.img $(WINIT_RUN) build/root-winit build/root-qs-egl build/ref-desktop-root
mac-quickshell-egl-root: mac-quickshell-egl mac-winit-root mac-desktop-root
	$(MAC_ROOT_POND)
	LINXNU_QT_TRANSFER=verify LINXNU_METAL_UPLOAD=verify python3 -B tests/qt_egl.py metal --root build/desktop-roots/ext4.img build/root-winit build/root-qs-egl build/desktop-root

.PHONY: arm-quickshell-egl-overlays mac-quickshell-egl-overlays
arm-quickshell-egl-overlays: arm-quickshell-egl-root arm-bus arm-persistence-writer
	LINXNU_QT_TRANSFER=verify LINXNU_METAL_UPLOAD=verify EGL_PLATFORM=surfaceless LIBGL_ALWAYS_SOFTWARE=1 GALLIUM_DRIVER=softpipe MESA_SHADER_CACHE_DISABLE=1 python3 -B tests/qt_egl.py linux --root build/desktop-roots/btrfs-16.img --bus $(WINIT_RUN) build/root-winit build/root-qs-egl build/ref-desktop-root build/dbus-daemon build/gdbus
	EGL_PLATFORM=surfaceless LIBGL_ALWAYS_SOFTWARE=1 GALLIUM_DRIVER=softpipe MESA_SHADER_CACHE_DISABLE=1 python3 -B tests/desktop_apps.py --search build/desktop-roots/btrfs-split.img $(WINIT_RUN) build/root-winit build/root-qs-egl build/ref-desktop-root build/dbus-daemon
	EGL_PLATFORM=surfaceless LIBGL_ALWAYS_SOFTWARE=1 GALLIUM_DRIVER=softpipe MESA_SHADER_CACHE_DISABLE=1 python3 -B tests/pond_sidebar.py build/desktop-roots/btrfs-split.img $(WINIT_RUN) build/root-winit build/root-qs-egl build/ref-desktop-root build/dbus-daemon build/gdbus
	EGL_PLATFORM=surfaceless LIBGL_ALWAYS_SOFTWARE=1 GALLIUM_DRIVER=softpipe MESA_SHADER_CACHE_DISABLE=1 python3 -B tests/pond_photo.py build/desktop-roots/btrfs-split.img $(WINIT_RUN) build/root-winit build/root-qs-egl build/ref-desktop-root build/dbus-daemon build/ref-persistence-test
mac-quickshell-egl-overlays: mac-quickshell-egl-root mac-bus mac-persistence-writer
	LINXNU_QT_TRANSFER=verify LINXNU_METAL_UPLOAD=verify python3 -B tests/qt_egl.py metal --root build/desktop-roots/btrfs-16.img --bus build/root-winit build/root-qs-egl build/desktop-root build/dbus-daemon build/gdbus
	python3 -B tests/desktop_apps.py --search build/desktop-roots/btrfs-split.img build/root-winit build/root-qs-egl build/desktop-root build/dbus-daemon
	python3 -B tests/pond_sidebar.py build/desktop-roots/btrfs-split.img build/root-winit build/root-qs-egl build/desktop-root build/dbus-daemon build/gdbus
	python3 -B tests/pond_photo.py build/desktop-roots/btrfs-split.img build/root-winit build/root-qs-egl build/desktop-root build/dbus-daemon build/persistence-test

.PHONY: arm-winit-plan mac-winit-plan
arm-winit-plan: build/desktop-index.json desktop-packages
	python3 -B loader/winit_plan.py --linux > build/winit.log
mac-winit-plan: build/desktop-index.json desktop-packages
	python3 -B gpu/angle.py
	python3 -B loader/winit_plan.py > build/winit.log
arm-winit: build/ref-kernel.o arm-winit-plan build/keymap.xkb arm-weston-client
	python3 -B loader/assets.py build/assets.s --linux
	$(ARM_CC) tests/assets.c macos/assets.c build/assets.s $(ARM_KERNEL) -o build/test-assets
	$(ARM_RUN) build/test-assets
	$(filter-out -static,$(ARM_CC)) $(WINIT_FLAGS) build/assets.s build/winit.s $(ARM_KERNEL) $$(tail -1 build/winit.log) -ldl -o build/winit
	EGL_PLATFORM=surfaceless LIBGL_ALWAYS_SOFTWARE=1 GALLIUM_DRIVER=softpipe MESA_SHADER_CACHE_DISABLE=1 python3 -B tests/winit.py linux $(WINIT_RUN) build/winit build/weston-client
	EGL_PLATFORM=surfaceless LIBGL_ALWAYS_SOFTWARE=1 GALLIUM_DRIVER=softpipe MESA_SHADER_CACHE_DISABLE=1 python3 -B tests/window.py linux $(WINIT_RUN) build/winit
mac-winit: mac-winit-plan build/keymap.xkb mac-weston-client
	python3 -B loader/assets.py build/assets.s
	$(MAC_CC) tests/assets.c macos/assets.c build/assets.s build/kernel.s -o build/test-assets
	build/test-assets
	$(MAC_CC) -fobjc-arc -Ibuild/angle/include $(WINIT_FLAGS) -DLINXNU_WINDOW macos/desktop.m macos/keyboard.c gpu/metal.m gpu/bridge.m build/assets.s build/winit.s build/kernel.s -framework Cocoa -framework QuartzCore -framework IOSurface -framework Metal -o build/winit
	python3 -B tests/winit.py metal build/winit build/weston-client
	python3 -B tests/window.py metal build/winit
.PHONY: arm-egl-session mac-egl-session mac-egl-transfer
arm-egl-session: arm-winit arm-quickshell arm-weston-egl-client
	EGL_PLATFORM=surfaceless LIBGL_ALWAYS_SOFTWARE=1 GALLIUM_DRIVER=softpipe MESA_SHADER_CACHE_DISABLE=1 python3 -B tests/desktop_session.py linux --egl $(POND_TEST) $(WINIT_RUN) build/winit build/qs-client build/weston-egl-client
mac-egl-session: mac-winit mac-quickshell mac-weston-egl-client
	python3 -B tests/desktop_session.py metal --egl $(POND_TEST) build/winit build/qs-client build/weston-egl-client
mac-egl-transfer: mac-winit mac-quickshell mac-weston-egl-client
	python3 -B tests/metal_transfer.py $(POND_TEST) build/winit build/qs-client build/weston-egl-client
.PHONY: arm-desktop-session mac-desktop-session arm-root-session mac-root-session
arm-desktop-session: arm-winit arm-quickshell
	EGL_PLATFORM=surfaceless LIBGL_ALWAYS_SOFTWARE=1 GALLIUM_DRIVER=softpipe MESA_SHADER_CACHE_DISABLE=1 python3 -B tests/desktop_session.py linux $(POND_TEST) $(WINIT_RUN) build/winit build/qs-client build/weston-client
ifneq ($(strip $(POND_SOURCE)),)
	EGL_PLATFORM=surfaceless LIBGL_ALWAYS_SOFTWARE=1 GALLIUM_DRIVER=softpipe MESA_SHADER_CACHE_DISABLE=1 python3 -B tests/pond_workspace.py $(WINIT_RUN) build/winit build/qs-client build/weston-client
endif
mac-desktop-session: mac-winit mac-quickshell
	python3 -B tests/desktop_session.py metal $(POND_TEST) build/winit build/qs-client build/weston-client
ifneq ($(strip $(POND_SOURCE)),)
	python3 -B tests/pond_workspace.py build/winit build/qs-client build/weston-client
endif
.PHONY: arm-quickshell-root mac-quickshell-root
arm-quickshell-root: arm-quickshell-plan build/ref-root.o desktop-root-files
	python3 -B loader/root_ui.py --qt $(POND_FILES) --linux
	$(ARM_CC) $(QT_ROOT_FLAGS) build/ref-root.o $$(tail -1 build/qt-plan.log) -o build/root-qs
	python3 -B tests/qt_root.py $(ARM_RUN) build/root-qs
mac-quickshell-root: mac-quickshell-plan desktop-root-files
	python3 -B loader/root_ui.py --qt $(POND_FILES)
	$(MAC_CC) $(QT_ROOT_FLAGS) build/root.s -o build/root-qs
	python3 -B tests/qt_root.py build/root-qs
arm-root-session: arm-winit-root arm-quickshell-root arm-weston-client
	@set -e; for image in ext4 btrfs-16; do \
		EGL_PLATFORM=surfaceless LIBGL_ALWAYS_SOFTWARE=1 GALLIUM_DRIVER=softpipe MESA_SHADER_CACHE_DISABLE=1 python3 -B tests/desktop_session.py --image build/desktop-roots/$$image.img linux $(POND_TEST) $(WINIT_RUN) build/root-winit build/root-qs build/weston-client; \
	done
mac-root-session: mac-winit-root mac-quickshell-root mac-weston-client
	@set -e; for image in ext4 btrfs-16; do \
		python3 -B tests/desktop_session.py --image build/desktop-roots/$$image.img metal $(POND_TEST) build/root-winit build/root-qs build/weston-client; \
	done
.PHONY: arm-workstation mac-workstation arm-pty mac-pty arm-terminal-ui mac-terminal-ui
arm-pty: arm-desktop-root
	@set -e; for image in ext4 btrfs-16; do \
		python3 -B tests/interactive.py build/desktop-roots/$$image.img $(WINIT_RUN) build/ref-desktop-root; \
	done
mac-pty: mac-desktop-root
	@set -e; for image in ext4 btrfs-16; do \
		python3 -B tests/interactive.py build/desktop-roots/$$image.img build/desktop-root; \
	done
arm-terminal-ui: arm-workstation arm-pty
	EGL_PLATFORM=surfaceless LIBGL_ALWAYS_SOFTWARE=1 GALLIUM_DRIVER=softpipe MESA_SHADER_CACHE_DISABLE=1 python3 -B tests/desktop_terminal.py build/desktop-roots/ext4.img $(WINIT_RUN) build/root-winit build/root-qs build/ref-desktop-root
mac-terminal-ui: mac-workstation mac-pty
	python3 -B tests/desktop_terminal.py build/desktop-roots/ext4.img build/root-winit build/root-qs build/desktop-root
arm-workstation: arm-root-session arm-desktop-root arm-bus check-mixed-poll
	@set -e; for image in ext4 btrfs-16; do \
		python3 -B tests/command_bus.py build/desktop-roots/$$image.img $(WINIT_RUN) build/ref-desktop-root build/dbus-daemon build/gdbus; \
		python3 -B tests/shared_root.py --poll build/desktop-roots/$$image.img $(WINIT_RUN) build/ref-desktop-root; \
		python3 -B tests/selection.py build/desktop-roots/$$image.img $(WINIT_RUN) build/ref-desktop-root build/ref-inspect; \
		EGL_PLATFORM=surfaceless LIBGL_ALWAYS_SOFTWARE=1 GALLIUM_DRIVER=softpipe MESA_SHADER_CACHE_DISABLE=1 python3 -B tests/desktop_commands.py build/desktop-roots/$$image.img $(WINIT_RUN) build/root-winit build/root-qs build/ref-desktop-root; \
	done
mac-workstation: mac-root-session mac-desktop-root mac-bus check-mixed-poll build/pasteboard
	@set -e; for image in ext4 btrfs-16; do \
		python3 -B tests/command_bus.py build/desktop-roots/$$image.img build/desktop-root build/dbus-daemon build/gdbus; \
		python3 -B tests/shared_root.py --poll build/desktop-roots/$$image.img build/desktop-root; \
		python3 -B tests/selection.py build/desktop-roots/$$image.img build/desktop-root build/inspect; \
		python3 -B tests/desktop_commands.py build/desktop-roots/$$image.img build/root-winit build/root-qs build/desktop-root; \
	done
	python3 -B tests/launcher.py
.PHONY: arm-notifications mac-notifications arm-wayland-commands mac-wayland-commands arm-foot mac-foot
NOTIFICATION_APPS = build/root-winit build/root-qs
.PHONY: arm-scale mac-scale
arm-scale: arm-workstation
	EGL_PLATFORM=surfaceless LIBGL_ALWAYS_SOFTWARE=1 GALLIUM_DRIVER=softpipe MESA_SHADER_CACHE_DISABLE=1 python3 -B tests/desktop_scale.py build/desktop-roots/ext4.img $(WINIT_RUN) $(NOTIFICATION_APPS) build/ref-desktop-root build/dbus-daemon
mac-scale: mac-workstation
	python3 -B tests/desktop_scale.py build/desktop-roots/ext4.img $(NOTIFICATION_APPS) build/desktop-root build/dbus-daemon
arm-notifications: arm-workstation
	EGL_PLATFORM=surfaceless LIBGL_ALWAYS_SOFTWARE=1 GALLIUM_DRIVER=softpipe MESA_SHADER_CACHE_DISABLE=1 python3 -B tests/notifications.py build/desktop-roots/ext4.img $(WINIT_RUN) $(NOTIFICATION_APPS) build/ref-desktop-root build/dbus-daemon build/gdbus
mac-notifications: mac-workstation
	python3 -B tests/notifications.py build/desktop-roots/ext4.img $(NOTIFICATION_APPS) build/desktop-root build/dbus-daemon build/gdbus
arm-wayland-commands: arm-workstation
	EGL_PLATFORM=surfaceless LIBGL_ALWAYS_SOFTWARE=1 GALLIUM_DRIVER=softpipe MESA_SHADER_CACHE_DISABLE=1 python3 -B tests/wayland_commands.py build/desktop-roots/btrfs-16.img $(WINIT_RUN) $(NOTIFICATION_APPS) build/ref-desktop-root build/dbus-daemon
	EGL_PLATFORM=surfaceless LIBGL_ALWAYS_SOFTWARE=1 GALLIUM_DRIVER=softpipe MESA_SHADER_CACHE_DISABLE=1 python3 -B tests/image_viewer.py build/desktop-roots/btrfs-split.img $(WINIT_RUN) build/root-winit build/ref-desktop-root build/dbus-daemon
mac-wayland-commands: mac-workstation
	python3 -B tests/wayland_commands.py build/desktop-roots/btrfs-16.img $(NOTIFICATION_APPS) build/desktop-root build/dbus-daemon
	python3 -B tests/image_viewer.py build/desktop-roots/btrfs-split.img build/root-winit build/desktop-root build/dbus-daemon
arm-foot: arm-workstation
	EGL_PLATFORM=surfaceless LIBGL_ALWAYS_SOFTWARE=1 GALLIUM_DRIVER=softpipe MESA_SHADER_CACHE_DISABLE=1 python3 -B tests/foot.py build/desktop-roots/btrfs-16.img $(WINIT_RUN) $(NOTIFICATION_APPS) build/ref-desktop-root build/dbus-daemon
	EGL_PLATFORM=surfaceless LIBGL_ALWAYS_SOFTWARE=1 GALLIUM_DRIVER=softpipe MESA_SHADER_CACHE_DISABLE=1 python3 -B tests/desktop_files.py build/desktop-roots/ext4.img $(WINIT_RUN) $(NOTIFICATION_APPS) build/ref-desktop-root build/dbus-daemon
mac-foot: mac-workstation
	python3 -B tests/foot.py build/desktop-roots/btrfs-16.img $(NOTIFICATION_APPS) build/desktop-root build/dbus-daemon
	python3 -B tests/desktop_files.py build/desktop-roots/ext4.img $(NOTIFICATION_APPS) build/desktop-root build/dbus-daemon
.PHONY: arm-egl-commands mac-egl-commands
EGL_COMMANDS = $(BUNDLE_SH) -DLINXNU_NIRI_ROOT -DLINXNU_DESKTOP_COMMANDS -DLINXNU_CLIENT_EGL -DWAYLAND_EGL macos/events.c macos/client_egl.c wayland/egl.c
SELECTED_COMMANDS ?= bashbug cat mg mkdir seq sort wc weston-simple-egl weston-simple-shm
SELECTED_LIMIT ?= 16
SELECTED_FLAGS = $(BUNDLE_SH) -DLINXNU_NIRI_ROOT -DLINXNU_DESKTOP_COMMANDS -DLINXNU_SPAWN macos/events.c macos/spawn.c macos/worker.c
.PHONY: arm-selected-desktop mac-selected-desktop arm-selected-check mac-selected-check
arm-selected-desktop: arm-inspect arm-winit-root arm-quickshell-root arm-bus
	python3 -B loader/installed.py --desktop --select "$(SELECTED_LIMIT)" --linux --runner "$(ARM_RUN)" --reader build/ref-inspect "$(INSTALLED_IMAGE)" $(SELECTED_COMMANDS) > build/ref-selected-desktop.log
	@grep -E '^(Selected|Excluded|Resolved) ' build/ref-selected-desktop.log
	@$(call link_arm_commands,build/ref-selected-desktop,build/ref-selected-desktop)
mac-selected-desktop: mac-inspect mac-winit-root mac-quickshell-root mac-bus
	python3 -B loader/installed.py --desktop --select "$(SELECTED_LIMIT)" "$(INSTALLED_IMAGE)" $(SELECTED_COMMANDS) > build/selected-desktop.log
	@grep -E '^(Selected|Excluded|Resolved) ' build/selected-desktop.log
	@$(call link_mac_commands,build/selected-desktop,build/selected-desktop)
arm-selected-check: arm-selected-desktop
	EGL_PLATFORM=surfaceless LIBGL_ALWAYS_SOFTWARE=1 GALLIUM_DRIVER=softpipe MESA_SHADER_CACHE_DISABLE=1 python3 -B tests/selected_desktop.py $(POND_TEST) $(WINIT_RUN)
mac-selected-check: mac-selected-desktop
	python3 -B tests/selected_desktop.py $(POND_TEST)
.PHONY: arm-x11-check mac-x11-check
arm-x11-check mac-x11-check: INSTALLED_IMAGE = build/desktop-roots/x11.img
arm-x11-check mac-x11-check: SELECTED_COMMANDS = --installed-apps xsetroot xedit xwininfo xsel
arm-x11-check mac-x11-check: SELECTED_LIMIT = 8
arm-x11-check: arm-selected-desktop check-display-bus build/ref-persistence.o
	EGL_PLATFORM=surfaceless LIBGL_ALWAYS_SOFTWARE=1 GALLIUM_DRIVER=llvmpipe MESA_SHADER_CACHE_DISABLE=1 python3 -B tests/x11_apps.py $(INSTALLED_IMAGE) $(WINIT_RUN) build/root-winit build/ref-selected-desktop build/dbus-daemon
	$(ARM_CC) $(SESSION_ROOT) -DLINXNU_PERSISTENCE build/ref-selected-desktop.s build/ref-persistence.o $$(tail -1 build/ref-selected-desktop.log) -o build/ref-x11-rw
	EGL_PLATFORM=surfaceless LIBGL_ALWAYS_SOFTWARE=1 GALLIUM_DRIVER=llvmpipe MESA_SHADER_CACHE_DISABLE=1 python3 -B tests/x11_editor.py $(INSTALLED_IMAGE) $(WINIT_RUN) build/root-winit build/root-qs build/ref-selected-desktop build/ref-x11-rw build/dbus-daemon
mac-x11-check: mac-selected-desktop check-display-bus
	python3 -B tests/x11_apps.py $(INSTALLED_IMAGE) build/root-winit build/selected-desktop build/dbus-daemon
	$(MAC_CC) $(SESSION_ROOT) -DLINXNU_PERSISTENCE build/selected-desktop.s build/persistence.s -o build/x11-rw
	python3 -B tests/x11_editor.py $(INSTALLED_IMAGE) build/root-winit build/root-qs build/selected-desktop build/x11-rw build/dbus-daemon
.PHONY: arm-gtk-check mac-gtk-check arm-file-manager-check mac-file-manager-check
.PHONY: arm-gnome-check mac-gnome-check arm-gtk-runtime mac-gtk-runtime
arm-gnome-check mac-gnome-check: SELECTED_COMMANDS = --gtk-gl --installed-apps nautilus gnome-text-editor sqlite3
arm-gnome-check mac-gnome-check: GTK_TEST = tests/gnome_session.py
arm-gnome-check mac-gnome-check: GTK_OPTIONS = $(filter --gtk-gl,$(SELECTED_COMMANDS))
mac-file-manager-check: build/test-file-promise build/test-file-drop
arm-file-manager-check mac-file-manager-check: SELECTED_COMMANDS = --installed-apps pcmanfm l3afpad
arm-file-manager-check mac-file-manager-check: GTK_TEST = tests/file_manager.py
arm-gtk-check mac-gtk-check: GTK_TEST = tests/gtk_editor.py
arm-gtk-check mac-gtk-check: SELECTED_COMMANDS = --installed-apps l3afpad
arm-gtk-check mac-gtk-check: SELECTED_LIMIT = 2
arm-file-manager-check mac-file-manager-check: SELECTED_LIMIT = 3
arm-gnome-check mac-gnome-check: SELECTED_LIMIT = 4
arm-gtk-runtime: arm-selected-desktop build/ref-persistence.o
	$(ARM_CC) $(SESSION_ROOT) -DLINXNU_PERSISTENCE $(call selected_adapters,build/ref-selected-desktop) build/ref-selected-desktop.s build/ref-persistence.o $$(tail -1 build/ref-selected-desktop.log) -o build/ref-gtk-rw
arm-gtk-check arm-file-manager-check arm-gnome-check: arm-gtk-runtime
	$(if $(filter arm-gnome-check,$@),grep -qx 'Selected SQLite WAL index' build/ref-selected-desktop.log)
	$(if $(GTK_OPTIONS),grep -qx 'Selected GTK 4 GLES' build/ref-selected-desktop.log)
	$(if $(filter-out arm-gnome-check,$@),grep -qx 'Selected GTK icons' build/ref-selected-desktop.log)
	EGL_PLATFORM=surfaceless LIBGL_ALWAYS_SOFTWARE=1 GALLIUM_DRIVER=llvmpipe MESA_SHADER_CACHE_DISABLE=1 python3 -B $(GTK_TEST) "$(INSTALLED_IMAGE)" $(GTK_OPTIONS) $(WINIT_RUN) build/root-winit build/root-qs build/ref-selected-desktop build/ref-gtk-rw build/dbus-daemon
mac-gtk-runtime: mac-selected-desktop
	$(MAC_CC) $(SESSION_ROOT) -DLINXNU_PERSISTENCE $(call selected_adapters,build/selected-desktop) build/selected-desktop.s build/persistence.s -o build/gtk-rw
mac-gtk-check mac-file-manager-check mac-gnome-check: mac-gtk-runtime
	$(if $(filter mac-gnome-check,$@),grep -qx 'Selected SQLite WAL index' build/selected-desktop.log)
	$(if $(GTK_OPTIONS),grep -qx 'Selected GTK 4 GLES' build/selected-desktop.log)
	$(if $(filter-out mac-gnome-check,$@),grep -qx 'Selected GTK icons' build/selected-desktop.log)
	python3 -B $(GTK_TEST) "$(INSTALLED_IMAGE)" $(GTK_OPTIONS) build/root-winit build/root-qs build/selected-desktop build/gtk-rw build/dbus-daemon
.PHONY: arm-audio-check mac-audio-check
arm-audio-check mac-audio-check: SELECTED_COMMANDS = aplay
arm-audio-check mac-audio-check: SELECTED_LIMIT = 2
arm-audio-check: arm-selected-desktop
	grep -qx 'Selected ALSA playback' build/ref-selected-desktop.log
	EGL_PLATFORM=surfaceless LIBGL_ALWAYS_SOFTWARE=1 GALLIUM_DRIVER=llvmpipe MESA_SHADER_CACHE_DISABLE=1 python3 -B tests/pcm_session.py "$(INSTALLED_IMAGE)" $(WINIT_RUN) build/root-winit build/ref-selected-desktop build/dbus-daemon -
mac-audio-check: mac-selected-desktop build/playback
	grep -qx 'Selected ALSA playback' build/selected-desktop.log
	python3 -B tests/pcm_session.py "$(INSTALLED_IMAGE)" build/root-winit build/selected-desktop build/dbus-daemon build/playback
.PHONY: arm-vulkan-check mac-vulkan-check
arm-vulkan-check mac-vulkan-check: INSTALLED_IMAGE = build/desktop-roots/vulkan.img
arm-vulkan-check mac-vulkan-check: SELECTED_COMMANDS = vkcube vulkaninfo weston-simple-egl weston-simple-vulkan wmenu fuzzel grim curl vkgears es2gears_wayland
arm-vulkan-check mac-vulkan-check: SELECTED_LIMIT = 11
arm-vulkan-check: arm-selected-desktop check-tcp
	EGL_PLATFORM=surfaceless LIBGL_ALWAYS_SOFTWARE=1 GALLIUM_DRIVER=llvmpipe MESA_SHADER_CACHE_DISABLE=1 python3 -B tests/vulkan_desktop.py $(INSTALLED_IMAGE) $(WINIT_RUN) build/root-winit build/ref-selected-desktop build/dbus-daemon
	EGL_PLATFORM=surfaceless LIBGL_ALWAYS_SOFTWARE=1 GALLIUM_DRIVER=llvmpipe MESA_SHADER_CACHE_DISABLE=1 python3 -B tests/wayland_menu.py $(INSTALLED_IMAGE) $(WINIT_RUN) build/root-winit build/ref-selected-desktop build/dbus-daemon
mac-vulkan-check: mac-selected-desktop check-tcp
	python3 -B gpu/moltenvk.py --offline
	python3 -B tests/vulkan_desktop.py $(INSTALLED_IMAGE) build/root-winit build/selected-desktop build/dbus-daemon
	python3 -B tests/wayland_menu.py $(INSTALLED_IMAGE) build/root-winit build/selected-desktop build/dbus-daemon
	python3 -B loader/qt_egl.py --pond "$(POND_SOURCE)"
	$(MAC_CC) -c build/qt-egl.s -o build/qt-egl.o
	$(MAC_ROOT_POND)
	python3 -B tests/metal_desktop.py --vulkan-fullscreen
arm-egl-commands: arm-workstation
	$(filter-out -static,$(ARM_CC)) $(EGL_COMMANDS) build/ref-desktop-root.s build/ref-root.o $$(tail -1 build/ref-desktop-root.log) -ldl -o build/ref-desktop-egl
	EGL_PLATFORM=surfaceless LIBGL_ALWAYS_SOFTWARE=1 GALLIUM_DRIVER=softpipe MESA_SHADER_CACHE_DISABLE=1 python3 -B tests/egl_commands.py build/desktop-roots/btrfs-16.img $(WINIT_RUN) $(NOTIFICATION_APPS) build/ref-desktop-egl build/dbus-daemon
	EGL_PLATFORM=surfaceless LIBGL_ALWAYS_SOFTWARE=1 GALLIUM_DRIVER=softpipe MESA_SHADER_CACHE_DISABLE=1 python3 -B tests/egl_commands.py build/desktop-roots/btrfs-16.img --foot-exec $(WINIT_RUN) $(NOTIFICATION_APPS) build/ref-desktop-egl build/dbus-daemon
mac-egl-commands: mac-workstation
	$(MAC_CC) -fobjc-arc -Ibuild/angle/include $(EGL_COMMANDS) gpu/metal.m build/desktop-root.s build/root.s -framework Foundation -framework IOSurface -framework Metal -o build/desktop-egl
	python3 -B tests/egl_commands.py build/desktop-roots/btrfs-16.img $(NOTIFICATION_APPS) build/desktop-egl build/dbus-daemon
	python3 -B tests/egl_commands.py build/desktop-roots/btrfs-16.img --foot-exec $(NOTIFICATION_APPS) build/desktop-egl build/dbus-daemon
.PHONY: arm-combined-egl arm-egl-callbacks mac-metal-buffers
arm-egl-callbacks: | build
	$(filter-out -static,$(ARM_CC)) -DLINXNU_CLIENT_EGL -DWAYLAND_EGL -DPACKAGED_WAYLAND -ffunction-sections -fdata-sections -Wl,--gc-sections tests/egl_callbacks.c -l:libwayland-client.so.0 -ldl -o build/test-egl-callbacks
	$(WINIT_RUN) $(abspath build/test-egl-callbacks)
	$(filter-out -static,$(ARM_CC)) -DLINXNU_WINIT -DWAYLAND_EGL -DPACKAGED_WAYLAND -ffunction-sections -fdata-sections -Wl,--gc-sections tests/border.c -lEGL -lGLESv2 -ldl -o build/test-border
	EGL_PLATFORM=surfaceless LIBGL_ALWAYS_SOFTWARE=1 GALLIUM_DRIVER=softpipe MESA_SHADER_CACHE_DISABLE=1 $(WINIT_RUN) $(abspath build/test-border)
arm-combined-egl: arm-egl-callbacks arm-egl-commands arm-quickshell-egl-root
	EGL_PLATFORM=surfaceless LIBGL_ALWAYS_SOFTWARE=1 GALLIUM_DRIVER=softpipe MESA_SHADER_CACHE_DISABLE=1 python3 -B tests/metal_desktop.py $(WINIT_RUN)
mac-metal-buffers: mac-egl-commands mac-quickshell-egl-root
	python3 -B tests/metal_desktop.py
mac-desktop: build/desktop-index.json desktop-packages
	@set -e; for name in $(DESKTOP_APPS); do \
		python3 -B loader/desktop.py "$$name" > "build/desktop-$$name.log"; \
		$(MAC_CC) $(DESKTOP_FLAGS) "build/desktop-$$name.s" build/kernel.s -o "build/desktop-$$name"; \
	done
	python3 -B tests/desktop.py hosted
arm-desktop: build/ref-kernel.o build/desktop-index.json desktop-packages
	@set -e; for name in $(DESKTOP_APPS); do \
		python3 -B loader/desktop.py "$$name" --linux > "build/desktop-$$name.log"; \
		$(ARM_CC) $(DESKTOP_FLAGS) "build/desktop-$$name.s" $(ARM_KERNEL) $$(tail -1 "build/desktop-$$name.log") -o "build/desktop-$$name"; \
	done
	python3 -B tests/desktop.py hosted $(ARM_RUN)

.PHONY: niri-images mac-niri-root arm-niri-root
niri-images: arch-packages desktop-packages
	python3 -B loader/compose.py --niri --images
mac-niri-root: build/arch-index.json build/desktop-index.json arch-packages desktop-packages
	python3 -B loader/compose.py --niri --materialize
	python3 -B loader/compose.py --niri build/niri-root.s
	$(MAC_CC) $(BUNDLE_SH) -DLINXNU_NIRI_ROOT build/niri-root.s build/root.s -o build/niri-root
	python3 -B tests/niri_root.py build/niri-root
arm-niri-root: build/ref-root.o build/arch-index.json build/desktop-index.json arch-packages desktop-packages
	python3 -B loader/compose.py --niri --materialize
	python3 -B loader/compose.py --niri build/ref-niri-root.s --linux > build/ref-niri-root.log
	$(ARM_CC) $(BUNDLE_SH) -DLINXNU_NIRI_ROOT build/ref-niri-root.s build/ref-root.o $$(tail -1 build/ref-niri-root.log) -o build/ref-niri-root
	python3 -B tests/niri_root.py $(ARM_RUN) build/ref-niri-root

.PHONY: desktop-images desktop-root-files mac-desktop-root arm-desktop-root mac-winit-root arm-winit-root
desktop-images: arch-packages desktop-packages
	python3 -B loader/compose.py --desktop $(POND_FILES) --images
ifneq ($(strip $(POND_SOURCE)),)
	python3 -ISB tests/aurora_install.py "$$POND_SOURCE"
endif
desktop-root-files: build/arch-index.json build/desktop-index.json arch-packages desktop-packages
	python3 -B loader/compose.py --desktop $(POND_FILES) --materialize
mac-desktop-root: desktop-root-files mac-inspect
	python3 -B loader/installed.py --desktop --discover build/desktop-roots/ext4.img
	$(MAC_CC) $(BUNDLE_SH) -DLINXNU_NIRI_ROOT -DLINXNU_DESKTOP_COMMANDS macos/events.c build/desktop-root.s build/root.s -o build/desktop-root
	python3 -B tests/desktop_root.py build/desktop-root
arm-desktop-root: build/ref-root.o desktop-root-files arm-inspect
	python3 -B loader/installed.py --desktop --discover --linux --runner "$(ARM_RUN)" --reader build/ref-inspect build/desktop-roots/ext4.img > build/ref-desktop-root.log
	$(ARM_CC) $(BUNDLE_SH) -DLINXNU_NIRI_ROOT -DLINXNU_DESKTOP_COMMANDS macos/events.c build/ref-desktop-root.s build/ref-root.o $$(tail -1 build/ref-desktop-root.log) -o build/ref-desktop-root
	python3 -B tests/desktop_root.py $(ARM_RUN) build/ref-desktop-root

.PHONY: claims-offline mac-claims
quality: claims-offline
claims-offline: | build
	$(HOSTCC) -std=gnu11 -O2 -Wall -Wextra -Werror -Wstrict-prototypes -Wformat=2 -DLINXNU_ROOT macos/claims.c core/partition.c -o build/check-claims
	python3 -B tests/claims.py --offline

mac-claims: claims-offline
	python3 -B tests/partition_mount.py --offline
	$(MAC_CC) -Wstrict-prototypes -Wformat=2 -DLINXNU_ROOT -DLINXNU_ATTACHED_TEST macos/claims.c macos/attached.c core/partition.c -framework CoreFoundation -framework IOKit -framework DiskArbitration -o build/attached-claims
	$(MAC_CC) -DLINXNU_ROOT -DLINXNU_MEDIA_FIXTURE $(MEDIA_SUPPORT) macos/claims.c core/partition.c -framework CoreFoundation -framework IOKit -framework DiskArbitration -o build/reader-claims
	python3 -B tests/claims.py --run
	$(MAC_CC) -DLINXNU_ROOT -DLINXNU_PERSISTENCE -DLINXNU_MEDIA_WRITE -DLINXNU_MEDIA_FIXTURE $(MEDIA_SUPPORT) macos/media_access.c $(MEDIA_FRAMEWORKS) -o build/media-access
	python3 -B tests/partition_mount.py --access

.PHONY: mac-attached mac-direct mac-direct-desktop
mac-attached: mac-desktop-root
	$(MAC_CC) $(BUNDLE_SH) -DLINXNU_NIRI_ROOT -DLINXNU_ATTACHED_TEST macos/attached.c build/desktop-root.s build/root.s -framework CoreFoundation -framework IOKit -o build/attached-root
	python3 -B tests/attached.py --run
mac-direct: mac-desktop-root
	$(MAC_CC) $(INSPECT) -DLINXNU_NIRI_ROOT -DLINXNU_ATTACHED_TEST -DLINXNU_DIRECT_TEST macos/attached.c build/root.s -framework CoreFoundation -framework IOKit -o build/direct-inspect
	$(MAC_CC) $(BUNDLE_SH) -DLINXNU_NIRI_ROOT -DLINXNU_ATTACHED_TEST -DLINXNU_DIRECT_TEST macos/attached.c build/desktop-root.s build/root.s -framework CoreFoundation -framework IOKit -o build/direct-root
	python3 -B tests/attached.py --direct
mac-direct-desktop: mac-direct mac-workstation
	python3 -B tests/attached.py --desktop

.PHONY: arm-persistence-writer mac-persistence-writer arm-persistence mac-persistence arm-desktop-persistence mac-desktop-persistence
arm-persistence-writer: arm-desktop-root build/ref-persistence.o
	$(ARM_CC) $(BUNDLE_SH) -DLINXNU_NIRI_ROOT -DLINXNU_PERSISTENCE build/ref-desktop-root.s build/ref-persistence.o $$(tail -1 build/ref-desktop-root.log) -o build/ref-persistence-test
mac-persistence-writer: mac-desktop-root
	$(MAC_CC) $(BUNDLE_SH) -DLINXNU_NIRI_ROOT -DLINXNU_PERSISTENCE build/desktop-root.s build/persistence.s -o build/persistence-test
arm-persistence: arm-persistence-writer
	python3 -B tests/persistence.py $(ARM_RUN) build/ref-persistence-test build/ref-desktop-root
mac-persistence: mac-persistence-writer
	python3 -B tests/persistence.py build/persistence-test build/desktop-root
arm-desktop-persistence: arm-persistence-writer arm-workstation
	EGL_PLATFORM=surfaceless LIBGL_ALWAYS_SOFTWARE=1 GALLIUM_DRIVER=softpipe MESA_SHADER_CACHE_DISABLE=1 python3 -B tests/persistence.py --desktop $(WINIT_RUN) build/ref-persistence-test build/ref-desktop-root $(NOTIFICATION_APPS) build/dbus-daemon
mac-desktop-persistence: mac-persistence-writer mac-workstation
	python3 -B tests/persistence.py --desktop build/persistence-test build/desktop-root $(NOTIFICATION_APPS) build/dbus-daemon

mac-winit-root: desktop-root-files mac-winit-plan build/keymap.xkb
	python3 -B loader/root_ui.py
	$(MAC_ROOT_WINIT)
	python3 -B tests/winit_root.py metal build/root-winit
arm-winit-root: build/ref-root.o desktop-root-files arm-winit-plan build/keymap.xkb
	python3 -B loader/root_ui.py --linux
	$(filter-out -static,$(ARM_CC)) $(WINIT_ROOT_FLAGS) build/ref-root.o $$(tail -1 build/winit.log) -ldl -o build/root-winit
	EGL_PLATFORM=surfaceless LIBGL_ALWAYS_SOFTWARE=1 GALLIUM_DRIVER=softpipe MESA_SHADER_CACHE_DISABLE=1 python3 -B tests/winit_root.py linux $(WINIT_RUN) build/root-winit

.PHONY: arm-nested
arm-nested: desktop-packages build/wayland-check
	sh wayland/fetch.sh
	$(CC) $(A64FLAGS) -O2 -Wall -Wextra -Werror -Wstrict-prototypes -Wformat=2 -fPIC -fvisibility=hidden -shared -pthread -DWAYLAND_EGL -DPACKAGED_WAYLAND wayland/egl.c wayland/server.c wayland/nested.c build/desktop/usr/lib/libwayland-client.so.0 -Wl,-soname,libEGL.so.1,-z,defs,-z,now,-z,relro -ldl -o build/nested-egl.so
	python3 -B tests/nested.py $(ARM_RUN)
	python3 -B tests/quickshell.py $(POND_FILES) $(ARM_RUN)
