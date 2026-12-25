#import <Cocoa/Cocoa.h>
#import <IOSurface/IOSurface.h>
#import <Metal/Metal.h>
#import <QuartzCore/QuartzCore.h>
#import "server.h"
#ifdef WAYLAND_EGL
#import "../gpu/bridge.h"
#include "keys.h"
#endif

@interface LXWestonView : NSView
#ifdef WAYLAND_EGL
@property (nonatomic, copy) void (^keyHandler)(uint32_t);
#endif
@end

@implementation LXWestonView
- (BOOL)acceptsFirstResponder { return YES; }
#ifdef WAYLAND_EGL
- (void)cancelOperation:(id)sender {
    if (_keyHandler) _keyHandler(LX_ESCAPE);
}
#endif
- (void)keyDown:(NSEvent *)event {
#ifdef WAYLAND_EGL
    if (_keyHandler && (event.keyCode == 53 || event.keyCode == 103 || event.keyCode == 3)) {
        if (!event.isARepeat) _keyHandler(event.keyCode == 53 ? LX_ESCAPE : LX_F11);
        return;
    }
#endif
    if (event.keyCode == 53 || [event.charactersIgnoringModifiers.lowercaseString isEqual:@"q"])
        [NSApp terminate:nil];
    else [super keyDown:event];
}
@end

@interface LXWeston : NSObject <NSApplicationDelegate, NSWindowDelegate> {
    NSWindow *_window;
    LXWestonView *_view;
    CAMetalLayer *_layer;
    CADisplayLink *_link;
    dispatch_semaphore_t _released;
    id<MTLCommandQueue> _queue;
    id<MTLTexture> _source, _destination;
    IOSurfaceRef _surface;
    NSMutableData *_readback;
    CGSize _size;
    struct lx_output _output;
    int _status;
    BOOL _check, _pending, _closing, _terminated, _finished;
    unsigned _frames;
#ifdef WAYLAND_EGL
    BOOL _triangle, _requestedFullscreen, _direct, _queueCheck, _resizeCheck;
    BOOL _started, _transitioning;
    uint32_t _token;
    LXProjector *_projector;
    LXMetrics *_metrics;
    unsigned _toggles, _read, _written;
    uint32_t _keys[16];
#endif
}
#ifdef WAYLAND_EGL
- (void)enqueue:(uint32_t)key;
- (uint32_t)dequeue;
- (void)fullscreen:(BOOL)enabled;
- (void)showTriangle;
- (BOOL)enableDirect:(BOOL)queueCheck resizing:(BOOL)resizing stats:(BOOL)stats;
#endif
- (instancetype)initForCheck:(BOOL)check;
- (int)submit:(const struct lx_frame *)frame;
- (int)run;
- (int)enqueueDrawable:(CGSize)size token:(uint32_t)token;
- (uint32_t)timestamp;
@end

static int present(void *p, const struct lx_frame *frame) {
    @autoreleasepool {
        return [(__bridge LXWeston *)p submit:frame];
    }
}

static uint32_t timestamp(void *p) {
    return [(__bridge LXWeston *)p timestamp];
}

#ifdef WAYLAND_EGL
static uint32_t key(void *p) {
    return [(__bridge LXWeston *)p dequeue];
}

static void fullscreen(void *p, int enabled) {
    @autoreleasepool {
        [(__bridge LXWeston *)p fullscreen:enabled != 0];
    }
}
#endif

