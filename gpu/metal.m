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
#ifdef WAYLAND_EGL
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
#ifdef WAYLAND_EGL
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

int lx_metal_transfer(void *pixels, const unsigned char *rgba, size_t width, size_t height) {
    if (!selected || !output || !width || !height || IOSurfaceGetWidth(output) != width ||
        IOSurfaceGetHeight(output) != height || IOSurfaceGetPixelFormat(output) != 'BGRA') return 0;
    size_t stride = IOSurfaceGetBytesPerRow(output);
    if (stride < width*4 || stride > IOSurfaceGetAllocSize(output)/height ||
        IOSurfaceLock(output,kIOSurfaceLockReadOnly,NULL) != kIOReturnSuccess) return 0;
    const unsigned char *base = IOSurfaceGetBaseAddress(output);
    int ok = base && (!rgba || matches(base,rgba,stride,width,height,0));
    for (size_t y = 0; ok && y < height; ++y)
        memcpy((unsigned char *)pixels+4*width*y,base+stride*(height-1-y),4*width);
    return IOSurfaceUnlock(output,kIOSurfaceLockReadOnly,NULL) == kIOReturnSuccess && ok;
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
#ifdef LINXNU_WINIT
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
    int ok = selected && output && lx_egl_ok();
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
