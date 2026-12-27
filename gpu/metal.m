#import <Foundation/Foundation.h>
#import <IOSurface/IOSurface.h>
#import <Metal/Metal.h>
#include <EGL/egl.h>
#include <EGL/eglext.h>
#include <GLES2/gl2.h>
#include <GLES2/gl2ext.h>
#include <dlfcn.h>
#include <stdio.h>
#include <string.h>
#if defined(LINXNU_WESTON_CLIENT) || defined(LINXNU_CLIENT_EGL)
#define LX_METAL_EXPORT 1
#endif
#if defined(LX_METAL_EXPORT) || defined(LINXNU_WINIT)
#include <stdlib.h>
#include <sys/mman.h>
#include <time.h>
#include <unistd.h>
#endif
#ifdef LINXNU_WINIT
#include <dispatch/dispatch.h>
#include "../macos/events.h"
#endif
#include "bind.h"
#ifdef WAYLAND_EGL
#include "bridge.h"
#else
#include "draw.h"
#endif

static PFNEGLGETPLATFORMDISPLAYEXTPROC platform_display;
static PFNEGLQUERYSTRINGPROC query_string;
static PFNEGLQUERYDISPLAYATTRIBEXTPROC display_attribute;
static PFNEGLQUERYDEVICEATTRIBEXTPROC device_attribute;
static PFNEGLGETCONFIGATTRIBPROC config_attribute;
static PFNEGLCREATEPBUFFERFROMCLIENTBUFFERPROC create_buffer;
static PFNEGLGETERRORPROC egl_error;
static IOSurfaceRef output;
static int selected;
#ifdef WAYLAND_EGL
#ifdef LINXNU_CLIENT_EGL
enum { SOURCE_SLOTS = LX_CLIENT_WINDOWS, EXPORT_SLOTS = LX_CLIENT_WINDOWS * LX_SLOTS };
static unsigned active_window;
#else
enum { SOURCE_SLOTS = LX_SLOTS, EXPORT_SLOTS = LX_CLIENT_SLOTS };
static unsigned populated;
#endif
static IOSurfaceRef sources[SOURCE_SLOTS];
static id<MTLTexture> textures[SOURCE_SLOTS];
static id<MTLSharedEvent> events[SOURCE_SLOTS];
static id<MTLDevice> renderer_device;
static uint64_t signals[SOURCE_SLOTS];
static PFNEGLCREATESYNCPROC create_sync;
static PFNEGLDESTROYSYNCPROC destroy_sync;
static PFNGLFLUSHPROC flush_gl;
#endif

static int extension(const char *list, const char *key) {
    if (!list) return 0;
    size_t n = strlen(key);
    for (const char *p = list; (p = strstr(p,key)); p += n)
        if ((p == list || p[-1] == ' ') && (!p[n] || p[n] == ' ')) return 1;
    return 0;
}

static EGLDisplay metal_display(void *native) {
    if (native) return EGL_NO_DISPLAY;
    const EGLint settings[] = {EGL_PLATFORM_ANGLE_TYPE_ANGLE, EGL_PLATFORM_ANGLE_TYPE_METAL_ANGLE,
                               EGL_PLATFORM_ANGLE_DEVICE_TYPE_ANGLE, EGL_PLATFORM_ANGLE_DEVICE_TYPE_HARDWARE_ANGLE,
                               EGL_NONE};
    return platform_display(EGL_PLATFORM_ANGLE_ANGLE,NULL,settings);
}

static int metal_device(EGLDisplay display) {
    EGLAttrib device = 0, native = 0;
    if (!display_attribute(display,EGL_DEVICE_EXT,&device) || !device ||
        !device_attribute((EGLDeviceEXT)device,EGL_METAL_DEVICE_ANGLE,&native) || !native)
        return 0;
    id<MTLDevice> renderer = (__bridge id<MTLDevice>)(void *)native;
    for (id<MTLDevice> gpu in MTLCopyAllDevices()) {
        if (renderer.registryID != gpu.registryID) continue;
#ifdef WAYLAND_EGL
        if (renderer_device && renderer_device.registryID != renderer.registryID) return 0;
        renderer_device = renderer;
#endif
        return 1;
    }
    return 0;
}

#ifdef WAYLAND_EGL
#ifdef LINXNU_CLIENT_EGL
void lx_metal_select(unsigned index) {
    active_window = index;
    output = sources[index];
}
#endif

