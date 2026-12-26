#include "session.h"
#include <stdint.h>
#include <stdlib.h>

enum glyph { ARROW, HAND, PALM, FIST, TEXT, VERTICAL, CROSS, MOVE, EW, NS, NWSE, NESW, BLOCKED };
enum { SIDE = 24, IMAGE = 0xfffd0002 };

#define ICON(name) SESSION_NIRI_ICONS "/default/cursors/" name
static const struct cursor {
    const char *path;
    enum glyph glyph;
} cursors[] = {
    {ICON("default"), ARROW}, {ICON("left_ptr"), ARROW},
    {ICON("pointer"), HAND}, {ICON("hand2"), HAND}, {ICON("hand1"), HAND},
    {ICON("grab"), PALM}, {ICON("grabbing"), FIST},
    {ICON("text"), TEXT}, {ICON("xterm"), TEXT}, {ICON("vertical-text"), VERTICAL},
    {ICON("crosshair"), CROSS}, {ICON("cross"), CROSS},
    {ICON("move"), MOVE}, {ICON("all-scroll"), MOVE}, {ICON("fleur"), MOVE},
    {ICON("ew-resize"), EW}, {ICON("e-resize"), EW}, {ICON("w-resize"), EW},
    {ICON("col-resize"), EW}, {ICON("sb_h_double_arrow"), EW},
    {ICON("ns-resize"), NS}, {ICON("n-resize"), NS}, {ICON("s-resize"), NS},
    {ICON("row-resize"), NS}, {ICON("sb_v_double_arrow"), NS},
    {ICON("nwse-resize"), NWSE}, {ICON("nw-resize"), NWSE}, {ICON("se-resize"), NWSE},
    {ICON("nesw-resize"), NESW}, {ICON("ne-resize"), NESW}, {ICON("sw-resize"), NESW},
    {ICON("no-drop"), BLOCKED}, {ICON("not-allowed"), BLOCKED}
};

const char *session_cursor_file(slot address, range_fn valid) {
    static const char prefix[] = ICON("");
    if (!valid(address, sizeof prefix - 1, 0) || memcmp((const void *)address, prefix, sizeof prefix - 1))
        return NULL;
    for (size_t i = 0; i < sizeof cursors / sizeof *cursors; ++i) {
        const char *path = cursors[i].path;
        size_t size = strlen(path) + 1;
        if (valid(address, size, 0) && !memcmp((const void *)address, path, size)) return path;
    }
    return NULL;
}

static int stroke(enum glyph glyph, int x, int y) {
    int a = abs(x - 11), b = abs(y - 11);
    switch (glyph) {
    case TEXT: return (a <= 1 && b <= 9) || (a <= 5 && b >= 8 && b <= 9);
    case VERTICAL: return stroke(TEXT, y, x);
    case CROSS: return (a <= 9 && !b) || (b <= 9 && !a);
    case EW: return (a <= 9 && b <= 1) || (a >= 5 && a + b <= 10);
    case NS: return stroke(EW, y, x);
    case MOVE: return stroke(EW, x, y) || stroke(NS, x, y);
    case NWSE: return (a <= 7 && b <= 7 && abs(x - y) <= 1) ||
                      (x >= 12 && y >= 12 && x <= 19 && y <= 19 && x + y >= 32) ||
                      (x <= 10 && y <= 10 && x >= 3 && y >= 3 && x + y <= 12);
    case NESW: return stroke(NWSE, 22 - x, y);
    case BLOCKED: return a*a + b*b <= 100 && (a*a + b*b >= 56 || abs(x - y) <= 1);
    default: return 0;
    }
}

