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
#include "draw.h"

static PFNEGLGETPLATFORMDISPLAYEXTPROC platform_display;
static PFNEGLQUERYSTRINGPROC query_string;
static PFNEGLQUERYDISPLAYATTRIBEXTPROC display_attribute;
static PFNEGLQUERYDEVICEATTRIBEXTPROC device_attribute;
static PFNEGLGETCONFIGATTRIBPROC config_attribute;
static PFNEGLCREATEPBUFFERFROMCLIENTBUFFERPROC create_buffer;
static PFNEGLGETERRORPROC egl_error;
static IOSurfaceRef output;
static int selected;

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
    for (id<MTLDevice> gpu in MTLCopyAllDevices())
        if (renderer.registryID == gpu.registryID) return 1;
    return 0;
}

static EGLSurface shared_buffer(EGLDisplay display, EGLConfig config, const EGLint *bounds) {
    EGLint target = 0;
    if (output || !bounds || bounds[0] != EGL_WIDTH || bounds[1] != WIDTH ||
        bounds[2] != EGL_HEIGHT || bounds[3] != HEIGHT || bounds[4] != EGL_NONE ||
        !extension(query_string(display,EGL_EXTENSIONS),"EGL_ANGLE_iosurface_client_buffer") ||
        !config_attribute(display,config,EGL_BIND_TO_TEXTURE_TARGET_ANGLE,&target) ||
        !metal_device(display)) return EGL_NO_SURFACE;
    selected = 1;
    NSDictionary *spec = @{(id)kIOSurfaceWidth:@(WIDTH), (id)kIOSurfaceHeight:@(HEIGHT),
        (id)kIOSurfaceBytesPerElement:@4, (id)kIOSurfacePixelFormat:@((uint32_t)'BGRA')};
    output = IOSurfaceCreate((__bridge CFDictionaryRef)spec);
    if (!output) return EGL_NO_SURFACE;
    const EGLint settings[] = {
        EGL_WIDTH, WIDTH, EGL_HEIGHT, HEIGHT, EGL_IOSURFACE_PLANE_ANGLE, 0,
        EGL_TEXTURE_TARGET, target, EGL_TEXTURE_FORMAT, EGL_TEXTURE_RGBA,
        EGL_TEXTURE_INTERNAL_FORMAT_ANGLE, GL_BGRA_EXT, EGL_TEXTURE_TYPE_ANGLE, GL_UNSIGNED_BYTE,
        EGL_NONE
    };
    return create_buffer(display,EGL_IOSURFACE_ANGLE,(EGLClientBuffer)output,config,settings);
}

static int matches(const unsigned char *src, const unsigned char *expected, size_t stride, int invert) {
    for (int y = 0; y < HEIGHT; ++y) {
        const unsigned char *row = src+stride*(invert ? HEIGHT-1-y : y);
        for (int x = 0; x < WIDTH; ++x, row += 4, expected += 4)
            if (row[2] != expected[0] || row[1] != expected[1] ||
                row[0] != expected[2] || row[3] != expected[3]) return 0;
    }
    return 1;
}

static int readback(const unsigned char *pixels) {
    if (!output || IOSurfaceGetWidth(output) != WIDTH || IOSurfaceGetHeight(output) != HEIGHT ||
        IOSurfaceGetPixelFormat(output) != 'BGRA') return 0;
    size_t stride = IOSurfaceGetBytesPerRow(output);
    if (stride < WIDTH*4 || stride > IOSurfaceGetAllocSize(output)/HEIGHT ||
        IOSurfaceLock(output,kIOSurfaceLockReadOnly,NULL) != kIOReturnSuccess) return 0;
    const unsigned char *base = IOSurfaceGetBaseAddress(output);
    int normal = base && matches(base,pixels,stride,0);
    int flipped = base && matches(base,pixels,stride,1);
    if (IOSurfaceUnlock(output,kIOSurfaceLockReadOnly,NULL) != kIOReturnSuccess || normal == flipped)
        return 0;
    fprintf(stderr,"PASS IOSurface and glReadPixels match with %s row order\n",normal ? "same" : "reversed");
    return 1;
}

static int load(void) {
    struct lx_library lib = {dlopen("@executable_path/angle/libEGL.dylib",RTLD_NOW|RTLD_LOCAL),
                             dlopen("@executable_path/angle/libGLESv2.dylib",RTLD_NOW|RTLD_LOCAL)};
    if (!lx_bind(lib,metal_display,shared_buffer)) return 0;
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

int main(void) {
    @autoreleasepool {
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
