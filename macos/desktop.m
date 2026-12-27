#import <Cocoa/Cocoa.h>
#import <QuartzCore/QuartzCore.h>
#import "keyboard.h"
#import "winit.h"
#import "channel.h"
#import "file_promise.m"
#import "file_drop.m"
#import "../wayland/server.h"
#import "../gpu/bridge.h"
#include <errno.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

enum { QUEUE_SIZE = 512, CHECK_MOVES = 24, LINK_IDLE_TICKS = 2 };

@interface LXSeat : NSView {
    NSTrackingArea *_area;
    struct lx_keyboard _keyboard;
    struct lx_key_event _events[QUEUE_SIZE], _redraw;
    unsigned _read, _count, _buttons;
    int _fd;
    BOOL _retry, _hidden;
    LXFileRequests *_exports;
    LXFileDrop *_drops;
    CALayer *_dropStatus;
    BOOL _dropHint;
    NSEvent *_press;
    BOOL _armed;
}
@property (nonatomic) CGSize viewport;
@property (nonatomic) int clipboardNotice;
- (void)connect:(int)socket;
- (BOOL)exportFiles:(int)socket;
- (BOOL)receiveFiles:(int)socket;
- (void)stopReceiving;
- (void)disconnect;
- (int)send:(uint16_t)kind code:(uint16_t)code value:(int32_t)value;
- (void)focus;
- (void)blur;
@end

static int key(void *context, uint16_t code, int32_t value) {
    return [(__bridge LXSeat *)context send:LX_KEY code:code value:value];
}

static char clipboardRequest(BOOL enabled, BOOL focused, NSEventModifierFlags flags,
                             NSString *characters, BOOL repeated) {
    if (!enabled || !focused || repeated) return 0;
    flags &= NSEventModifierFlagDeviceIndependentFlagsMask;
    if (flags != (NSEventModifierFlagCommand | NSEventModifierFlagShift)) return 0;
    if ([characters isEqualToString:@"V"] || [characters isEqualToString:@"v"]) return 'P';
    if ([characters isEqualToString:@"C"] || [characters isEqualToString:@"c"]) return 'Y';
    return 0;
}

static int checkClipboardShortcuts(void) {
    NSEventModifierFlags flags = NSEventModifierFlagCommand | NSEventModifierFlagShift;
    if (clipboardRequest(YES,YES,flags,@"V",NO) != 'P' ||
        clipboardRequest(YES,YES,flags,@"c",NO) != 'Y' ||
        clipboardRequest(NO,YES,flags,@"V",NO) ||
        clipboardRequest(YES,NO,flags,@"C",NO) ||
        clipboardRequest(YES,YES,flags,@"V",YES) ||
        clipboardRequest(YES,YES,flags,@"X",NO) ||
        clipboardRequest(YES,YES,flags | NSEventModifierFlagOption,@"C",NO) ||
        clipboardRequest(YES,YES,NSEventModifierFlagCommand,@"V",NO) ||
        clipboardRequest(YES,YES,NSEventModifierFlagShift,@"C",NO)) return 1;
    puts("Clipboard shortcut filter passed");
    return 0;
}

