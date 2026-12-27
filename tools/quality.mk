.PHONY: format-check lint typecheck quality blood-quality check-pool check-scripts check-input-flow

check: check-pool check-scripts check-input-flow
.PHONY: check-loader-calls
check: check-loader-calls
.PHONY: check-vim
check: check-vim
check-vim: | build
	python3 -ISB -Werror tests/vim_adapter.py
	$(HOSTCC) -std=gnu11 -O2 -Wall -Wextra -Werror -Wstrict-prototypes -Wformat=2 -pthread -DLINXNU_VIM tests/vim_timeout.c macos/vim.c -o build/test-vim-timeout
	./build/test-vim-timeout
check-loader-calls: | build
	$(HOSTCC) -std=gnu11 -O2 -Wall -Wextra -Werror -Wstrict-prototypes -Wformat=2 tests/spawn_args.c macos/spawn.c -o build/test-spawn-args
	./build/test-spawn-args
	$(HOSTCC) -std=gnu11 -O2 -Wall -Wextra -Werror -Wstrict-prototypes -Wformat=2 -DLINXNU_SPAWN tests/worker.c macos/worker.c -o build/test-worker
	./build/test-worker
	$(HOSTCC) -std=gnu11 -O2 -Wall -Wextra -Werror -Wstrict-prototypes -Wformat=2 tests/child_info.c -o build/test-child-info
	./build/test-child-info
	$(HOSTCC) -std=gnu11 -O2 -Wall -Wextra -Werror -Wstrict-prototypes -Wformat=2 tests/loader_calls.c -o build/test-loader-calls
	./build/test-loader-calls
.PHONY: check-pacing
check: check-pacing
check-pacing: | build
	$(HOSTCC) -std=gnu11 -O2 -Wall -Wextra -Werror -Wstrict-prototypes -Wformat=2 tests/pacing.c -o build/test-pacing
	./build/test-pacing

.PHONY: check-client-exec check-desktop-imports check-inline-programs check-usr-files
check: check-client-exec check-desktop-imports check-inline-programs check-usr-files
check-usr-files:
	python3 -ISB tests/usr_files.py
check-inline-programs:
	python3 -B tests/inline_programs.py
check-desktop-imports:
	PYTHONPATH=tests python3 -B -c 'import aurora_partition, aurora_payload, aurora_edit, aurora_cycle'
	python3 -ISB -Werror tests/aurora_blocks_test.py
	PYTHONPATH=tests python3 -B -c 'import file_manager, gnome_session, gtk_editor, x11_editor, gtk_icons, gtk_egl, fm_launch, pcm_session, alsa'
	PYTHONPATH=tests python3 -B -c 'import desktop_terminal; desktop_terminal.check_screen()'
	PYTHONPATH=tests python3 -B -c 'import attached, discovery, launcher, egl_commands, session_config, desktop_scale'
	PYTHONPATH=tests python3 -B -c 'import partition_reader, launcher, session_config, metal_desktop, selected_desktop'
	PYTHONPATH=tests python3 -B -c 'import partition_mount, winit, winit_plan, root_ui, qt_egl; assert root_ui.winit is qt_egl.winit is winit_plan and winit is not winit_plan and callable(winit_plan.render.export_client)'
	PYTHONPATH=tests python3 -B -c 'import desktop_apps, persistence, pond_sidebar; desktop_apps.check_requests()'
	PYTHONPATH=tests python3 -B -c 'import app_menu; app_menu.check_metadata()'
	PYTHONPATH=tests python3 -B -c 'import pond_sidebar, wayland_menu'
	python3 -ISB -Werror tests/selection_text.py
	python3 -ISB -Werror tests/wayland_export_paths.py
	python3 -ISB -Werror tests/home_browser.py
	python3 -ISB -Werror tests/pond_niri_config.py
	python3 -ISB -Werror tests/wallpaper_png.py
	python3 -ISB -Werror tests/terminal_grid.py
	LINXNU_MEDIA_FD=3 LINXNU_MEDIA_SELECTION=4 python3 -B tests/partition_reader.py --offline
	LINXNU_MEDIA_ACCESS=read-write python3 -B tests/partition_mount.py --offline
