#pragma once
#include <stddef.h>
#include <stdint.h>
#include "slots.h"
#include "../gpu/bind.h"

#ifdef LINXNU_CLIENT_EGL
#ifdef LINXNU_DESKTOP_COMMANDS
#define LX_EGL_SOURCE "App"
#define LX_EGL_TRANSFER "LINXNU_APP_TRANSFER"
#else
#define LX_EGL_SOURCE "Qt"
#define LX_EGL_TRANSFER "LINXNU_QT_TRANSFER"
#endif
enum { LX_CLIENT_WINDOWS = 8 };
int lx_client_transfer(void);
#endif

#ifdef LINXNU_WESTON_CLIENT
enum { LX_CLIENT_SLOTS = LX_SLOTS + 1 };
#else
enum { LX_CLIENT_SLOTS = LX_SLOTS };
#endif
void lx_drop_connection(void);
int lx_frame_pool(size_t, void **);
int lx_release_pool(int);
#ifdef LINXNU_VULKAN
void *lx_vulkan_frame(void *, void *, unsigned, unsigned, unsigned *);
int lx_vulkan_present(void);
int lx_vulkan_close(void);
#endif
int lx_egl_open(struct lx_library, void *, void *);
int lx_metal_required(void);
void *lx_egl_resolve(const char *);
int lx_egl_init(struct lx_library, void *, void *);
int lx_egl_ok(void);
struct lx_exchange *lx_egl_targets(int);
#ifndef __APPLE__
const uint32_t *lx_egl_capture(uint32_t);
#endif

#ifdef __APPLE__
int lx_metal_start(void);
int lx_metal_probe(void);
#ifdef LINXNU_CLIENT_EGL
void lx_metal_select(unsigned);
#endif
#if defined(LINXNU_WESTON_CLIENT) || defined(LINXNU_CLIENT_EGL)
void lx_metal_register(void *, int, size_t);
void lx_metal_unregister(void *);
int lx_metal_signal_pool(void *, void *);
int lx_metal_export_complete(void);
#endif
#ifdef LINXNU_WINIT
int lx_metal_capture(uint32_t, uint32_t, uint32_t);
void *lx_metal_snapshot(void *, unsigned long, void *, size_t, size_t, size_t, int);
#endif
int lx_metal_fence(void *, uint32_t);
int lx_metal_finish(void);
void lx_metal_retire(void);
int lx_metal_transfer(void *, const unsigned char *, size_t, size_t);
#endif