@implementation LXSeat
- (instancetype)initWithFrame:(NSRect)rect {
    self = [super initWithFrame:rect];
    if (self) {
        _keyboard.emit = key;
        _keyboard.context = (__bridge void *)self;
        _fd = -1;
        _clipboardNotice = -1;
    }
    return self;
}
- (void)connect:(int)socket {
    _fd = socket;
    int on = 1;
    setsockopt(_fd,SOL_SOCKET,SO_NOSIGPIPE,&on,sizeof on);
    if (self.window.isKeyWindow) [self focus];
}
- (void)cursor:(BOOL)hidden {
    if (hidden == _hidden) return;
    _hidden = hidden;
    if (hidden) [NSCursor hide];
    else [NSCursor unhide];
}
- (void)disconnect {
    [self stopReceiving];
    [self cursor:NO];
    [_exports cancel];
    _exports = nil;
    _press = nil;
    if (_fd >= 0) close(_fd);
    _fd = -1;
    _clipboardNotice = -1;
    _count = 0;
    _redraw.type = 0;
}
- (void)flush {
    while (_count) {
        struct lx_key_event *event = &_events[_read];
        ssize_t n = send(_fd,event,sizeof *event,MSG_DONTWAIT);
        if (n < 0 && errno == EINTR) continue;
        if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK || errno == ENOBUFS)) {
            if (!_retry) {
                _retry = YES;
                dispatch_after(dispatch_time(DISPATCH_TIME_NOW,2*NSEC_PER_MSEC),dispatch_get_main_queue(),^{
                    self->_retry = NO;
                    [self flush];
                });
            }
            return;
        }
        if (n != sizeof *event) { [self disconnect]; return; }
        _read = (_read+1)%QUEUE_SIZE;
        --_count;
        if (_redraw.type) {
            _events[(_read+_count++)%QUEUE_SIZE] = _redraw;
            _redraw.type = 0;
        }
    }
}
- (int)send:(uint16_t)kind code:(uint16_t)code value:(int32_t)value {
    if (_fd < 0) return 0;
    struct timespec time;
    if (clock_gettime(CLOCK_MONOTONIC,&time)) return 0;
    struct lx_key_event event = {time.tv_sec,time.tv_nsec/1000,kind,code,value};
    if (_count && (kind == LX_ABSOLUTE || kind == LX_RESIZE || kind == LX_REFRESH || kind == LX_REDRAW)) {
        struct lx_key_event *tail = &_events[(_read+_count-1)%QUEUE_SIZE];
        if (tail->type == kind) { *tail = event; return 1; }
    }
    if (_count == QUEUE_SIZE) {
        if (kind != LX_REDRAW) return 0;
        _redraw = event;
        return 1;
    }
    _events[(_read+_count++)%QUEUE_SIZE] = event;
    [self flush];
    return _fd >= 0;
}
- (BOOL)acceptsFirstResponder { return YES; }
- (BOOL)acceptsFirstMouse:(NSEvent *)event { return YES; }
- (BOOL)sendClipboardShortcut:(NSEvent *)event {
    if (_clipboardNotice < 0 || event.type != NSEventTypeKeyDown) return NO;
    char request = clipboardRequest(_fd >= 0,self.window.isKeyWindow,
        event.modifierFlags,event.charactersIgnoringModifiers,event.isARepeat);
    if (!request) return NO;
    ssize_t n;
    do n = send(_clipboardNotice,&request,1,MSG_DONTWAIT); while (n < 0 && errno == EINTR);
    if (n != 1) NSBeep();
    return YES;
}
- (BOOL)performKeyEquivalent:(NSEvent *)event {
    return [self sendClipboardShortcut:event] || [super performKeyEquivalent:event];
}
- (void)keyDown:(NSEvent *)event {
    if (event.isARepeat || [self sendClipboardShortcut:event]) return;
    lx_keyboard_flags(&_keyboard,UINT16_MAX,event.modifierFlags);
    lx_keyboard_key(&_keyboard,event.keyCode,1);
}
- (void)keyUp:(NSEvent *)event {
    lx_keyboard_key(&_keyboard,event.keyCode,0);
}
- (void)flagsChanged:(NSEvent *)event {
    lx_keyboard_flags(&_keyboard,event.keyCode,event.modifierFlags);
}
- (void)cancelOperation:(id)sender {
    lx_keyboard_key(&_keyboard,53,1);
    lx_keyboard_key(&_keyboard,53,0);
}
- (void)updateTrackingAreas {
    [super updateTrackingAreas];
    if (_area) [self removeTrackingArea:_area];
    _area = [[NSTrackingArea alloc] initWithRect:NSZeroRect
        options:NSTrackingActiveInKeyWindow|NSTrackingInVisibleRect|NSTrackingMouseEnteredAndExited|
                NSTrackingMouseMoved|NSTrackingEnabledDuringMouseDrag
        owner:self userInfo:nil];
    [self addTrackingArea:_area];
}
- (void)position:(NSPoint)location {
    NSPoint p = [self convertPoint:location fromView:nil];
    NSRect bounds = self.bounds;
    BOOL inside = NSPointInRect(p,bounds);
    [self cursor:inside && self.window.isKeyWindow && _fd >= 0];
    if (!inside && !_buttons) {
        [self send:LX_ABSOLUTE code:LX_POINTER_LEAVE value:0];
        return;
    }
    if (NSIsEmptyRect(bounds) || _viewport.width < 1 || _viewport.height < 1) return;
    double x = (p.x-NSMinX(bounds))*_viewport.width/NSWidth(bounds);
    double y = (NSMaxY(bounds)-p.y)*_viewport.height/NSHeight(bounds);
    [self send:LX_ABSOLUTE code:(uint16_t)MIN(_viewport.width-1,MAX(0,x))
                           value:(int32_t)MIN(_viewport.height-1,MAX(0,y))];
}
- (void)focus {
    if (_fd < 0) return;
    lx_keyboard_flags(&_keyboard,UINT16_MAX,NSEvent.modifierFlags);
    [self position:self.window.mouseLocationOutsideOfEventStream];
}
- (void)blur {
    [_exports cancel];
    _press = nil;
    [self cursor:NO];
    lx_keyboard_release(&_keyboard);
    for (unsigned i=0; i<3; ++i)
        if (_buttons & (1u<<i)) [self send:LX_KEY code:LX_BTN_LEFT+i value:0];
    _buttons = 0;
    [self send:LX_ABSOLUTE code:LX_POINTER_LEAVE value:0];
}
- (void)button:(NSEvent *)event pressed:(BOOL)down {
    if (event.buttonNumber < 0 || event.buttonNumber > 2) return;
    [self position:event.locationInWindow];
    unsigned bit = 1u<<event.buttonNumber;
    if ([self send:LX_KEY code:LX_BTN_LEFT+event.buttonNumber value:down]) {
        if (down) _buttons |= bit;
        else _buttons &= ~bit;
    }
    if (!down) [self position:event.locationInWindow];
}
- (void)offerFile:(LXFilePromise *)promise {
    NSEvent *press = _press;
    _press = nil;
    if (!_armed || !press || press.window != self.window || !self.window.isKeyWindow ||
        !(_buttons & 1) || !(NSEvent.pressedMouseButtons & 1)) { [promise cancel]; return; }
    NSDraggingItem *item = [promise itemAt:[self convertPoint:press.locationInWindow fromView:nil]];
    [self position:self.window.mouseLocationOutsideOfEventStream];
    [self cursor:NO];
    if (!item || !(NSEvent.pressedMouseButtons & 1) ||
        ![self send:LX_KEY code:LX_BTN_LEFT value:0]) { [promise cancel]; return; }
    _buttons &= ~1u;
    if (![self beginDraggingSessionWithItems:@[item] event:press source:promise]) [promise cancel];
}
- (BOOL)exportFiles:(int)socket {
    __weak LXSeat *seat = self;
    _exports = [[LXFileRequests alloc] initWithSocket:socket ready:^(LXFilePromise *promise) {
        LXSeat *owner = seat;
        if (owner) [owner offerFile:promise];
        else [promise cancel];
    }];
    return _exports != nil;
}
- (void)dropMessage:(NSString *)text seconds:(unsigned)seconds {
    [_dropStatus removeFromSuperlayer];
    _dropStatus = nil;
    if (!text) return;
    CALayer *box = [CALayer layer];
    box.frame = CGRectMake(floor((NSWidth(self.bounds)-288)/2),22,288,36);
    box.autoresizingMask = kCALayerMinXMargin | kCALayerMaxXMargin | kCALayerMaxYMargin;
    box.backgroundColor = [NSColor colorWithCalibratedWhite:0.08 alpha:0.94].CGColor;
    box.cornerRadius = 10;
    CATextLayer *label = [CATextLayer layer];
    label.frame = CGRectMake(8,8,272,18);
    label.contentsScale = self.window.backingScaleFactor;
    label.alignmentMode = kCAAlignmentCenter;
    label.font = (__bridge CFStringRef)[NSFont systemFontOfSize:13 weight:NSFontWeightMedium].fontName;
    label.fontSize = 13;
    label.foregroundColor = NSColor.whiteColor.CGColor;
    label.string = text;
    [box addSublayer:label];
    [self.layer addSublayer:box];
    _dropStatus = box;
    if (seconds) dispatch_after(dispatch_time(DISPATCH_TIME_NOW,seconds*NSEC_PER_SEC),dispatch_get_main_queue(),^{
        if (self->_dropStatus == box) [self dropMessage:nil seconds:0];
    });
}
- (BOOL)receiveFiles:(int)socket {
    __weak LXSeat *seat = self;
    _drops = [[LXFileDrop alloc] initWithSocket:socket completed:^(char status, NSString *name) {
        (void)name;
        NSString *text = status == 'S' ? @"Copied to your Linux home" :
                         status == 'C' ? @"That name is already in your Linux home" :
                         status == 'F' ? @"Check your Linux home for the file" : @"Could not copy to your Linux home";
        [seat dropMessage:text seconds:status == 'S' ? 3 : 6];
    }];
    if (!_drops) return NO;
    [self registerForDraggedTypes:@[NSPasteboardTypeFileURL]];
    return YES;
}
- (void)stopReceiving {
    if (!_drops) return;
    [self unregisterDraggedTypes];
    [_drops cancel];
    _drops = nil;
    [self dropMessage:nil seconds:0];
}
- (NSDragOperation)draggingEntered:(id<NSDraggingInfo>)sender {
    if (_fd < 0 || ![_drops accepts:sender]) return NSDragOperationNone;
    [self cursor:NO];
    _dropHint = YES;
    [self dropMessage:@"Copy to your Linux home" seconds:0];
    return NSDragOperationCopy;
}
- (void)draggingExited:(id<NSDraggingInfo>)sender {
    if (_dropHint) [self dropMessage:nil seconds:0];
    _dropHint = NO;
}
- (BOOL)performDragOperation:(id<NSDraggingInfo>)sender {
    _dropHint = NO;
    if (_fd < 0 || ![_drops perform:sender]) {
        [self dropMessage:@"Could not copy to your Linux home" seconds:4];
        return NO;
    }
    [self dropMessage:@"Copying to your Linux home…" seconds:0];
    return YES;
}
- (void)mouseDown:(NSEvent *)event {
    [_exports cancel];
    _armed = NO;
    [self button:event pressed:YES];
    _press = _exports && (_buttons & 1) && event.type == NSEventTypeLeftMouseDown ? event : nil;
}
- (void)rightMouseDown:(NSEvent *)event { [self button:event pressed:YES]; }
- (void)otherMouseDown:(NSEvent *)event { [self button:event pressed:YES]; }
- (void)mouseUp:(NSEvent *)event {
    [_exports cancel];
    _press = nil;
    if (!_exports || (_buttons & 1)) [self button:event pressed:NO];
}
- (void)rightMouseUp:(NSEvent *)event { [self button:event pressed:NO]; }
- (void)otherMouseUp:(NSEvent *)event { [self button:event pressed:NO]; }
- (void)mouseMoved:(NSEvent *)event { [self position:event.locationInWindow]; }
- (void)mouseDragged:(NSEvent *)event {
    if (_press && !_armed && event.type == NSEventTypeLeftMouseDragged &&
        (_buttons & 1) && (NSEvent.pressedMouseButtons & 1) && self.window.isKeyWindow) {
        NSPoint from = _press.locationInWindow, to = event.locationInWindow;
        if (hypot(to.x-from.x,to.y-from.y)*self.window.backingScaleFactor > 4) {
            _armed = YES;
            [_exports arm];
        }
    }
    [self mouseMoved:event];
}
- (void)rightMouseDragged:(NSEvent *)event { [self mouseMoved:event]; }
- (void)otherMouseDragged:(NSEvent *)event { [self mouseMoved:event]; }
- (void)mouseEntered:(NSEvent *)event { [self mouseMoved:event]; }
- (void)mouseExited:(NSEvent *)event {
    [self cursor:NO];
    [self send:LX_ABSOLUTE code:LX_POINTER_LEAVE value:0];
}
- (void)scrollWheel:(NSEvent *)event {
    [self position:event.locationInWindow];
    double scale = -256.0*(event.hasPreciseScrollingDeltas ? 1.0 : 15.0);
    double x = scale*event.scrollingDeltaX, y = scale*event.scrollingDeltaY;
    if (isfinite(x) && x) [self send:LX_AXIS code:LX_HORIZONTAL value:(int32_t)round(fmin(1e7,fmax(-1e7,x)))];
    if (isfinite(y) && y) [self send:LX_AXIS code:LX_VERTICAL value:(int32_t)round(fmin(1e7,fmax(-1e7,y)))];
}
@end

