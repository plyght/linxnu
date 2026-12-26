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
#if defined(LINXNU_WESTON_CLIENT) || defined(LINXNU_WINIT)
#include <stdlib.h>
#include <sys/mman.h>
#include <unistd.h>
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
#ifdef LINXNU_QT_EGL
static unsigned active_window;
static IOSurfaceRef window_outputs[LX_QT_WINDOWS];

void lx_metal_select(unsigned index) {
    active_window = index;
    output = window_outputs[index];
}
#endif
#ifdef WAYLAND_EGL
static unsigned populated;
static IOSurfaceRef sources[LX_SLOTS];
static id<MTLTexture> textures[LX_SLOTS];
static id<MTLSharedEvent> events[LX_SLOTS];
static id<MTLDevice> renderer_device;
static uint64_t signals[LX_SLOTS];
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

static EGLSurface shared_buffer(EGLDisplay display, EGLConfig config, const EGLint *bounds) {
    EGLint target = 0;
#if defined(WAYLAND_EGL) && !defined(LINXNU_QT_EGL)
    if (populated >= LX_SLOTS) return EGL_NO_SURFACE;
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
#ifdef LINXNU_QT_EGL
    window_outputs[active_window] = source;
#elif defined(WAYLAND_EGL)
    unsigned slot = populated++;
    sources[slot] = source;
    MTLTextureDescriptor *desc = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatBGRA8Unorm
        width:bounds[1] height:bounds[3] mipmapped:NO];
    desc.storageMode = MTLStorageModeShared;
    desc.usage = MTLTextureUsageShaderRead;
    textures[slot] = [renderer_device newTextureWithDescriptor:desc iosurface:source plane:0];
    if (!textures[slot]) return EGL_NO_SURFACE;
    if (create_sync && destroy_sync && flush_gl &&
        extension(query_string(display,EGL_EXTENSIONS),"EGL_ANGLE_metal_shared_event_sync"))
        events[slot] = [renderer_device newSharedEvent];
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
    return token && token <= LX_SLOTS ? textures[token-1] : nil;
}

int lx_metal_fence(void *display, uint32_t token) {
    if (!token || token > LX_SLOTS) return -1;
    unsigned slot = token-1;
    if (!events[slot]) return 0;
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
    return destroy_sync(display,fence) ? 1 : -1;
}

int lx_metal_wait(id<MTLCommandBuffer> command, uint32_t token) {
    if (!command || !token || token > LX_SLOTS) return 0;
    unsigned slot = token-1;
    if (events[slot]) {
        if (!signals[slot]) return 0;
        [command encodeWaitForEvent:events[slot] value:signals[slot]];
    }
    return 1;
}

#if defined(LINXNU_WESTON_CLIENT) || defined(LINXNU_WINIT)
static id<MTLComputePipelineState> transfer_pipeline;
static id<MTLCommandQueue> transfer_queue;
static int initialized;
#ifdef LINXNU_WESTON_CLIENT
static id<MTLBuffer> transfer_buffers[LX_SLOTS];
static void *transfer_pixels[LX_SLOTS];
static int checked[LX_SLOTS];
static unsigned registered, verified, transferred, copied;
#endif

