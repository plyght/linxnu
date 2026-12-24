#pragma once
#include <stddef.h>
#include "../gpu/bind.h"

void lx_drop_connection(void);
int lx_frame_pool(size_t, void **);
int lx_release_pool(int);
int lx_egl_init(struct lx_library, void *, void *);
int lx_egl_ok(void);

#ifdef __APPLE__
int lx_metal_start(void);
int lx_metal_finish(void);
int lx_metal_transfer(void *, const unsigned char *, size_t, size_t);
#endif
