#import <Foundation/Foundation.h>
#import <QuartzCore/QuartzCore.h>
#import "bridge.h"
#include <limits.h>
#include <stdlib.h>

@implementation LXProjector {
    id<MTLCommandQueue> _queue;
    id<MTLRenderPipelineState> _pipeline;
    id<MTLTexture> _destination;
    NSMutableData *_readback;
}
- (instancetype)initWithQueue:(id<MTLCommandQueue>)queue {
    self = [super init];
    if (!self) return nil;
    _queue = queue;
    NSString *code =
        @"#include <metal_stdlib>\n"
        "using namespace metal;\n"
        "struct Vertex { float4 position [[position]]; float2 uv; };\n"
        "vertex Vertex project(uint index [[vertex_id]]) {\n"
        "    float2 uv = float2((index << 1) & 2, index & 2);\n"
        "    return {float4(uv*2.0f-1.0f,0.0f,1.0f),uv};\n"
        "}\n"
        "fragment float4 display(Vertex pixel [[stage_in]], texture2d<float> image [[texture(0)]]) {\n"
        "    constexpr sampler filterXY(coord::normalized, address::clamp_to_edge, filter::linear);\n"
        "    return image.sample(filterXY,pixel.uv);\n"
        "}\n";
    NSError *error = nil;
    id<MTLLibrary> library = [_queue.device newLibraryWithSource:code options:nil error:&error];
    if (!library) {
        fprintf(stderr,"Cannot compile presenter: %s\n",error.localizedDescription.UTF8String);
        return nil;
    }
    MTLRenderPipelineDescriptor *desc = [MTLRenderPipelineDescriptor new];
    desc.vertexFunction = [library newFunctionWithName:@"project"];
    desc.fragmentFunction = [library newFunctionWithName:@"display"];
    desc.colorAttachments[0].pixelFormat = MTLPixelFormatBGRA8Unorm;
    if (!desc.vertexFunction || !desc.fragmentFunction) return nil;
    _pipeline = [_queue.device newRenderPipelineStateWithDescriptor:desc error:&error];
    if (!_pipeline) {
        fprintf(stderr,"Cannot initialize presenter: %s\n",error.localizedDescription.UTF8String);
        return nil;
    }
    return self;
}
- (id<MTLCommandBuffer>)draw:(uint32_t)token to:(id<MTLTexture>)destination {
    id<MTLTexture> source = lx_metal_texture(token);
    if (!source || source.device.registryID != _queue.device.registryID ||
        destination.device.registryID != _queue.device.registryID ||
        destination.pixelFormat != MTLPixelFormatBGRA8Unorm || !destination.width || !destination.height)
        return nil;
    id<MTLCommandBuffer> command = [_queue commandBuffer];
    if (!lx_metal_wait(command,token)) return nil;
    MTLRenderPassDescriptor *pass = [MTLRenderPassDescriptor renderPassDescriptor];
    pass.colorAttachments[0].texture = destination;
    pass.colorAttachments[0].loadAction = MTLLoadActionDontCare;
    pass.colorAttachments[0].storeAction = MTLStoreActionStore;
    id<MTLRenderCommandEncoder> encoder = [command renderCommandEncoderWithDescriptor:pass];
    if (!encoder) return nil;
    [encoder setRenderPipelineState:_pipeline];
    [encoder setFragmentTexture:source atIndex:0];
    [encoder drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3];
    [encoder endEncoding];
    return command;
}
- (BOOL)verify:(uint32_t)token width:(size_t)width height:(size_t)height {
    if (!_destination || width != _destination.width || height != _destination.height) {
        MTLTextureDescriptor *desc = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatBGRA8Unorm
            width:width height:height mipmapped:NO];
        desc.storageMode = MTLStorageModeShared;
        desc.usage = MTLTextureUsageRenderTarget;
        _destination = [_queue.device newTextureWithDescriptor:desc];
        _readback = [NSMutableData dataWithLength:width*height*4];
        if (!_destination || !_readback) return NO;
    }
    id<MTLCommandBuffer> command = [self draw:token to:_destination];
    if (!command) return NO;
    [command commit];
    [command waitUntilCompleted];
    if (command.status != MTLCommandBufferStatusCompleted) return NO;
    [_destination getBytes:_readback.mutableBytes bytesPerRow:width*4
                fromRegion:MTLRegionMake2D(0,0,width,height) mipmapLevel:0];
    uint32_t header[] = {(uint32_t)width,(uint32_t)height,0,1};
    return fwrite(header,sizeof header,1,stdout) == 1 &&
           fwrite(_readback.bytes,1,_readback.length,stdout) == _readback.length;
}
@end

#ifdef LINXNU_WINIT
int lx_metal_capture(uint32_t token, uint32_t width, uint32_t height) {
    @autoreleasepool {
        static LXProjector *projector;
        if (!projector) {
            id<MTLTexture> image = lx_metal_texture(token);
            if (!image) return 0;
            projector = [[LXProjector alloc] initWithQueue:[image.device newCommandQueue]];
        }
        return [projector verify:token width:width height:height];
    }
}
#endif

#include "pacing.c"

