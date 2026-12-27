#include <string.h>
#include "events.h"

struct files {
    void *file;
    struct files *next, *prev;
};

#if defined(LINXNU_DESKTOP_COMMANDS) && (defined(LINXNU_LIBFM) || defined(LINXNU_NAUTILUS))
extern const char *desktop_id(void *) __asm__("_lx_fm_g_app_info_get_id");
extern const char *command_line(void *) __asm__("_lx_fm_g_app_info_get_commandline");
extern char *file_path(void *) __asm__("_lx_fm_g_file_get_path");
extern void release_path(void *) __asm__("_lx_fm_g_free");

static int open_local(void *app, struct files *files) {
    if (!app || !files || !files->file || files->next || files->prev) return 0;
    const char *command = command_line(app), *id = desktop_id(app);
    if (!id || !command) return 0;
    enum document_editor editor;
    if (!strcmp(id, "l3afpad.desktop") && (!strcmp(command, "l3afpad %f") || !strcmp(command, "/usr/bin/l3afpad %f")))
        editor = DOCUMENT_L3AFPAD;
    else if (!strcmp(id, "org.gnome.TextEditor.desktop") &&
             (!strcmp(command, "gnome-text-editor %U") || !strcmp(command, "/usr/bin/gnome-text-editor %U")))
        editor = DOCUMENT_GNOME;
    else return 0;
    char *path = file_path(files->file);
    if (!path) return 0;
    int opened = desktop_open_document(path, editor);
    release_path(path);
    return opened;
}
#endif

#ifdef LINXNU_LIBFM
extern int original(void *, struct files *, void *, void *) __asm__("_lx_fm_original");
int launch_document(void *, struct files *, void *, void *) __asm__("_lx_fm_launch");

int launch_document(void *app, struct files *files, void *context, void *error) {
#ifdef LINXNU_DESKTOP_COMMANDS
    if (open_local(app, files)) return 1;
#endif
    return original(app, files, context, error);
}
#endif

#ifdef LINXNU_NAUTILUS
extern int gio_launch(void *, struct files *, void *, void *) __asm__("_lx_nautilus_original");
int nautilus_launch(void *, struct files *, void *, void *) __asm__("_lx_nautilus_launch");

int nautilus_launch(void *app, struct files *files, void *context, void *error) {
#ifdef LINXNU_DESKTOP_COMMANDS
    if (open_local(app, files)) return 1;
#endif
    return gio_launch(app, files, context, error);
}
#endif