struct samples { unsigned panel, title, body, input, sky, ink, white; };

static int nearColor(const uint8_t *p, int red, int green, int blue) {
    return p[3] == 255 && abs(p[2]-red) <= 1 && abs(p[1]-green) <= 1 && abs(p[0]-blue) <= 1;
}

static unsigned pondSamples(const uint8_t *pixels, size_t width, size_t height, size_t pitch, size_t scale) {
    if (width < 660*scale || height < 300*scale) return 0;
    unsigned clock = 0, date = 0, map = 0, sky = 0, shades = 0;
    for (size_t y = 15*scale; y < 124*scale; ++y) {
        const uint8_t *row = pixels + y*pitch;
        for (size_t x = 18*scale; x < 155*scale; ++x) {
            const uint8_t *p = row + 4*x;
            if (y < 59*scale && x < 108*scale && p[0] >= 220) ++clock;
            if (y < 59*scale && x >= 115*scale && p[0] >= 200) ++date;
            if (y >= 82*scale && p[0] >= 170) ++map;
        }
    }
    unsigned char seen[256] = {0};
    for (size_t y = height/2; y < height; y += 2) {
        const uint8_t *row = pixels + y*pitch;
        for (size_t x = 10*scale; x < 156*scale; x += 2) {
            const uint8_t *p = row + 4*x;
            if (p[3] != 255) continue;
            ++sky;
            if (!seen[p[0]]) { seen[p[0]] = 1; ++shades; }
        }
    }
    return clock >= 32 && date >= 8 && map >= 4 && shades >= 6 ? clock + date + map + sky : 0;
}

