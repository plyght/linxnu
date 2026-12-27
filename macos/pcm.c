#include <errno.h>
#include <limits.h>
#include <stddef.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>
#include "events.h"

int pcm_open(void **, const char *, int, int) __asm__("_lx_pcm_open");

#ifdef LINXNU_DESKTOP_COMMANDS
enum {
    VERSION = 0x10002, BOUNDARY_WA = 4, INTERLEAVED = 3, S16_LE = 2, CHANNELS = 2, RATE = 48000,
    FRAME_BYTES = 4, MAX_PACKET = 4096, MAX_BUFFER = 16384,
    HW_ACCESS = 0, HW_FORMAT, HW_CHANNELS, HW_RATE, HW_PERIOD_BYTES, HW_BUFFER_BYTES, HW_PERIODS
};

struct area {
    const unsigned char *addr;
    unsigned first, step;
};

struct ioplug {
    unsigned version;
    const char *name;
    unsigned flags;
    int poll_fd;
    unsigned poll_events, mmap_rw;
    const struct callbacks *callback;
    void *private_data, *pcm;
    int stream, state;
    volatile unsigned long appl_ptr, hw_ptr;
    int nonblock, access, format;
    unsigned channels, rate;
    unsigned long period_size, buffer_size;
};

struct callbacks {
    int (*start)(struct ioplug *);
    int (*stop)(struct ioplug *);
    long (*pointer)(struct ioplug *);
    long (*transfer)(struct ioplug *, const struct area *, unsigned long, unsigned long);
    int (*close)(struct ioplug *);
    int (*hw_params)(struct ioplug *, void *);
    int (*hw_free)(struct ioplug *);
    int (*sw_params)(struct ioplug *, void *);
    int (*prepare)(struct ioplug *);
    int (*drain)(struct ioplug *);
    void (*controls[6])(void);
    int (*delay)(struct ioplug *, long *);
    void (*channel_maps[3])(void);
};

_Static_assert(__BYTE_ORDER__ == __ORDER_LITTLE_ENDIAN__, "PCM endianness");
_Static_assert(sizeof(struct area) == 16 && sizeof(struct ioplug) == 120 &&
               offsetof(struct ioplug, pcm) == 48 && offsetof(struct ioplug, buffer_size) == 112 &&
               sizeof(struct callbacks) == 160 && offsetof(struct callbacks, drain) == 72 &&
               offsetof(struct callbacks, delay) == 128, "ALSA ioplug ABI");

struct playback {
    struct ioplug io;
    int fd, running, pending;
    pid_t owner;
    unsigned long boundary, submitted, staged;
    unsigned char prefill[MAX_BUFFER * FRAME_BYTES];
};

extern int create(struct ioplug *, const char *, int, int) __asm__("_lx_snd_pcm_ioplug_create");
extern int destroy(struct ioplug *) __asm__("_lx_snd_pcm_ioplug_delete");
extern int constrain(struct ioplug *, int, unsigned, const unsigned *) __asm__("_lx_snd_pcm_ioplug_set_param_list");
extern int range(struct ioplug *, int, unsigned, unsigned) __asm__("_lx_snd_pcm_ioplug_set_param_minmax");
extern int boundary(void *, unsigned long *) __asm__("_lx_snd_pcm_sw_params_get_boundary");

static int send_all(int fd, const void *data, size_t length) {
    int flags = 0;
#ifdef MSG_NOSIGNAL
    flags = MSG_NOSIGNAL;
#endif
    const unsigned char *p = data;
    while (length) {
        ssize_t n = send(fd, p, length, flags);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) return 0;
        p += n;
        length -= (size_t)n;
    }
    return 1;
}

static int connected(const struct playback *out) {
    return out->fd >= 0 && out->owner == getpid();
}

static int exchange(struct playback *out, uint32_t frames, const unsigned char *data, char expected) {
    if (!connected(out)) return -5;
    if (send_all(out->fd, &frames, sizeof frames) &&
        (!data || send_all(out->fd, data, frames * FRAME_BYTES))) {
        char response;
        ssize_t n;
        do n = recv(out->fd, &response, 1, 0); while (n < 0 && errno == EINTR);
        if (n == 1 && response == expected) return 0;
    }
    close(out->fd);
    out->fd = -1;
    return -5;
}

static int submit(struct playback *out, const unsigned char *data, unsigned long frames) {
    while (frames) {
        uint32_t n = frames > MAX_PACKET ? MAX_PACKET : (uint32_t)frames;
        if (exchange(out, n, data, 'W')) return -5;
        out->pending = 1;
        out->submitted = (out->submitted + n) % out->boundary;
        data += n * FRAME_BYTES;
        frames -= n;
    }
    return 0;
}

static int start(struct ioplug *io) {
    struct playback *out = (struct playback *)io;
    if (!connected(out)) return -5;
    if (io->nonblock) return -95;
    if (submit(out, out->prefill, out->staged)) return -5;
    out->staged = 0;
    out->running = 1;
    return 0;
}

