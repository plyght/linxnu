#pragma once

struct lx_library {
    void *egl, *gles;
};

int lx_bind(struct lx_library, void *, void *);
