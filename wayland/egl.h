#pragma once
#include <stddef.h>
#include <stdint.h>
#include "slots.h"
#include "../gpu/bind.h"

#ifdef LINXNU_QT_EGL
enum { LX_QT_WINDOWS = 4 };
#endif

void lx_drop_connection(void);
int lx_frame_pool(size_t, void **);
int lx_release_pool(int);
int lx_egl_open(struct lx_library, void *, void *);
void *lx_egl_resolve(const char *);
int lx_egl_init(struct lx_library, void *, void *);
int lx_egl_ok(void);
struct lx_exchange *lx_egl_targets(int);
#ifndef __APPLE__
const uint32_t *lx_egl_capture(uint32_t);
#endif

#ifdef __APPLE__
int lx_metal_start(void);
#ifdef LINXNU_QT_EGL
void lx_metal_select(unsigned);
#endif
#ifdef LINXNU_WESTON_CLIENT
void lx_metal_register(void *, int, size_t);
void lx_metal_unregister(void *);
int lx_metal_signal_pool(void *, void *);
#endif
#ifdef LINXNU_WINIT
int lx_metal_capture(uint32_t, uint32_t, uint32_t);
void *lx_metal_snapshot(void *, void *, size_t, size_t, size_t, int);
#endif
int lx_metal_fence(void *, uint32_t);
int lx_metal_finish(void);
void lx_metal_retire(void);
int lx_metal_transfer(void *, const unsigned char *, size_t, size_t);
#endif
