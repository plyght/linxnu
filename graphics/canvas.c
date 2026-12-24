#include "canvas.h"

typedef unsigned long word;
typedef unsigned int pixel;

extern long request(word, word, word, word, word, word, word);
__asm__(".text\n"
        ".p2align 2\n"
        ".globl _start\n"
        ".type _start,%function\n"
        "_start:\n"
        "mov x0,sp\n"
        "bl paint\n"
        "mov x6,#93\n"
        "b request\n"
        ".size _start,.-_start\n"
        ".globl request\n"
        ".type request,%function\n"
        "request:\n"
        "str x30,[sp,#-16]!\n"
        "mov x8,x6\n"
        "svc #0\n"
        "ldr x30,[sp],#16\n"
        "ret\n"
        ".size request,.-request\n");

enum {
    UNLINK = 35, OPEN = 56, CLOSE = 57, SEEK = 62, READ = 63, WRITE = 64,
    UNMAP = 215, MAP = 222, LIMIT = 131072
};

struct stroke {
    int x, y, u, v, radius;
    pixel color;
    unsigned first;
};

struct canvas {
    pixel *pixels;
    int width, height, pitch, unit;
    int history, count, x, y, prev_x, prev_y, down, drawing, control;
    int color, radius;
};

static const pixel colors[] = {0xff192336, 0xff3167e8, 0xff019879, 0xffee5b45, 0xffefa726};

static long file_io(word nr, int fd, void *data, word len) {
    return request(fd, (word)data, len, 0, 0, 0, nr);
}

static pixel blend(pixel fg, pixel bg, unsigned alpha) {
    unsigned inv = 256 - alpha;
    unsigned rb = (fg & 0xff00ff) * alpha + (bg & 0xff00ff) * inv;
    unsigned g = (fg & 0x00ff00) * alpha + (bg & 0x00ff00) * inv;
    return 0xff000000 | ((rb >> 8) & 0xff00ff) | ((g >> 8) & 0xff00);
}

static void dot(struct canvas *c, int x, int y, int r, pixel color) {
    int inner = r*r - r, outer = r*r + r;
    for (int j = -r; j <= r; ++j) {
        if ((unsigned)(y+j) >= (unsigned)c->height) continue;
        for (int i = -r; i <= r; ++i) {
            int d = j*j + i*i;
            if (d >= outer || (unsigned)(x+i) >= (unsigned)c->width) continue;
            pixel *p = c->pixels + (y+j)*c->pitch + x+i;
            *p = d <= inner ? color : blend(color, *p, (outer-d)*128u/r);
        }
    }
}

static void paper(struct canvas *c) {
    for (int y = 0; y < c->height; ++y)
        for (int x = 0; x < c->width; ++x)
            c->pixels[y*c->pitch+x] = 0xfff8f8f5;
    int step = c->unit*26;
    for (int y = step/2; y < c->height; y += step)
        for (int x = step/2; x < c->width; x += step)
            dot(c, x, y, c->unit, 0xffccd1d6);
}

static int toolbar_y(const struct canvas *c) {
    return c->height-44*c->unit;
}

static void toolbar(struct canvas *c) {
    int s = c->unit, x = c->width/2-108*s, y = toolbar_y(c);
    int r = 25*s;
    for (int row = y-r; row <= y+r; ++row)
        for (int col = x-r; col <= x+216*s+r; ++col)
            c->pixels[row*c->pitch+col] = 0xfff8f8f5;
    dot(c,x,y,r,0xffe6e9ec);
    dot(c,x+216*s,y,r,0xffe6e9ec);
    for (int dy = -r; dy <= r; ++dy)
        for (int dx = 0; dx <= 216*s; ++dx)
            c->pixels[(y+dy)*c->pitch+x+dx] = 0xffe6e9ec;
    for (int i = 0; i < 5; ++i) {
        int cx = x + 36*i*s;
        if (i == c->color) {
            dot(c,cx,y,16*s,colors[i]);
            dot(c,cx,y,14*s,0xffe6e9ec);
        }
        dot(c,cx,y,11*s,colors[i]);
    }
    dot(c,x+180*s,y,3*s,0xff39455a);
    dot(c,x+216*s,y,9*s,0xff39455a);
    dot(c,x+(c->radius == 3 ? 180 : 216)*s,y+15*s,2*s,0xff39455a);
}

static void stroke(struct canvas *c, const struct stroke *line) {
    int dx = line->u-line->x, dy = line->v-line->y;
    int ax = dx < 0 ? -dx : dx, ay = dy < 0 ? -dy : dy;
    int steps = ax > ay ? ax : ay;
    if (!steps) steps = 1;
    for (int i = 0; i <= steps; ++i)
        dot(c, line->x+dx*i/steps, line->y+dy*i/steps, line->radius, line->color);
}

