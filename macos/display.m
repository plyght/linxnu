// SPDX-License-Identifier: GPL-2.0-only
// Host display experiment. Shows the actual LKL boot transcript, not a desktop.
#import <Cocoa/Cocoa.h>
#import <QuartzCore/QuartzCore.h>
#import <Metal/Metal.h>
#import <IOSurface/IOSurface.h>

#include "port.h"
#ifdef LINXNU_CANVAS
#include "canvas.h"
#endif
#include <errno.h>
#include <fcntl.h>
#include <math.h>
#include <signal.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>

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

@interface Shell : NSObject
@property(nonatomic,strong) NSTask *task;
@property(nonatomic,strong) NSFileHandle *input;
@property(nonatomic,strong) NSMutableString *history;
@property(nonatomic,copy) void (^changed)(void);
@property(nonatomic) BOOL finished;
- (BOOL)start;
- (BOOL)submit:(NSString *)line;
- (void)stop;
@end

@implementation Shell
- (void)append:(NSString *)text {
    [self.history appendString:text];
    if (self.history.length>16384)
        [self.history deleteCharactersInRange:NSMakeRange(0,self.history.length-16384)];
    if (self.changed) self.changed();
}
- (BOOL)start {
    self.history=[NSMutableString string];
    NSURL *dir=NSBundle.mainBundle.executableURL.URLByDeletingLastPathComponent;
    NSPipe *commands=[NSPipe pipe], *output=[NSPipe pipe];
    self.input=commands.fileHandleForWriting;
    int fd=self.input.fileDescriptor;
    int flags=fcntl(fd,F_GETFL);
    if (!dir || flags<0 || fcntl(fd,F_SETFL,flags|O_NONBLOCK)<0) {
        self.finished=YES;
        [self append:@"Could not initialize console input."];
        return NO;
    }
    self.task=[NSTask new];
    self.task.executableURL=[dir URLByAppendingPathComponent:@"native-shell"];
    self.task.arguments=@[@"--console"];
    self.task.standardInput=commands;
    self.task.standardOutput=output;
    self.task.standardError=output;
    NSError *error=nil;
    if (![self.task launchAndReturnError:&error]) {
        self.finished=YES;
        [self append:[NSString stringWithFormat:@"Unable to launch native-shell. %@",error.localizedDescription]];
        return NO;
    }
    signal(SIGPIPE,SIG_IGN);
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED,0), ^{
        int reader=output.fileHandleForReading.fileDescriptor;
        for (;;) {
            @autoreleasepool {
                char bytes[4096];
                ssize_t n=read(reader,bytes,sizeof bytes);
                if (n<0 && errno==EINTR) continue;
                if (n<0) [self.task terminate];
                if (n<=0) break;
                for (ssize_t i=0;i<n;i++)
                    if (bytes[i]!='\n' && (bytes[i]<32 || bytes[i]>126)) bytes[i]=' ';
                NSString *text=[[NSString alloc] initWithBytes:bytes length:(NSUInteger)n
                                                      encoding:NSASCIIStringEncoding];
                dispatch_sync(dispatch_get_main_queue(), ^{ [self append:text]; });
            }
        }
        [self.task waitUntilExit];
        dispatch_async(dispatch_get_main_queue(), ^{
            self.finished=YES;
            [self append:[NSString stringWithFormat:@"\nShell closed (status %d). RAM files discarded.",
                          self.task.terminationStatus]];
        });
    });
    return YES;
}
- (BOOL)submit:(NSString *)line {
    if (self.finished || line.length>511) return NO;
    NSString *command=[line stringByAppendingString:@"\n"];
    NSData *data=[command dataUsingEncoding:NSASCIIStringEncoding];
    if (!data || write(self.input.fileDescriptor,data.bytes,data.length)!=(ssize_t)data.length)
        return NO;
    [self append:command];
    return YES;
}
- (void)stop {
    if (self.task.running) [self.task terminate];
}
@end

