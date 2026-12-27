#ifdef LINXNU_DESKTOP_COMMANDS
#include "../threads/runtime.c"
#include "../macos/session.h"
#include <assert.h>
#include <netinet/in.h>

const slot bundle_count = 0;

static int accessible(word address, word size, int writing) {
    return address > (word)(1 + writing) && address + size > address;
}

static long issue(const word *args) {
    long result;
    assert(desktop_events_call(args, accessible, &result));
    return result;
}

#define REQUEST(nr, ...) issue((word[9]){__VA_ARGS__, [8] = (nr)})

struct linux_address {
    uint16_t family, port;
    unsigned char data[24];
};

static void wait_for(int fd, short events) {
    struct { int32_t fd; int16_t events, revents; } item = {fd, events, 0};
    long timeout[] = {5, 0};
    assert(REQUEST(73, (word)&item, 1, (word)timeout) == 1 && (item.revents & events));
}

static int option(int fd, int level, int name) {
    int value = -1;
    uint32_t size = sizeof value;
    assert(!REQUEST(209, fd, level, name, (word)&value, (word)&size) && size == sizeof value);
    return value;
}

static void check_address(int fd, int call, const struct linux_address *expected) {
    struct linux_address endpoint;
    uint32_t length = sizeof endpoint;
    int ipv6 = expected->family == 10;
    assert(!REQUEST(call, fd, (word)&endpoint, (word)&length));
    assert(length == (ipv6 ? 28u : 16u) && expected->family == endpoint.family && expected->port == endpoint.port);
    unsigned offset = ipv6 ? 4 : 0;
    assert(!memcmp(expected->data + offset, endpoint.data + offset, ipv6 ? 16 : 4));
}

static void lookup_name(int control) {
    int fd = (int)REQUEST(198, 2, 2 | 2048 | 524288, 17);
    struct linux_address server = {.family = 2, .port = htons(54), .data = {127, 0, 0, 1}};
    assert(fd >= SESSION_MAX && REQUEST(203, fd, (word)&server, 16) == -95);
    server.port = htons(53);
    assert(REQUEST(203, fd, (word)&server, 15) == -22 && !REQUEST(203, fd, (word)&server, 16));
    check_address(fd, 205, &server);
    unsigned char query[] = {7, 1, 1, 0, 0, 1, 0, 0, 0, 0, 0, 0,
                             9, 'l','o','c','a','l','h','o','s','t', 0, 0, 1, 0, 1};
    assert(REQUEST(206, fd, (word)query, 11) == -90 && REQUEST(206, fd, (word)query, 1233) == -90);
    struct iovec vec = {query, sizeof query};
    word batch[2][8] = {{0, 0, (word)&vec, 1}, {0, 0, (word)&vec, 1}};
    assert(REQUEST(269, fd, (word)batch, 3) == -95);
    assert(REQUEST(269, fd, (word)batch, 2, 0x4000) == 2);
    for (int i = 0; i < 2; ++i) {
        assert(batch[i][7] == sizeof query);
        unsigned char record[8 + sizeof query];
        struct iovec data = {record, sizeof record};
        union ancillary right = {0};
        struct msghdr msg = {.msg_iov = &data, .msg_iovlen = 1,
                             .msg_control = right.bytes, .msg_controllen = sizeof right.bytes};
        int32_t expected[] = {getpid(), SESSION_TCP};
        assert(recvmsg(control, &msg, 0) == sizeof record && !memcmp(record, expected, 8));
        struct cmsghdr *c = CMSG_FIRSTHDR(&msg);
        assert(c && c->cmsg_level == SOL_SOCKET && c->cmsg_type == SCM_RIGHTS && c->cmsg_len == CMSG_LEN(sizeof(int)));
        int peer;
        memcpy(&peer, CMSG_DATA(c), sizeof peer);
        assert(!memcmp(record + 8, query, sizeof query));
        assert(send(peer, query, sizeof query, 0) == sizeof query && !close(peer));
        wait_for(fd, 1);
        struct linux_address source;
        uint32_t n = sizeof source;
        assert(REQUEST(207, fd, (word)record, sizeof record, 0, (word)&source, (word)&n) == sizeof query);
        assert(n == 16 && !memcmp(&source, &server, n) && !memcmp(record, query, sizeof query));
    }
    assert(!REQUEST(57, fd));
}

