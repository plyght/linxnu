.DELETE_ON_ERROR:
LKL ?= $(CURDIR)/vendor/linux
CROSS_COMPILE ?= aarch64-linux-gnu-
CC = $(CROSS_COMPILE)gcc
LD = $(CROSS_COMPILE)ld
HOSTCC ?= cc
TARGETFLAGS = -mgeneral-regs-only -mno-outline-atomics -mstrict-align -ffixed-x18 -fno-stack-protector
CFLAGS = -O2 -Wall -Wextra -Werror -ffreestanding -fno-builtin $(TARGETFLAGS) -Icore -I$(LKL)/arch/lkl/include/uapi
OBJS = build/start.o build/elf.o build/main.o build/host.o build/switch.o build/gate.o
.PHONY: all linux check test clean
all: build/lab.elf
linux:
	bash tools/build-linux.sh "$(LKL)" "$(CROSS_COMPILE)" "$(TARGETFLAGS)"
build:
	mkdir -p build
vpath %.S lab core
vpath %.c lab core
build/%.o: %.c core/host.h core/gate.h | build
	$(CC) $(CFLAGS) -c $< -o $@
build/%.o: %.S | build
	$(CC) $(CFLAGS) -c $< -o $@
build/lab.elf: $(OBJS) $(LKL)/lkl.o lab/layout.ld
	$(LD) -T lab/layout.ld -Map=build/lab.map -o $@ $(OBJS) $(LKL)/lkl.o
check: | build
	$(HOSTCC) -std=c11 -Wall -Wextra -Werror -Icore tests/gate.c core/gate.c -o build/test-gate
	./build/test-gate
test: check build/lab.elf
	python3 tests/boot.py
clean:
	rm -rf build

build/probe.elf: build/probe.o lab/probe.ld
	$(LD) -z max-page-size=16384 -T lab/probe.ld -o $@ $<
build/start.o: build/probe.elf
build/main.o build/elf.o: lab/elf.h

vpath %.c macos
build/payload.elf: build/host.o build/switch.o build/gate.o build/payload.o $(LKL)/lkl.o macos/payload.ld
	$(LD) -pie -Bsymbolic --no-relax --emit-relocs -T macos/payload.ld -o $@ $(filter %.o,$^)
build/kernel.s: build/payload.elf tools/macho.py
	python3 tools/macho.py $< $@