static int checkShell(void) {
    Shell *shell=[Shell new];
    if (![shell start] || ![shell submit:@"echo $((6*7)) > note"] ||
        ![shell submit:@"read -r value < note"] || ![shell submit:@"echo result=$value"] ||
        ![shell submit:@"exit 0"]) {
        [shell stop];
        fprintf(stderr,"Failed to start console test: %s\n",shell.history.UTF8String);
        return 1;
    }
    NSDate *deadline=[NSDate dateWithTimeIntervalSinceNow:45];
    while (!shell.finished && deadline.timeIntervalSinceNow>0)
        [NSRunLoop.mainRunLoop runUntilDate:[NSDate dateWithTimeIntervalSinceNow:0.05]];
    [shell stop];
    if (!shell.finished || shell.task.terminationStatus!=0 ||
        ![shell.history containsString:@"linxnu> "] || ![shell.history containsString:@"result=42\n"]) {
        fprintf(stderr,"Console test failed: %s\n",shell.history.UTF8String);
        return 1;
    }
    puts("PASS display shell transport, prompt, RAM file and exit");
    return 0;
}

id<MTLTexture> LXSurfaceTexture(id<MTLDevice> device, IOSurfaceRef surface) {
    if (!surface || IOSurfaceGetPixelFormat(surface)!='BGRA' ||
        IOSurfaceGetBytesPerElement(surface)!=4) return nil;
    size_t w=IOSurfaceGetWidth(surface), h=IOSurfaceGetHeight(surface);
    if (!w || !h || w>8192 || h>8192 || IOSurfaceGetBytesPerRow(surface)<4*w ||
        IOSurfaceGetBytesPerRow(surface)>IOSurfaceGetAllocSize(surface)/h) return nil;
    MTLTextureDescriptor *td=[MTLTextureDescriptor
        texture2DDescriptorWithPixelFormat:MTLPixelFormatBGRA8Unorm
        width:w height:h mipmapped:NO];
    td.storageMode=MTLStorageModeShared;
    return [device newTextureWithDescriptor:td
                  iosurface:surface plane:0];
}

// Main-thread only. One pending frame. Metal retains submitted textures
// until completion. The current producer sends immutable one-shot surfaces.
@interface Scanout : NSView
@property(nonatomic,strong) id<MTLCommandQueue> queue;
@property(nonatomic,strong) id<MTLTexture> pending;
@property(nonatomic,strong) CADisplayLink *link;
@property(nonatomic,copy) NSString *report;
@property(nonatomic,strong) Shell *shell;
#ifdef LINXNU_CANVAS
@property(nonatomic,strong) LXCanvas *canvas;
#endif
@property(nonatomic,strong) NSMutableString *line;
@property(nonatomic) BOOL dirty;
@property(nonatomic) NSUInteger presented;
@end

