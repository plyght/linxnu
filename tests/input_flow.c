#include "../wayland/server.c"
#include <assert.h>

static int keys, client;
static struct session seat;

static void ping(void) {
    uint32_t packet[3];
    assert(recv(client, packet, sizeof packet, MSG_WAITALL) == sizeof packet);
    assert(packet[0] == seat.wm && packet[1] == (12u << 16) && packet[2] == seat.input_ping);
}

static void press(uint32_t ms, uint16_t code, int pressed) {
    struct lx_key_event event = {ms / 1000, ms % 1000 * 1000, LX_KEY, code, pressed};
    assert(send(keys, &event, sizeof event, 0) == sizeof event && pending_input(&seat));
    uint32_t packet[7];
    assert(recv(client, packet, 24, MSG_WAITALL) == 24);
    assert(packet[0] == seat.keyboard && packet[1] == ((24u << 16) | 3));
    assert(packet[3] == ms && packet[4] == code && packet[5] == (uint32_t)pressed);
    if (code == LX_LSHIFT) {
        assert(recv(client, packet, 28, MSG_WAITALL) == 28);
        assert(packet[0] == seat.keyboard && packet[1] == ((28u << 16) | 4));
        assert(packet[3] == (pressed ? LX_SHIFT : 0));
    }
    if (seat.input_rounds) ping();
    assert(recv(client, packet, 1, MSG_DONTWAIT) == -1 && (errno == EWOULDBLOCK || errno == EAGAIN));
}

static void release_before_draw(void) {
    struct lx_key_event event = {1, 0, LX_KEY, 39, 1};
    uint32_t packet[12];
    char frame;
    assert(send(client, "x", 1, 0) == 1);
    assert(send(keys, &event, sizeof event, 0) == sizeof event);
    event.value = 0;
    assert(send(keys, &event, sizeof event, 0) == sizeof event);
    assert(wait_ready(&seat) && !seat.down[event.code]);
    assert(recv(client, packet, sizeof packet, MSG_WAITALL) == sizeof packet);
    for (unsigned i = 0; i < 2; ++i) {
        assert(packet[6*i] == seat.keyboard && packet[6*i+1] == ((24u << 16) | 3));
        assert(packet[6*i+4] == event.code && packet[6*i+5] == 1-i);
    }
    event.value = 1;
    assert(send(keys, &event, sizeof event, 0) == sizeof event);
    assert(wait_ready(&seat) && seat.down[event.code]);
    assert(recv(client, packet, 24, MSG_WAITALL) == 24 && packet[5] == 1);
    assert(recv(seat.socket, &frame, 1, 0) == 1 && frame == 'x');
    press(1000, event.code, 0);
    puts("PASS queued key releases reach the compositor before concurrent redraws without delaying held keys");
}

static void queue_event(struct lx_key_event event) {
    assert(send(keys, &event, sizeof event, MSG_DONTWAIT) == sizeof event);
}

static void pointer_packet(unsigned op, const uint32_t *expected, unsigned count) {
    uint32_t packet[6];
    size_t size = 4*(count+2);
    assert(size <= sizeof packet && recv(client, packet, size, MSG_WAITALL) == (ssize_t)size);
    assert(packet[0] == seat.pointer && packet[1] == ((uint32_t)size << 16 | op));
    assert(!memcmp(packet+2, expected, size-8));
}