static int prepare_texture(unsigned slot, IOSurfaceRef source, EGLDisplay display, const EGLint *bounds) {
    MTLTextureDescriptor *desc = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatBGRA8Unorm
        width:bounds[1] height:bounds[3] mipmapped:NO];
    desc.storageMode = MTLStorageModeShared;
    desc.usage = MTLTextureUsageShaderRead;
    textures[slot] = [renderer_device newTextureWithDescriptor:desc iosurface:source plane:0];
    if (!textures[slot]) return 0;
    if (create_sync && destroy_sync && flush_gl &&
        extension(query_string(display,EGL_EXTENSIONS),"EGL_ANGLE_metal_shared_event_sync"))
        events[slot] = [renderer_device newSharedEvent];
    return 1;
}
#endif

static EGLSurface shared_buffer(EGLDisplay display, EGLConfig config, const EGLint *bounds) {
    EGLint target = 0;
#if defined(WAYLAND_EGL) && !defined(LINXNU_CLIENT_EGL)
    if (populated >= SOURCE_SLOTS) return EGL_NO_SURFACE;
#else
    if (output) return EGL_NO_SURFACE;
#endif
    if (!bounds || bounds[0] != EGL_WIDTH || bounds[1] <= 0 || bounds[1] > 8192 ||
        bounds[2] != EGL_HEIGHT || bounds[3] <= 0 || bounds[3] > 8192 || bounds[4] != EGL_NONE ||
        (size_t)bounds[1]*bounds[3]*4 > (128u<<20) ||
        !extension(query_string(display,EGL_EXTENSIONS),"EGL_ANGLE_iosurface_client_buffer") ||
        !config_attribute(display,config,EGL_BIND_TO_TEXTURE_TARGET_ANGLE,&target) ||
        !metal_device(display)) return EGL_NO_SURFACE;
    selected = 1;
    NSDictionary *spec = @{(id)kIOSurfaceWidth:@(bounds[1]), (id)kIOSurfaceHeight:@(bounds[3]),
        (id)kIOSurfaceBytesPerElement:@4, (id)kIOSurfacePixelFormat:@((uint32_t)'BGRA')};
    IOSurfaceRef source = IOSurfaceCreate((__bridge CFDictionaryRef)spec);
    if (!source) return EGL_NO_SURFACE;
    if (!output) output = source;
#ifdef LINXNU_CLIENT_EGL
    sources[active_window] = source;
    if (lx_client_transfer() && !prepare_texture(active_window,source,display,bounds)) return EGL_NO_SURFACE;
#elif defined(WAYLAND_EGL)
    unsigned slot = populated++;
    sources[slot] = source;
    if (!prepare_texture(slot,source,display,bounds)) return EGL_NO_SURFACE;
#endif
    const EGLint settings[] = {
        EGL_WIDTH, bounds[1], EGL_HEIGHT, bounds[3], EGL_IOSURFACE_PLANE_ANGLE, 0,
        EGL_TEXTURE_TARGET, target, EGL_TEXTURE_FORMAT, EGL_TEXTURE_RGBA,
        EGL_TEXTURE_INTERNAL_FORMAT_ANGLE, GL_BGRA_EXT, EGL_TEXTURE_TYPE_ANGLE, GL_UNSIGNED_BYTE,
        EGL_NONE
    };
    return create_buffer(display,EGL_IOSURFACE_ANGLE,(EGLClientBuffer)source,config,settings);
}

static int matches(const unsigned char *src, const unsigned char *expected, size_t stride,
                   size_t width, size_t height, int invert) {
    for (size_t y = 0; y < height; ++y) {
        const unsigned char *row = src+stride*(invert ? height-1-y : y);
        for (size_t x = 0; x < width; ++x, row += 4, expected += 4)
            if (row[2] != expected[0] || row[1] != expected[1] ||
                row[0] != expected[2] || row[3] != expected[3]) return 0;
    }
    return 1;
}

#ifdef WAYLAND_EGL
id<MTLTexture> lx_metal_texture(uint32_t token) {
    return token && token <= SOURCE_SLOTS ? textures[token-1] : nil;
}

int lx_metal_fence(void *display, uint32_t token) {
    if (!token || token > SOURCE_SLOTS) return -1;
    unsigned slot = token-1;
    if (!events[slot]) {
#ifdef LINXNU_WINIT
        if (!desktop_wayland_complete(0)) return -1;
#endif
        if (!lx_metal_required()) return 0;
        fputs("Metal transfers require ANGLE shared events\n",stderr);
        return -1;
    }
    uint64_t value = ++signals[slot];
    const EGLAttrib attrs[] = {
        EGL_SYNC_METAL_SHARED_EVENT_OBJECT_ANGLE, (EGLAttrib)(__bridge void *)events[slot],
        EGL_SYNC_METAL_SHARED_EVENT_SIGNAL_VALUE_LO_ANGLE, (EGLAttrib)(uint32_t)value,
        EGL_SYNC_METAL_SHARED_EVENT_SIGNAL_VALUE_HI_ANGLE, (EGLAttrib)(value>>32),
        EGL_NONE
    };
    EGLSync fence = create_sync(display,EGL_SYNC_METAL_SHARED_EVENT_ANGLE,attrs);
    if (!fence) return -1;
    flush_gl();
    EGLBoolean dropped = destroy_sync(display,fence);
#ifdef LINXNU_WINIT
    if (!desktop_wayland_reap()) return -1;
#endif
    return dropped ? 1 : -1;
}