@implementation Scanout
- (BOOL)acceptsFirstResponder { return YES; }
- (void)refresh {
    self.dirty=YES;
    self.link.paused=NO;
}
- (BOOL)performKeyEquivalent:(NSEvent *)event {
    if (self.shell && (event.modifierFlags & NSEventModifierFlagCommand)) {
        NSString *key=event.charactersIgnoringModifiers.lowercaseString;
        if ([key isEqual:@"v"] || [key isEqual:@"q"]) {
            [self keyDown:event];
            return YES;
        }
    }
    return [super performKeyEquivalent:event];
}
#ifdef LINXNU_CANVAS
- (void)mouseDown:(NSEvent *)event {
    if (self.canvas) [self.canvas input:event view:self];
    else [super mouseDown:event];
}
- (void)mouseDragged:(NSEvent *)event {
    if (self.canvas) [self.canvas input:event view:self];
    else [super mouseDragged:event];
}
- (void)mouseUp:(NSEvent *)event {
    if (self.canvas) [self.canvas input:event view:self];
    else [super mouseUp:event];
}
#endif
- (void)keyDown:(NSEvent *)event {
    NSString *key=event.charactersIgnoringModifiers.lowercaseString;
    BOOL command=(event.modifierFlags & NSEventModifierFlagCommand)!=0;
    if (event.keyCode==53 || ([key isEqual:@"q"] && (!self.shell || command))) {
        [NSApp terminate:nil];
        return;
    }
#ifdef LINXNU_CANVAS
    if (self.canvas) { [self.canvas input:event view:self]; return; }
#endif
    if (!self.shell || self.shell.finished) { [super keyDown:event]; return; }
    if (event.keyCode==36 || event.keyCode==76) {
        if (![self.shell submit:self.line]) { NSBeep(); return; }
        [self.line setString:@""];
    } else if (event.keyCode==51) {
        if (command) [self.line setString:@""];
        else if (self.line.length) [self.line deleteCharactersInRange:NSMakeRange(self.line.length-1,1)];
    } else {
        NSString *text=event.characters;
        if (command) {
            if (![key isEqual:@"v"]) { [super keyDown:event]; return; }
            text=[NSPasteboard.generalPasteboard stringForType:NSPasteboardTypeString];
        }
        if (!text.length || text.length>511-self.line.length) { NSBeep(); return; }
        for (NSUInteger i=0;i<text.length;i++) {
            unichar c=[text characterAtIndex:i];
            if (c<32 || c>126) { NSBeep(); return; }
        }
        [self.line appendString:text];
    }
    [self refresh];
}
- (void)drawShell {
    CGFloat width=self.bounds.size.width-72;
    if (width<100) return;
    NSColor *accent=[NSColor colorWithSRGBRed:0.45 green:0.9 blue:0.8 alpha:1];
    NSDictionary *label=@{NSFontAttributeName:[NSFont systemFontOfSize:13 weight:NSFontWeightMedium],
                          NSForegroundColorAttributeName:accent};
    [@"linxnu    /    BusyBox ash    /    Linux RAM" drawAtPoint:NSMakePoint(36,24) withAttributes:label];
    [@"Return  Run      ⌘V  Paste one line      Esc  Close" drawAtPoint:NSMakePoint(36,self.bounds.size.height-44)
        withAttributes:@{NSFontAttributeName:[NSFont systemFontOfSize:13],
                         NSForegroundColorAttributeName:NSColor.lightGrayColor}];
    NSFont *font=[NSFont monospacedSystemFontOfSize:16 weight:NSFontWeightRegular];
    NSDictionary *style=@{NSFontAttributeName:font, NSForegroundColorAttributeName:NSColor.whiteColor,
                          NSLigatureAttributeName:@0};
    NSUInteger columns=MAX(1,floor(width/[@"M" sizeWithAttributes:style].width));
    NSString *text=self.shell.history;
    if (!self.shell.finished) text=[text stringByAppendingFormat:@"%@▏",self.line];
    NSMutableArray<NSString *> *rows=[NSMutableArray array];
    for (NSString *line in [text componentsSeparatedByString:@"\n"]) {
        if (!line.length) [rows addObject:@""];
        for (NSUInteger i=0;i<line.length;i+=columns)
            [rows addObject:[line substringWithRange:NSMakeRange(i,MIN(columns,line.length-i))]];
    }
    NSUInteger visible=MAX(1,floor((self.bounds.size.height-124)/22));
    NSUInteger start=rows.count>visible ? rows.count-visible : 0;
    for (NSUInteger i=start;i<rows.count;i++)
        [rows[i] drawAtPoint:NSMakePoint(36,60+22*(i-start)) withAttributes:style];
}
- (BOOL)enqueueSurface:(IOSurfaceRef)surface {
    id<MTLTexture> texture=LXSurfaceTexture(self.queue.device,surface);
    if (!texture) return NO;
    self.pending=texture;
    self.link.paused=NO;
    return YES;
}
- (void)present:(CADisplayLink *)link {
    if (self.dirty) { self.dirty=NO; [self redraw]; }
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
#ifdef LINXNU_CANVAS
    LXCanvas *canvas=self.canvas;
    if (canvas) {
        if (!blit) { [canvas complete:NO]; return; }
        [cmd addCompletedHandler:^(id<MTLCommandBuffer> finished) {
            [canvas complete:finished.status==MTLCommandBufferStatusCompleted];
        }];
    }
#endif
    [blit copyFromTexture:self.pending toTexture:drawable.texture];
    [blit endEncoding];
    [drawable addPresentedHandler:^(id<MTLDrawable> frame) {
        if (frame.presentedTime>0)
            dispatch_async(dispatch_get_main_queue(), ^{ self.presented++; });
    }];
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
    float hz=MIN(120,MAX(1,self.window.screen.maximumFramesPerSecond));
    self.link.preferredFrameRateRange=CAFrameRateRangeMake(MIN(30,hz),hz,hz);
#ifdef LINXNU_CANVAS
    if (self.canvas) {
        layer.drawableSize=self.canvas.size;
        return;
    }
#endif
    layer.drawableSize=CGSizeMake(w,h);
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
        if (self.shell) [self drawShell];
        else [self.report drawInRect:inset withAttributes:@{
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
@property(nonatomic) BOOL interactive;
#ifdef LINXNU_CANVAS
@property(nonatomic) BOOL drawing;
#endif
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
    self.window.contentMinSize=NSMakeSize(440,240);
    self.window.title=self.interactive ? @"linxnu • BusyBox ash" : @"linxnu • Linux kernel console test";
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
    if (self.interactive) {
        self.view.shell=[Shell new];
        self.view.line=[NSMutableString string];
        __weak Scanout *view=self.view;
        self.view.shell.changed=^{ [view refresh]; };
        [self.view.shell start];
    }
    [self.window center];
#ifdef LINXNU_CANVAS
    if (self.drawing) {
        self.window.title=@"linxnu • Linux canvas • 1–5 color, [ ] size, Z undo, C clear";
        NSScreen *screen=self.window.screen ?: NSScreen.mainScreen;
        CGSize size=[screen convertRectToBacking:screen.frame].size;
        CGFloat ratio=MIN(1.0,CANVAS_MAX_EDGE/MAX(1.0,MAX(size.width,size.height)));
        size=CGSizeMake(floor(size.width*ratio),floor(size.height*ratio));
        __weak Scanout *view=self.view;
        self.view.canvas=[[LXCanvas alloc] initWithSize:size submit:^BOOL(IOSurfaceRef frame) {
            return [view enqueueSurface:frame];
        }];
        if (!self.view.canvas) { NSLog(@"Cannot initialize IOSurface"); [NSApp terminate:nil]; return; }
    }
#endif
    [self.window makeKeyAndOrderFront:nil];
    [self.window makeFirstResponder:self.view];
    [NSApp activate];
    [self.window toggleFullScreen:nil];
    [self.view redraw];
#ifdef LINXNU_CANVAS
    if (self.drawing) { [self.view.canvas start]; return; }
#endif
    if (self.interactive) return;
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED,0), ^{
        transcript=[NSMutableData data];
        size_t size=96ul<<20;
        void *arena=calloc(1,size);
        long result=arena ? linxnu_run(arena,size,logLine,now,NULL) : -1;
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
- (void)applicationWillTerminate:(NSNotification *)note {
#ifdef LINXNU_CANVAS
    [self.view.canvas stop];
#endif
    [self.view.shell stop];
    [self.view.link invalidate];
    fprintf(stderr,"Metal frames presented: %lu, screen maximum: %ld Hz\n",
            (unsigned long)self.view.presented,(long)self.window.screen.maximumFramesPerSecond);
}
@end

int main(int argc, const char *argv[]) {
    @autoreleasepool {
        if (argc==2 && !strcmp(argv[1],"--shell-check")) return checkShell();
        BOOL shell=argc==2 && !strcmp(argv[1],"--shell");
#ifdef LINXNU_CANVAS
        if (argc==2 && !strcmp(argv[1],"--canvas-check")) return canvas_check();
        BOOL drawing=argc==2 && !strcmp(argv[1],"--canvas");
        if (argc!=1 && !shell && !drawing) {
            fprintf(stderr,"Usage: display [--shell | --shell-check | --canvas | --canvas-check]\n");
            return 2;
        }
#else
        if (argc!=1 && !shell) {
            fprintf(stderr,"Usage: display [--shell | --shell-check]\n");
            return 2;
        }
#endif
        NSApplication *app=NSApplication.sharedApplication;
        [app setActivationPolicy:NSApplicationActivationPolicyRegular];
        __attribute__((objc_precise_lifetime)) Controller *controller=[Controller new];
        controller.interactive=shell;
#ifdef LINXNU_CANVAS
        controller.drawing=drawing;
#endif
        app.delegate=controller;
        [app run];
        (void)controller;
    }
    return 0;
}