static void pointer_before_draw(void) {
    seat.surface = 2;
    seat.pointer = 3;
    seat.width = 1024;
    seat.height = 768;
    assert(create(&seat, seat.surface, SURFACE, 1) && create(&seat, seat.pointer, POINTER, 1));
    uint32_t serial = seat.serial;
    const struct lx_key_event burst[] = {
        {1, 0, LX_ABSOLUTE, 1, 2}, {1, 1000, LX_ABSOLUTE, 3, 4}, {1, 2000, LX_ABSOLUTE, 5, 6},
        {1, 3000, LX_KEY, LX_BTN_LEFT, 1}, {1, 4000, LX_ABSOLUTE, 7, 8}, {1, 5000, LX_ABSOLUTE, 9, 10},
        {1, 6000, LX_AXIS, LX_VERTICAL, -256}, {1, 7000, LX_AXIS, LX_HORIZONTAL, 128},
        {1, 8000, LX_ABSOLUTE, 11, 12}, {1, 9000, LX_ABSOLUTE, LX_POINTER_LEAVE, 0},
        {1, 10000, LX_KEY, LX_BTN_LEFT, 0}, {1, 11000, LX_ABSOLUTE, 13, 14},
        {1, 12000, LX_ABSOLUTE, LX_POINTER_LEAVE, 0}, {1, 13000, LX_ABSOLUTE, 15, 16}
    };
    assert(send(client, "x", 1, 0) == 1);
    for (unsigned i = 0; i < sizeof burst / sizeof *burst; ++i) queue_event(burst[i]);
    assert(wait_ready(&seat) && seat.entered && !seat.leaving && !seat.buttons);
    pointer_packet(0, (uint32_t[]){++serial, seat.surface, 256, 2*256}, 4);
    pointer_packet(2, (uint32_t[]){1002, 5*256, 6*256}, 3);
    pointer_packet(3, (uint32_t[]){++serial, 1003, LX_BTN_LEFT, 1}, 4);
    pointer_packet(2, (uint32_t[]){1005, 9*256, 10*256}, 3);
    pointer_packet(4, (uint32_t[]){1006, 0, (uint32_t)-256}, 3);
    pointer_packet(4, (uint32_t[]){1007, 1, 128}, 3);
    pointer_packet(2, (uint32_t[]){1008, 11*256, 12*256}, 3);
    pointer_packet(3, (uint32_t[]){++serial, 1010, LX_BTN_LEFT, 0}, 4);
    pointer_packet(1, (uint32_t[]){++serial, seat.surface}, 2);
    pointer_packet(0, (uint32_t[]){++serial, seat.surface, 13*256, 14*256}, 4);
    pointer_packet(1, (uint32_t[]){++serial, seat.surface}, 2);
    pointer_packet(0, (uint32_t[]){++serial, seat.surface, 15*256, 16*256}, 4);
    char frame;
    assert(recv(seat.socket, &frame, 1, 0) == 1 && frame == 'x');
    assert(seat.serial == serial && pending_input(&seat));
    puts("PASS queued pointer motion, drag, both scroll axes and deferred leave preserve click order");
}

static void pointer_budget(void) {
    assert(send(client, "x", 1, 0) == 1);
    for (unsigned i = 0; i <= INPUT_BATCH; ++i)
        queue_event((struct lx_key_event){1, 1000*i, LX_ABSOLUTE, i, 0});
    assert(wait_ready(&seat));
    pointer_packet(2, (uint32_t[]){999+INPUT_BATCH, (INPUT_BATCH-1)*256, 0}, 3);
    char frame;
    assert(recv(seat.socket, &frame, 1, 0) == 1 && frame == 'x');
    assert(recv(client, &frame, 1, MSG_DONTWAIT) < 0 && (errno == EAGAIN || errno == EWOULDBLOCK));
    assert(pending_input(&seat));
    pointer_packet(2, (uint32_t[]){1000+INPUT_BATCH, INPUT_BATCH*256, 0}, 3);
    puts("PASS a continuous pointer burst yields to a pending redraw at the batch limit");
}

static void invalid_motion(void) {
    const struct lx_key_event invalid[] = {
        {1, 0, LX_ABSOLUTE, MAX_EDGE, 1}, {1, 0, LX_ABSOLUTE, 1, -1}, {1, 0, LX_ABSOLUTE, 1, MAX_EDGE},
        {1, 0, LX_ABSOLUTE, LX_POINTER_LEAVE, 1}, {1, 1000000, LX_ABSOLUTE, 1, 1},
        {-1, 0, LX_ABSOLUTE, 1, 1}, {1, -1, LX_ABSOLUTE, 1, 1}
    };
    struct lx_key_event motion_event = {1, 0, LX_ABSOLUTE, 1, 2};
    unsigned char bytes[sizeof motion_event + 1] = {0};
    memcpy(bytes, &motion_event, sizeof motion_event);
    unsigned count = sizeof invalid / sizeof *invalid;
    for (unsigned i = 0; i < count + 2; ++i) {
        queue_event(motion_event);
        if (i < count) queue_event(invalid[i]);
        else {
            size_t size = i == count ? sizeof motion_event - 1 : sizeof bytes;
            assert(send(keys, bytes, size, MSG_DONTWAIT) == (ssize_t)size);
        }
        queue_event((struct lx_key_event){1, 1000, LX_ABSOLUTE, 3, 4});
        assert(!pending_input(&seat));
        pointer_packet(2, (uint32_t[]){1000, 256, 2*256}, 3);
        assert(pending_input(&seat));
        pointer_packet(2, (uint32_t[]){1001, 3*256, 4*256}, 3);
    }
    puts("PASS invalid coordinates, timestamps and datagram lengths abort a burst before later motion");
}

