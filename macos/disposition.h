#pragma once
#include "port.h"
#include <string.h>

static long guest_bus_action(syscall_fn call, int (*range)(unsigned long, unsigned long, int),
                             unsigned long low, unsigned long high, const unsigned long *args) {
    if (args[0] != 7 || args[3] != 8 || low >= high) return -22;
    unsigned long incoming[4], next[4] = {0}, previous[4] = {0};
    if (args[2] && !range(args[2], sizeof incoming, 1)) return -14;
    if (args[1]) {
        if (!range(args[1], sizeof incoming, 0)) return -14;
        memcpy(incoming, (const void *)args[1], sizeof incoming);
        unsigned long address = incoming[0];
        if (address > 1 && ((address & 3) || address < low || address >= high || high - address < 4))
            return -13;
        if (incoming[1] & ~0x58000004ul) return -95;
        next[0] = address;
        next[1] = incoming[1];
        next[2] = incoming[3];
    }
    long request[6] = {7, args[1] ? (long)next : 0, args[2] ? (long)previous : 0, 8};
    long rc = call(134, request);
    if (!rc && args[2]) {
        unsigned long result[] = {previous[0], previous[1], 0, previous[2]};
        memcpy((void *)args[2], result, sizeof result);
    }
    return rc;
}