int lx_metal_wait(id<MTLCommandBuffer> command, uint32_t token) {
    if (!command || !token || token > SOURCE_SLOTS) return 0;
    unsigned slot = token-1;
    if (events[slot]) {
        if (!signals[slot]) return 0;
        [command encodeWaitForEvent:events[slot] value:signals[slot]];
    }
    return 1;
}

#if defined(LX_METAL_EXPORT) || defined(LINXNU_WINIT)
static id<MTLCommandQueue> transfer_queue;
static int initialized, pipeline;
static unsigned submitted, completed, deferred, blocked, samples;
static uint64_t wait_ns;
static double gpu_seconds;

static int finish_transfer(id<MTLCommandBuffer> command) {
    if (!command || command.status == MTLCommandBufferStatusError) return 0;
    if (command.status != MTLCommandBufferStatusCompleted) {
        uint64_t start = clock_gettime_nsec_np(CLOCK_MONOTONIC_RAW);
        [command waitUntilCompleted];
        wait_ns += clock_gettime_nsec_np(CLOCK_MONOTONIC_RAW)-start;
        ++blocked;
    }
    if (command.status != MTLCommandBufferStatusCompleted) return 0;
    ++completed;
    double begin = command.GPUStartTime, end = command.GPUEndTime;
    if (begin > 0 && end > begin) {
        gpu_seconds += end-begin;
        ++samples;
    }
    return 1;
}

#ifdef LX_METAL_EXPORT
static id<MTLComputePipelineState> transfer_pipeline;
static id<MTLCommandBuffer> pending_export;
static id<MTLBuffer> transfer_buffers[EXPORT_SLOTS];
static void *transfer_pixels[EXPORT_SLOTS];
static int checked[EXPORT_SLOTS];
static unsigned registered, verified, transferred, copied;
#endif

static int start_transfer(void) {
    if (initialized) return transfer_queue && transfer_queue.device.registryID == renderer_device.registryID;
    initialized = 1;
    const char *mode = getenv("LINXNU_METAL_SHM");
    if (mode && !strcmp(mode,"cpu")) return 0;
    pipeline = lx_metal_required();
#ifndef LINXNU_CLIENT_EGL
    const char *schedule = getenv("LINXNU_METAL_PIPELINE");
    const char *tracking = getenv("LINXNU_METAL_UPLOAD");
    if (schedule && !strcmp(schedule,"1") && tracking && !strcmp(tracking,"verify")) pipeline = 1;
#endif
#ifdef LX_METAL_EXPORT
    NSString *code =
        @"#include <metal_stdlib>\n"
        "using namespace metal;\n"
        "kernel void export_bgra(texture2d<float,access::read> src [[texture(0)]],\n"
        "                        device uchar4 *dst [[buffer(0)]], uint2 p [[thread_position_in_grid]]) {\n"
        "    uint w = src.get_width(), h = src.get_height();\n"
        "    if (p.x >= w || p.y >= h) return;\n"
        "    float4 pixel = src.read(uint2(p.x,h-1-p.y));\n"
        "    dst[p.y*w+p.x] = uchar4(round(pixel.bgra*255.0f));\n"
        "}\n";
    NSError *error = nil;
    id<MTLLibrary> library = [renderer_device newLibraryWithSource:code options:nil error:&error];
    id<MTLFunction> kernel = [library newFunctionWithName:@"export_bgra"];
    if (kernel) transfer_pipeline = [renderer_device newComputePipelineStateWithFunction:kernel error:&error];
    if (!transfer_pipeline || transfer_pipeline.maxTotalThreadsPerThreadgroup < 64) {
        fprintf(stderr,"Metal shared buffer pipeline unavailable: %s\n",
                error ? error.localizedDescription.UTF8String : "unsupported threadgroup");
        transfer_pipeline = nil;
        return 0;
    }
#endif
    transfer_queue = [renderer_device newCommandQueue];
    if (!transfer_queue) fputs("Metal shared buffer queue unavailable\n",stderr);
    return transfer_queue != nil;
}