#ifdef LINXNU_WINIT
static int rate_event(uint16_t code, int32_t rate) {
    struct lx_key_event event = {1, 0, LX_REFRESH, code, rate};
    assert(send(keys, &event, sizeof event, 0) == sizeof event);
    return pending_input(&seat);
}

static void mode_packet(uint32_t rate, int resizing) {
    uint32_t packet[23];
    size_t words = 22 + resizing;
    assert(recv(client, packet, words*4, MSG_WAITALL) == (ssize_t)words*4);
    for (unsigned i = 0; i < 2; ++i) {
        uint32_t *mode = packet + 6*i;
        assert(mode[0] == 8+i && mode[1] == ((24u << 16) | 1) && mode[2] == 3);
        assert(mode[3] == 1024 && mode[4] == 768 && mode[5] == rate);
    }
    assert(packet[12] == 9 && packet[13] == ((8u << 16) | 2));
    assert(packet[14] == seat.top && packet[15] == (20u + 4*resizing) << 16);
    assert(packet[16] == 1024 && packet[17] == 768 && packet[18] == 4u*resizing);
    if (resizing) assert(packet[19] == 3);
    assert(packet[words-3] == seat.role && packet[words-2] == (12u << 16));
    assert(packet[words-1] == seat.configure && seat.configure);
    assert(request(&seat, seat.role, 4, packet + words-1, 1) && commit(&seat));
}

static void redraw_packet(void) {
    uint32_t packet[8];
    assert(recv(client, packet, sizeof packet, MSG_WAITALL) == sizeof packet);
    assert(packet[0] == seat.top && packet[1] == (20u << 16));
    assert(packet[2] == 1024 && packet[3] == 768 && !packet[4]);
    assert(packet[5] == seat.role && packet[6] == (12u << 16) && packet[7] == seat.configure);
    assert(seat.configure && request(&seat, seat.role, 4, packet + 7, 1) && commit(&seat));
}

static void rates(struct lx_output *output) {
    _Atomic(uint32_t) rate = 60000;
    struct lx_exchange targets = {0};
    output->targets = &targets;
    assert(!rate_event(0, 120000));
    targets.millihertz = &rate;
    seat.millihertz = seat.requested_rate = output->millihertz = rate;
    seat.width = output->width = 1024;
    seat.height = output->height = 768;
    assert(lx_request_size(&targets, seat.width, seat.height));
    seat.offered_size = requested(&seat);
    seat.role = 6;
    seat.top = 7;
    assert(create(&seat, seat.role, ROLE, 1) && create(&seat, seat.top, TOP, 1));
    assert(create(&seat, 8, OUTPUT, 1) && create(&seat, 9, OUTPUT, 2));
    assert(!rate_event(0, -1) && !rate_event(0, 999) && !rate_event(0, 120001) && !rate_event(1, 60000));
    assert(rate_event(0, 60000) && !seat.configure && rate == 60000);
    assert(rate_event(0, 120000) && rate_event(0, 59940) && rate_event(0, 90000) && rate == 120000);
    mode_packet(120000, 1);
    assert(rate == 90000);
    mode_packet(90000, 0);
    assert(!seat.configure && !seat.resizing && rate_event(0, 90000));
    struct lx_key_event redraw = {.type = LX_REDRAW};
    assert(!input_event(&seat, (struct lx_key_event){.type = LX_REDRAW, .value = 1}));
    assert(!input_event(&seat, (struct lx_key_event){.type = LX_REDRAW, .code = 1}));
    assert(!seat.configure && input_event(&seat, redraw) && seat.configure && !seat.redraw);
    uint32_t first = seat.configure;
    assert(input_event(&seat, redraw) && input_event(&seat, redraw) && seat.redraw && seat.configure == first);
    redraw_packet();
    assert(!seat.redraw && seat.configure && seat.configure != first);
    redraw_packet();
    assert(!seat.configure && !seat.resizing && !seat.redraw && rate == 90000);
    char unused;
    assert(recv(client, &unused, 1, MSG_DONTWAIT) == -1 && (errno == EWOULDBLOCK || errno == EAGAIN));
    output->targets = NULL;
    puts("PASS redraw requests coalesce during pending configuration without changing the output mode");
    puts("PASS live refresh changes, queued rates, mode delivery to both Wayland versions and invalid requests");
}

