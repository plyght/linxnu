// SPDX-License-Identifier: GPL-2.0-only
// Host display experiment. Shows the actual LKL boot transcript, not a desktop.
#import <Cocoa/Cocoa.h>
#import <QuartzCore/QuartzCore.h>
#import <Metal/Metal.h>
#import <IOSurface/IOSurface.h>

extern long linxnu_smoke(void *,unsigned long,void (*)(const char *,int),
                         unsigned long long (*)(void));

static unsigned long long now(void) {
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC,&t)) abort();
    return 1000000000ull*t.tv_sec+t.tv_nsec;
}
static NSMutableData *transcript;
static void logLine(const char *s, int n) {
    if (n>0 && transcript.length+(NSUInteger)n <= 65536)
        [transcript appendBytes:s length:n];
}

// Main-thread only. One pending frame. Metal retains submitted textures
// until completion. The current producer sends immutable one-shot surfaces.
@interface Scanout : NSView
@property(nonatomic,strong) id<MTLCommandQueue> queue;
@property(nonatomic,strong) id<MTLTexture> pending;
@property(nonatomic,strong) CADisplayLink *link;
@property(nonatomic,copy) NSString *report;
@end

@implementation Scanout
- (BOOL)acceptsFirstResponder { return YES; }
- (void)keyDown:(NSEvent *)event {
    if (event.keyCode==53 || [event.charactersIgnoringModifiers isEqual:@"q"]) {
        [NSApp terminate:nil];
    } else {
        [super keyDown:event];
    }
}
- (BOOL)enqueueSurface:(IOSurfaceRef)surface {
    if (!surface || IOSurfaceGetPixelFormat(surface)!='BGRA' ||
        IOSurfaceGetBytesPerElement(surface)!=4) return NO;
    size_t w=IOSurfaceGetWidth(surface), h=IOSurfaceGetHeight(surface);
    if (!w || !h || w>8192 || h>8192 || IOSurfaceGetBytesPerRow(surface)<4*w ||
        IOSurfaceGetBytesPerRow(surface)>IOSurfaceGetAllocSize(surface)/h) return NO;
    MTLTextureDescriptor *td=[MTLTextureDescriptor
        texture2DDescriptorWithPixelFormat:MTLPixelFormatBGRA8Unorm
        width:w height:h mipmapped:NO];
    td.storageMode=MTLStorageModeShared;
    id<MTLTexture> texture=[self.queue.device newTextureWithDescriptor:td
                                                       iosurface:surface plane:0];
    if (!texture) return NO;
    self.pending=texture;
    self.link.paused=NO;
    return YES;
}
- (void)present:(CADisplayLink *)link {
    if (!self.pending) { link.paused=YES; return; }
    CAMetalLayer *layer=(CAMetalLayer *)self.layer;
    id<CAMetalDrawable> drawable=[layer nextDrawable];
    if (!drawable) return;
    if (drawable.texture.width!=self.pending.width ||
        drawable.texture.height!=self.pending.height) {
        [self redraw];
        return;
    }
    id<MTLCommandBuffer> cmd=[self.queue commandBuffer];
    id<MTLBlitCommandEncoder> blit=[cmd blitCommandEncoder];
    [blit copyFromTexture:self.pending toTexture:drawable.texture];
    [blit endEncoding];
    [cmd presentDrawable:drawable];
    [cmd commit];
    self.pending=nil;
    link.paused=YES;
}
- (void)redraw {
    if (!self.report || !self.window || !self.queue) return;
    NSRect pixels=[self convertRectToBacking:self.bounds];
    size_t w=(size_t)pixels.size.width, h=(size_t)pixels.size.height;
    if (!w || !h || w>8192 || h>8192) return;
    CAMetalLayer *layer=(CAMetalLayer *)self.layer;
    layer.drawableSize=CGSizeMake(w,h);
    float hz=MIN(120,MAX(1,self.window.screen.maximumFramesPerSecond));
    self.link.preferredFrameRateRange=CAFrameRateRangeMake(MIN(30,hz),hz,hz);
    NSDictionary *attrs=@{(id)kIOSurfaceWidth:@(w), (id)kIOSurfaceHeight:@(h),
        (id)kIOSurfacePixelFormat:@((uint32_t)'BGRA'), (id)kIOSurfaceBytesPerElement:@4};
    IOSurfaceRef surface=IOSurfaceCreate((__bridge CFDictionaryRef)attrs);
    if (!surface) return;
    if (IOSurfaceLock(surface,0,NULL)!=kIOReturnSuccess) { CFRelease(surface); return; }
    CGColorSpaceRef space=CGColorSpaceCreateDeviceRGB();
    CGContextRef ctx=CGBitmapContextCreate(IOSurfaceGetBaseAddress(surface),w,h,8,
        IOSurfaceGetBytesPerRow(surface),space,
        kCGImageAlphaPremultipliedFirst | kCGBitmapByteOrder32Little);
    CGColorSpaceRelease(space);
    if (ctx) {
        CGContextSetRGBFillColor(ctx,0.035,0.047,0.067,1);
        CGContextFillRect(ctx,CGRectMake(0,0,w,h));
        CGFloat scale=self.window.backingScaleFactor;
        CGContextScaleCTM(ctx,scale,-scale);
        CGContextTranslateCTM(ctx,0,-(CGFloat)h/scale);
        [NSGraphicsContext saveGraphicsState];
        [NSGraphicsContext setCurrentContext:
            [NSGraphicsContext graphicsContextWithCGContext:ctx flipped:YES]];
        NSRect inset=NSInsetRect(self.bounds,36,48);
        [self.report drawInRect:inset withAttributes:@{
            NSFontAttributeName:[NSFont monospacedSystemFontOfSize:14 weight:NSFontWeightRegular],
            NSForegroundColorAttributeName:NSColor.whiteColor
        }];
        [NSGraphicsContext restoreGraphicsState];
        CGContextRelease(ctx);
    }
    IOSurfaceUnlock(surface,0,NULL);
    if (!ctx || ![self enqueueSurface:surface])
        NSLog(@"Failed to import console surface");
    CFRelease(surface);
}
- (void)layout { [super layout]; [self redraw]; }
- (void)viewDidChangeBackingProperties { [super viewDidChangeBackingProperties]; [self redraw]; }
@end