#ifdef LX_METAL_EXPORT
void lx_metal_register(void *pixels, int fd, size_t span) {
    @autoreleasepool {
        long page = sysconf(_SC_PAGESIZE);
        if (!pixels || fd < 0 || !span || page <= 0 || span%(size_t)page ||
            span > renderer_device.maxBufferLength) {
            fputs("Invalid Metal shared buffer dimensions\n",stderr);
            return;
        }
        if (!start_transfer()) return;
        unsigned i = 0;
        while (i < EXPORT_SLOTS && transfer_pixels[i]) ++i;
        if (i == EXPORT_SLOTS) return;
        void *alias = mmap(NULL,span,PROT_READ|PROT_WRITE,MAP_SHARED,fd,0);
        if (alias == MAP_FAILED) {
            perror("Metal shared buffer mapping");
            return;
        }
        id<MTLBuffer> buffer = [renderer_device newBufferWithBytesNoCopy:alias length:span
            options:MTLResourceStorageModeShared deallocator:^(void *address, NSUInteger length) {
                munmap(address,length);
            }];
        if (!buffer) {
            munmap(alias,span);
            fputs("Metal rejected shared file mapping\n",stderr);
            return;
        }
        if (buffer.contents != alias || buffer.length != span || buffer.storageMode != MTLStorageModeShared) {
            fputs("Metal mapping did not preserve shared storage\n",stderr);
            return;
        }
        transfer_buffers[i] = buffer;
        transfer_pixels[i] = pixels;
        checked[i] = 0;
        ++registered;
    }
}

void lx_metal_unregister(void *pixels) {
    for (unsigned i=0; i<EXPORT_SLOTS; ++i) {
        if (transfer_pixels[i] != pixels) continue;
        transfer_buffers[i] = nil;
        transfer_pixels[i] = NULL;
        break;
    }
}

static unsigned transfer_slot(void *pixels) {
    unsigned i = 0;
    while (i < EXPORT_SLOTS && transfer_pixels[i] != pixels) ++i;
    return i;
}

static uint32_t transfer_token(void) {
#ifdef LINXNU_CLIENT_EGL
    return active_window+1;
#else
    return 1;
#endif
}

int lx_metal_signal_pool(void *display, void *pixels) {
    if (transfer_slot(pixels) == EXPORT_SLOTS) {
        if (!lx_metal_required()) return 0;
        fputs("Metal export requires a registered shared buffer\n",stderr);
        return -1;
    }
    return lx_metal_fence(display,transfer_token());
}

int lx_metal_export_complete(void) {
    if (!pending_export) return 1;
    int ok = finish_transfer(pending_export);
    pending_export = nil;
    if (ok) ++transferred;
    return ok;
}

static int export_frame(unsigned i, size_t width, size_t height) {
    @autoreleasepool {
        if (pending_export) return 0;
        id<MTLTexture> source = lx_metal_texture(transfer_token());
        id<MTLBuffer> dest = transfer_buffers[i];
        if (!source || source.width != width || source.height != height ||
            source.device.registryID != transfer_queue.device.registryID ||
            !dest || dest.length < width*height*4) return 0;
        id<MTLCommandBuffer> command = [transfer_queue commandBuffer];
        if (!lx_metal_wait(command,transfer_token())) return 0;
        id<MTLComputeCommandEncoder> encoder = [command computeCommandEncoder];
        if (!encoder) return 0;
        [encoder setComputePipelineState:transfer_pipeline];
        [encoder setTexture:source atIndex:0];
        [encoder setBuffer:dest offset:0 atIndex:0];
        [encoder dispatchThreadgroups:MTLSizeMake((width+7)/8,(height+7)/8,1)
                 threadsPerThreadgroup:MTLSizeMake(8,8,1)];
        [encoder endEncoding];
        [command commit];
        pending_export = command;
        ++submitted;
        return 1;
    }
}
#else
static id<MTLSharedEvent> import_event;
static uint64_t import_signal;
static unsigned long long blit_bytes;
static PFNEGLWAITSYNCPROC wait_sync;

static int import_ready(void *task) {
    id<MTLCommandBuffer> command = (__bridge id<MTLCommandBuffer>)task;
    MTLCommandBufferStatus status = command.status;
    return status == MTLCommandBufferStatusCompleted || status == MTLCommandBufferStatusError;
}

static int finish_import(void *task) {
    id<MTLCommandBuffer> command = (__bridge_transfer id<MTLCommandBuffer>)task;
    return finish_transfer(command);
}

static int finish_immediate(id<MTLCommandBuffer> command) {
    int ready = desktop_wayland_complete(0);
    return finish_transfer(command) && ready;
}

