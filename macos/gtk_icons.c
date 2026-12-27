#include <stddef.h>
#include <stdint.h>
#include <string.h>

struct png_image {
    void *opaque;
    uint32_t version, width, height, format, flags, entries, status;
    char message[64];
};

_Static_assert(sizeof(struct png_image) == 104, "libpng 1.6 simplified API");

enum { PNG_IMAGE_VERSION = 1, PNG_FORMAT_RGBA = 3, GDK_COLORSPACE_RGB = 0 };

extern const unsigned char icons_begin[] __asm__("_lx_gtk_icons_begin");
extern const unsigned char icons_end[] __asm__("_lx_gtk_icons_end");
extern void *original(const char *, void **) __asm__("_lx_gtk_original");
extern void *lookup(const char *, unsigned, void **) __asm__("_lx_g_resources_lookup_data");
extern const void *contents(void *, size_t *) __asm__("_lx_g_bytes_get_data");
extern void release(void *) __asm__("_lx_g_bytes_unref");
extern void drop(void *) __asm__("_lx_g_object_unref");
extern void *allocate(int, int, int, int, int) __asm__("_lx_gdk_pixbuf_new");
extern unsigned char *pixels(void *, unsigned *) __asm__("_lx_gdk_pixbuf_get_pixels_with_length");
extern int stride(void *) __asm__("_lx_gdk_pixbuf_get_rowstride");
extern int begin(struct png_image *, const void *, size_t) __asm__("_lx_png_image_begin_read_from_memory");
extern int finish(struct png_image *, const void *, void *, int32_t, void *) __asm__("_lx_png_image_finish_read");
extern void clear(struct png_image *) __asm__("_lx_png_image_free");

static void *decode(const unsigned char *data, size_t size) {
    uintptr_t address = (uintptr_t)data, end = (uintptr_t)icons_end;
    if (address < (uintptr_t)icons_begin || address >= end || size > end - address ||
        size < 33 || size > 65536 || memcmp(data, "\211PNG\r\n\032\n", 8)) return NULL;
    struct png_image image = {.version = PNG_IMAGE_VERSION};
    void *icon = NULL;
    if (begin(&image, data, size) && image.width && image.width <= 256 && image.height && image.height <= 256) {
        image.format = PNG_FORMAT_RGBA;
        icon = allocate(GDK_COLORSPACE_RGB, 1, 8, (int)image.width, (int)image.height);
        if (icon) {
            unsigned length = 0;
            unsigned char *dst = pixels(icon, &length);
            int pitch = stride(icon);
            if (!dst || pitch < (int)image.width * 4 || (size_t)pitch * (image.height - 1) + 4 * image.width > length ||
                !finish(&image, NULL, dst, pitch, NULL)) {
                drop(icon);
                icon = NULL;
            }
        }
    }
    clear(&image);
    return icon;
}

void *gtk_icon(const char *, void **) __asm__("_lx_gtk_icon");

void *gtk_icon(const char *path, void **error) {
    const char prefix[] = "/org/gtk/libgtk/icons/";
    if (path && (!error || !*error) && !strncmp(path, prefix, sizeof prefix - 1)) {
        size_t length = strlen(path);
        if (length <= 192 && !memcmp(path + length - 4, ".png", 4)) {
            void *bytes = lookup(path, 0, NULL);
            if (bytes) {
                size_t size = 0;
                const unsigned char *data = contents(bytes, &size);
                void *icon = decode(data, size);
                release(bytes);
                if (icon) return icon;
            }
        }
    }
    return original(path, error);
}

extern void *new_theme(void) __asm__("_lx_gtk_icon_theme_new");
extern void set_search_path(void *, const char **, int) __asm__("_lx_gtk_icon_theme_set_search_path");
extern void *theme_original(void *, const char *, int, int, unsigned, void **) __asm__("_lx_gtk_theme_original");
void *gtk_theme(void *, const char *, int, int, unsigned, void **) __asm__("_lx_gtk_theme");

void *gtk_theme(void *theme, const char *name, int size, int scale, unsigned flags, void **error) {
    enum { NO_SVG = 1, FORCE_SVG = 2, USE_BUILTIN = 4, GENERIC_FALLBACK = 8 };
    unsigned fallback = USE_BUILTIN | GENERIC_FALLBACK;
    if (theme && name && (flags & (fallback | FORCE_SVG)) == fallback && !strcmp(name, "image-missing")) {
        void *resources = new_theme();
        if (resources) {
            set_search_path(resources, NULL, 0);
            void *icon = theme_original(resources, name, size, scale, flags | NO_SVG, error);
            drop(resources);
            return icon;
        }
    }
    return theme_original(theme, name, size, scale, flags, error);
}
