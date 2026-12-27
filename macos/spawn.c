#include "session.h"
#include <limits.h>

struct glibc_spawn {
    slot mask, path, exec, actions, attr, argv, argc, envp;
    unsigned xflags;
    unsigned char clone3;
    int error, pidfd;
};
struct glibc_spawn_attr {
    unsigned short flags;
    int pgroup;
    slot defaults[16], mask;
};
struct glibc_spawn_actions {
    int allocated, used;
    slot entries;
};
struct glibc_spawn_action {
    int tag, padding, fd, target;
    slot extra[2];
};
_Static_assert(sizeof(struct glibc_spawn) == 80 && offsetof(struct glibc_spawn, error) == 72, "glibc spawn");
_Static_assert(offsetof(struct glibc_spawn_attr, mask) == 136, "glibc spawn mask");
_Static_assert(sizeof(struct glibc_spawn_action) == 32, "glibc spawn action");

static int readable(range_fn check, slot p, slot n) {
    return p && p <= ULONG_MAX - n && check(p, n, 0);
}

static long parse_actions(slot address, range_fn check, struct session_spawn_args *out) {
    struct glibc_spawn_actions table;
    if (!readable(check, address, sizeof table)) return -14;
    memcpy(&table, (const void *)address, sizeof table);
    if (table.used < 0 || table.used > table.allocated) return -22;
    if (table.used > SESSION_MAX) return -7;
    if (!table.used) return 0;
    struct glibc_spawn_action action;
    if (!readable(check, table.entries, table.used * sizeof action)) return -14;
    for (int i = 0; i < table.used; ++i) {
        memcpy(&action, (const void *)(table.entries + i * sizeof action), sizeof action);
        if (action.tag != 0 && action.tag != 1) return -38;
        if ((unsigned)action.fd >= SESSION_MAX || (action.tag && (unsigned)action.target >= SESSION_MAX))
            return -9;
        out->actions[i] = (struct session_spawn_action){action.fd, action.tag ? action.target : -1};
    }
    out->count = (unsigned)table.used;
    return 0;
}

long session_parse_spawn(slot address, range_fn check, struct session_spawn_args *out) {
    if (!check || !out) return -22;
    struct glibc_spawn args;
    if (!readable(check, address, sizeof args)) return -14;
    memcpy(&args, (const void *)address, sizeof args);
    if (args.xflags || args.clone3) return -38;
    if (args.error || args.pidfd || !args.argc) return -22;
    if (args.argc > SESSION_ARGS + 1) return -7;
    struct glibc_spawn_attr attr;
    if (!readable(check, args.attr, sizeof attr) || !readable(check, args.path, 1) ||
        !readable(check, args.argv, sizeof(slot)) || (args.envp && !readable(check, args.envp, sizeof(slot))))
        return -14;
    memcpy(&attr, (const void *)args.attr, sizeof attr);
    if (attr.flags & ~(SESSION_SPAWN_SETPGROUP | SESSION_SPAWN_SETSIGDEF | SESSION_SPAWN_SETSIGMASK)) return -38;
    if ((attr.flags & SESSION_SPAWN_SETPGROUP) && attr.pgroup < 0) return -22;
    struct session_spawn_args parsed = {.path = args.path, .argv = args.argv, .envp = args.envp,
                                        .flags = attr.flags, .sigmask = args.mask};
    if (attr.flags & SESSION_SPAWN_SETPGROUP) parsed.pgroup = attr.pgroup;
    if (attr.flags & SESSION_SPAWN_SETSIGDEF) parsed.sigdefault = attr.defaults[0];
    if (attr.flags & SESSION_SPAWN_SETSIGMASK) parsed.sigmask = attr.mask & ~((1ul << 31) | (1ul << 32));
    parsed.sigmask &= ~((1ul << 8) | (1ul << 18));
    if (args.actions) {
        long rc = parse_actions(args.actions, check, &parsed);
        if (rc) return rc;
    }
    *out = parsed;
    return 0;
}