static EGLSync import_fence(EGLDisplay display, id<MTLCommandBuffer> command) {
    if (!pipeline || !create_sync || !destroy_sync || !wait_sync ||
        !extension(query_string(display,EGL_EXTENSIONS),"EGL_ANGLE_metal_shared_event_sync"))
        return EGL_NO_SYNC;
    if (!import_event) import_event = [renderer_device newSharedEvent];
    id<MTLSharedEvent> event = import_event;
    if (!event || import_signal == UINT64_MAX) return EGL_NO_SYNC;
    uint64_t value = ++import_signal;
    const EGLAttrib attrs[] = {
        EGL_SYNC_METAL_SHARED_EVENT_OBJECT_ANGLE, (EGLAttrib)(__bridge void *)event,
        EGL_SYNC_METAL_SHARED_EVENT_SIGNAL_VALUE_LO_ANGLE, (EGLAttrib)(uint32_t)value,
        EGL_SYNC_METAL_SHARED_EVENT_SIGNAL_VALUE_HI_ANGLE, (EGLAttrib)(value>>32),
        EGL_SYNC_CONDITION, EGL_SYNC_METAL_SHARED_EVENT_SIGNALED_ANGLE,
        EGL_NONE
    };
    EGLSync fence = create_sync(display,EGL_SYNC_METAL_SHARED_EVENT_ANGLE,attrs);
    if (!fence) {
        egl_error();
        return EGL_NO_SYNC;
    }
    [command encodeSignalEvent:event value:value];
    [command addCompletedHandler:^(id<MTLCommandBuffer> done) {
        if (done.status != MTLCommandBufferStatusCompleted && event.signaledValue < value)
            event.signaledValue = value;
        dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED,0), ^{
            @autoreleasepool {
                desktop_wayland_progress();
            }
        });
    }];
    return fence;
}

static int schedule_import(EGLDisplay display, unsigned long peer, id<MTLCommandBuffer> command, int verify) {
    EGLSync fence = verify ? EGL_NO_SYNC : import_fence(display,command);
    if (!fence && lx_metal_required()) {
        fputs("Niri requires a Metal import fence\n",stderr);
        return 0;
    }
    [command commit];
    ++submitted;
    if (!fence) return finish_immediate(command);
    EGLBoolean accepted = wait_sync(display,fence,0);
    EGLBoolean dropped = destroy_sync(display,fence);
    if (!accepted || !dropped) {
        egl_error();
        return finish_immediate(command) && !lx_metal_required();
    }
    void *task = (__bridge_retained void *)command;
    if (!desktop_wayland_defer_replies(peer,task,import_ready,finish_import))
        return finish_immediate((__bridge_transfer id<MTLCommandBuffer>)task) && !lx_metal_required();
    ++deferred;
    return 1;
}

static id<MTLTexture> snapshot_target(size_t width, size_t height) {
    MTLTextureDescriptor *desc = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatBGRA8Unorm
        width:width height:height mipmapped:NO];
    desc.storageMode = MTLStorageModeShared;
    desc.usage = MTLTextureUsageShaderRead | MTLTextureUsageShaderWrite | MTLTextureUsageRenderTarget |
                 MTLTextureUsagePixelFormatView;
    return [renderer_device newTextureWithDescriptor:desc];
}

static id<MTLCommandBuffer> snapshot_blit(id<MTLBuffer> source, id<MTLTexture> texture) {
    size_t width = texture.width, height = texture.height;
    if (!width || width > 8192 || !height || height > 8192 || source.length < width*height*4) return nil;
    id<MTLCommandBuffer> command = [transfer_queue commandBuffer];
    id<MTLBlitCommandEncoder> encoder = [command blitCommandEncoder];
    if (!encoder) return nil;
    [encoder copyFromBuffer:source sourceOffset:0 sourceBytesPerRow:width*4 sourceBytesPerImage:0
                 sourceSize:MTLSizeMake(width,height,1) toTexture:texture destinationSlice:0
           destinationLevel:0 destinationOrigin:MTLOriginMake(0,0,0)];
    [encoder endEncoding];
    return command;
}

static int probe_snapshot(void) {
    enum { width = 67, height = 5 };
    unsigned char input[width*height*4], copy[sizeof input] = {0};
    for (size_t i=0; i<sizeof input; ++i) input[i] = (unsigned char)(i*37);
    id<MTLBuffer> buffer = [renderer_device newBufferWithBytes:input length:sizeof input
                                                     options:MTLResourceStorageModeShared];
    id<MTLTexture> texture = snapshot_target(width,height);
    id<MTLCommandBuffer> command = snapshot_blit(buffer,texture);
    if (!command) return 0;
    [command commit];
    [command waitUntilCompleted];
    if (command.status != MTLCommandBufferStatusCompleted) return 0;
    [texture getBytes:copy bytesPerRow:width*4 fromRegion:MTLRegionMake2D(0,0,width,height) mipmapLevel:0];
    return !memcmp(input,copy,sizeof input);
}

