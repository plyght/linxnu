#include "../macos/session.h"
#include <assert.h>
#include <limits.h>
#include <stdio.h>

static struct {
    slot args[10], attr[42];
    int capacity, used;
    slot entries;
    int actions[SESSION_MAX][8];
    char path[16];
    slot argv[2], envp[1];
} guest;
static slot denied;

static int valid(slot p, slot n, int write_access) {
    assert(!write_access && n && p <= ULONG_MAX - n);
    return p >= (slot)&guest && n <= sizeof guest && p - (slot)&guest <= sizeof guest - n &&
           (denied < p || denied - p >= n);
}

static void reject(long error) {
    struct session_spawn_args out;
    memset(&out, 0xa5, sizeof out);
    assert(session_parse_spawn((slot)guest.args, valid, &out) == error);
    for (size_t i = 0; i < sizeof out; ++i) assert(((unsigned char *)&out)[i] == 0xa5);
}

int main(void) {
    struct session_spawn_args out;
    slot args = (slot)guest.args;
    strcpy(guest.path, "/usr/bin/true");
    guest.args[0] = 1ul << 16;
    guest.args[1] = guest.argv[0] = (slot)guest.path;
    guest.args[4] = (slot)guest.attr;
    guest.args[5] = (slot)guest.argv;
    guest.args[6] = 2;
    guest.args[8] = 0xaaul << 40;
    guest.attr[0] = ULONG_MAX << 32;
    guest.attr[1] = 1ul << 14;
    guest.attr[17] = ULONG_MAX;
    assert(!session_parse_spawn(args, valid, &out));
    assert(out.path == (slot)guest.path && out.argv == (slot)guest.argv && !out.envp);
    assert(!out.flags && !out.pgroup && !out.sigdefault && !out.count && out.sigmask == (1ul << 16));
    guest.args[3] = (slot)&guest.capacity;
    guest.args[7] = (slot)guest.envp;
    guest.attr[0] = 14 | (42ul << 32);
    assert(!session_parse_spawn(args, valid, &out));
    assert(out.flags == 14 && out.pgroup == 42 && out.envp == (slot)guest.envp && !out.count);
    assert(out.sigdefault == (1ul << 14));
    assert(out.sigmask == ~(1ul << 8 | 1ul << 18 | 1ul << 31 | 1ul << 32));
    guest.capacity = SESSION_MAX;
    guest.used = 3;
    guest.entries = (slot)guest.actions;
    guest.actions[0][0] = 1;
    guest.actions[0][2] = guest.actions[1][2] = 255;
    guest.actions[1][3] = -99;
    guest.actions[2][0] = guest.actions[2][2] = guest.actions[2][3] = 1;
    assert(!session_parse_spawn(args, valid, &out));
    assert(out.count == 3 && out.actions[0].fd == 255 && !out.actions[0].target);
    assert(out.actions[1].fd == 255 && out.actions[1].target == -1);
    assert(out.actions[2].fd == 1 && out.actions[2].target == 1);
    slot blocked[] = {args + 79, guest.args[1], guest.args[3] + 15, guest.args[4] + 143,
                      guest.args[5], guest.args[7], guest.entries + 95};
    for (size_t i = 0; i < sizeof blocked / sizeof *blocked; ++i) {
        denied = blocked[i];
        reject(-14);
    }
    denied = 0;
    assert(session_parse_spawn(ULONG_MAX - 4, valid, &out) == -14);
    guest.entries = ULONG_MAX - 30;
    reject(-14);
    guest.entries = (slot)guest.actions;
    guest.used = SESSION_MAX;
    assert(!session_parse_spawn(args, valid, &out) && out.count == SESSION_MAX);
    guest.capacity = guest.used = SESSION_MAX + 1;
    reject(-7);
    guest.capacity = 2;
    guest.used = 3;
    reject(-22);
    guest.used = -1;
    reject(-22);
    guest.used = guest.capacity = 3;
    guest.actions[2][0] = 2;
    reject(-38);
    guest.actions[2][0] = 1;
    guest.actions[2][3] = 256;
    reject(-9);
    guest.actions[2][3] = -1;
    reject(-9);
    guest.actions[2][3] = 1;
    guest.actions[1][2] = -1;
    reject(-9);
    guest.actions[1][2] = 255;
    guest.attr[0] = 2 | (ULONG_MAX << 32);
    reject(-22);
    for (slot flag = 1; flag < 65536; flag <<= 1) {
        if (flag & 14) continue;
        guest.attr[0] = flag;
        reject(-38);
    }
    guest.attr[0] = 2;
    guest.args[8] = 1;
    reject(-38);
    guest.args[8] = 1ul << 32;
    reject(-38);
    guest.args[8] = 0;
    guest.args[9] = 1;
    reject(-22);
    guest.args[9] = 1ul << 32;
    reject(-22);
    guest.args[9] = 0;
    guest.args[6] = SESSION_ARGS + 2;
    reject(-7);
    guest.args[6] = 2;
    assert(!session_parse_spawn(args, valid, &out) && !out.pgroup);
    puts("PASS glibc spawn attributes, signal masks, descriptor actions and guest ranges");
    return 0;
}
