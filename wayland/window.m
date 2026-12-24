#import <Cocoa/Cocoa.h>
#import <IOSurface/IOSurface.h>
#import <Metal/Metal.h>
#import <QuartzCore/QuartzCore.h>
#import "server.h"

@interface LXWestonView : NSView
@end

@implementation LXWestonView
- (BOOL)acceptsFirstResponder { return YES; }
- (void)keyDown:(NSEvent *)event {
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
}
- (instancetype)initForCheck:(BOOL)check;
- (int)submit:(const struct lx_frame *)frame;
- (int)run;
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

@implementation LXWeston
- (instancetype)initForCheck:(BOOL)check {
    self = [super init];
    if (!self) return nil;
    _check = check;
    _released = dispatch_semaphore_create(0);
    _output = (struct lx_output){800,600,60000,(__bridge void *)self,NULL,present,check ? timestamp : NULL};
    id<MTLDevice> device = MTLCreateSystemDefaultDevice();
    if (device) {
        _queue = [device newCommandQueue];
        if (!_queue) return nil;
    } else if (!check) return nil;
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
    _layer.drawableSize = _size;
}
- (void)windowDidResize:(NSNotification *)notification {
    [self layout];
}
- (int)submit:(const struct lx_frame *)frame {
    if (![self configure:frame] || IOSurfaceLock(_surface,0,NULL) != kIOReturnSuccess) return -1;
    char *dst = IOSurfaceGetBaseAddress(_surface);
    size_t stride = IOSurfaceGetBytesPerRow(_surface), w = frame->width, h = frame->height;
    if (dst) {
        for (size_t y = 0; y < h; ++y) memcpy(dst+y*stride,frame->pixels+y*w,4*w);
    }
    if (IOSurfaceUnlock(_surface,0,NULL) != kIOReturnSuccess || !dst) return -1;
    if (_check) return [self verify:frame] ? ++_frames == 3 : -1;
    dispatch_async(dispatch_get_main_queue(), ^{
        if (self->_closing) { [self complete:1]; return; }
        if (!CGSizeEqualToSize(self->_size,CGSizeMake(w,h))) {
            self->_size = CGSizeMake(w,h);
            [self layout];
        }
        self->_pending = YES;
        self->_link.paused = NO;
    });
    dispatch_semaphore_wait(_released,DISPATCH_TIME_FOREVER);
    return _status;
}
- (void)tick:(CADisplayLink *)link {
    if (!_pending) { link.paused = YES; return; }
    id<CAMetalDrawable> drawable = [_layer nextDrawable];
    if (!drawable) return;
    _pending = NO;
    link.paused = YES;
    id<MTLCommandBuffer> command = [self copyTo:drawable.texture];
    if (!command) { [self complete:-1]; return; }
    [command addCompletedHandler:^(id<MTLCommandBuffer> finished) {
        [self complete:finished.status == MTLCommandBufferStatusCompleted ? 0 : -1];
    }];
    [command presentDrawable:drawable];
    [command commit];
}
- (int)run {
    if (lx_run(&_output)) return 1;
    if (_check) {
        if (_frames != 3 || fflush(stdout)) return 1;
        fprintf(stderr,"PASS Weston ARM64, shared buffers and IOSurface readback\n");
        if (_queue) fprintf(stderr,"PASS Metal blit and readback\n");
        else fprintf(stderr,"SKIP Metal blit, no Metal device available\n");
    }
    return 0;
}
- (void)applicationDidFinishLaunching:(NSNotification *)notification {
    _window = [[NSWindow alloc] initWithContentRect:NSMakeRect(0,0,640,640)
        styleMask:NSWindowStyleMaskTitled|NSWindowStyleMaskClosable|NSWindowStyleMaskResizable
        backing:NSBackingStoreBuffered defer:NO];
    _window.releasedWhenClosed = NO;
    _window.delegate = self;
    _window.title = @"linxnu • Weston simple-shm";
    _window.backgroundColor = NSColor.blackColor;
    _window.collectionBehavior = NSWindowCollectionBehaviorFullScreenPrimary;
    _view = [[LXWestonView alloc] initWithFrame:_window.contentView.bounds];
    _layer = [CAMetalLayer layer];
    _layer.device = _queue.device;
    _layer.framebufferOnly = NO;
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
        if (argc != 1 && !check) {
            fprintf(stderr,"Usage: wayland-window [--check]\n");
            return 2;
        }
        __attribute__((objc_precise_lifetime)) LXWeston *app = [[LXWeston alloc] initForCheck:check];
        if (!app) { fprintf(stderr,"Cannot initialize Metal output\n"); return 1; }
        if (check) return [app run];
        NSApplication *shared = NSApplication.sharedApplication;
        [shared setActivationPolicy:NSApplicationActivationPolicyRegular];
        shared.delegate = app;
        [shared run];
    }
    return 0;
}