static id<MTLTexture> snapshot_texture(EGLDisplay display, unsigned long peer, id<MTLBuffer> source,
                                       size_t width, size_t height, int verify) {
    id<MTLTexture> texture = snapshot_target(width,height);
    id<MTLCommandBuffer> command = snapshot_blit(source,texture);
    if (!command || !schedule_import(display,peer,command,verify)) return nil;
    blit_bytes += width*height*4;
    if (verify) {
        size_t bytes = width*height*4;
        void *copy = malloc(bytes);
        if (!copy) return nil;
        [texture getBytes:copy bytesPerRow:width*4 fromRegion:MTLRegionMake2D(0,0,width,height) mipmapLevel:0];
        int equal = !memcmp(copy,source.contents,bytes);
        free(copy);
        if (!equal) return nil;
    }
    return texture;
}

void *lx_metal_snapshot(void *display, unsigned long peer, void *alias, size_t span,
                        size_t width, size_t height, int verify) {
    @autoreleasepool {
        long page = sysconf(_SC_PAGESIZE);
        PFNEGLCREATEIMAGEKHRPROC create = lx_egl_resolve("eglCreateImageKHR");
        if (!peer || !create || !renderer_device ||
            page <= 0 || span%(size_t)page ||
            span > renderer_device.maxBufferLength || width > 8192 || height > 8192 ||
            !width || !height || width*height*4 > span ||
            !extension(query_string(display,EGL_EXTENSIONS),"EGL_ANGLE_metal_texture_client_buffer") ||
            !start_transfer()) {
            munmap(alias,span);
            return NULL;
        }
        id<MTLBuffer> buffer = [renderer_device newBufferWithBytesNoCopy:alias length:span
            options:MTLResourceStorageModeShared deallocator:^(void *address, NSUInteger length) {
                munmap(address,length);
            }];
        if (!buffer) {
            munmap(alias,span);
            return NULL;
        }
        if (buffer.contents != alias || buffer.length != span || buffer.storageMode != MTLStorageModeShared)
            return NULL;
        id<MTLTexture> texture = snapshot_texture(display,peer,buffer,width,height,verify);
        if (!texture) return NULL;
        const EGLint attrs[] = {EGL_IMAGE_PRESERVED_KHR,EGL_TRUE,EGL_NONE};
        EGLImageKHR image = create(display,EGL_NO_CONTEXT,EGL_METAL_TEXTURE_ANGLE,(__bridge void *)texture,attrs);
        if (!image) desktop_wayland_complete(peer);
        return image;
    }
}
#endif
#endif

int lx_metal_transfer(void *pixels, const unsigned char *rgba, size_t width, size_t height) {
    if (!selected || !output || !width || !height || IOSurfaceGetWidth(output) != width ||
        IOSurfaceGetHeight(output) != height || IOSurfaceGetPixelFormat(output) != 'BGRA') return 0;
    size_t stride = IOSurfaceGetBytesPerRow(output);
    if (stride < width*4 || stride > IOSurfaceGetAllocSize(output)/height) return 0;
#ifdef LX_METAL_EXPORT
    unsigned slot = transfer_slot(pixels);
    if (lx_metal_required() && (slot == EXPORT_SLOTS || rgba || !pipeline)) return 0;
    if (slot < EXPORT_SLOTS) {
        if (!export_frame(slot,width,height)) return 0;
        if (pipeline && (checked[slot] || lx_metal_required()) && !rgba) {
            ++deferred;
            return 1;
        }
        if (!lx_metal_export_complete()) return 0;
        if (checked[slot] && !rgba) return 1;
    } else ++copied;
#endif
    if (IOSurfaceLock(output,kIOSurfaceLockReadOnly,NULL) != kIOReturnSuccess) return 0;
    const unsigned char *base = IOSurfaceGetBaseAddress(output);
    int ok = base && (!rgba || matches(base,rgba,stride,width,height,0));
    for (size_t y = 0; ok && y < height; ++y) {
        unsigned char *dest = (unsigned char *)pixels+4*width*y;
        const unsigned char *src = base+stride*(height-1-y);
#ifdef LX_METAL_EXPORT
        if (slot < EXPORT_SLOTS) {
            ok = !memcmp(dest,src,4*width);
            continue;
        }
#endif
        memcpy(dest,src,4*width);
    }
    if (IOSurfaceUnlock(output,kIOSurfaceLockReadOnly,NULL) != kIOReturnSuccess || !ok) return 0;
#ifdef LX_METAL_EXPORT
    if (slot < EXPORT_SLOTS && !checked[slot]) {
        checked[slot] = 1;
        ++verified;
    }
#endif
    return 1;
}
#else
static int readback(const unsigned char *pixels) {
    if (!output || IOSurfaceGetWidth(output) != WIDTH || IOSurfaceGetHeight(output) != HEIGHT ||
        IOSurfaceGetPixelFormat(output) != 'BGRA') return 0;
    size_t stride = IOSurfaceGetBytesPerRow(output);
    if (stride < WIDTH*4 || stride > IOSurfaceGetAllocSize(output)/HEIGHT ||
        IOSurfaceLock(output,kIOSurfaceLockReadOnly,NULL) != kIOReturnSuccess) return 0;
    const unsigned char *base = IOSurfaceGetBaseAddress(output);
    int normal = base && matches(base,pixels,stride,WIDTH,HEIGHT,0);
    int flipped = base && matches(base,pixels,stride,WIDTH,HEIGHT,1);
    if (IOSurfaceUnlock(output,kIOSurfaceLockReadOnly,NULL) != kIOReturnSuccess || normal == flipped)
        return 0;
    fprintf(stderr,"PASS IOSurface and glReadPixels match with %s row order\n",normal ? "same" : "reversed");
    return 1;
}