ifeq ($(shell uname -s),Darwin)
CLIENT_EXEC_LINK = -Wl,-dead_strip
else
CLIENT_EXEC_LINK = -ffunction-sections -fdata-sections -Wl,--gc-sections
endif
.PHONY: check-discard
.PHONY: check-mixed-poll check-tcp check-display-bus
check: check-discard check-mixed-poll check-tcp check-display-bus
check-tcp: check-names
.PHONY: check-names
check-names:
	python3 -ISB -Werror tests/local_names.py
	python3 -ISB -Werror tests/name_channel.py
check-display-bus: DISPLAY_RUNNER = python3 -ISB -Werror tests/display_bus.py --native
check-display-bus: check-display-protocol
.PHONY: check-display-protocol
check-display-protocol:
	python3 -ISB -Werror tests/display_bus.py
check-mixed-poll check-tcp check-display-bus: check-%: | build
	$(HOSTCC) -std=gnu11 -O2 -Wall -Wextra -Werror -Wstrict-prototypes -Wformat=2 -DBUNDLE -DSESSION -DLINXNU_THREADS -DLINXNU_DESKTOP_COMMANDS -fvisibility=hidden $(CLIENT_EXEC_LINK) -pthread tests/$(subst -,_,$*).c macos/events.c macos/exchange.c macos/process.c macos/terminal.c -o build/test-$*
	$(DISPLAY_RUNNER) ./build/test-$*
check-discard: | build
	$(HOSTCC) -std=gnu11 -O2 -Wall -Wextra -Werror -Wstrict-prototypes -Wformat=2 -DLINXNU_DESKTOP -DLINXNU_THREADS -fvisibility=hidden $(CLIENT_EXEC_LINK) -pthread tests/discard.c threads/runtime.c -o build/test-discard
	./build/test-discard

check-client-exec: | build
	$(HOSTCC) -std=gnu11 -O2 -Wall -Wextra -Werror -Wstrict-prototypes -Wformat=2 -DBUNDLE -DSESSION -DLINXNU_ROOT -DLINXNU_THREADS -DLINXNU_NIRI_ROOT -DLINXNU_DESKTOP_COMMANDS -DLINXNU_CLIENT_EGL -fvisibility=hidden $(CLIENT_EXEC_LINK) -pthread tests/client_exec.c macos/events.c threads/runtime.c -o build/test-client-exec
	./build/test-client-exec

check-input-flow: | build
	$(HOSTCC) -std=gnu11 -O2 -Wall -Wextra -Werror -Wstrict-prototypes -Wformat=2 tests/input_flow.c -o build/test-input-flow
	./build/test-input-flow
	$(HOSTCC) -std=gnu11 -O2 -Wall -Wextra -Werror -Wstrict-prototypes -Wformat=2 -DLINXNU_WINIT tests/input_flow.c -o build/test-winit-flow
	./build/test-winit-flow

check-scripts: | build
	$(HOSTCC) -std=gnu11 -O2 -Wall -Wextra -Werror -Wstrict-prototypes -Wformat=2 tests/scripts.c -o build/test-scripts
	./build/test-scripts

check-pool: | build
	$(HOSTCC) -std=gnu11 -O2 -Wall -Wextra -Werror -Wstrict-prototypes -Wformat=2 -pthread tests/wayland_pool.c -o build/test-pool
	./build/test-pool

