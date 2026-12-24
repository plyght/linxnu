#pragma once

enum {
    CANVAS_TEST_WIDTH = 769, CANVAS_TEST_HEIGHT = 433,
    CANVAS_TEST_STRIDE = 3136, CANVAS_IO_BYTES = 24,
    CANVAS_MAX_EDGE = 8192,
    CANVAS_SYNC = 0, CANVAS_KEY = 1, CANVAS_ABS = 3,
    CANVAS_X = 0, CANVAS_Y = 1, CANVAS_TIP = 272,
    CANVAS_ONE = 2, CANVAS_FIVE = 6, CANVAS_CLEAR = 46,
    CANVAS_UNDO = 44, CANVAS_MINUS = 12, CANVAS_PLUS = 13
};

struct canvas_event {
    long seconds, microseconds;
    unsigned short type, code;
    int value;
};

_Static_assert(sizeof(struct canvas_event) == CANVAS_IO_BYTES, "Linux evdev record size");

struct canvas_target {
    unsigned width, height, stride;
    unsigned long length;
    void *pixels;
    void *owner;
    int (*receive)(void *, struct canvas_event *);
    int (*publish)(void *);
};

int canvas_run(const struct canvas_target *);

#ifdef __OBJC__
#import <Cocoa/Cocoa.h>
#import <IOSurface/IOSurface.h>
#import <Metal/Metal.h>

id<MTLTexture> LXSurfaceTexture(id<MTLDevice> device, IOSurfaceRef surface);

@interface LXCanvas : NSObject
@property(nonatomic,readonly) CGSize size;
- (instancetype)initWithSize:(CGSize)size submit:(BOOL (^)(IOSurfaceRef))submit;
- (void)start;
- (void)input:(NSEvent *)event view:(NSView *)view;
- (void)complete:(BOOL)success;
- (void)stop;
@end
int canvas_check(void);
#endif