static int stop(struct ioplug *io) {
    struct playback *out = (struct playback *)io;
    out->staged = 0;
    out->running = 0;
    if (!connected(out) || (out->pending && exchange(out, UINT32_MAX, NULL, 'X'))) return -5;
    out->pending = 0;
    return 0;
}

static int configure(struct ioplug *io, void *params) {
    struct playback *out = (struct playback *)io;
    unsigned long limit;
    int result = boundary(params, &limit);
    if (result < 0) return result;
    if (limit < io->buffer_size || !limit || limit > LONG_MAX) return -22;
    out->boundary = limit;
    return 0;
}

static int prepare(struct ioplug *io) {
    struct playback *out = (struct playback *)io;
    if (io->nonblock || io->stream || io->mmap_rw || io->access != INTERLEAVED || io->format != S16_LE ||
        io->rate != RATE || io->channels != CHANNELS || io->period_size < 64 || io->period_size > MAX_PACKET ||
        io->buffer_size < 256 || io->buffer_size > MAX_BUFFER || out->boundary < io->buffer_size) return -95;
    out->submitted = 0;
    return stop(io);
}

static long position(struct ioplug *io) {
    struct playback *out = (struct playback *)io;
    if (!connected(out)) return -5;
    return (long)out->submitted;
}

static long transfer(struct ioplug *io, const struct area *areas, unsigned long offset, unsigned long frames) {
    struct playback *out = (struct playback *)io;
    if (!connected(out)) return -5;
    if (io->nonblock) return -95;
    if (!areas || !areas[0].addr || areas[1].addr != areas[0].addr || areas[0].first || areas[1].first != 16 ||
        areas[0].step != 32 || areas[1].step != 32 || frames > io->buffer_size || frames > MAX_BUFFER ||
        !out->boundary || offset > SIZE_MAX / FRAME_BYTES - frames ||
        (uintptr_t)areas[0].addr > UINTPTR_MAX - (offset + frames) * FRAME_BYTES) return -22;
    const unsigned char *data = areas[0].addr + offset * FRAME_BYTES;
    if (out->running) {
        if (submit(out, data, frames)) return -5;
    } else {
        if (out->staged > io->buffer_size - frames || out->staged > MAX_BUFFER - frames) return -22;
        memcpy(out->prefill + out->staged * FRAME_BYTES, data, frames * FRAME_BYTES);
        out->staged += frames;
    }
    return (long)frames;
}

static int drain(struct ioplug *io) {
    struct playback *out = (struct playback *)io;
    if (io->nonblock) return -95;
    if (submit(out, out->prefill, out->staged) || exchange(out, 0, NULL, 'D')) return -5;
    out->staged = 0;
    out->pending = 0;
    out->running = 0;
    return 0;
}

static int delay(struct ioplug *io, long *frames) {
    struct playback *out = (struct playback *)io;
    if (!connected(out)) return -5;
    if (out->pending) return -95;
    *frames = (long)out->staged;
    return 0;
}

static int release(struct ioplug *io) {
    struct playback *out = (struct playback *)io;
    if (out->fd >= 0) close(out->fd);
    free(out);
    return 0;
}

static const struct callbacks callbacks = {
    .start = start, .stop = stop, .pointer = position, .transfer = transfer, .close = release,
    .sw_params = configure, .prepare = prepare, .drain = drain, .delay = delay
};

static int playback_open(void **pcm, const char *name) {
    struct playback *out = calloc(1, sizeof *out);
    if (!out) return -12;
    out->owner = getpid();
    out->fd = desktop_audio_open();
    if (out->fd < 0) {
        free(out);
        return -19;
    }
    struct ioplug *io = &out->io;
    io->version = VERSION;
    io->name = "Linxnu playback";
    io->flags = BOUNDARY_WA;
    io->poll_fd = -1;
    io->callback = &callbacks;
    int r = create(io, name, 0, 0);
    if (r < 0) {
        release(io);
        return r;
    }
    const unsigned access = INTERLEAVED, format = S16_LE;
    if ((r = constrain(io, HW_ACCESS, 1, &access)) < 0 ||
        (r = constrain(io, HW_FORMAT, 1, &format)) < 0 ||
        (r = range(io, HW_CHANNELS, CHANNELS, CHANNELS)) < 0 ||
        (r = range(io, HW_RATE, RATE, RATE)) < 0 ||
        (r = range(io, HW_PERIOD_BYTES, 256, MAX_PACKET * FRAME_BYTES)) < 0 ||
        (r = range(io, HW_BUFFER_BYTES, 1024, MAX_BUFFER * FRAME_BYTES)) < 0 ||
        (r = range(io, HW_PERIODS, 2, 8)) < 0) {
        destroy(io);
        return r;
    }
    *pcm = io->pcm;
    return 0;
}
#endif

int pcm_open(void **pcm, const char *name, int stream, int mode) {
    if (!pcm || !name) return -22;
    if (stream || mode) return -95;
    if (strcmp(name, "default")) return -19;
#ifdef LINXNU_DESKTOP_COMMANDS
    return playback_open(pcm, name);
#else
    return -19;
#endif
}