QUALITY_FILES := Makefile linux/Kbuild $(wildcard wayland/*.sh gpu/*.sh tools/*.mk tools/*.sh tools/*.py tests/*.py wayland/*.py loader/*.py gpu/*.py threads/*.py .github/workflows/*.yml experiments/blood/*.blood experiments/blood/*.c)
QUALITY_FILES += $(foreach dir,core graphics lab linux macos peer tests xnu wayland loader gpu threads,$(wildcard $(dir)/*.c $(dir)/*.h $(dir)/*.S $(dir)/*.m $(dir)/*.ld))
QUALITY_FILES += $(wildcard loader/*.qml loader/*.kdl)

format-check:
	@LC_ALL=C awk '/[[:space:]]$$/ {print FILENAME ":" FNR ": trailing whitespace"; bad=1} END {exit bad}' $(QUALITY_FILES)

lint:
	bash -n tools/build-linux.sh
	bash -n tools/build-ash.sh
	@set -e; for script in $(filter-out tools/build-linux.sh tools/build-ash.sh,$(wildcard tools/*.sh wayland/*.sh gpu/*.sh)); do sh -n "$$script"; done
	python3 -Werror -c 'import sys, pathlib; [compile(pathlib.Path(p).read_bytes(), p, "exec") for p in sys.argv[1:]]' tools/*.py tests/*.py wayland/*.py loader/*.py gpu/*.py threads/*.py

typecheck:
	$(HOSTCC) -std=gnu11 -Wall -Wextra -Werror -Wformat=2 -Wstrict-prototypes -DLINXNU_DESKTOP_COMMANDS -DLINXNU_SPAWN -DLINXNU_THREADS -DLINXNU_NIRI_ROOT -DBUNDLE -DGLIBC -DPLAN -DLINXNU_ROOT -DDISTRO -DSESSION -fsyntax-only macos/spawn.c macos/worker.c macos/process.c macos/shell.c threads/runtime.c macos/events.c
	$(HOSTCC) -std=gnu11 -Wall -Wextra -Werror -Wformat=2 -Wstrict-prototypes -DLINXNU_LIBFM -DLINXNU_NAUTILUS -fsyntax-only macos/gtk_icons.c macos/fm_launch.c macos/pcm.c
	$(HOSTCC) -std=gnu11 -Wall -Wextra -Werror -Wformat=2 -Wstrict-prototypes -DLINXNU_DESKTOP_COMMANDS -DLINXNU_LIBFM -DLINXNU_NAUTILUS -fsyntax-only macos/fm_launch.c macos/pcm.c
	$(HOSTCC) -std=gnu11 -Wall -Wextra -Werror -Wformat=2 -Wstrict-prototypes -Icore -fsyntax-only tests/*.c macos/smoke.c macos/peers.c macos/shell.c macos/storage.c macos/canvas.c macos/cursors.c macos/address.c macos/process.c macos/terminal.c macos/vfs.c macos/exchange.c macos/root_client.c wayland/*.c gpu/main.c gpu/bind.c threads/host.c threads/runtime.c core/partition.c lab/btrfs.c
	$(HOSTCC) -std=gnu11 -DDISTRO -Wall -Wextra -Werror -Wformat=2 -Wstrict-prototypes -Icore -fsyntax-only macos/shell.c
	$(HOSTCC) -std=gnu11 -DDISTRO -DGLIBC -Wall -Wextra -Werror -Wformat=2 -Wstrict-prototypes -Icore -fsyntax-only macos/shell.c
	$(HOSTCC) -std=gnu11 -DDISTRO -DGLIBC -DPLAN -Wall -Wextra -Werror -Wformat=2 -Wstrict-prototypes -Icore -fsyntax-only macos/shell.c
	$(HOSTCC) -std=gnu11 -DDISTRO -DGLIBC -DPLAN -DLINXNU_THREADS -DLINXNU_DESKTOP -DLINXNU_MODULES -Wall -Wextra -Werror -Wformat=2 -Wstrict-prototypes -Icore -fsyntax-only macos/shell.c macos/events.c
	$(HOSTCC) -std=gnu11 -DDISTRO -DGLIBC -DPLAN -DLINXNU_THREADS -DLINXNU_DESKTOP -DLINXNU_BUS -Wall -Wextra -Werror -Wformat=2 -Wstrict-prototypes -Icore -fsyntax-only macos/shell.c macos/events.c macos/bus.c threads/runtime.c
	$(HOSTCC) -std=gnu11 -DDISTRO -DGLIBC -DPLAN -DLINXNU_THREADS -DLINXNU_DESKTOP -DLINXNU_MODULES -DLINXNU_WINIT -Wall -Wextra -Werror -Wformat=2 -Wstrict-prototypes -Icore -fsyntax-only macos/shell.c macos/events.c macos/winit.c macos/assets.c
	$(HOSTCC) -std=gnu11 -DDISTRO -DGLIBC -DPLAN -DLINXNU_THREADS -DLINXNU_DESKTOP -DLINXNU_MODULES -DLINXNU_WINIT -DLINXNU_WINDOW -Wall -Wextra -Werror -Wformat=2 -Wstrict-prototypes -Icore -fsyntax-only macos/shell.c macos/winit.c macos/keyboard.c
	$(HOSTCC) -std=gnu11 -DDISTRO -DGLIBC -DPLAN -DLINXNU_THREADS -DLINXNU_DESKTOP -DLINXNU_MODULES -DLINXNU_WINIT -DLINXNU_ROOT -DLINXNU_WINIT_ROOT -Wall -Wextra -Werror -Wformat=2 -Wstrict-prototypes -Icore -fsyntax-only macos/shell.c macos/winit.c macos/root_ui.c macos/storage.c
	$(HOSTCC) -std=gnu11 -DDISTRO -DGLIBC -DPLAN -DLINXNU_THREADS -DLINXNU_DESKTOP -DLINXNU_MODULES -DLINXNU_QT -Wall -Wextra -Werror -Wformat=2 -Wstrict-prototypes -Icore -fsyntax-only macos/shell.c macos/events.c macos/assets.c macos/qt_files.c tests/qt_files.c tests/assets.c
	$(HOSTCC) -std=gnu11 -DDISTRO -DGLIBC -DPLAN -DLINXNU_THREADS -DLINXNU_DESKTOP -DLINXNU_MODULES -DLINXNU_QT -DLINXNU_POND -Wall -Wextra -Werror -Wformat=2 -Wstrict-prototypes -Icore -fsyntax-only macos/shell.c macos/events.c macos/assets.c macos/qt_files.c tests/qt_files.c tests/assets.c
	$(HOSTCC) -std=gnu11 -DDISTRO -DGLIBC -DPLAN -DLINXNU_THREADS -DLINXNU_DESKTOP -DLINXNU_MODULES -DLINXNU_QT -DLINXNU_POND -DLINXNU_QT_EGL -DLINXNU_CLIENT_EGL -Wall -Wextra -Werror -Wformat=2 -Wstrict-prototypes -Icore -fsyntax-only macos/shell.c macos/events.c macos/assets.c macos/qt_files.c tests/qt_files.c tests/assets.c
	$(HOSTCC) -std=gnu11 -DDISTRO -DGLIBC -DPLAN -DLINXNU_THREADS -DLINXNU_DESKTOP -DLINXNU_MODULES -DLINXNU_QT -DLINXNU_ROOT -DLINXNU_QT_ROOT -Wall -Wextra -Werror -Wformat=2 -Wstrict-prototypes -Icore -fsyntax-only macos/shell.c macos/events.c macos/root_ui.c macos/qt_files.c macos/storage.c
	$(HOSTCC) -std=gnu11 -DDISTRO -DGLIBC -DPLAN -DLINXNU_THREADS -DLINXNU_DESKTOP -DLINXNU_MODULES -DLINXNU_QT -DLINXNU_ROOT -DLINXNU_QT_ROOT -DLINXNU_POND -Wall -Wextra -Werror -Wformat=2 -Wstrict-prototypes -Icore -fsyntax-only macos/shell.c macos/events.c macos/root_ui.c macos/qt_files.c macos/storage.c
	$(HOSTCC) -std=gnu11 -DLINXNU_WESTON_CLIENT -Wall -Wextra -Werror -Wformat=2 -Wstrict-prototypes -Icore -fsyntax-only wayland/host.c
	$(HOSTCC) -std=gnu11 -DDISTRO -DSESSION -Wall -Wextra -Werror -Wformat=2 -Wstrict-prototypes -Icore -fsyntax-only macos/shell.c
	$(HOSTCC) -std=gnu11 -DLINXNU_ROOT -DDISTRO -DSESSION -Wall -Wextra -Werror -Wformat=2 -Wstrict-prototypes -Icore -fsyntax-only macos/shell.c macos/process.c macos/terminal.c macos/vfs.c macos/exchange.c macos/storage.c core/partition.c lab/btrfs.c
	$(HOSTCC) -std=gnu11 -DLINXNU_THREADS -DLINXNU_NIRI_ROOT -DBUNDLE -DGLIBC -DPLAN -DLINXNU_ROOT -DDISTRO -DSESSION -Wall -Wextra -Werror -Wformat=2 -Wstrict-prototypes -Icore -fsyntax-only macos/shell.c macos/process.c macos/terminal.c macos/vfs.c macos/exchange.c macos/storage.c core/partition.c lab/btrfs.c
	$(HOSTCC) -std=gnu11 -DLINXNU_THREADS -DLINXNU_NIRI_ROOT -DLINXNU_PERSISTENCE -DBUNDLE -DGLIBC -DPLAN -DLINXNU_ROOT -DDISTRO -DSESSION -Wall -Wextra -Werror -Wformat=2 -Wstrict-prototypes -Icore -fsyntax-only macos/shell.c macos/process.c macos/terminal.c macos/vfs.c macos/exchange.c macos/storage.c core/partition.c lab/btrfs.c
	$(HOSTCC) -std=gnu11 -DLINXNU_THREADS -DLINXNU_NIRI_ROOT -DLINXNU_PERSISTENCE -DLINXNU_SESSION_CONFIG -DBUNDLE -DGLIBC -DPLAN -DLINXNU_ROOT -DDISTRO -DSESSION -Wall -Wextra -Werror -Wformat=2 -Wstrict-prototypes -Icore -fsyntax-only macos/shell.c macos/assets.c macos/vfs.c macos/storage.c core/partition.c lab/btrfs.c lab/root.c lab/volume.c
	$(HOSTCC) -std=gnu11 -DLINXNU_THREADS -DLINXNU_NIRI_ROOT -DLINXNU_SESSION_CONFIG -DBUNDLE -DGLIBC -DPLAN -DLINXNU_ROOT -DDISTRO -DSESSION -Wall -Wextra -Werror -Wformat=2 -Wstrict-prototypes -Icore -fsyntax-only macos/shell.c macos/vfs.c macos/assets.c
	$(HOSTCC) -std=gnu11 -DLINXNU_THREADS -DLINXNU_NIRI_ROOT -DLINXNU_SESSION_CONFIG -DLINXNU_MEDIA_READER -DBUNDLE -DGLIBC -DPLAN -DLINXNU_ROOT -DDISTRO -DSESSION -Wall -Wextra -Werror -Wformat=2 -Wstrict-prototypes -Icore -fsyntax-only macos/shell.c macos/vfs.c macos/assets.c
	$(HOSTCC) -std=gnu11 -DLINXNU_DESKTOP_COMMANDS -DLINXNU_THREADS -DLINXNU_NIRI_ROOT -DBUNDLE -DGLIBC -DPLAN -DLINXNU_ROOT -DDISTRO -DSESSION -Wall -Wextra -Werror -Wformat=2 -Wstrict-prototypes -Icore -fsyntax-only macos/shell.c macos/process.c macos/events.c
	$(HOSTCC) -std=gnu11 -DLINXNU_VIM -DLINXNU_CLIENT_EGL -DLINXNU_DESKTOP_COMMANDS -DLINXNU_THREADS -DLINXNU_NIRI_ROOT -DBUNDLE -DGLIBC -DPLAN -DLINXNU_ROOT -DDISTRO -DSESSION -Wall -Wextra -Werror -Wformat=2 -Wstrict-prototypes -Icore -fsyntax-only macos/shell.c macos/process.c macos/events.c threads/runtime.c
	$(HOSTCC) -std=gnu11 -DLINXNU_DURABILITY -Wall -Wextra -Werror -Wformat=2 -Wstrict-prototypes -Icore -fsyntax-only macos/storage.c
	$(HOSTCC) -std=gnu11 -DLINXNU_ROOT -DLINXNU_PERSISTENCE -Wall -Wextra -Werror -Wformat=2 -Wstrict-prototypes -Icore -fsyntax-only macos/storage.c lab/root.c lab/volume.c core/partition.c lab/btrfs.c
	$(HOSTCC) -std=gnu11 -DLINXNU_ROOT -Wall -Wextra -Werror -Wformat=2 -Wstrict-prototypes -Icore -fsyntax-only macos/inspect.c
	$(HOSTCC) -std=gnu11 -DLINXNU_ROOT -DLINXNU_MEDIA_READER -Wall -Wextra -Werror -Wformat=2 -Wstrict-prototypes -Icore -fsyntax-only macos/inspect.c macos/storage.c
	$(HOSTCC) -std=gnu11 -DLINXNU_ROOT -DLINXNU_MEDIA_READER -DLINXNU_MEDIA_PROBE -Wall -Wextra -Werror -Wformat=2 -Wstrict-prototypes -Icore -fsyntax-only macos/storage.c
ifeq ($(shell uname -s),Darwin)
typecheck: mac-check
quality: format-check lint typecheck check
else
	$(CC) $(CFLAGS) -DLINXNU_ROOT -Wformat=2 -Wstrict-prototypes -fsyntax-only lab/root.c lab/volume.c
	$(CC) $(CFLAGS) -Wformat=2 -Wstrict-prototypes -fsyntax-only core/*.c graphics/*.c lab/*.c peer/*.c macos/payload.c macos/fixture.c
quality: format-check lint typecheck test peers build/kernel.s
endif

blood-quality: format-check
	cd experiments/blood && blood check && blood lint && blood test

build/test-root-client: tests/root_client.c macos/root_client.c macos/exchange.c macos/session.h macos/disposition.h wayland/server.h | build
	$(HOSTCC) -std=gnu11 -O2 -Wall -Wextra -Werror -pthread $(filter %.c,$^) -o $@
test: test-root-client
.PHONY: test-root-client
test-root-client: build/test-root-client
	./build/test-root-client

ifeq ($(shell uname -s),Linux)
.PHONY: check-upload check-qt-frames
quality: check-upload check-qt-frames
check-qt-frames: | build
	$(HOSTCC) -std=gnu11 -O2 -Wall -Wextra -Werror -Wstrict-prototypes -Wformat=2 -DLINXNU_QT -DLINXNU_QT_EGL -DLINXNU_CLIENT_EGL -DLINXNU_THREADS -DLINXNU_DESKTOP -ffunction-sections -fdata-sections -Wl,--gc-sections -pthread tests/qt_frames.c macos/events.c threads/runtime.c -o build/test-qt-frames
	./build/test-qt-frames

check-upload: | build
	$(HOSTCC) -std=gnu11 -O2 -Wall -Wextra -Werror -Wstrict-prototypes -Wformat=2 -DLINXNU_WINIT -DLINXNU_THREADS -DLINXNU_DESKTOP -DLINXNU_MODULES -ffunction-sections -fdata-sections -Wl,--gc-sections -pthread tests/upload.c macos/events.c threads/runtime.c -o build/test-upload
	./build/test-upload
endif
