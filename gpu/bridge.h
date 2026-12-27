#pragma once
#import <Metal/Metal.h>
#include "../wayland/egl.h"

id<MTLTexture> lx_metal_texture(uint32_t);
int lx_metal_wait(id<MTLCommandBuffer>,uint32_t);

@interface LXProjector : NSObject
- (instancetype)initWithQueue:(id<MTLCommandQueue>)queue;
- (id<MTLCommandBuffer>)draw:(uint32_t)token to:(id<MTLTexture>)destination;
- (BOOL)verify:(uint32_t)token width:(size_t)width height:(size_t)height;
@end

@interface LXMetrics : NSObject
- (void)watch:(id<MTLDrawable>)drawable;
- (void)watch:(id<MTLDrawable>)drawable handoff:(double)time command:(id<MTLCommandBuffer>)command;
- (void)displayLink:(double)time;
- (void)idle;
- (void)timeout;
- (void)finishCheckFrom:(unsigned)first summaryHz:(double)hz;
- (void)finish;
@end