static int start_transfer(void) {
    if (initialized) return transfer_queue && transfer_queue.device.registryID == renderer_device.registryID;
    initialized = 1;
    const char *mode = getenv("LINXNU_METAL_SHM");
    if (mode && !strcmp(mode,"cpu")) return 0;
    NSString *code =
        @"#include <metal_stdlib>\n"
        "using namespace metal;\n"
#ifdef LINXNU_WESTON_CLIENT
        "kernel void export_bgra(texture2d<float,access::read> src [[texture(0)]],\n"
        "                        device uchar4 *dst [[buffer(0)]], uint2 p [[thread_position_in_grid]]) {\n"
        "    uint w = src.get_width(), h = src.get_height();\n"
        "    if (p.x >= w || p.y >= h) return;\n"
        "    float4 pixel = src.read(uint2(p.x,h-1-p.y));\n"
        "    dst[p.y*w+p.x] = uchar4(round(pixel.bgra*255.0f));\n"
#else
        "kernel void import_bgra(texture2d<float,access::write> dst [[texture(0)]],\n"
        "                        device const uchar4 *src [[buffer(0)]], uint2 p [[thread_position_in_grid]]) {\n"
        "    uint w = dst.get_width(), h = dst.get_height();\n"
        "    if (p.x >= w || p.y >= h) return;\n"
        "    dst.write(float4(src[p.y*w+p.x].bgra)/255.0f,p);\n"
#endif
        "}\n";
    NSError *error = nil;
    id<MTLLibrary> library = [renderer_device newLibraryWithSource:code options:nil error:&error];
#ifdef LINXNU_WESTON_CLIENT
    id<MTLFunction> kernel = [library newFunctionWithName:@"export_bgra"];
#else
    id<MTLFunction> kernel = [library newFunctionWithName:@"import_bgra"];
#endif
    if (kernel) transfer_pipeline = [renderer_device newComputePipelineStateWithFunction:kernel error:&error];
    if (!transfer_pipeline || transfer_pipeline.maxTotalThreadsPerThreadgroup < 64) {
        fprintf(stderr,"Metal shared buffer pipeline unavailable: %s\n",
                error ? error.localizedDescription.UTF8String : "unsupported threadgroup");
        transfer_pipeline = nil;
        return 0;
    }
    transfer_queue = [renderer_device newCommandQueue];
    if (!transfer_queue) fputs("Metal shared buffer queue unavailable\n",stderr);
    return transfer_queue != nil;
}

#ifdef LINXNU_WESTON_CLIENT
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
        while (i < LX_SLOTS && transfer_pixels[i]) ++i;
        if (i == LX_SLOTS) return;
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
    for (unsigned i=0; i<LX_SLOTS; ++i) {
        if (transfer_pixels[i] != pixels) continue;
        transfer_buffers[i] = nil;
        transfer_pixels[i] = NULL;
        break;
    }
}

static unsigned transfer_slot(void *pixels) {
    unsigned i = 0;
    while (i < LX_SLOTS && transfer_pixels[i] != pixels) ++i;
    return i;
}

int lx_metal_signal_pool(void *display, void *pixels) {
    if (transfer_slot(pixels) == LX_SLOTS) return 0;
    return lx_metal_fence(display,1);
}

static int export_frame(unsigned i, size_t width, size_t height) {
    @autoreleasepool {
        id<MTLTexture> source = textures[0];
        id<MTLBuffer> dest = transfer_buffers[i];
        if (!source || source.width != width || source.height != height ||
            source.device.registryID != transfer_queue.device.registryID ||
            !dest || dest.length < width*height*4) return 0;
        id<MTLCommandBuffer> command = [transfer_queue commandBuffer];
        if (!lx_metal_wait(command,1)) return 0;
        id<MTLComputeCommandEncoder> encoder = [command computeCommandEncoder];
        if (!encoder) return 0;
        [encoder setComputePipelineState:transfer_pipeline];
        [encoder setTexture:source atIndex:0];
        [encoder setBuffer:dest offset:0 atIndex:0];
        [encoder dispatchThreadgroups:MTLSizeMake((width+7)/8,(height+7)/8,1)
                 threadsPerThreadgroup:MTLSizeMake(8,8,1)];
        [encoder endEncoding];
        [command commit];
        [command waitUntilCompleted];
        return command.status == MTLCommandBufferStatusCompleted;
    }
}
#else
static id<MTLTexture> snapshot_texture(id<MTLBuffer> source, size_t width, size_t height, int verify) {
    MTLTextureDescriptor *desc = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatBGRA8Unorm
        width:width height:height mipmapped:NO];
    desc.storageMode = MTLStorageModeShared;
    desc.usage = MTLTextureUsageShaderRead | MTLTextureUsageShaderWrite | MTLTextureUsageRenderTarget |
                 MTLTextureUsagePixelFormatView;
    id<MTLTexture> texture = [renderer_device newTextureWithDescriptor:desc];
    if (!texture) return nil;
    id<MTLCommandBuffer> command = [transfer_queue commandBuffer];
    id<MTLComputeCommandEncoder> encoder = [command computeCommandEncoder];
    if (!encoder) return nil;
    [encoder setComputePipelineState:transfer_pipeline];
    [encoder setTexture:texture atIndex:0];
    [encoder setBuffer:source offset:0 atIndex:0];
    [encoder dispatchThreadgroups:MTLSizeMake((width+7)/8,(height+7)/8,1)
             threadsPerThreadgroup:MTLSizeMake(8,8,1)];
    [encoder endEncoding];
    [command commit];
    [command waitUntilCompleted];
    if (command.status != MTLCommandBufferStatusCompleted) return nil;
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