static uint32_t color(enum glyph glyph, int x, int y) {
    static const char shapes[4][SIDE][SIDE] = {
        {
            "#", "##", "#o#", "#oo#", "#ooo#", "#oooo#", "#ooooo#",
            "#oooooo#", "#ooooooo#", "#oooooooo#", "#ooooooooo#",
            "#oooooooooo#", "#ooooooooooo#", "#oooooooooooo#",
            "#ooooooo#######", "#oooo#oo#", "#ooo##ooo#", "#oo# #ooo#",
            "#o#   #ooo#", "##    #ooo#", "#      #ooo#", "       #oo#",
            "        ##"
        }, {
            "       ###", "      #ooo#", "      #ooo#", "      #ooo#",
            "      #ooo#", "      #ooo#", "      #ooo####", "      #ooo#ooo###",
            "      #ooo#ooo#oo###", "      #ooo#ooo#oo#oo#", "  ### #ooo#ooo#oo#oo#",
            " #ooo##ooooooooooooo#", " #oooo#ooooooooooooo#", "  #ooooooooooooooooo#",
            "   #oooooooooooooooo#", "    #ooooooooooooooo#", "     #ooooooooooooo#",
            "      #oooooooooooo#", "       #oooooooooo#", "        #ooooooooo#",
            "        #ooooooooo#", "        #ooooooooo#", "        ###########"
        }, {
            "", "          ##", "      ## #oo# ##", "     #oo##oo##oo#",
            "     #oo##oo##oo# ##", "     #oo##oo##oo##oo#", "     #oo##oo##oo##oo#",
            "     #oo##oo##oo##oo#", "     #oo##oo##oo##oo#", " ##  #oo#ooo#ooo#ooo#",
            "#ooo##oooooooooooooo#", "#oooo#oooooooooooooo#", " #oooooooooooooooooo#",
            "  #ooooooooooooooooo#", "   #oooooooooooooooo#", "    #oooooooooooooo#",
            "     #ooooooooooooo#", "      #ooooooooooo#", "       #oooooooooo#",
            "       #oooooooooo#", "       #oooooooooo#", "       ############"
        }, {
            "", "", "", "", "", "         ###", "     ####ooo###", "    #ooo#ooo#oo####",
            "    #ooo#ooo#oo#ooo#", "    #ooo#ooo#oo#ooo#", "  ###ooo#ooo#oo#ooo#",
            " #ooo#ooooooooooooo#", " #oooo#oooooooooooo#", "  #oooooooooooooooo#",
            "   #ooooooooooooooo#", "    #ooooooooooooo#", "     #oooooooooooo#",
            "      #oooooooooo#", "      #oooooooooo#", "      #oooooooooo#", "      ############"
        }
    };
    if (glyph <= FIST) {
        char c = shapes[glyph][y][x];
        return c == '#' ? 0xfffaffff : c == 'o' ? 0xff112137 : 0;
    }
    if (stroke(glyph, x, y)) return 0xff112137;
    for (int j = y - 1; j <= y + 1; ++j)
        for (int i = x - 1; i <= x + 1; ++i)
            if (stroke(glyph, i, j)) return 0xfffaffff;
    return 0;
}

static int install(syscall_fn call, const struct cursor *cursor) {
    enum glyph glyph = cursor->glyph;
    unsigned hot_x = glyph == ARROW ? 1 : glyph == HAND ? 8 : 11;
    unsigned hot_y = glyph == ARROW || glyph == HAND ? 1 : 11;
    uint32_t data[4 + 2 * (3 + 9) + 5 * SIDE * SIDE] = {0x72756358, 16, 0x10000, 2};
    unsigned used = 10;
    for (unsigned scale = 1; scale <= 2; ++scale) {
        unsigned side = scale * SIDE;
        uint32_t entry[] = {IMAGE, side, used * 4};
        memcpy(data + 4 + (scale - 1) * 3, entry, sizeof entry);
        uint32_t header[] = {36, IMAGE, side, 1, side, side, hot_x * scale, hot_y * scale, 0};
        memcpy(data + used, header, sizeof header);
        used += 9;
        for (unsigned y = 0; y < side; ++y)
            for (unsigned x = 0; x < side; ++x)
                data[used++] = color(glyph, x / scale, y / scale);
    }
    long open[6] = {-100, (long)cursor->path, 0301, 0444};
    long fd = call(56, open);
    if (fd < 0) return -1;
    long write[6] = {fd, (long)data, sizeof data};
    long n = call(64, write);
    long close[6] = {fd};
    return call(57, close) || n != sizeof data;
}

int session_cursors(syscall_fn call) {
    const char *dirs[] = {"/run/icons/default", "/run/icons/default/cursors", SESSION_NIRI_ICONS,
                          SESSION_NIRI_ICONS "/default", SESSION_NIRI_ICONS "/default/cursors"};
    for (size_t i = 0; i < sizeof dirs / sizeof *dirs; ++i) {
        long dir[6] = {-100, (long)dirs[i], 0755};
        if (call(34, dir)) return -1;
    }
    const char *files_by_glyph[BLOCKED + 1] = {0};
    for (size_t i = 0; i < sizeof cursors / sizeof *cursors; ++i) {
        const struct cursor *cursor = &cursors[i];
        const char *existing = files_by_glyph[cursor->glyph];
        if (existing) {
            long link[6] = {-100, (long)existing, -100, (long)cursor->path};
            if (call(37, link)) return -1;
        } else {
            if (install(call, cursor)) return -1;
            files_by_glyph[cursor->glyph] = cursor->path;
        }
    }
    long legacy[6] = {-100, (long)files_by_glyph[ARROW], -100, (long)"/run/icons/default/cursors/left_ptr"};
    return call(37, legacy) ? -1 : 0;
}