@interface Controller : NSObject <NSApplicationDelegate,NSWindowDelegate>
@property(nonatomic,strong) NSWindow *window;
@property(nonatomic,strong) Scanout *view;
@end

@implementation Controller
- (void)applicationDidFinishLaunching:(NSNotification *)note {
    id<MTLDevice> device=MTLCreateSystemDefaultDevice();
    if (!device) { NSLog(@"A Metal device is required"); [NSApp terminate:nil]; return; }
    self.window=[[NSWindow alloc] initWithContentRect:NSMakeRect(0,0,980,620)
        styleMask:NSWindowStyleMaskTitled|NSWindowStyleMaskClosable|NSWindowStyleMaskResizable
        backing:NSBackingStoreBuffered defer:NO];
    self.window.releasedWhenClosed=NO;
    self.window.delegate=self;
    self.window.title=@"linxnu • Linux kernel console test";
    self.window.collectionBehavior=NSWindowCollectionBehaviorFullScreenPrimary;
    self.view=[[Scanout alloc] initWithFrame:self.window.contentView.bounds];
    self.view.queue=[device newCommandQueue];
    CAMetalLayer *layer=[CAMetalLayer layer];
    layer.device=device;
    layer.pixelFormat=MTLPixelFormatBGRA8Unorm;
    layer.framebufferOnly=NO;
    self.view.layer=layer;
    self.view.wantsLayer=YES;
    self.window.contentView=self.view;
    self.view.link=[self.view displayLinkWithTarget:self.view selector:@selector(present:)];
    [self.view.link addToRunLoop:NSRunLoop.mainRunLoop forMode:NSRunLoopCommonModes];
    self.view.report=@"linxnu  /  Starting unprivileged Linux kernel test…";
    [self.window center];
    [self.window makeKeyAndOrderFront:nil];
    [self.window makeFirstResponder:self.view];
    [NSApp activate];
    [self.window toggleFullScreen:nil];
    [self.view redraw];
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED,0), ^{
        transcript=[NSMutableData data];
        size_t size=96ul<<20;
        void *arena=calloc(1,size);
        long result=arena ? linxnu_smoke(arena,size,logLine,now) : -1;
        free(arena);
        NSString *text=[[NSString alloc] initWithData:transcript encoding:NSUTF8StringEncoding];
        dispatch_async(dispatch_get_main_queue(), ^{
            self.view.report=[NSString stringWithFormat:
                @"linxnu  /  Native arm64 kernel test  /  EL0\n\n%@\n%@   •   %ld switches\n\nEsc or Q to close",
                text ?: @"Log decoding failed", result>0 ? @"Linux halted" : @"Test failed",result];
            [self.view redraw];
        });
    });
}
- (void)windowDidChangeScreen:(NSNotification *)note { [self.view redraw]; }
- (void)windowWillClose:(NSNotification *)note { [NSApp terminate:nil]; }
- (void)applicationWillTerminate:(NSNotification *)note { [self.view.link invalidate]; }
@end

int main(void) {
    @autoreleasepool {
        NSApplication *app=NSApplication.sharedApplication;
        [app setActivationPolicy:NSApplicationActivationPolicyRegular];
        __attribute__((objc_precise_lifetime)) Controller *controller=[Controller new];
        app.delegate=controller;
        [app run];
        (void)controller;
    }
    return 0;
}