@implementation LXWeston
#ifdef WAYLAND_EGL
- (void)showTriangle { _triangle = YES; }
- (BOOL)enableDirect:(BOOL)queueCheck resizing:(BOOL)resizing stats:(BOOL)stats {
    _direct = YES;
    _queueCheck = queueCheck;
    _resizeCheck = resizing;
    _projector = [[LXProjector alloc] initWithQueue:_queue];
    if (!_projector) return NO;
    if (stats) _metrics = [LXMetrics new];
    _output.targets = lx_egl_targets(!_check || queueCheck);
    return YES;
}
- (int)verifyDirect:(const struct lx_frame *)frame {
    size_t w = frame->width, h = frame->height;
    if (_queueCheck && !_resizeCheck) {
        static const uint32_t sizes[][2] = {{256,192},{256,192},{256,192},{128,96},{511,287},{96,160}};
        w = sizes[_frames%6][0];
        h = sizes[_frames%6][1];
    }
    if (![_projector verify:frame->image width:w height:h]) return -1;
    ++_frames;
    if (_resizeCheck) return lx_resize_step(_output.targets,_frames);
    if (_queueCheck) return _frames == 60;
    return _frames <= LX_CHECK_FRAMES ? 0 : -1;
}
- (void)enqueue:(uint32_t)key {
    @synchronized (self) {
        if (_written-_read < 16) _keys[_written++%16] = key;
    }
}
- (uint32_t)dequeue {
    if (_check) return _queueCheck ? 0 : lx_check_key(_frames);
    @synchronized (self) {
        if (_read != _written) return _keys[_read++%16];
    }
    return 0;
}
- (void)fullscreen:(BOOL)enabled {
    if (_check) {
        if ((!_toggles) != enabled) _toggles = 99;
        ++_toggles;
        return;
    }
    dispatch_async(dispatch_get_main_queue(), ^{
        if (self->_closing || self->_requestedFullscreen == enabled) return;
        self->_requestedFullscreen = enabled;
        [self->_window toggleFullScreen:nil];
    });
}
#endif
- (instancetype)initForCheck:(BOOL)check {
    self = [super init];
    if (!self) return nil;
    _check = check;
    _released = dispatch_semaphore_create(0);
    _output = (struct lx_output){800,600,60000,(__bridge void *)self,NULL,present,
                                 check ? timestamp : NULL,NULL,NULL,-1,NULL,-1};
#ifdef WAYLAND_EGL
    _output.width = 256;
    _output.height = 192;
    _output.key = key;
    _output.fullscreen = fullscreen;
#endif
    id<MTLDevice> device = MTLCreateSystemDefaultDevice();
    if (device) {
        _queue = [device newCommandQueue];
        if (!_queue) return nil;
    } else if (!check) return nil;
#ifdef WAYLAND_EGL
    if (!_queue) return nil;
#endif
    return self;
}
- (void)dealloc {
    if (_surface) CFRelease(_surface);
}
- (uint32_t)timestamp {
    return _frames*1000/60;
}
- (BOOL)configure:(const struct lx_frame *)frame {
    size_t w = frame->width, h = frame->height;
    if (_surface && IOSurfaceGetWidth(_surface) == w && IOSurfaceGetHeight(_surface) == h) return YES;
    if (_surface) CFRelease(_surface);
    size_t stride = (4*w+63)&~63ul;
    NSDictionary *attributes = @{(id)kIOSurfaceWidth:@(w), (id)kIOSurfaceHeight:@(h),
        (id)kIOSurfacePixelFormat:@((uint32_t)'BGRA'), (id)kIOSurfaceBytesPerElement:@4,
        (id)kIOSurfaceBytesPerRow:@(stride)};
    _surface = IOSurfaceCreate((__bridge CFDictionaryRef)attributes);
    if (!_surface || IOSurfaceGetWidth(_surface) != w || IOSurfaceGetHeight(_surface) != h ||
        IOSurfaceGetBytesPerRow(_surface) != stride || IOSurfaceGetAllocSize(_surface) < stride*h)
        return NO;
    if (_queue) {
        MTLTextureDescriptor *descriptor = [MTLTextureDescriptor
            texture2DDescriptorWithPixelFormat:MTLPixelFormatBGRA8Unorm width:w height:h mipmapped:NO];
        descriptor.storageMode = MTLStorageModeShared;
        _source = [_queue.device newTextureWithDescriptor:descriptor iosurface:_surface plane:0];
        if (!_source) return NO;
        if (_check) {
            _destination = [_queue.device newTextureWithDescriptor:descriptor];
            _readback = [NSMutableData dataWithLength:w*h*4];
            if (!_destination || !_readback) return NO;
        }
    }
    return YES;
}
- (id<MTLCommandBuffer>)copyTo:(id<MTLTexture>)texture {
    if (texture.width != _source.width || texture.height != _source.height) return nil;
    id<MTLCommandBuffer> command = [_queue commandBuffer];
    id<MTLBlitCommandEncoder> blit = [command blitCommandEncoder];
    if (!blit) return nil;
    [blit copyFromTexture:_source toTexture:texture];
    [blit endEncoding];
    return command;
}
- (BOOL)verify:(const struct lx_frame *)frame {
    size_t w = frame->width, h = frame->height;
    if (_queue) {
        id<MTLCommandBuffer> command = [self copyTo:_destination];
        if (!command) return NO;
        [command commit];
        [command waitUntilCompleted];
        if (command.status != MTLCommandBufferStatusCompleted) return NO;
        [_destination getBytes:_readback.mutableBytes bytesPerRow:w*4
                   fromRegion:MTLRegionMake2D(0,0,w,h) mipmapLevel:0];
        if (memcmp(_readback.bytes,frame->pixels,w*h*4)) return NO;
    }
    if (IOSurfaceLock(_surface,kIOSurfaceLockReadOnly,NULL) != kIOReturnSuccess) return NO;
    const char *pixels = IOSurfaceGetBaseAddress(_surface);
    size_t stride = IOSurfaceGetBytesPerRow(_surface);
    uint32_t header[] = {frame->width,frame->height,frame->format,frame->scale};
    BOOL ok = pixels && fwrite(header,sizeof header,1,stdout) == 1;
    for (size_t y = 0; ok && y < h; ++y) {
        const char *row = pixels+stride*y;
        ok = !memcmp(frame->pixels+y*w,row,4*w) && fwrite(row,4,w,stdout) == w;
    }
    return IOSurfaceUnlock(_surface,kIOSurfaceLockReadOnly,NULL) == kIOReturnSuccess && ok;
}
- (void)complete:(int)status {
    _status = status;
    dispatch_semaphore_signal(_released);
}
- (void)layout {
    if (!_size.width || !_size.height) return;
    NSRect bounds = _window.contentView.bounds;
    CGFloat scale = MIN(bounds.size.width/_size.width,bounds.size.height/_size.height);
    NSSize size = NSMakeSize(_size.width*scale,_size.height*scale);
    _view.frame = NSMakeRect(NSMidX(bounds)-size.width/2,NSMidY(bounds)-size.height/2,
                             size.width,size.height);
#ifdef WAYLAND_EGL
    if (_direct) {
        NSSize pixels = [_view convertRectToBacking:_view.bounds].size;
        _layer.contentsScale = _window.backingScaleFactor;
        _layer.drawableSize = CGSizeMake(MIN(8192,MAX(1,round(pixels.width))),
                                         MIN(8192,MAX(1,round(pixels.height))));
        return;
    }
#endif
    _layer.drawableSize = _size;
}
#ifdef WAYLAND_EGL
- (void)requestExtent {
    if (!_direct || !_started || _closing || _transitioning || _window.inLiveResize) return;
    NSView *content = _window.contentView;
    NSSize size = [content convertRectToBacking:content.bounds].size;
    if (size.width < 1 || size.height < 1 || size.width > 8192 || size.height > 8192) return;
    lx_request_size(_output.targets,(uint32_t)round(size.width),(uint32_t)round(size.height));
}
- (void)windowDidEndLiveResize:(NSNotification *)notification {
    [self requestExtent];
}
- (void)windowWillEnterFullScreen:(NSNotification *)notification {
    _transitioning = YES;
}
- (void)windowWillExitFullScreen:(NSNotification *)notification {
    _transitioning = YES;
}
- (void)windowDidFailToEnterFullScreen:(NSWindow *)window {
    _transitioning = NO;
    _requestedFullscreen = NO;
    [self requestExtent];
}
- (void)windowDidFailToExitFullScreen:(NSWindow *)window {
    _transitioning = NO;
    _requestedFullscreen = YES;
    [self requestExtent];
}
- (void)windowDidEnterFullScreen:(NSNotification *)notification {
    _transitioning = NO;
    [self requestExtent];
}
- (void)windowDidExitFullScreen:(NSNotification *)notification {
    _transitioning = NO;
    [self requestExtent];
}
#endif
- (void)windowDidResize:(NSNotification *)notification {
    [self layout];
#ifdef WAYLAND_EGL
    [self requestExtent];
#endif
}
#ifdef WAYLAND_EGL
- (void)windowDidChangeScreen:(NSNotification *)notification {
    if (!_direct || !_link) return;
    int hz = (int)MIN(120,MAX(1,_window.screen.maximumFramesPerSecond));
    _link.preferredFrameRateRange = CAFrameRateRangeMake(MIN(30,hz),hz,hz);
    [self layout];
    [self requestExtent];
}
- (void)windowDidChangeBackingProperties:(NSNotification *)notification {
    if (_direct) {
        [self layout];
        [self requestExtent];
    }
}
- (void)windowDidChangeOcclusionState:(NSNotification *)notification {
    if (_direct && _link)
        _link.paused = _closing || !(_window.occlusionState & NSWindowOcclusionStateVisible);
}
#endif
- (int)submit:(const struct lx_frame *)frame {
#ifdef WAYLAND_EGL
    if (_direct) {
        id<MTLTexture> texture = lx_metal_texture(frame->image);
        if (!texture || frame->pixels || texture.width != frame->width || texture.height != frame->height ||
            frame->format || frame->scale != 1) return -1;
        if (_check) return [self verifyDirect:frame];
        uint32_t token = frame->image;
        return [self enqueueDrawable:CGSizeMake(frame->width,frame->height) token:token];
    }
#endif
    if (frame->image || !frame->pixels || ![self configure:frame] || IOSurfaceLock(_surface,0,NULL) != kIOReturnSuccess) return -1;
    char *dst = IOSurfaceGetBaseAddress(_surface);
    size_t stride = IOSurfaceGetBytesPerRow(_surface), w = frame->width, h = frame->height;
    if (dst) {
        for (size_t y = 0; y < h; ++y) memcpy(dst+y*stride,frame->pixels+y*w,4*w);
    }
    if (IOSurfaceUnlock(_surface,0,NULL) != kIOReturnSuccess || !dst) return -1;
#ifdef WAYLAND_EGL
    if (_check) return [self verify:frame] && ++_frames <= LX_CHECK_FRAMES ? 0 : -1;
#else
    if (_check) return [self verify:frame] ? ++_frames == 3 : -1;
#endif
    return [self enqueueDrawable:CGSizeMake(w,h) token:0];
}
- (int)enqueueDrawable:(CGSize)size token:(uint32_t)token {
    dispatch_async(dispatch_get_main_queue(), ^{
        if (self->_closing) { [self complete:1]; return; }
        if (!CGSizeEqualToSize(self->_size,size)) {
            self->_size = size;
            [self layout];
        }
        self->_pending = YES;
#ifdef WAYLAND_EGL
        self->_token = token;
        if (self->_direct) {
            self->_link.paused = !(self->_window.occlusionState & NSWindowOcclusionStateVisible);
            return;
        }
#else
        (void)token;
#endif
        self->_link.paused = NO;
    });
    dispatch_semaphore_wait(_released,DISPATCH_TIME_FOREVER);
    return _status;
}
- (void)tick:(CADisplayLink *)link {
    if (!_pending) {
#ifdef WAYLAND_EGL
        if (_direct) {
            [_metrics idle];
            return;
        }
#endif
        link.paused = YES;
        return;
    }
    id<CAMetalDrawable> drawable = [_layer nextDrawable];
    if (!drawable) {
#ifdef WAYLAND_EGL
        [_metrics timeout];
#endif
        return;
    }
    _pending = NO;
#ifdef WAYLAND_EGL
    link.paused = !_direct;
    id<MTLCommandBuffer> command = _direct ? [_projector draw:_token to:drawable.texture] :
                                           [self copyTo:drawable.texture];
    if (command) [_metrics watch:drawable];
#else
    link.paused = YES;
    id<MTLCommandBuffer> command = [self copyTo:drawable.texture];
#endif
    if (!command) { [self complete:-1]; return; }
    [command addCompletedHandler:^(id<MTLCommandBuffer> finished) {
        [self complete:finished.status == MTLCommandBufferStatusCompleted ? 0 : -1];
    }];
    [command presentDrawable:drawable];
    [command commit];
}
- (int)run {
#ifdef WAYLAND_EGL
    const char *option = _check ? (_triangle ? NULL : "-v") : "-f";
    int result = lx_run(&_output,option);
    [_metrics finish];
    if (!lx_metal_finish() || result) return 1;
    if (_check) {
        if (fflush(stdout)) return 1;
        if (_queueCheck) {
            if (_frames != (_resizeCheck ? LX_RESIZE_FRAMES : 60u) || _toggles) return 1;
            fprintf(stderr,"PASS Weston ARM64 EGL direct Metal buffer queue and resized %s\n",
                    _resizeCheck ? "Linux framebuffers" : "destinations");
            return 0;
        }
        if (_frames != LX_CHECK_FRAMES || _toggles != 2) return 1;
        fprintf(stderr,"PASS Weston ARM64 EGL via ANGLE Metal, IOSurface and Wayland keyboard input\n");
    }
#else
    if (lx_run(&_output,NULL)) return 1;
    if (_check) {
        if (_frames != 3 || fflush(stdout)) return 1;
        fprintf(stderr,"PASS Weston ARM64, shared buffers and IOSurface readback\n");
        if (_queue) fprintf(stderr,"PASS Metal blit and readback\n");
        else fprintf(stderr,"SKIP Metal blit, no Metal device available\n");
    }
#endif
    return 0;
}
- (void)applicationDidFinishLaunching:(NSNotification *)notification {
    _window = [[NSWindow alloc] initWithContentRect:NSMakeRect(0,0,640,640)
        styleMask:NSWindowStyleMaskTitled|NSWindowStyleMaskClosable|NSWindowStyleMaskResizable
        backing:NSBackingStoreBuffered defer:NO];
    _window.releasedWhenClosed = NO;
    _window.delegate = self;
#ifdef WAYLAND_EGL
    _window.title = @"linxnu • Weston simple-egl";
#else
    _window.title = @"linxnu • Weston simple-shm";
#endif
    _window.backgroundColor = NSColor.blackColor;
    _window.collectionBehavior = NSWindowCollectionBehaviorFullScreenPrimary;
    _view = [[LXWestonView alloc] initWithFrame:_window.contentView.bounds];
#ifdef WAYLAND_EGL
    __weak LXWeston *weakSelf = self;
    _view.keyHandler = ^(uint32_t key) { [weakSelf enqueue:key]; };
    _requestedFullscreen = YES;
#endif
    _layer = [CAMetalLayer layer];
    _layer.device = _queue.device;
#ifdef WAYLAND_EGL
    _layer.framebufferOnly = _direct;
    _layer.maximumDrawableCount = 3;
    _layer.allowsNextDrawableTimeout = YES;
    _layer.displaySyncEnabled = YES;
#else
    _layer.framebufferOnly = NO;
#endif
    _layer.opaque = YES;
    _layer.pixelFormat = MTLPixelFormatBGRA8Unorm;
    _view.layer = _layer;
    _view.wantsLayer = YES;
    [_window.contentView addSubview:_view];
    [_window center];
    [_window makeKeyAndOrderFront:nil];
    [_window makeFirstResponder:_view];
    [NSApp activate];
    NSScreen *screen = _window.screen ?: NSScreen.mainScreen;
    CGSize size = [screen convertRectToBacking:screen.frame].size;
    int hz = (int)MIN(120,MAX(1,screen.maximumFramesPerSecond));
    _output.width = (uint32_t)MIN(8192,MAX(1,size.width));
    _output.height = (uint32_t)MIN(8192,MAX(1,size.height));
    _output.millihertz = hz*1000;
    _link = [_view displayLinkWithTarget:self selector:@selector(tick:)];
    _link.preferredFrameRateRange = CAFrameRateRangeMake(MIN(30,hz),hz,hz);
    _link.paused = YES;
    [_link addToRunLoop:NSRunLoop.mainRunLoop forMode:NSRunLoopCommonModes];
#ifdef WAYLAND_EGL
    _started = YES;
#endif
    [_window toggleFullScreen:nil];
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED,0), ^{
        @autoreleasepool {
            int status = [self run];
            dispatch_async(dispatch_get_main_queue(), ^{
                if (status) fprintf(stderr,"Wayland session failed\n");
                [self->_link invalidate];
                self->_finished = YES;
                if (self->_terminated) [NSApp replyToApplicationShouldTerminate:YES];
                else [NSApp terminate:nil];
            });
        }
    });
}
- (BOOL)windowShouldClose:(NSWindow *)sender {
    [NSApp terminate:nil];
    return NO;
}
- (NSApplicationTerminateReply)applicationShouldTerminate:(NSApplication *)sender {
    if (_finished) return NSTerminateNow;
    _terminated = YES;
    _closing = YES;
    if (_pending) {
        _pending = NO;
        [self complete:1];
    }
    return NSTerminateLater;
}
@end

