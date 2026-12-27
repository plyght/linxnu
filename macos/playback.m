#import <AVFoundation/AVFoundation.h>
#include "channel.h"
#include <dispatch/dispatch.h>
#include <poll.h>
#include <signal.h>
#include <stdio.h>
#include <sys/time.h>

enum { MAX_FRAMES = 4096, QUEUE_SIZE = 4, TIMEOUT = 5 };
_Static_assert(__BYTE_ORDER__ == __ORDER_LITTLE_ENDIAN__, "PCM requires a little-endian host");

@interface Playback : NSObject
- (BOOL)startOffline:(BOOL)offline;
- (BOOL)write:(const int16_t *)samples frames:(uint32_t)frames;
- (BOOL)resetDraining:(BOOL)drain;
- (void)stop;
@property (readonly) uint64_t rendered;
@end

@implementation Playback {
    AVAudioEngine *engine;
    AVAudioPlayerNode *player;
    AVAudioFormat *format;
    AVAudioPCMBuffer *output;
    dispatch_semaphore_t completed;
    uint32_t queued[QUEUE_SIZE];
    unsigned pending;
}

- (BOOL)startOffline:(BOOL)offline {
    format = [[AVAudioFormat alloc] initStandardFormatWithSampleRate:48000 channels:2];
    engine = [AVAudioEngine new];
    player = [AVAudioPlayerNode new];
    if (!format || !engine || !player) return NO;
    NSError *error = nil;
    if (offline) {
        if (![engine enableManualRenderingMode:AVAudioEngineManualRenderingModeOffline
                                        format:format maximumFrameCount:MAX_FRAMES error:&error]) return NO;
        output = [[AVAudioPCMBuffer alloc] initWithPCMFormat:format frameCapacity:MAX_FRAMES];
        if (!output) return NO;
    }
    [engine attachNode:player];
    [engine connect:player to:engine.mainMixerNode format:format];
    [engine prepare];
    completed = dispatch_semaphore_create(0);
    return completed && [engine startAndReturnError:&error] && engine.running;
}

- (BOOL)finishOne {
    if (!engine.running || !player.playing) return NO;
    if (output) {
        NSError *error = nil;
        AVAudioEngineManualRenderingStatus status = [engine renderOffline:queued[0] toBuffer:output error:&error];
        for (int i = 0; status == AVAudioEngineManualRenderingStatusCannotDoInCurrentContext && i < 8; ++i) {
            usleep(1000);
            status = [engine renderOffline:queued[0] toBuffer:output error:&error];
        }
        if (status != AVAudioEngineManualRenderingStatusSuccess || output.frameLength != queued[0]) return NO;
        float *const *planes = output.floatChannelData;
        if (!planes) return NO;
        for (unsigned ch = 0; ch < 2; ++ch)
            for (unsigned i = 0; i < queued[0]; ++i)
                if (planes[ch][i] != 0.0f) return NO;
        _rendered += queued[0];
    } else if (dispatch_semaphore_wait(completed, dispatch_time(DISPATCH_TIME_NOW, 2 * NSEC_PER_SEC))) {
        return NO;
    }
    memmove(queued, queued + 1, --pending * sizeof *queued);
    return engine.running && player.playing;
}

- (BOOL)write:(const int16_t *)samples frames:(uint32_t)frames {
    if (!engine.running || (pending && !player.playing) || (pending == QUEUE_SIZE && ![self finishOne])) return NO;
    AVAudioPCMBuffer *buffer = [[AVAudioPCMBuffer alloc] initWithPCMFormat:format frameCapacity:frames];
    if (!buffer) return NO;
    buffer.frameLength = frames;
    float *const *planes = buffer.floatChannelData;
    if (!planes) return NO;
    for (uint32_t i = 0; i < frames; ++i) {
        planes[0][i] = samples[2 * i] / 32768.0f;
        planes[1][i] = samples[2 * i + 1] / 32768.0f;
    }
    if (output) {
        [player scheduleBuffer:buffer completionHandler:nil];
    } else {
        dispatch_semaphore_t token = completed;
        [player scheduleBuffer:buffer completionCallbackType:AVAudioPlayerNodeCompletionDataPlayedBack
             completionHandler:^(AVAudioPlayerNodeCompletionCallbackType type) {
                 if (type == AVAudioPlayerNodeCompletionDataPlayedBack) dispatch_semaphore_signal(token);
             }];
    }
    queued[pending++] = frames;
    if (!player.playing) [player play];
    return engine.running && player.playing;
}

- (BOOL)resetDraining:(BOOL)drain {
    while (drain && pending) if (![self finishOne]) return NO;
    [player stop];
    pending = 0;
    completed = dispatch_semaphore_create(0);
    return completed && engine.running;
}

- (void)stop {
    [player stop];
    [engine stop];
}
@end

static int read_exact(int fd, void *dst, size_t bytes) {
    size_t offset = 0;
    while (offset < bytes) {
        ssize_t n = read(fd, (char *)dst + offset, bytes - offset);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) return n == 0 && !offset ? 0 : -1;
        offset += (size_t)n;
    }
    return 1;
}

static int reply(int fd, char byte) {
    ssize_t n;
    do n = write(fd, &byte, 1); while (n < 0 && errno == EINTR);
    return n == 1;
}

static int serve(int fd, Playback *sink) {
    int16_t samples[2 * MAX_FRAMES];
    if (!reply(fd, 'R')) return 1;
    for (;;) @autoreleasepool {
        alarm(0);
        struct pollfd p = {.fd = fd, .events = POLLIN};
        int ready;
        do ready = poll(&p, 1, -1); while (ready < 0 && errno == EINTR);
        alarm(TIMEOUT);
        if (ready < 0) return 1;
        uint32_t frames;
        int status = read_exact(fd, &frames, sizeof frames);
        if (status <= 0) return status < 0;
        if (frames == 0 || frames == UINT32_MAX) {
            if (![sink resetDraining:frames == 0] || !reply(fd, frames ? 'X' : 'D')) return 1;
        } else if (frames > MAX_FRAMES || read_exact(fd, samples, frames * 4) != 1 ||
                   ![sink write:samples frames:frames] || !reply(fd, 'W')) return 1;
    }
}

int main(int argc, char **argv) {
    BOOL offline = argc == 3 && !strcmp(argv[2], "--offline");
    if (argc != 2 && !offline) return 64;
    int fd = desktop_channel(argv[1]);
    int flags = fcntl(fd, F_GETFL);
    if (flags < 0 || fcntl(fd, F_SETFL, flags & ~O_NONBLOCK)) return 64;
    struct timeval timeout = {.tv_sec = 2};
    if (setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &timeout, sizeof timeout)) return 1;
    sigset_t timer;
    sigemptyset(&timer);
    sigaddset(&timer, SIGALRM);
    if (signal(SIGPIPE, SIG_IGN) == SIG_ERR || signal(SIGALRM, SIG_DFL) == SIG_ERR ||
        sigprocmask(SIG_UNBLOCK, &timer, NULL)) return 1;
    alarm(TIMEOUT);
    @autoreleasepool {
        @try {
            Playback *sink = [Playback new];
            if (![sink startOffline:offline]) return 1;
            int status = serve(fd, sink);
            close(fd);
            if (status) _exit(1);
            [sink stop];
            if (offline) printf("Rendered %llu silent frames\n", (unsigned long long)sink.rendered);
            return 0;
        } @catch (NSException *exception) {
            return 1;
        }
    }
}