static void presentation(const unsigned long long *times, unsigned long long submitted, unsigned first,
                         struct lx_intervals *intervals) {
    if (first) {
        for (unsigned long long i = lx_begin(submitted); i < submitted; ++i) {
            unsigned long long t = times[i%HISTORY];
            if (t == ULLONG_MAX || !t)
                fprintf(stderr,"Metal drawable %llu %s\n",i+1,t ? "unreported" : "dropped");
            else fprintf(stderr,"Metal drawable %llu presented %llu us\n",i+1,t);
        }
    }
    unsigned count = intervals->count;
    unsigned long long *gaps = intervals->samples;
    if (!count) {
        fputs("SKIP Metal presentation timing, no consecutive increasing drawable timestamps\n",stderr);
        return;
    }
    qsort(gaps,count,sizeof *gaps,compare_time);
    fprintf(stderr,"Metal presentation intervals %u, p50 %llu us, p95 %llu us, longest %llu us\n",
            count,gaps[(count-1)/2],gaps[(95*count-1)/100],gaps[count-1]);
}

@implementation LXMetrics {
    dispatch_group_t _pending;
    struct lx_pacing _pacing;
    unsigned long long _submitted, _shown, _dropped, _idle, _timeouts, _times[HISTORY];
}
- (instancetype)init {
    self = [super init];
    if (self) _pending = dispatch_group_create();
    return self;
}
- (void)idle {
    @synchronized (self) { ++_idle; }
}
- (void)timeout {
    @synchronized (self) { ++_timeouts; }
}
- (void)watch:(id<MTLDrawable>)drawable {
    [self watch:drawable handoff:0 command:nil];
}
- (void)displayLink:(double)time {
    unsigned long long callback = lx_microseconds(CACurrentMediaTime());
    @synchronized (self) {
        unsigned index = _pacing.ticks++%HISTORY;
        _pacing.links[index] = lx_microseconds(time);
        _pacing.callbacks[index] = callback;
    }
}
- (void)watch:(id<MTLDrawable>)drawable handoff:(double)time command:(id<MTLCommandBuffer>)command {
    unsigned long long index;
    @synchronized (self) {
        index = _submitted++;
        _times[index%HISTORY] = ULLONG_MAX;
        _pacing.handoffs[index%HISTORY] = lx_microseconds(time);
        _pacing.encoded[index%HISTORY] = time ? lx_microseconds(CACurrentMediaTime()) : 0;
        _pacing.completed[index%HISTORY] = 0;
        _pacing.gpu[index%HISTORY] = 0;
    }
    if (time && command) {
        dispatch_group_enter(_pending);
        [command addCompletedHandler:^(id<MTLCommandBuffer> finished) {
            unsigned long long done = lx_microseconds(CACurrentMediaTime());
            if (finished.status == MTLCommandBufferStatusCompleted) {
                double start = finished.GPUStartTime, end = finished.GPUEndTime;
                @synchronized (self) {
                    if (self->_submitted-index <= HISTORY) {
                        self->_pacing.completed[index%HISTORY] = done;
                        if (start > 0 && end > start)
                            self->_pacing.gpu[index%HISTORY] = lx_microseconds(end-start);
                    }
                }
            }
            dispatch_group_leave(self->_pending);
        }];
    }
    dispatch_group_enter(_pending);
    [drawable addPresentedHandler:^(id<MTLDrawable> frame) {
        unsigned long long us = lx_microseconds(frame.presentedTime);
        @synchronized (self) {
            if (us) ++self->_shown;
            else ++self->_dropped;
            if (self->_submitted-index <= HISTORY) self->_times[index%HISTORY] = us;
        }
        dispatch_group_leave(self->_pending);
    }];
}
- (void)finish {
    [self finishCheckFrom:0 summaryHz:0];
}
- (void)finishCheckFrom:(unsigned)first summaryHz:(double)hz {
    dispatch_group_wait(_pending,dispatch_time(DISPATCH_TIME_NOW,NSEC_PER_SEC));
    @synchronized (self) {
        fprintf(stderr,"Metal submitted %llu, shown %llu, dropped %llu, unreported %llu, idle ticks %llu, no drawable %llu\n",
                _submitted,_shown,_dropped,_submitted-_shown-_dropped,_idle,_timeouts);
        struct lx_intervals gaps = lx_presentations(_times,_submitted,first);
        presentation(_times,_submitted,first,&gaps);
        if (_pacing.ticks) lx_pacing_print(stderr,&_pacing,_times,_submitted);
        if (hz) {
            struct lx_pacing_report report;
            lx_pacing_measure(&_pacing,_times,_submitted,&report);
            printf("AppKit initially requested %.6g Hz.\n",hz);
            printf("Metal submitted %llu frames, %llu shown, %llu dropped, %llu unreported.\n",
                   _submitted,_shown,_dropped,_submitted-_shown-_dropped);
            printf("Recent timing includes idle gaps and covers up to %d frames.\n",HISTORY);
            lx_summary_line(stdout,"Display link interval",&report.display);
            lx_summary_line(stdout,"Linux frame interval",&report.linux_frames);
            lx_summary_line(stdout,"Metal presentation interval",&gaps);
            lx_summary_line(stdout,"Linux frame to presentation",&report.latency);
            fflush(stdout);
        }
    }
}
@end