void *lx_metal_snapshot(void *display, void *alias, size_t span, size_t width, size_t height, int verify) {
    @autoreleasepool {
        long page = sysconf(_SC_PAGESIZE);
        PFNEGLCREATEIMAGEKHRPROC create = lx_egl_resolve("eglCreateImageKHR");
        if (!create || !renderer_device || page <= 0 || span%(size_t)page ||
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
        id<MTLTexture> texture = snapshot_texture(buffer,width,height,verify);
        if (!texture) return NULL;
        const EGLint attrs[] = {EGL_IMAGE_PRESERVED_KHR,EGL_TRUE,EGL_NONE};
        return create(display,EGL_NO_CONTEXT,EGL_METAL_TEXTURE_ANGLE,(__bridge void *)texture,attrs);
    }
}
#endif
#endif

int lx_metal_transfer(void *pixels, const unsigned char *rgba, size_t width, size_t height) {
    if (!selected || !output || !width || !height || IOSurfaceGetWidth(output) != width ||
        IOSurfaceGetHeight(output) != height || IOSurfaceGetPixelFormat(output) != 'BGRA') return 0;
    size_t stride = IOSurfaceGetBytesPerRow(output);
    if (stride < width*4 || stride > IOSurfaceGetAllocSize(output)/height) return 0;
#ifdef LINXNU_WESTON_CLIENT
    unsigned slot = transfer_slot(pixels);
    if (slot < LX_SLOTS) {
        if (!export_frame(slot,width,height)) return 0;
        ++transferred;
        if (checked[slot] && !rgba) return 1;
    } else ++copied;
#endif
    if (IOSurfaceLock(output,kIOSurfaceLockReadOnly,NULL) != kIOReturnSuccess) return 0;
    const unsigned char *base = IOSurfaceGetBaseAddress(output);
    int ok = base && (!rgba || matches(base,rgba,stride,width,height,0));
    for (size_t y = 0; ok && y < height; ++y) {
        unsigned char *dest = (unsigned char *)pixels+4*width*y;
        const unsigned char *src = base+stride*(height-1-y);
#ifdef LINXNU_WESTON_CLIENT
        if (slot < LX_SLOTS) {
            ok = !memcmp(dest,src,4*width);
            continue;
        }
#endif
        memcpy(dest,src,4*width);
    }
    if (IOSurfaceUnlock(output,kIOSurfaceLockReadOnly,NULL) != kIOReturnSuccess || !ok) return 0;
#ifdef LINXNU_WESTON_CLIENT
    if (slot < LX_SLOTS && !checked[slot]) {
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
#if defined(LINXNU_WINIT) || defined(LINXNU_QT_EGL)
    if (!lx_egl_open(lib,metal_display,shared_buffer)) return 0;
#else
    if (!lx_egl_init(lib,metal_display,shared_buffer)) return 0;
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

void lx_metal_retire(void) {
#ifdef LINXNU_QT_EGL
    if (output) CFRelease(output);
    window_outputs[active_window] = NULL;
#endif
    for (unsigned i=0; i<populated; ++i) {
        textures[i] = nil;
        events[i] = nil;
        signals[i] = 0;
        CFRelease(sources[i]);
        sources[i] = NULL;
    }
    renderer_device = nil;
    populated = 0;
    output = NULL;
}

int lx_metal_finish(void) {
#ifdef LINXNU_QT_EGL
    int ok = selected && lx_egl_ok();
    for (unsigned i=0; i<LX_QT_WINDOWS; ++i)
        if (window_outputs[i]) ok = 0;
#else
    int ok = selected && output && lx_egl_ok();
#endif
#ifdef LINXNU_WESTON_CLIENT
    fprintf(stderr,"Weston Metal shared memory %u GPU transfers, %u CPU copies, %u/%u pools verified\n",
            transferred,copied,verified,registered);
    for (unsigned i=0; i<LX_SLOTS; ++i) {
        if (transfer_pixels[i]) ok = 0;
        transfer_buffers[i] = nil;
    }
    if (verified != registered || (!transferred && !copied)) ok = 0;
#endif
#if defined(LINXNU_WESTON_CLIENT) || defined(LINXNU_WINIT)
    transfer_pipeline = nil;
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
