#import <Foundation/Foundation.h>
#import "bridge.h"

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

@implementation LXMetrics {
    dispatch_group_t _pending;
    unsigned _submitted, _shown, _dropped, _idle, _timeouts;
    double _first, _last, _longest;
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
    @synchronized (self) { ++_submitted; }
    dispatch_group_enter(_pending);
    [drawable addPresentedHandler:^(id<MTLDrawable> frame) {
        double t = frame.presentedTime;
        @synchronized (self) {
            if (t > 0) {
                ++self->_shown;
                if (!self->_first) self->_first = t;
                if (self->_last && t > self->_last)
                    self->_longest = MAX(self->_longest,t-self->_last);
                self->_last = MAX(self->_last,t);
            } else ++self->_dropped;
        }
        dispatch_group_leave(self->_pending);
    }];
}
- (void)finish {
    dispatch_group_wait(_pending,dispatch_time(DISPATCH_TIME_NOW,NSEC_PER_SEC));
    @synchronized (self) {
        fprintf(stderr,"Metal submitted %u, shown %u, dropped %u, unreported %u, idle ticks %u, no drawable %u\n",
                _submitted,_shown,_dropped,_submitted-_shown-_dropped,_idle,_timeouts);
        if (_shown > 1 && _last > _first)
            fprintf(stderr,"Drawable timestamps %.2f frames/s, longest interval %.2f ms\n",
                    (_shown-1)/(_last-_first),_longest*1000);
    }
}
@end
