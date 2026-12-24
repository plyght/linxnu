#include "draw.h"
#include <stdio.h>

int main(void) {
    unsigned char pixels[BYTES*COUNT];
    char renderer[RENDERER] = {0};
    int rc = linux_draw(pixels, renderer);
    fprintf(stderr, "Renderer %s, result %d\n", renderer, rc);
    if (rc) return rc;
    return fwrite(pixels, BYTES, COUNT, stdout) != COUNT;
}
