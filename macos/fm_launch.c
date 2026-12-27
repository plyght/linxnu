#include <string.h>
#include "events.h"

struct files {
    void *file;
    struct files *next, *prev;
};

extern const char *command_line(void *) __asm__("_lx_fm_g_app_info_get_commandline");
extern char *file_path(void *) __asm__("_lx_fm_g_file_get_path");
extern void release_path(void *) __asm__("_lx_fm_g_free");
extern int original(void *, struct files *, void *, void *) __asm__("_lx_fm_original");

int launch_document(void *, struct files *, void *, void *) __asm__("_lx_fm_launch");

int launch_document(void *app, struct files *files, void *context, void *error) {
#ifdef LINXNU_DESKTOP_COMMANDS
    if (app && files && files->file && !files->next && !files->prev) {
        const char *command = command_line(app);
        if (command && (!strcmp(command, "l3afpad %f") || !strcmp(command, "/usr/bin/l3afpad %f"))) {
            char *path = file_path(files->file);
            if (path) {
                int opened = desktop_open_document(path);
                release_path(path);
                if (opened) return 1;
            }
        }
    }
#endif
    return original(app, files, context, error);
}
