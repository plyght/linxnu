#import "canvas.h"

struct packet {
    struct canvas_event events[4];
    unsigned count;
    BOOL motion;
};

enum { QUEUE_SIZE = 64 };

@interface LXCanvas () {
    IOSurfaceRef _surface;
    void *_pixels;
    BOOL _locked, _stopped, _pending;
    BOOL (^_submit)(IOSurfaceRef);
    NSCondition *_gate;
    struct packet _packets[QUEUE_SIZE];
    unsigned _head, _used, _index;
    id<MTLCommandQueue> _queue;
    id<MTLTexture> _source, _output;
    NSMutableData *_readback;
}
- (int)receive:(struct canvas_event *)event;
- (int)publish;
- (int)run;
@end

static int receive(void *p, struct canvas_event *event) {
    return [(__bridge LXCanvas *)p receive:event];
}

static int publish(void *p) {
    @autoreleasepool {
        return [(__bridge LXCanvas *)p publish];
    }
}

@implementation LXCanvas
- (instancetype)initWithSize:(CGSize)size submit:(BOOL (^)(IOSurfaceRef))submit {
    self=[super init];
    if (!self || !(size.width>=320 && size.width<=CANVAS_MAX_EDGE &&
                   size.height>=200 && size.height<=CANVAS_MAX_EDGE)) return nil;
    unsigned w=(unsigned)size.width, h=(unsigned)size.height;
    _size=CGSizeMake(w,h);
    _gate=[NSCondition new];
    _submit=[submit copy];
    unsigned stride=(4*w+63)&~63u;
    NSDictionary *attrs=@{(id)kIOSurfaceWidth:@(w), (id)kIOSurfaceHeight:@(h),
        (id)kIOSurfacePixelFormat:@((uint32_t)'BGRA'), (id)kIOSurfaceBytesPerElement:@4,
        (id)kIOSurfaceBytesPerRow:@(stride)};
    _surface=IOSurfaceCreate((__bridge CFDictionaryRef)attrs);
    if (!_surface || IOSurfaceGetWidth(_surface)!=w || IOSurfaceGetHeight(_surface)!=h ||
        IOSurfaceGetBytesPerRow(_surface)!=stride || IOSurfaceGetAllocSize(_surface)<(size_t)stride*h)
        return nil;
    if (!_submit) {
        id<MTLDevice> device=MTLCreateSystemDefaultDevice();
        if (device) {
            _queue=[device newCommandQueue];
            _source=LXSurfaceTexture(device,_surface);
            MTLTextureDescriptor *desc=[MTLTextureDescriptor
                texture2DDescriptorWithPixelFormat:MTLPixelFormatBGRA8Unorm
                width:w height:h mipmapped:NO];
            desc.storageMode=MTLStorageModeShared;
            _output=[device newTextureWithDescriptor:desc];
            _readback=[NSMutableData dataWithLength:(size_t)w*h*4];
            if (!_queue || !_source || !_output || !_readback) return nil;
        }
    }
    return self;
}
- (void)dealloc {
    if (_surface) CFRelease(_surface);
}
- (BOOL)lock {
    if (IOSurfaceLock(_surface,0,NULL)!=kIOReturnSuccess) return NO;
    _locked=YES;
    void *address=IOSurfaceGetBaseAddress(_surface);
    if (!address || (_pixels && _pixels!=address)) return NO;
    _pixels=address;
    return YES;
}
- (BOOL)unlock {
    if (!_locked) return YES;
    _locked=NO;
    return IOSurfaceUnlock(_surface,0,NULL)==kIOReturnSuccess;
}
- (void)input:(NSEvent *)event view:(NSView *)view {
    struct packet p={0};
    if (event.type==NSEventTypeKeyDown) {
        NSString *text=event.charactersIgnoringModifiers.lowercaseString;
        if (text.length!=1) return;
        unsigned short code;
        unichar key=[text characterAtIndex:0];
        if (key>='1' && key<='5') code=CANVAS_ONE+key-'1';
        else if (key=='c') code=CANVAS_CLEAR;
        else if (key=='z') code=CANVAS_UNDO;
        else if (key=='-' || key=='[') code=CANVAS_MINUS;
        else if (key=='=' || key=='+' || key==']') code=CANVAS_PLUS;
        else return;
        p.events[0]=(struct canvas_event){0,0,CANVAS_KEY,code,1};
        p.events[1]=(struct canvas_event){0,0,CANVAS_KEY,code,0};
        p.count=3;
    } else {
        NSPoint point=[view convertPoint:event.locationInWindow fromView:nil];
        NSSize bounds=view.bounds.size;
        if (bounds.width<1 || bounds.height<1) return;
        CGFloat y=view.isFlipped ? point.y : bounds.height-point.y;
        int px=MAX(0,MIN(_size.width-1,point.x*_size.width/bounds.width));
        int py=MAX(0,MIN(_size.height-1,y*_size.height/bounds.height));
        p.events[0]=(struct canvas_event){0,0,CANVAS_ABS,CANVAS_X,px};
        p.events[1]=(struct canvas_event){0,0,CANVAS_ABS,CANVAS_Y,py};
        p.events[2]=(struct canvas_event){0,0,CANVAS_KEY,CANVAS_TIP,event.type!=NSEventTypeLeftMouseUp};
        p.count=4;
        p.motion=event.type==NSEventTypeLeftMouseDragged;
    }
    [_gate lock];
    unsigned last=(_head+_used+QUEUE_SIZE-1)%QUEUE_SIZE;
    if (p.motion && _used && (_used>1 || !_index) && _packets[last].motion) {
        _packets[last]=p;
    } else if (_used<QUEUE_SIZE) {
        _packets[(_head+_used++)%QUEUE_SIZE]=p;
    } else if (event.type==NSEventTypeLeftMouseUp) {
        _packets[last]=p;
    }
    [_gate signal];
    [_gate unlock];
}
- (int)receive:(struct canvas_event *)event {
    if (!_submit) {
        size_t n=fread(event,1,sizeof *event,stdin);
        if (!n && feof(stdin)) return 0;
        return n==sizeof *event ? 1 : -5;
    }
    [_gate lock];
    while (!_stopped && !_used) [_gate wait];
    BOOL ready=!_stopped;
    if (ready) {
        *event=_packets[_head].events[_index++];
        if (_index==_packets[_head].count) {
            _index=0;
            _head=(_head+1)%QUEUE_SIZE;
            --_used;
        }
    }
    [_gate unlock];
    return ready;
}
- (BOOL)checkFrame {
    NSUInteger w=(NSUInteger)_size.width, h=(NSUInteger)_size.height;
    if (_queue) {
        id<MTLCommandBuffer> cmd=[_queue commandBuffer];
        id<MTLBlitCommandEncoder> blit=[cmd blitCommandEncoder];
        if (!blit) return NO;
        [blit copyFromTexture:_source toTexture:_output];
        [blit endEncoding];
        [cmd commit];
        [cmd waitUntilCompleted];
        if (cmd.status!=MTLCommandBufferStatusCompleted) return NO;
        [_output getBytes:_readback.mutableBytes bytesPerRow:w*4
               fromRegion:MTLRegionMake2D(0,0,w,h) mipmapLevel:0];
    }
    if (IOSurfaceLock(_surface,kIOSurfaceLockReadOnly,NULL)!=kIOReturnSuccess) return NO;
    const unsigned char *pixels=IOSurfaceGetBaseAddress(_surface);
    const unsigned char *gpu=_readback.bytes;
    size_t stride=IOSurfaceGetBytesPerRow(_surface);
    BOOL ok=pixels!=NULL;
    for (NSUInteger y=0;ok && y<h;++y) {
        const unsigned char *row=pixels+stride*y;
        if (gpu && memcmp(row,gpu+w*4*y,w*4)) ok=NO;
        if (fwrite(row,4,w,stdout)!=w) ok=NO;
    }
    return IOSurfaceUnlock(_surface,kIOSurfaceLockReadOnly,NULL)==kIOReturnSuccess && ok;
}
- (int)publish {
    if (![self unlock]) return 0;
    if (!_submit) return [self checkFrame] && [self lock];
    [_gate lock];
    if (!_stopped) {
        _pending=YES;
        dispatch_async(dispatch_get_main_queue(), ^{
            if (!self->_submit(self->_surface)) [self complete:NO];
        });
    }
    while (_pending && !_stopped) [_gate wait];
    BOOL ok=!_stopped;
    [_gate unlock];
    return ok && [self lock];
}
- (void)complete:(BOOL)success {
    [_gate lock];
    if (!success) _stopped=YES;
    _pending=NO;
    [_gate signal];
    [_gate unlock];
}
- (void)stop {
    [self complete:NO];
}
- (int)run {
    if (![self lock]) {
        [self unlock];
        return 1;
    }
    struct canvas_target frame={
        (unsigned)_size.width,(unsigned)_size.height,(unsigned)IOSurfaceGetBytesPerRow(_surface),
        IOSurfaceGetAllocSize(_surface),_pixels,(__bridge void *)self,receive,publish
    };
    int status=canvas_run(&frame);
    if (![self unlock]) return 1;
    if (!_submit && !status) {
        fprintf(stderr,"PASS IOSurface input and readback\n");
        if (_queue) fprintf(stderr,"PASS Metal blit and readback\n");
        else fprintf(stderr,"SKIP Metal blit, no Metal device available\n");
    }
    return status;
}
- (void)start {
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED,0), ^{
        @autoreleasepool {
            int status=[self run];
            if (status) {
                fprintf(stderr,"Linux framebuffer client exited with an error.\n");
                dispatch_async(dispatch_get_main_queue(), ^{ [NSApp terminate:nil]; });
            }
        }
    });
}
@end

int canvas_check(void) {
    CGSize size=CGSizeMake(CANVAS_TEST_WIDTH,CANVAS_TEST_HEIGHT);
    LXCanvas *canvas=[[LXCanvas alloc] initWithSize:size submit:nil];
    return canvas ? [canvas run] : 1;
}