#endif

static int load(void) {
    struct lx_library lib = {dlopen("@executable_path/angle/libEGL.dylib",RTLD_NOW|RTLD_LOCAL),
                             dlopen("@executable_path/angle/libGLESv2.dylib",RTLD_NOW|RTLD_LOCAL)};
#ifdef WAYLAND_EGL
#if defined(LINXNU_WINIT) || defined(LINXNU_CLIENT_EGL)
    if (!lx_egl_open(lib,metal_display,shared_buffer)) return 0;
#else
    if (!lx_egl_init(lib,metal_display,shared_buffer)) return 0;
#endif
#ifdef LINXNU_WINIT
    wait_sync = dlsym(lib.egl,"eglWaitSync");
#endif
    create_sync = dlsym(lib.egl,"eglCreateSync");
    destroy_sync = dlsym(lib.egl,"eglDestroySync");
    flush_gl = dlsym(lib.gles,"glFlush");
#else
    if (!lx_bind(lib,metal_display,shared_buffer)) return 0;
#endif
    platform_display = dlsym(lib.egl,"eglGetPlatformDisplayEXT");
    query_string = dlsym(lib.egl,"eglQueryString");
    config_attribute = dlsym(lib.egl,"eglGetConfigAttrib");
    create_buffer = dlsym(lib.egl,"eglCreatePbufferFromClientBuffer");
    display_attribute = dlsym(lib.egl,"eglQueryDisplayAttribEXT");
    device_attribute = dlsym(lib.egl,"eglQueryDeviceAttribEXT");
    egl_error = dlsym(lib.egl,"eglGetError");
    return platform_display && query_string && config_attribute && create_buffer &&
           display_attribute && device_attribute && egl_error &&
           extension(query_string(EGL_NO_DISPLAY,EGL_EXTENSIONS),"EGL_ANGLE_platform_angle");
}

static int prepare(void) {
    if (!load()) {
        const char *error = dlerror();
        fprintf(stderr,"Cannot load ANGLE imports (%s)\n",error ? error : "extension unavailable");
        return 1;
    }
    fprintf(stderr,"PASS loaded ANGLE and bound Linux EGL/GLES imports\n");
    if (!MTLCreateSystemDefaultDevice() && !MTLCopyAllDevices().count) {
        fprintf(stderr,"SKIP Metal rendering, no Metal device available\n");
        return 77;
    }
    return 0;
}

#ifdef WAYLAND_EGL
int lx_metal_start(void) {
    return prepare();
}

#if defined(LINXNU_CLIENT_EGL) || defined(LINXNU_WINIT)
int lx_metal_probe(void) {
    @autoreleasepool {
        if (prepare() || !lx_metal_required()) return 0;
        PFNEGLINITIALIZEPROC initialize = lx_egl_resolve("eglInitialize");
        PFNEGLTERMINATEPROC terminate = lx_egl_resolve("eglTerminate");
        EGLDisplay display = metal_display(NULL);
        if (!initialize || !terminate || !display || !initialize(display,NULL,NULL)) return 0;
        const char *extensions = query_string(display,EGL_EXTENSIONS);
        int ok = metal_device(display) && create_sync && destroy_sync && flush_gl &&
                 extension(extensions,"EGL_ANGLE_iosurface_client_buffer") &&
                 extension(extensions,"EGL_ANGLE_metal_shared_event_sync") &&
                 [renderer_device newSharedEvent] != nil && start_transfer() && pipeline;
#ifdef LINXNU_WINIT
        ok = ok && probe_snapshot() && wait_sync && extension(extensions,"EGL_ANGLE_metal_texture_client_buffer") &&
             lx_egl_resolve("eglCreateImageKHR") && lx_egl_resolve("eglDestroyImageKHR") &&
             lx_egl_resolve("glEGLImageTargetTexture2DOES");
#endif
        return terminate(display) && ok;
    }
}
#endif