static struct samples measure(const uint8_t *pixels, size_t width, size_t height, size_t pitch, size_t sidebar) {
    struct samples total = {0};
    for (size_t y = 0; y < height; y += 4) {
        const uint8_t *row = pixels + y*pitch;
        for (size_t x = 0; x < width; x += 4) {
            const uint8_t *p = row + 4*x;
            if (y < height/4 && nearColor(p,0x15,0x23,0x37)) ++total.panel;
            else if (nearColor(p,0x1b,0x29,0x3b)) ++total.title;
            else if (nearColor(p,0x10,0x18,0x24)) ++total.body;
            else if (nearColor(p,0x17,0x23,0x34)) ++total.input;
            if (x < width/2) continue;
            if (nearColor(p,0x99,0xd3,0xff)) ++total.sky;
            else if (p[2] < 96 && p[1] > p[2]+48 && p[0] > p[2]+72) ++total.ink;
            else if (p[0] > 244 && p[1] > 244 && p[2] > 244) ++total.white;
        }
    }
    if (sidebar) total.panel = pondSamples(pixels,width,height,pitch,sidebar);
    return total;
}

static int desktopVisible(struct samples total, size_t width, size_t height) {
    return total.panel >= width/4 && total.title >= 64 && total.input >= 64 &&
           total.body >= MIN(4096,width*height/512);
}

@interface LXDesktop : NSObject <NSApplicationDelegate, NSWindowDelegate> {
    NSWindow *_window;
    LXSeat *_view;
    CAMetalLayer *_layer;
    CADisplayLink *_link;
    id<MTLCommandQueue> _queue;
    LXProjector *_projector;
    LXMetrics *_metrics;
    dispatch_semaphore_t _released;
    dispatch_source_t _closeCheck;
    struct lx_output _output;
    struct lx_frame _pending;
    struct lx_delivery _delivery;
    CGSize _requested, _first;
    unsigned _completed, _resized;
    unsigned _idleTicks, _linkStarts, _linkPauses, _visibilityPauses;
    BOOL _closing, _running, _fullscreen, _check, _requestedClose;
    BOOL _clipboard;
    BOOL _verifyDrawable, _verifySidebar, _verifyCube, _verified, _entered;
    BOOL _pacing, _eager, _matched, _cancelledTick, _timing;
    BOOL _suspended, _deferred, _asleep, _didHide;
    double _handoff;
    char _reportedScale;
    int _reply, _argc, _notice, _reportedMillihertz, _exportSocket, _dropSocket;
    char **_argv;
}
@property (nonatomic, readonly) int status;
- (instancetype)initWithArguments:(int)argc values:(char **)argv;
- (int)submit:(const struct lx_frame *)frame;
- (void)encodeOnHandoff:(BOOL)early;
- (void)complete:(unsigned)event;
- (void)commit:(id<MTLCommandBuffer>)command drawable:(id<CAMetalDrawable>)drawable;
- (void)updateVisibility;
@end

static int present(void *context, const struct lx_frame *frame) {
    @autoreleasepool {
        return [(__bridge LXDesktop *)context submit:frame];
    }
}

