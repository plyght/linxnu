#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-only
# Read headers only. A declaration is neither an export nor permission to call.
set -eu
export LC_ALL=C

if [ "$#" -eq 1 ]; then
    sdk=$1
    echo "Offline SDK header scan"
elif [ "$#" -eq 0 ] && command -v xcrun >/dev/null; then
    sdk=$(xcrun --sdk macosx --show-sdk-path)
    printf 'macOS SDK %s\n' "$(xcrun --sdk macosx --show-sdk-version)"
else
    echo 'Usage on macOS: sh tools/xnu-audit.sh [SDK_DIRECTORY]' >&2
    exit 2
fi
[ -d "$sdk" ] || { echo 'No SDK directory' >&2; exit 2; }

scan() {
    printf '\n%s\n' "$1"
    if [ ! -r "$sdk/$1" ]; then
        echo '  Header unavailable'
        return
    fi
    awk -v names="$2" '
        $0 ~ names {printf "  %d  %s\n", NR, $0; hits++}
        END {if (!hits) print "  No matching text"}
    ' "$sdk/$1"
}

echo 'Text matches only. No kernel or processor operation is invoked.'
mach='processor_(exit|start|control)[[:space:]]*[(]'
k=System/Library/Frameworks/Kernel.framework/Headers
scan usr/include/mach/processor.h "$mach"
scan "$k/mach/processor.h" "$mach"
scan "$k/pexpert/pexpert.h" 'PE_cpu_(start|halt)[[:space:]]*[(]'
scan "$k/IOKit/IOCPU.h" '(startCPU|haltCPU)[[:space:]]*[(]'
scan "$k/IOKit/IOBufferMemoryDescriptor.h" 'inTaskWithOptions[[:space:]]*[(]'