static void retire_texture(unsigned slot) {
    textures[slot] = nil;
    events[slot] = nil;
    signals[slot] = 0;
    if (sources[slot]) CFRelease(sources[slot]);
    sources[slot] = NULL;
}

void lx_metal_retire(void) {
#ifdef LINXNU_WINIT
    desktop_wayland_complete(0);
    import_event = nil;
    import_signal = 0;
#endif
#ifdef LINXNU_CLIENT_EGL
    retire_texture(active_window);
#else
    for (unsigned i=0; i<populated; ++i) retire_texture(i);
    renderer_device = nil;
    populated = 0;
#endif
    output = NULL;
}

int lx_metal_finish(void) {
#ifdef LINXNU_CLIENT_EGL
    int ok = selected && lx_egl_ok();
    for (unsigned i=0; i<SOURCE_SLOTS; ++i) {
        if (!sources[i]) continue;
        ok = 0;
        retire_texture(i);
    }
    renderer_device = nil;
#else
    int ok = selected && output && lx_egl_ok();
#ifdef LINXNU_WINIT
    if (!desktop_wayland_complete(0)) ok = 0;
#endif
#endif
#ifdef LX_METAL_EXPORT
    if (!lx_metal_export_complete()) ok = 0;
#ifdef LINXNU_CLIENT_EGL
    if (lx_client_transfer()) {
        const char *mode = getenv("LINXNU_METAL_SHM");
        int cpu = mode && !strcmp(mode,"cpu");
        if (cpu ? transferred || registered : copied || !registered) ok = 0;
        fprintf(stderr,LX_EGL_SOURCE " Metal shared memory %u GPU transfers, %u CPU copies, %u/%u pools verified\n",
                transferred,copied,verified,registered);
    }
#else
    fprintf(stderr,"Weston Metal shared memory %u GPU transfers, %u CPU copies, %u/%u pools verified\n",
            transferred,copied,verified,registered);
#endif
    for (unsigned i=0; i<EXPORT_SLOTS; ++i) {
        if (transfer_pixels[i]) ok = 0;
        transfer_buffers[i] = nil;
    }
    if (verified != (lx_metal_required() ? 0 : registered) || (!transferred && !copied)) ok = 0;
#endif
#if defined(LX_METAL_EXPORT) || defined(LINXNU_WINIT)
    if (lx_metal_required() && (!submitted || deferred != submitted)) ok = 0;
    if (submitted) {
#ifdef LINXNU_CLIENT_EGL
        const char *stage = LX_EGL_SOURCE " export";
#elif defined(LX_METAL_EXPORT)
        const char *stage = "export";
#else
        const char *stage = "import";
        fprintf(stderr,"Metal BGRA blits %u snapshots, %llu bytes\n",submitted,blit_bytes);
#endif
        fprintf(stderr,"Metal %s %u submitted, %u deferred, %u completed, %u CPU waits, %.1f us total wait, "
                       "%u GPU samples, %.1f us total GPU\n",stage,submitted,deferred,completed,blocked,
                (double)wait_ns/1000,samples,gpu_seconds*1e6);
        if (submitted != completed) ok = 0;
    }
#ifdef LX_METAL_EXPORT
    transfer_pipeline = nil;
#endif
    transfer_queue = nil;
#endif
    if (!ok) fprintf(stderr,"Metal Wayland render failed (EGL %#x)\n",egl_error());
    lx_metal_retire();
    return ok;
}
#else
int main(void) {
    @autoreleasepool {
        int ready = prepare();
        if (ready) return ready;
        unsigned char pixels[BYTES*COUNT];
        char renderer[RENDERER] = {0};
        int status = linux_draw(pixels,renderer);
        int ok = !status && selected && strstr(renderer,"ANGLE Metal Renderer") &&
                 readback(pixels+BYTES*(COUNT-1));
        if (output) CFRelease(output);
        if (!ok) {
            fprintf(stderr,"Metal render failed (%d, EGL %#x, renderer %s)\n",status,egl_error(),renderer);
            return 1;
        }
        fprintf(stderr,"PASS Linux ARM64 GLES via a verified ANGLE Metal device\n");
        return fwrite(pixels,BYTES,COUNT,stdout) != COUNT;
    }
}
#endif