static int undo(struct canvas *c) {
    struct stroke line;
    while (c->count) {
        long pos = --c->count * sizeof line;
        if (request(c->history,pos,0,0,0,0,SEEK) != pos ||
            file_io(READ,c->history,&line,sizeof line) != sizeof line) return 0;
        if (line.first) break;
    }
    if (request(c->history,0,0,0,0,0,SEEK)) return 0;
    paper(c);
    for (int i = 0; i < c->count; ++i) {
        if (file_io(READ,c->history,&line,sizeof line) != sizeof line) return 0;
        stroke(c,&line);
    }
    return 1;
}

static int update(struct canvas *c) {
    if (c->down && !c->drawing) {
        int x = c->x - c->width/2;
        int y = c->y - toolbar_y(c);
        int s = c->unit;
        if (!c->control && y >= -25*s && y <= 25*s && x >= -133*s && x <= 133*s) {
            int id = (x+126*s)/(36*s);
            if (id < 5) c->color = id;
            else c->radius = id == 5 ? 3 : 9;
            c->control = 1;
        }
    }
    if ((c->down || c->drawing) && !c->control && c->count < LIMIT) {
        struct stroke line = {c->drawing ? c->prev_x : c->x, c->drawing ? c->prev_y : c->y,
                              c->x, c->y, c->radius*c->unit, colors[c->color], !c->drawing};
        if (file_io(WRITE,c->history,&line,sizeof line) != sizeof line) return 0;
        ++c->count;
        stroke(c,&line);
    }
    c->prev_x = c->x;
    c->prev_y = c->y;
    c->drawing = c->down && !c->control;
    if (!c->down) c->control = 0;
    toolbar(c);
    return 1;
}

static int input(struct canvas *c) {
    word ready = 1;
    if (file_io(WRITE,1,&ready,sizeof ready) != sizeof ready) return 1;
    for (;;) {
        struct canvas_event event;
        word used = 0;
        while (used < sizeof event) {
            long n = file_io(READ,0,(char *)&event+used,sizeof event-used);
            if (n == -4) continue;
            if (n == 0 && used == 0) return 0;
            if (n <= 0 || (word)n > sizeof event-used) return 2;
            used += n;
        }
        int v = event.value;
        unsigned code = event.code;
        if (event.type == CANVAS_ABS) {
            if (code == CANVAS_X && (unsigned)v < (unsigned)c->width) c->x = v;
            if (code == CANVAS_Y && (unsigned)v < (unsigned)c->height) c->y = v;
        } else if (event.type == CANVAS_KEY) {
            if (code == CANVAS_TIP) c->down = v != 0;
            else if (v == 1 && !c->down) {
                if (code >= CANVAS_ONE && code <= CANVAS_FIVE) c->color = code-CANVAS_ONE;
                if (code == CANVAS_PLUS) c->radius = 9;
                if (code == CANVAS_MINUS) c->radius = 3;
                if (code == CANVAS_CLEAR) {
                    if (request(c->history,0,0,0,0,0,SEEK)) return 3;
                    c->count = 0;
                    paper(c);
                }
                if (code == CANVAS_UNDO && !undo(c)) return 3;
            }
        } else if (event.type == CANVAS_SYNC && !code) {
            if (!update(c)) return 4;
            if (file_io(WRITE,1,&ready,sizeof ready) != sizeof ready) return 5;
        }
    }
}

static int number(const char *p) {
    int n = 0;
    if (!*p) return -1;
    for (; *p; ++p) {
        if (*p < '0' || *p > '9' || n > 100000) return -1;
        n = 10*n + *p-'0';
    }
    return n;
}

int paint(const word *stack) {
    if (stack[0] != 5) return 64;
    int w = number((const char *)stack[2]), h = number((const char *)stack[3]);
    int stride = number((const char *)stack[4]), fd = number((const char *)stack[5]);
    if (w < 320 || w > CANVAS_MAX_EDGE || h < 200 || h > CANVAS_MAX_EDGE ||
        stride < w*4 || stride > CANVAS_MAX_EDGE*4 || stride % 4 || fd < 3) return 65;
    word length = (word)stride*h;
    long map = request(0,length,3,1,fd,0,MAP);
    if (map < 0) return 66;
    const char name[] = ".linxnu-canvas";
    long history = request(-100,(word)name,194,0600,0,0,OPEN);
    if (history < 0 || request(-100,(word)name,0,0,0,0,UNLINK)) return 67;
    int unit = w >= 2560 && h >= 1400 ? 3 : w >= 1400 && h >= 800 ? 2 : 1;
    struct canvas c = {.pixels=(pixel *)map, .width=w, .height=h, .pitch=stride/4,
                       .unit=unit, .history=history, .radius=3, .color=1};
    paper(&c);
    toolbar(&c);
    int result = input(&c);
    if (request(history,0,0,0,0,0,CLOSE) || request(map,length,0,0,0,0,UNMAP)) return 68;
    return result;
}