static void round_trip(int ipv6) {
    union {
        struct sockaddr address;
        struct sockaddr_in v4;
        struct sockaddr_in6 v6;
    } host = {0};
    socklen_t size = ipv6 ? sizeof host.v6 : sizeof host.v4;
    int server = socket(ipv6 ? AF_INET6 : AF_INET, SOCK_STREAM, 0);
    assert(server >= 0);
    if (ipv6) {
        host.v6.sin6_family = AF_INET6;
        host.v6.sin6_addr = in6addr_loopback;
    } else {
        host.v4.sin_family = AF_INET;
        host.v4.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    }
#ifdef __APPLE__
    host.address.sa_len = (uint8_t)size;
#endif
    assert(!bind(server, &host.address, size) && !listen(server, 1));
    assert(!getsockname(server, &host.address, &size));
    struct linux_address target = {.family = ipv6 ? 10 : 2};
    if (ipv6) memcpy(target.data + 4, &host.v6.sin6_addr, 16);
    else memcpy(target.data, &host.v4.sin_addr, 4);
    int fd = (int)REQUEST(198, target.family, 1 | 524288 | (ipv6 ? 0 : 2048), ipv6 ? 0 : 6);
    assert(fd >= SESSION_MAX && REQUEST(25, fd, 1) == 1);
    assert(REQUEST(200, fd, (word)&target, size) < 0 && REQUEST(201, fd, 1) < 0);
    target.port = ipv6 ? host.v6.sin6_port : host.v4.sin_port;
    assert(REQUEST(203, fd, (word)&target, 1) < 0 && REQUEST(203, fd, 0, size) == -14);
    int on = 1;
    assert(!REQUEST(208, fd, 1, 2, (word)&on, sizeof on) && option(fd, 1, 2) == 1);
    assert(!REQUEST(208, fd, 1, 9, (word)&on, sizeof on) && option(fd, 1, 9) == 1);
    assert(!REQUEST(208, fd, 6, 1, (word)&on, sizeof on) && option(fd, 6, 1) == 1);
    long result = REQUEST(203, fd, (word)&target, size);
    assert(!result || (!ipv6 && result == -115));
    wait_for(fd, 4);
    assert(!option(fd, 1, 4));
    int peer = accept(server, &host.address, &size);
    assert(peer >= 0 && !close(server));
    check_address(fd, 205, &target);
    if (ipv6) {
        assert(REQUEST(24, fd, 3, 0) == 3);
        check_address(3, 205, &target);
        char byte;
        assert(!option(3, 1, 4) && option(3, 1, 39) == 10);
        assert(REQUEST(207, 3, (word)&byte, 1, 0x40) == -11);
        assert(REQUEST(206, 3, (word)"c", 1, 0x4000) == 1 && read(peer, &byte, 1) == 1 && byte == 'c');
        assert(write(peer, "d", 1) == 1 && REQUEST(207, 3, (word)&byte, 1) == 1 && byte == 'd');
        assert(!session_call((word[9]){3, [8] = 57}));
        assert(REQUEST(205, 3, (word)&target, (word)&size) == -9);
    }
    uint16_t prefix[2] = {0, UINT16_MAX};
    uint32_t length = 2;
    assert(!REQUEST(205, fd, (word)prefix, (word)&length) && length == size);
    assert(prefix[0] == target.family && prefix[1] == UINT16_MAX);
    target.port = ipv6 ? host.v6.sin6_port : host.v4.sin_port;
    check_address(fd, 204, &target);
    int alias = (int)REQUEST(23, fd);
    assert(alias >= SESSION_MAX && alias != fd && !REQUEST(25, alias, 1) && !REQUEST(57, fd));
    char byte;
    if (!ipv6) assert(REQUEST(207, alias, (word)&byte, 1) == -11);
    assert(REQUEST(206, alias, (word)"a", 1, 0x4000) == 1 && !REQUEST(210, alias, 1));
    assert(read(peer, &byte, 1) == 1 && byte == 'a' && read(peer, &byte, 1) == 0);
    assert(write(peer, "b", 1) == 1);
    wait_for(alias, 1);
    assert(REQUEST(207, alias, (word)&byte, 1) == 1 && byte == 'b');
    assert(!close(peer) && !REQUEST(57, alias));
}

int main(void) {
    alarm(15);
    int control[2];
    assert(desktop_events_start() && !socketpair(AF_UNIX, SOCK_DGRAM, 0, control));
    assert(!session_begin(control[0], SESSION_SCRIPT, accessible, 0));
    assert(REQUEST(198, 2, 1, 0) == -97);
    int desktop = SESSION_BUS | SESSION_NIRI | SESSION_WAYLAND;
    desktop_command_requests(control[0], getpid(), desktop);
    assert(REQUEST(198, 2, 1, 6) == -97 && REQUEST(198, 10, 1, 0) == -97);
    assert(REQUEST(198, 2, 2, 17) == -97);
    desktop_command_requests(control[0], getpid(), desktop | SESSION_TCP);
    assert(REQUEST(198, 2, 2, 6) < 0 && REQUEST(198, 10, 3, 6) < 0 && REQUEST(198, 2, 1, 17) < 0);
    lookup_name(control[1]);
    round_trip(0);
    round_trip(1);
    desktop_events_reset();
    assert(desktop_events_start());
    assert(REQUEST(198, 2, 1, 0) == -97);
    desktop_events_reset();
    assert(!close(control[0]) && !close(control[1]));
    for (int i = 0; i < 3; ++i) assert(!session_call((word[9]){(word)i, [8] = 57}));
    puts("PASS opt-in Linux hostname requests, IPv4 and IPv6 TCP, polling, addresses, redirects and half-close");
    return 0;
}
#endif