static void acknowledge(void) {
    uint32_t serial = seat.input_ping, stale = serial - 1;
    assert(seat.input_rounds == 2);
    assert(!request(&seat, seat.wm, 3, &serial, 0));
    assert(!request(&seat, seat.wm, 3, &stale, 1));
    assert(request(&seat, seat.wm, 3, &serial, 1));
    assert(!request(&seat, seat.wm, 3, &serial, 1));
    assert(seat.input_rounds == 1);
    ping();
    serial = seat.input_ping;
    assert(request(&seat, seat.wm, 3, &serial, 1));
    assert(!seat.input_rounds && !request(&seat, seat.wm, 3, &serial, 1));
}

static void stalled_reply(void) {
    uint32_t start, end;
    char data[8];
    seat.input_rounds = 2;
    assert(send(client, "X", 1, 0) == 1 && monotonic_ms(&start));
    seat.input_started = start - INPUT_TIMEOUT_MS + 25;
    assert(receive(&seat, data, sizeof data) == -1);
    assert(monotonic_ms(&end) && end - start >= 20);
}
#endif

int main(void) {
    alarm(10);
    int keyboard[2], display[2];
    assert(!socketpair(AF_UNIX, SOCK_DGRAM, 0, keyboard));
    int capacity = 65536;
    assert(!setsockopt(keyboard[1], SOL_SOCKET, SO_RCVBUF, &capacity, sizeof capacity));
    assert(!socketpair(AF_UNIX, SOCK_STREAM, 0, display));
    struct lx_output output = {.events = keyboard[1]};
    keys = keyboard[0];
    client = display[1];
    seat.output = &output;
    seat.socket = display[0];
    seat.keyboard = 4;
    seat.wm = 5;
    seat.focused = seat.mapped = 1;
    assert(create(&seat, seat.keyboard, KEYBOARD, 1) && create(&seat, seat.wm, WM, 1));
    release_before_draw();
    pointer_before_draw();
    pointer_budget();
    invalid_motion();
    for (unsigned i = 0; i < 1000; ++i) {
        press(i * 80, LX_LSHIFT, 1);
        press(i * 80 + 5, 30, 1);
        press(i * 80 + 20, 30, 0);
        press(i * 80 + 25, LX_LSHIFT, 0);
        assert(!seat.input_rounds);
    }
    for (unsigned i = 1; i <= 1000; ++i) {
        press(81000, 30, 1);
        assert(!seat.input_rounds);
        press(81000, 30, 0);
#ifdef LINXNU_WINIT
        if (i % 32 == 0) acknowledge();
#endif
        assert(!seat.input_rounds);
    }
    press(82000, LX_LSHIFT, 1);
    for (int i = 0; i < 80; ++i) {
        press(82000, 30, 1);
        press(82000, 30, 0);
        assert(!seat.input_rounds);
    }
    seat.serial = UINT32_MAX - 2;
    press(82000, LX_LSHIFT, 0);
#ifdef LINXNU_WINIT
    assert(seat.input_ping == 0);
    acknowledge();
    rates(&output);
    stalled_reply();
    puts("PASS keyboard burst acknowledgments, held Shift, serial wrap and stalled reply deadline");
#else
    assert(!seat.input_rounds);
    puts("PASS standalone keyboard events without Winit pacing");
#endif
    close(display[0]);
    close(display[1]);
    close(keyboard[0]);
    close(keyboard[1]);
    return 0;
}