int main(int argc, const char *argv[]) {
    @autoreleasepool {
        BOOL check = argc == 2 && !strcmp(argv[1],"--check");
#ifdef WAYLAND_EGL
        BOOL triangle = argc == 2 && (!strcmp(argv[1],"--triangle-check") ||
                                     !strcmp(argv[1],"--direct-triangle-check"));
        BOOL resize = argc == 2 && !strcmp(argv[1],"--resize-check");
        BOOL queue = resize || (argc == 2 && !strcmp(argv[1],"--queue-check"));
        BOOL stats = argc == 2 && !strcmp(argv[1],"--stats");
        BOOL direct = argc == 1 || stats || queue || (argc == 2 && (!strcmp(argv[1],"--direct-check") ||
                                                               !strcmp(argv[1],"--direct-triangle-check")));
        check = check || triangle || queue || (direct && !stats && argc == 2);
        if (argc != 1 && !check && !stats) {
            fprintf(stderr,"Usage: egl-window [--stats|--check|--triangle-check|--direct-check|--direct-triangle-check|--queue-check|--resize-check]\n");
            return 2;
        }
        int ready = lx_metal_start();
        if (ready) return ready;
#else
        if (argc != 1 && !check) {
            fprintf(stderr,"Usage: wayland-window [--check]\n");
            return 2;
        }
#endif
        __attribute__((objc_precise_lifetime)) LXWeston *app = [[LXWeston alloc] initForCheck:check];
        if (!app) { fprintf(stderr,"Cannot initialize Metal output\n"); return 1; }
#ifdef WAYLAND_EGL
        if (triangle) [app showTriangle];
        if (direct && ![app enableDirect:queue resizing:resize stats:stats]) return 1;
#endif
        if (check) return [app run];
        NSApplication *shared = NSApplication.sharedApplication;
        [shared setActivationPolicy:NSApplicationActivationPolicyRegular];
        shared.delegate = app;
        [shared run];
    }
    return 0;
}