@implementation LXDesktop
- (instancetype)initWithArguments:(int)argc values:(char **)argv {
    self = [super init];
    if (!self) return nil;
    _status = 1;
    const char *pacing = getenv("LINXNU_PACING");
    _pacing = pacing && !strcmp(pacing,"1");
    const char *eager = getenv("LINXNU_EAGER_PRESENT");
    _eager = !eager || !strcmp(eager,"1");
    _fullscreen = !strcmp(argv[1],"--fullscreen");
    _check = !strcmp(argv[1],"--window-check");
    _verifySidebar = argc >= 3 && !strcmp(argv[2],"--verify-sidebar");
    _verifyDrawable = _verifySidebar || (argc >= 3 && !strcmp(argv[2],"--verify-drawable"));
    if (_verifyDrawable) { --argc; ++argv; }
    _clipboard = argc >= 3 && !strcmp(argv[2],"--clipboard");
    if (_clipboard) { --argc; ++argv; }
    _timing = argc >= 3 && !strcmp(argv[2],"--timing");
    if (_timing) { _pacing = YES; --argc; ++argv; }
    _exportSocket = -1;
    if (argc >= 3 && !strcmp(argv[2],"--export-fd")) {
        if (_check || argc < 4 || (_exportSocket = desktop_socket(argv[3],SOCK_DGRAM)) < 0) return nil;
        argc -= 2;
        argv += 2;
    }
    _dropSocket = -1;
    if (argc >= 3 && !strcmp(argv[2],"--drop-fd")) {
        if (_check || argc < 4 || (_dropSocket = desktop_socket(argv[3],SOCK_DGRAM)) < 0 ||
            _dropSocket == _exportSocket) return nil;
        argc -= 2;
        argv += 2;
    }
    _argc = argc-1;
    _argv = argv+1;
    _notice = -1;
    if (argc >= 3 && !strcmp(argv[2],"--close-fd")) {
        if (_check || argc < 6 || strcmp(argv[4],"--session-fd")) return nil;
        _notice = desktop_channel(argv[3]);
        int session = desktop_channel(argv[5]);
        if (_notice < 0 || session < 0 || _notice == session) return nil;
        _argc -= 2;
        _argv += 2;
    }
    if ((_verifyDrawable || _clipboard || _exportSocket >= 0 || _dropSocket >= 0) && _notice < 0) return nil;
    _released = dispatch_semaphore_create(0);
    _metrics = [LXMetrics new];
    return self;
}
- (void)finish:(int)status {
    if (_closeCheck) dispatch_source_cancel(_closeCheck);
    [_link invalidate];
    [NSWorkspace.sharedWorkspace.notificationCenter removeObserver:self];
    if (_eager) fprintf(stderr,"Metal handoff commits %llu, retried on link %llu, closing without link %d\n",
                        _delivery.eager,_delivery.linked,_cancelledTick);
    fprintf(stderr,"Metal hidden frames %llu, cancelled before submission %llu, suspended link waits %llu\n",
            _delivery.hidden,_delivery.cancelled,_delivery.bypassed);
    if (_check && !_pacing) fprintf(stderr,"AppKit display link starts %u, idle pauses %u, visibility pauses %u\n",
                                     _linkStarts,_linkPauses,_visibilityPauses);
    [_view disconnect];
    if (_exportSocket >= 0) { close(_exportSocket); _exportSocket = -1; }
    if (_dropSocket >= 0) { close(_dropSocket); _dropSocket = -1; }
    if (_notice >= 0) { close(_notice); _notice = -1; }
    _status = status;
    _running = NO;
    [NSApp stop:nil];
    [NSApp postEvent:[NSEvent otherEventWithType:NSEventTypeApplicationDefined location:NSZeroPoint
        modifierFlags:0 timestamp:0 windowNumber:0 context:nil subtype:0 data1:0 data2:0] atStart:NO];
}
- (int)refreshMillihertz {
    NSScreen *screen = _window.screen ?: NSScreen.mainScreen;
    int rate = lx_display_millihertz(screen.maximumFramesPerSecond,screen.minimumRefreshInterval);
    float hz = rate/1000.0f;
    _link.preferredFrameRateRange = CAFrameRateRangeMake(MIN(30.0f,hz),hz,hz);
    if (_running && !_closing && _window.screen && rate != _reportedMillihertz &&
        [_view send:LX_REFRESH code:0 value:rate]) _reportedMillihertz = rate;
    return rate;
}
- (BOOL)reportScale {
    if (_notice < 0) return YES;
    char scale = _window.backingScaleFactor >= 1.5 ? '2' : '1';
    if (scale == _reportedScale) return YES;
    ssize_t n;
    do n = send(_notice,&scale,1,MSG_DONTWAIT); while (n < 0 && errno == EINTR);
    if (n != 1) return NO;
    _reportedScale = scale;
    return YES;
}
- (void)resize {
    if (!_layer || _closing || _suspended || (_running && ![_window isVisible])) return;
    NSSize size = [_view convertRectToBacking:_view.bounds].size;
    if (size.width < 1 || size.height < 1) return;
    double factor = MIN(1,MIN(8192/MAX(size.width,size.height),sqrt((double)(1u<<25)/(size.width*size.height))));
    CGSize next = CGSizeMake(MAX(1,floor(size.width*factor)),MAX(1,floor(size.height*factor)));
    _layer.contentsScale = _window.backingScaleFactor;
    _layer.drawableSize = next;
    if (_running && ![self reportScale]) { [self closeSession]; return; }
    if (!_running || _view.inLiveResize || CGSizeEqualToSize(next,_requested)) return;
    if ([_view send:LX_RESIZE code:(uint16_t)next.width value:(int32_t)next.height]) _requested = next;
}
- (void)windowDidChangeScreen:(NSNotification *)notification {
    [self refreshMillihertz];
    [self resize];
    [self updateVisibility];
}
- (void)applicationDidChangeScreenParameters:(NSNotification *)notification {
    [self refreshMillihertz];
    [self resize];
    [self updateVisibility];
}
- (void)screenPowerChanged:(NSNotification *)notification {
    BOOL asleep = [notification.name isEqualToString:NSWorkspaceScreensDidSleepNotification];
    dispatch_async(dispatch_get_main_queue(),^{
        self->_asleep = asleep;
        [self updateVisibility];
    });
}
- (void)windowDidMiniaturize:(NSNotification *)notification { [self updateVisibility]; }
- (void)windowDidDeminiaturize:(NSNotification *)notification { [self updateVisibility]; }
- (void)windowDidChangeOcclusionState:(NSNotification *)notification { [self updateVisibility]; }
- (void)applicationDidHide:(NSNotification *)notification { [self updateVisibility]; }
- (void)applicationDidUnhide:(NSNotification *)notification { [self updateVisibility]; }
- (void)windowDidResize:(NSNotification *)notification { [self resize]; }
- (void)windowDidEndLiveResize:(NSNotification *)notification { [self resize]; }
- (void)windowDidChangeBackingProperties:(NSNotification *)notification { [self resize]; }
- (void)windowDidEnterFullScreen:(NSNotification *)notification {
    _entered = YES;
    [self resize];
    fprintf(stderr,"AppKit entered fullscreen at %.0fx%.0f\n",_requested.width,_requested.height);
}
- (void)windowDidExitFullScreen:(NSNotification *)notification { _entered = NO; [self resize]; }
- (void)windowDidBecomeKey:(NSNotification *)notification { if (!_check) [_view focus]; }
- (void)windowDidResignKey:(NSNotification *)notification { if (!_check) [_view blur]; }
- (void)releaseImage:(int)result {
    _reply = result;
    dispatch_semaphore_signal(_released);
}
- (void)retirePending {
    if (!_pending.image || !lx_delivery_retire(&_delivery,_closing)) return;
    uint32_t image = _pending.image;
    _pending.image = 0;
    id<MTLCommandBuffer> command = [_queue commandBuffer];
    if (!command || !lx_metal_wait(command,image)) {
        _delivery.waiting = 0;
        [self releaseImage:-1];
        return;
    }
    [self commit:command drawable:nil];
}
- (void)deferHidden {
    if (_deferred || !_pending.image) return;
    _deferred = YES;
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW,250*NSEC_PER_MSEC),dispatch_get_main_queue(),^{
        self->_deferred = NO;
        [self updateVisibility];
        if (self->_suspended && self->_running && !self->_closing) [self retirePending];
    });
}
- (void)armLink {
    _idleTicks = 0;
    if (_link.paused) {
        ++_linkStarts;
        _link.paused = NO;
    }
}
- (void)updateVisibility {
    if (!_running || _closing) return;
    BOOL hidden = _asleep || [NSApp isHidden] || ![_window isVisible] || [_window isMiniaturized] || !_window.screen ||
                  !(_window.occlusionState & NSWindowOcclusionStateVisible);
    if (hidden == _suspended) return;
    _suspended = hidden;
    if (hidden) {
        if (!_link.paused) ++_visibilityPauses;
        _link.paused = YES;
        if (lx_delivery_suspend(&_delivery)) [self complete:LX_WAIT_LINK];
        [self deferHidden];
    } else {
        [self refreshMillihertz];
        [self resize];
        BOOL requested = !_closing && [_view send:LX_REDRAW code:0 value:0];
        if (_check && _didHide && requested)
            fputs("AppKit requested a Linux redraw after restoring the window\n",stderr);
        if (!_check && !_closing && [_window isKeyWindow]) [_view focus];
        if (!_closing && (_pending.image || _pacing)) [self armLink];
    }
}
- (int)submit:(const struct lx_frame *)image {
    double handoff = _pacing ? CACurrentMediaTime() : 0;
    struct lx_frame frame = *image;
    dispatch_async(dispatch_get_main_queue(),^{
        [self updateVisibility];
        self->_pending = frame;
        if (self->_closing) { [self retirePending]; return; }
        self->_handoff = handoff;
        if (self->_check && !self->_pacing && self->_resized && !self->_didHide) {
            self->_didHide = YES;
            [self->_window orderOut:nil];
            [self updateVisibility];
        }
        if (self->_suspended) { [self deferHidden]; return; }
        [self armLink];
        if (self->_eager) [self encodeOnHandoff:YES];
    });
    dispatch_semaphore_wait(_released,DISPATCH_TIME_FOREVER);
    return _reply;
}
- (void)checkCompletedSize:(CGSize)size matched:(BOOL)matched {
    ++_completed;
    if (_completed == 1) {
        if (!matched) { [self releaseImage:-1]; return; }
        _first = size;
    } else {
        if (!matched || CGSizeEqualToSize(size,_first) || !CGSizeEqualToSize(size,_requested)) {
            [self releaseImage:_resized ? -1 : 0];
            return;
        }
        if (!_resized) _resized = _completed;
        unsigned step = _completed-_resized+1;
        if (step <= CHECK_MOVES) {
            int sent = [_view send:LX_ABSOLUTE code:32+step*20 value:55+(step%2)*40];
            [self releaseImage:sent ? 0 : -1];
            return;
        }
    }
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW,150*NSEC_PER_MSEC),dispatch_get_main_queue(),^{
        if (!self->_resized && !self->_closing) [self->_window setContentSize:NSMakeSize(704,416)];
        [self releaseImage:self->_resized || self->_closing];
    });
}
- (BOOL)verify:(id<MTLTexture>)texture command:(id<MTLCommandBuffer>)command {
    BOOL cube = _verifyCube;
    if ((_verified && !cube) || (_fullscreen && !_entered)) return YES;
    NSUInteger width = texture.width, height = texture.height;
    if (width != _requested.width || height != _requested.height) return YES;
    if (!width || !height || width > 8192 || height > 8192 || width*height > (1u<<25) ||
        texture.pixelFormat != MTLPixelFormatBGRA8Unorm) return NO;
    NSUInteger pitch = (width*4 + 255) & ~(NSUInteger)255;
    id<MTLBuffer> result = [texture.device newBufferWithLength:pitch*height options:MTLResourceStorageModeShared];
    if (!result || !result.contents) return NO;
    id<MTLBlitCommandEncoder> blit = [command blitCommandEncoder];
    if (!blit) return NO;
    [blit copyFromTexture:texture sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0,0,0)
        sourceSize:MTLSizeMake(width,height,1) toBuffer:result destinationOffset:0
        destinationBytesPerRow:pitch destinationBytesPerImage:pitch*height];
    [blit endEncoding];
    size_t sidebar = _verifySidebar ? (_reportedScale == '2' ? 2 : 1) : 0;
    [command addCompletedHandler:^(id<MTLCommandBuffer> finished) {
        if (finished.status != MTLCommandBufferStatusCompleted) return;
        struct samples total = measure(result.contents,width,height,pitch,sidebar);
        if (!desktopVisible(total,width,height)) return;
        dispatch_async(dispatch_get_main_queue(),^{
            if (self->_closing || (self->_fullscreen && !self->_entered) ||
                width != self->_requested.width || height != self->_requested.height) return;
            if (cube) {
                if (!self->_verifyCube || total.sky < 1024 || total.ink < 32 || total.white < 4) return;
                self->_verifyCube = NO;
                fprintf(stderr,"Metal fullscreen Vulkan cube %zux%zu samples sky=%u ink=%u white=%u\n",
                        (size_t)width,(size_t)height,total.sky,total.ink,total.white);
                return;
            }
            if (self->_verified) return;
            self->_verified = YES;
            fprintf(stderr,"Metal drawable verified %s %zux%zu samples panel=%u title=%u body=%u input=%u\n",
                self->_fullscreen ? "fullscreen" : "window",(size_t)width,(size_t)height,
                total.panel,total.title,total.body,total.input);
        });
    }];
    return YES;
}
- (void)complete:(unsigned)event {
    if (!lx_delivery_finish(&_delivery,event)) return;
    if (_check && !_closing) {
        if (!_delivery.offscreen) { [self checkCompletedSize:_view.viewport matched:_matched]; return; }
        if (![_window isVisible]) [_window makeKeyAndOrderFront:nil];
        [self updateVisibility];
    }
    [self releaseImage:_closing];
}
- (void)tick:(CADisplayLink *)link {
    if (_suspended || _closing) return;
    if (_pacing) [_metrics displayLink:link.timestamp];
    if (_delivery.waiting & LX_WAIT_LINK) {
        [self complete:LX_WAIT_LINK];
        return;
    }
    if (!_pending.image) {
        if (_pacing) [_metrics idle];
        else if (++_idleTicks == LINK_IDLE_TICKS) {
            ++_linkPauses;
            link.paused = YES;
        }
        return;
    }
    [self encodeOnHandoff:NO];
}
- (void)encodeOnHandoff:(BOOL)early {
    id<CAMetalDrawable> drawable = [_layer nextDrawable];
    if (!lx_delivery_start(&_delivery,early,drawable != nil)) {
        if (!early) [_metrics timeout];
        return;
    }
    struct lx_frame frame = _pending;
    _pending.image = 0;
    id<MTLCommandBuffer> command = [_projector draw:frame.image to:drawable.texture];
    if (!command) { _delivery.waiting = 0; [self releaseImage:-1]; return; }
    if (_verifyDrawable && ![self verify:drawable.texture command:command]) {
        fputs("Cannot read the Metal drawable for verification\n",stderr);
        _delivery.waiting = 0;
        [self releaseImage:-1];
        return;
    }
    [_metrics watch:drawable handoff:_handoff command:command];
    CGSize size = CGSizeMake(frame.width/frame.scale,frame.height/frame.scale);
    _view.viewport = size;
    _matched = _check && size.width == drawable.texture.width && size.height == drawable.texture.height;
    [self commit:command drawable:drawable];
}
- (void)commit:(id<MTLCommandBuffer>)command drawable:(id<CAMetalDrawable>)drawable {
    [command addCompletedHandler:^(id<MTLCommandBuffer> finished) {
        BOOL ok = finished.status == MTLCommandBufferStatusCompleted;
        dispatch_async(dispatch_get_main_queue(),^{
            if (!ok) {
                fprintf(stderr,"Metal desktop command failed\n");
                self->_delivery.waiting = 0;
                [self releaseImage:-1];
            } else [self complete:LX_WAIT_METAL];
        });
    }];
    if (drawable) [command presentDrawable:drawable];
    [command commit];
}
- (void)closeSession {
    if (_closing || !_running) return;
    _closing = YES;
    [_view stopReceiving];
    _view.clipboardNotice = -1;
    [_view blur];
    if (_pending.image) {
        [self retirePending];
    } else if (_delivery.waiting) {
        _cancelledTick = !!(_delivery.waiting & LX_WAIT_LINK);
        [self complete:LX_WAIT_LINK];
    } else {
        [_view send:LX_CLOSE code:0 value:0];
    }
}
- (void)requestClose {
    if (_requestedClose || _closing || !_running) return;
    if (_notice >= 0) {
        ssize_t n;
        do n = send(_notice,"C",1,MSG_DONTWAIT); while (n < 0 && errno == EINTR);
        if (n == 1) {
            _requestedClose = YES;
            [_view stopReceiving];
            _view.clipboardNotice = -1;
            [_view blur];
            dispatch_after(dispatch_time(DISPATCH_TIME_NOW,20*NSEC_PER_SEC),dispatch_get_main_queue(),^{
                [self closeSession];
            });
            return;
        }
    }
    [self closeSession];
}
- (BOOL)windowShouldClose:(NSWindow *)sender {
    [self requestClose];
    return NO;
}
- (NSApplicationTerminateReply)applicationShouldTerminate:(NSApplication *)sender {
    if (!_running) return NSTerminateNow;
    [self requestClose];
    return NSTerminateCancel;
}
- (BOOL)watchCloseCheck {
    int fd = fcntl(_notice,F_DUPFD_CLOEXEC,3);
    if (fd < 0) return NO;
    _closeCheck = dispatch_source_create(DISPATCH_SOURCE_TYPE_READ,fd,0,dispatch_get_main_queue());
    if (!_closeCheck) { close(fd); return NO; }
    __weak LXDesktop *owner = self;
    dispatch_source_set_cancel_handler(_closeCheck,^{ close(fd); });
    dispatch_source_set_event_handler(_closeCheck,^{
        LXDesktop *desktop = owner;
        if (!desktop || !desktop->_running) return;
        char request;
        ssize_t n;
        do n = recv(fd,&request,1,MSG_DONTWAIT); while (n < 0 && errno == EINTR);
        if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) return;
        if (n == 1 && request == 'V' && desktop->_verified && desktop->_verifySidebar &&
            desktop->_entered && !desktop->_requestedClose) {
            desktop->_verifyCube = YES;
            return;
        }
        dispatch_source_cancel(desktop->_closeCheck);
        if (n == 1 && request == 'C' && desktop->_verified && !desktop->_requestedClose)
            [desktop->_window performClose:nil];
    });
    dispatch_resume(_closeCheck);
    return YES;
}
- (void)start {
    if (_verifyDrawable && ![self watchCloseCheck]) { [self finish:1]; return; }
    if (![self reportScale]) { [self finish:1]; return; }
    _requested = _layer.drawableSize;
    _view.viewport = _requested;
    _reportedMillihertz = [self refreshMillihertz];
    double hz = _reportedMillihertz/1000.0;
    _output = (struct lx_output){.width=(uint32_t)_requested.width,.height=(uint32_t)_requested.height,
        .millihertz=(uint32_t)_reportedMillihertz,.context=(__bridge void *)self,.present=present};
    int socket = desktop_winit_view(&_output);
    if (socket < 0) { [self finish:1]; return; }
    [_view connect:socket];
    if (_exportSocket >= 0) {
        int fd = _exportSocket;
        _exportSocket = -1;
        if (![_view exportFiles:fd]) { [self finish:1]; return; }
    }
    if (_dropSocket >= 0) {
        int fd = _dropSocket;
        _dropSocket = -1;
        if (![_view receiveFiles:fd]) { [self finish:1]; return; }
    }
    if (_clipboard) _view.clipboardNotice = _notice;
    _running = YES;
    fprintf(stderr,"Window starts at %ux%u, display link requests %.6g Hz\n",_output.width,_output.height,hz);
    if (_fullscreen) [_window toggleFullScreen:nil];
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED,0),^{
        @autoreleasepool {
            int status = desktop_linux_main(self->_argc,self->_argv);
            if (self->_pacing) dispatch_sync(dispatch_get_main_queue(),^{ self->_link.paused = YES; });
            [self->_metrics finishCheckFrom:self->_resized summaryHz:(self->_timing ? hz : 0)];
            dispatch_async(dispatch_get_main_queue(),^{
                int result = status;
                if (self->_verifyDrawable && !self->_verified) {
                    fputs("No completed Metal drawable contained the Bash window and panel\n",stderr);
                    result = 1;
                }
                if (self->_check) {
                    if (self->_closing || !self->_resized || self->_completed-self->_resized != CHECK_MOVES)
                        result = 1;
                    if (!result) fprintf(stderr,"PASS AppKit completed %u Metal commands at %.0fx%.0f and %.0fx%.0f, resized at command %u\n",
                        self->_completed,self->_first.width,self->_first.height,
                        self->_view.viewport.width,self->_view.viewport.height,self->_resized);
                }
                [self finish:result];
            });
        }
    });
    if (_check) dispatch_after(dispatch_time(DISPATCH_TIME_NOW,45*NSEC_PER_SEC),dispatch_get_main_queue(),^{
        if (self->_running) [self closeSession];
    });
}
- (void)applicationDidFinishLaunching:(NSNotification *)notification {
    id<MTLDevice> device = MTLCreateSystemDefaultDevice();
    _queue = [device newCommandQueue];
    if (_queue) _projector = [[LXProjector alloc] initWithQueue:_queue];
    if (!_projector) { [self finish:1]; return; }
    NSRect rect = _check ? NSMakeRect(0,0,640,480) : NSMakeRect(0,0,1024,704);
    _window = [[NSWindow alloc] initWithContentRect:rect styleMask:NSWindowStyleMaskTitled|
        NSWindowStyleMaskClosable|NSWindowStyleMaskMiniaturizable|NSWindowStyleMaskResizable
        backing:NSBackingStoreBuffered defer:NO];
    _window.title = @"linxnu";
    _window.delegate = self;
    _window.releasedWhenClosed = NO;
    _window.backgroundColor = NSColor.blackColor;
    _window.collectionBehavior = NSWindowCollectionBehaviorFullScreenPrimary;
    _window.acceptsMouseMovedEvents = YES;
    _window.contentMinSize = NSMakeSize(320,200);
    _view = [[LXSeat alloc] initWithFrame:rect];
    _layer = [CAMetalLayer layer];
    _layer.device = device;
    _layer.framebufferOnly = !_verifyDrawable;
    _layer.opaque = YES;
    _layer.displaySyncEnabled = YES;
    _layer.maximumDrawableCount = 3;
    _layer.allowsNextDrawableTimeout = YES;
    _layer.pixelFormat = MTLPixelFormatBGRA8Unorm;
    _view.layer = _layer;
    _view.wantsLayer = YES;
    _window.contentView = _view;
    [_window center];
    [_window makeKeyAndOrderFront:nil];
    [_window makeFirstResponder:_view];
    [NSApp activate];
    _link = [_view displayLinkWithTarget:self selector:@selector(tick:)];
    if (!_link) { [self finish:1]; return; }
    _link.paused = YES;
    [_link addToRunLoop:NSRunLoop.mainRunLoop forMode:NSRunLoopCommonModes];
    NSNotificationCenter *center = NSWorkspace.sharedWorkspace.notificationCenter;
    [center addObserver:self selector:@selector(screenPowerChanged:) name:NSWorkspaceScreensDidSleepNotification object:nil];
    [center addObserver:self selector:@selector(screenPowerChanged:) name:NSWorkspaceScreensDidWakeNotification object:nil];
    [self resize];
    [self start];
}
@end

int main(int argc, char **argv) {
    if (argc == 2 && !strcmp(argv[1],"--check-clipboard-shortcuts")) {
        @autoreleasepool { return checkClipboardShortcuts(); }
    }
    if (argc < 2 || (strcmp(argv[1],"--window") && strcmp(argv[1],"--fullscreen") &&
        strcmp(argv[1],"--window-check"))) return desktop_linux_main(argc,argv);
    @autoreleasepool {
        NSApplication *application = NSApplication.sharedApplication;
        [application setActivationPolicy:NSApplicationActivationPolicyRegular];
        if (!NSScreen.screens.count) {
            fputs("Cannot create an AppKit desktop without a display\n",stderr);
            return 77;
        }
        LXDesktop *delegate = [[LXDesktop alloc] initWithArguments:argc values:argv];
        if (!delegate) return 64;
        application.delegate = delegate;
        [application run];
        return delegate.status;
    }
}
