struct image_spec {
    word offset_rx, offset_rw, size, code_size, data_offset, displacement, file_data, mem_data, relro;
    char name[64];
};
extern const struct image_spec glibc_layout[] __asm__("_glibc_layout");
extern const word glibc_count __asm__("_glibc_count");
extern const char glibc_program[] __asm__("_glibc_program");
enum { MAX_ARGS = 32, MAX_IMAGES = 256, FILE_BASE = 1024, HAVE_RX = 1, HAVE_RW = 2, HAVE_BSS = 4, SEALED = 8 };
struct mapped_image {
    const struct image_spec *spec;
    word text, text_end, data, file_end, mem_end;
    word state, required;
};
static struct mapped_image images[MAX_IMAGES];
static struct library_fd { struct mapped_image *image; word pos; } files[MAX_IMAGES];
static word active_count;
static int libraries_ready;
#if defined(BUNDLE) || defined(LINXNU_MODULES)
static void *module_data[MAX_IMAGES];
#endif
#ifdef BUNDLE
static const struct program *active;
static word glibc_initial;
extern const unsigned char bundle_ld_begin[] __asm__("_bundle_ld_begin");
extern const unsigned char bundle_ld_end[] __asm__("_bundle_ld_end");

static const char *module_path(word index) {
    return bundle_files[active->objects[index]].path;
}
#else
#ifdef LINXNU_MODULES
extern const word glibc_initial __asm__("_glibc_initial");
extern const char glibc_paths[][96] __asm__("_glibc_paths");

static const char *module_path(word index) {
    return glibc_paths[index];
}
#endif
static int glibc_argc;
static char **glibc_argv;
#endif
static int valid(word, word, int);
static int glibc_complete(void);

static word page_end(word bytes) {
    return (bytes + PAGE - 1) & ~(word)(PAGE - 1);
}

#ifdef BUNDLE
static int select_program(slot id) {
    if (id >= bundle_count || glibc_count > MAX_IMAGES) return 0;
    active = &bundle_programs[id];
    if (active->initial < 2 || active->initial > active->count || active->count > glibc_count ||
        active->objects[1] != 1) return 0;
    glibc_initial = active->initial;
    memset(images, 0, sizeof images);
    memset(files, 0, sizeof files);
    active_count = active->count;
#else
static int glibc_init(int argc, char **argv) {
    if (argc < 1 || argc > MAX_ARGS || glibc_count < 2 || glibc_count > MAX_IMAGES) return 0;
    for (int i = 1; i < argc; ++i)
        if (strlen(argv[i]) > 4095) return 0;
    glibc_argc = argc;
    glibc_argv = argv;
    active_count = glibc_count;
#ifdef LINXNU_MODULES
    if (glibc_initial < 2 || glibc_initial > active_count) return 0;
    for (word i = glibc_initial; i < active_count; ++i)
        if (!memchr(glibc_paths[i], 0, sizeof glibc_paths[i]) ||
            strncmp(glibc_paths[i], "/usr/lib/", 9)) return 0;
#endif
#endif
    libraries_ready = 0;
    for (word i = 0; i < active_count; ++i) {
        struct mapped_image *m = &images[i];
        word index = i;
#ifdef BUNDLE
        index = active->objects[i];
        if (index >= glibc_count) return 0;
#endif
        const struct image_spec *s = &glibc_layout[index];
        word text_bytes = (word)ash_text_end - (word)ash_text;
        word data_bytes = (word)ash_data_end - (word)ash_data;
        if (s->offset_rx % PAGE || s->offset_rw % PAGE || (!s->relro && i < 2) || s->relro % PAGE ||
            s->displacement != s->data_offset % PAGE || s->code_size > s->size ||
            s->file_data > s->mem_data || s->mem_data > data_bytes ||
            !inside(s->data_offset, s->file_data, 0, s->size) ||
            !inside(s->offset_rx, s->code_size, 0, text_bytes) ||
            !inside(s->offset_rw, page_end(s->displacement + s->mem_data), 0, data_bytes) ||
            s->relro > s->displacement + s->mem_data || !memchr(s->name, 0, sizeof s->name)) return 0;
#ifdef BUNDLE
        if (i >= glibc_initial) {
            const char *path = module_path(i);
            if (!memchr(path, 0, sizeof bundle_files[index].path) || strncmp(path, "/usr/lib/", 9) ||
                strcmp(strrchr(path, '/') + 1, s->name)) return 0;
        }
#endif
        m->spec = s;
        m->text = (word)ash_text + s->offset_rx;
        m->text_end = m->text + page_end(s->code_size);
        m->data = (word)ash_data + s->offset_rw;
        m->file_end = m->data + page_end(s->displacement + s->file_data);
        m->mem_end = m->data + s->displacement + s->mem_data;
        if (m->text % PAGE || m->data % PAGE || m->text_end >= m->data) return 0;
        for (word k = 0; k < i; ++k) {
            const struct mapped_image *prev = &images[k];
            if ((m->text < prev->text_end && prev->text < m->text_end) ||
                (m->data < page_end(prev->mem_end) && prev->data < page_end(m->mem_end))) return 0;
        }
        m->required = HAVE_RX | HAVE_RW | (m->mem_end > m->file_end ? HAVE_BSS : 0);
        m->state = i < 2 ? m->required : 0;
    }
#ifdef BUNDLE
    if (active->begin >= active->end || active->end > images[0].spec->code_size ||
        active->entry < active->begin || active->entry >= active->end) return 0;
    session_code(images[0].text + active->begin, images[0].text + active->end);
#endif
    return 1;
}

#ifdef BUNDLE
#if defined(LINXNU_DESKTOP_COMMANDS) && defined(SESSION)
extern void digest(const unsigned char *, size_t, unsigned char *) __asm__("_linxnu_root_digest");

int session_glibc_spawn(word caller, word callback) {
    static const unsigned char expected[SESSION_HASH] = {
        0xd1, 0x4b, 0x18, 0x40, 0x57, 0x6d, 0xaa, 0xb5, 0xbd, 0xad, 0xe8, 0x93, 0x22, 0x00, 0x72, 0x2f,
        0xca, 0x99, 0x6c, 0x30, 0xc7, 0x72, 0x4d, 0x5e, 0xcc, 0x15, 0x63, 0x17, 0x16, 0x77, 0xe7, 0xd7
    };
    for (word i = 2; i < glibc_initial; ++i) {
        const struct mapped_image *m = &images[i];
        if (!(m->state & SEALED) || caller != m->text + 0xdab74 || callback != m->text + 0xdaba0) continue;
        const struct source *s = &bundle_files[active->objects[i]];
        word bytes = (word)bundle_hash_end - (word)bundle_hashes;
        word length = session_hash_bytes(s->size);
        if (s->size != 1853736 || m->spec->size != s->size || strcmp(m->spec->name, "libc.so.6") ||
            s->offset % SESSION_HASH || s->offset > bytes || length > bytes - s->offset) return 0;
        unsigned char sum[SESSION_HASH];
        digest(bundle_hashes + s->offset, length, sum);
        return !memcmp(sum, expected, sizeof sum);
    }
    return 0;
}
#endif

static int program_data(unsigned char *initial[MAX_IMAGES], int restore) {
    for (word i = 0; i < active_count; ++i) {
        const struct mapped_image *image = &images[i];
        word index = active->objects[i];
        size_t bytes = page_end(image->mem_end - image->data);
        if (!bytes) continue;
        void *data = (void *)image->data;
        if (restore) {
            if (!initial[index] || (image->spec->relro &&
                mprotect(data, image->spec->relro, PROT_READ | PROT_WRITE))) return -1;
            memcpy(data, initial[index], bytes);
        } else if (!initial[index]) {
            initial[index] = malloc(bytes);
            if (!initial[index]) return -1;
            memcpy(initial[index], data, bytes);
        }
    }
    return 0;
}

static int active_range(word p, word n, int write_access) {
    if (p > (word)ash_data_end || p < (write_access ? (word)ash_data : (word)ash_text)) return 0;
    for (word i = 0; i < active_count; ++i) {
        const struct mapped_image *m = &images[i];
        if ((m->state & HAVE_RX) && !write_access && inside(p, n, m->text, m->spec->code_size)) return 1;
        word end = i == 1 ? page_end(m->mem_end) : m->mem_end;
        if ((m->state & HAVE_RW) && inside(p, n, m->data, end - m->data)) return 1;
    }
    return 0;
}
#else
static word *glibc_stack(unsigned char *top) {
    const char *env[] = {
#ifdef LINXNU_UI_ROOT
        linux_owner[0] ? desktop_profile.home : "HOME=/",
        linux_owner[0] ? desktop_profile.user : NULL,
        linux_owner[0] ? desktop_profile.login : NULL,
#else
        "HOME=/",
#endif
        "PATH=/usr/bin:/bin", "PS1=linxnu> ", "LANG=C",
#if defined(LINXNU_BUS) || defined(LINXNU_QT)
        bus_fd >= 0 ? "DBUS_SESSION_BUS_ADDRESS=unix:path=/tmp/linxnu-bus" : NULL,
#endif
#if defined(LINXNU_WINIT) || defined(LINXNU_QT)
#ifdef LINXNU_WINIT
        SESSION_ICON_SEARCH SESSION_NIRI_ICONS,
#endif
#ifdef LINXNU_UI_ROOT
        linux_owner[0] ? desktop_profile.runtime : "XDG_RUNTIME_DIR=/tmp",
#else
        "XDG_RUNTIME_DIR=/tmp",
#endif
        "XDG_CACHE_HOME=/tmp", "XDG_SESSION_TYPE=wayland",
        "WAYLAND_DISPLAY=linxnu-private", "WAYLAND_SOCKET=64", "XKB_CONFIG_ROOT=/usr/share/X11/xkb",
        "XCOMPOSEFILE=/usr/share/X11/locale/en_US.UTF-8/Compose", "FONTCONFIG_FILE=/etc/fonts/fonts.conf",
#endif
#ifdef LINXNU_QT
        "LC_CTYPE=C.utf8",
        qt_streams[STREAM_NIRI] >= 0 ? "NIRI_SOCKET=/tmp/linxnu-niri" : NULL,
        qt_streams[STREAM_ACTIONS] >= 0 ? "LINXNU_NIRI_ACTIONS=/tmp/linxnu-actions" : NULL,
        qt_streams[STREAM_APPS] >= 0 ? "LINXNU_APPS=/tmp/linxnu-apps" : NULL,
        qt_streams[STREAM_SHELL] >= 0 ? "LINXNU_SHELL=/tmp/linxnu-shell" : NULL,
        qt_terminal ? "LINXNU_TERMINAL=1" : NULL,
#ifdef LINXNU_POND
        "LINXNU_POND=1", "QML_IMPORT_PATH=/usr/lib/qt6/qml",
#if defined(LINXNU_QT_ROOT) && defined(LINXNU_QT_EGL)
        qt_streams[STREAM_PREFERENCES] >= 0 ? "LINXNU_PREFERENCES=/tmp/linxnu-preferences" : NULL,
        qt_streams[STREAM_FILES] >= 0 ? "LINXNU_FILES=/tmp/linxnu-files" : NULL,
#endif
#endif
        "QT_PLUGIN_PATH=/usr/lib/qt6/plugins",
        "QT_QPA_PLATFORM=wayland", "QSG_RENDER_LOOP=basic",
#ifdef LINXNU_QT_EGL
        qt_sidebar ? "QS_CONFIG_PATH=/etc/xdg/quickshell/PondDesktop.qml" :
                     "QS_CONFIG_PATH=/etc/xdg/quickshell/shell.qml",
#ifdef __linux__
        getenv("LIBGL_ALWAYS_SOFTWARE") && !strcmp(getenv("LIBGL_ALWAYS_SOFTWARE"), "1") ?
            "LINXNU_SOFTWARE_GL=1" : NULL,
#endif
        "QSG_RHI_BACKEND=opengl", "QT_WAYLAND_CLIENT_BUFFER_INTEGRATION=wayland-egl",
        "QSG_INFO=1", "QSG_RHI_DISABLE_DISK_CACHE=1", "QT_WAYLAND_FRAME_CALLBACK_TIMEOUT=10000",
        "QT_LOGGING_RULES=qt.rhi.general=true;qt.qpa.gl=true",
#else
        "QS_CONFIG_PATH=/etc/xdg/quickshell/shell.qml", "QT_QUICK_BACKEND=software",
#endif
        "QV4_FORCE_INTERPRETER=1", "QML_DISABLE_DISK_CACHE=1", "QT_WAYLAND_DISABLE_WINDOWDECORATION=1",
        "QS_DISABLE_CRASH_HANDLER=1", "QS_DISABLE_DMABUF=1", "QS_DISABLE_FILE_WATCHER=1",
#endif
    };
    enum { ENVC = sizeof env / sizeof *env };
    word header[MAX_ARGS + ENVC + 3];
    int used = 0;
    unsigned char *cursor = top - 16;
    arc4random_buf(cursor, 16);
    header[used++] = glibc_argc;
    for (int i = 0; i < glibc_argc + ENVC; ++i) {
        if (i == glibc_argc) header[used++] = 0;
        const char *s = !i ? glibc_program : i < glibc_argc ? glibc_argv[i] : env[i - glibc_argc];
        if (!s) continue;
        size_t n = strlen(s) + 1;
        cursor -= n;
        memcpy(cursor, s, n);
        header[used++] = (word)cursor;
    }
    header[used++] = 0;
    const word aux[] = {
        3, (word)ash_text + 64, 4, 56, 5, ash_text[56], 6, PAGE,
        7, (word)distro_ld, 9, (word)distro_entry,
#ifdef LINXNU_DESKTOP
        11, linux_owner[0], 12, linux_owner[0], 13, linux_owner[1], 14, linux_owner[1],
        16, 3, 17, 100, 23, 0, 25, (word)top - 16,
#else
        11, 0, 12, 0, 13, 0, 14, 0, 16, 3, 17, 100, 23, 0, 25, (word)top - 16,
#endif
        31, header[1], 0, 0
    };
    word *sp = (word *)(((word)cursor - used * sizeof(word) - sizeof aux) & ~15ul);
    memcpy(sp, header, used * sizeof(word));
    memcpy(sp + used, aux, sizeof aux);
    return sp;
}

#endif

static int glibc_readonly(word p, word n) {
    if (!n || p >= (word)ash_data_end || (p < (word)ash_data && n <= (word)ash_data - p)) return 0;
    for (word i = 0; i < active_count; ++i) {
        const struct mapped_image *m = &images[i];
        if ((m->state & SEALED) && p < m->data + m->spec->relro &&
            (p >= m->data || n > m->data - p)) return 1;
    }
    return 0;
}

static long glibc_stat(word dst, word id, const struct image_spec *spec) {
    if (!valid(dst, 128, 1)) return -14;
    word size = spec ? spec->size : 0;
    word mode = spec ? 0100444 : 020600;
    word stat[16] = {1, id + 1, (1ul << 32) | mode, 0, spec ? 0 : id + 1,
                     0, size, 4096, (size + 511) / 512};
    memcpy((void *)dst, stat, sizeof stat);
    return 0;
}

static long glibc_console_stat(const word *r) {
#ifdef SESSION
    return session_call(r);
#else
    long rc = dispatch(r, valid, NULL, NULL);
    if (rc != -9) return rc;
    const word check[9] = {r[0], 1, [8] = 25};
    if (dispatch(check, valid, NULL, NULL) < 0) return -9;
    return glibc_stat(r[1], r[0], NULL);
#endif
}

static int glibc_path(word address, const char *name) {
    size_t size = strlen(name) + 1;
    return valid(address, size, 0) && !memcmp((const void *)address, name, size);
}

static int lookup_library(word address) {
    static const char *dirs[] = {
        "/lib/", "/usr/lib/", "/lib/aarch64-linux-gnu/", "/usr/lib/aarch64-linux-gnu/",
        "/usr/bin/../lib/", "/usr/lib/libproxy/", "/usr/lib/tinysparql-3.0/"
    };
    word limit = active_count;
#if defined(BUNDLE) || defined(LINXNU_MODULES)
    limit = glibc_initial;
#endif
    for (word j = 0; j < sizeof dirs / sizeof *dirs; ++j) {
        size_t n = strlen(dirs[j]);
        if (!valid(address, n, 0) || memcmp((const void *)address, dirs[j], n)) continue;
        for (word i = 2; i < limit; ++i)
            if (glibc_path(address + n, images[i].spec->name)) return (int)i;
    }
    return -1;
}

static long open_image(int i) {
    for (word k = 0; k < MAX_IMAGES; ++k) {
        if (files[k].image) continue;
        files[k] = (struct library_fd){&images[i], 0};
        libraries_ready = 0;
        return FILE_BASE + (long)k;
    }
    return -24;
}

#if defined(BUNDLE) || defined(LINXNU_MODULES)
#ifdef LINXNU_QT
#ifdef LINXNU_QT_ROOT
int desktop_root_plugin(syscall_fn, size_t, unsigned char *, size_t);
#else
extern const unsigned char qt_platform[] __asm__("_lx_qt_platform");
extern const unsigned char qt_platform_end[] __asm__("_lx_qt_platform_end");
extern const unsigned char qt_shell[] __asm__("_lx_qt_shell");
extern const unsigned char qt_shell_end[] __asm__("_lx_qt_shell_end");
#ifdef LINXNU_QT_EGL
extern const unsigned char qt_assets[] __asm__("_lx_assets");
extern const unsigned char qt_assets_end[] __asm__("_lx_assets_end");
extern const word qt_offsets[] __asm__("_lx_qt_offsets");
extern const unsigned char qt_egl[] __asm__("_lx_qt_egl");
extern const unsigned char qt_egl_end[] __asm__("_lx_qt_egl_end");
#endif

#ifdef LINXNU_POND
extern const unsigned char qt_core[] __asm__("_lx_qt_core");
extern const unsigned char qt_core_end[] __asm__("_lx_qt_core_end");
#endif
#endif

static long plugin_metadata(const struct mapped_image *m, const word *r) {
#ifdef LINXNU_QT_ROOT
    word index = (word)(m - images);
    if (index < glibc_initial || strncmp(glibc_paths[index], "/usr/lib/qt6/", 13)) return -9;
    word length = m->spec->size;
#else
    const unsigned char *data, *end;
    if (!strcmp(m->spec->name, "libqwayland.so")) {
        data = qt_platform;
        end = qt_platform_end;
    } else if (!strcmp(m->spec->name, "libxdg-shell.so")) {
        data = qt_shell;
        end = qt_shell_end;
#ifdef LINXNU_QT_EGL
    } else if (!strcmp(m->spec->name, "libqt-plugin-wayland-egl.so")) {
        data = qt_egl;
        end = qt_egl_end;
    } else if (qt_offsets[m - images]) {
        word start = qt_offsets[m - images];
        word bytes = (word)qt_assets_end - (word)qt_assets;
        if (start >= bytes || m->spec->size > bytes - start) return -5;
        data = qt_assets + start;
        end = data + m->spec->size;
#endif
#ifdef LINXNU_POND
    } else if (!strcmp(m->spec->name, "libqtqmlcoreplugin.so")) {
        data = qt_core;
        end = qt_core_end;
#endif
    } else return -9;
    word length = (word)end - (word)data;
#endif
    if (!length || length > 1 << 20) return -5;
    if (r[8] == 291) {
        if (!(r[2] & 0x1000) || r[2] & ~0x1900ul || !glibc_path(r[1], "")) return -22;
        if (!valid(r[4], 256, 1)) return -14;
        word stat[32] = {(4096ul << 32) | 0x707, 0, 1, 0100444ul << 32,
                         FILE_BASE + (word)(m - images) + 1, length, (length + 511) / 512};
        memcpy((void *)r[4], stat, sizeof stat);
        return 0;
    }
    if (r[0] || r[1] != length || r[2] != 1 || r[3] != 1 || r[5]) return -13;
    word request[9] = {0, length};
    long address = memory_file(length);
    if (address < 0) return address;
    request[0] = (word)address;
#ifdef LINXNU_QT_ROOT
    if (desktop_root_plugin(ram_call, index, (unsigned char *)address, length)) {
        request[8] = 215;
        memory_call(request);
        return -5;
    }
#else
    memcpy((void *)address, data, length);
#endif
    request[2] = 1;
    request[8] = 226;
    long rc = memory_call(request);
    if (!rc) return address;
    request[8] = 215;
    memory_call(request);
    return rc;
}
#endif

static int module_call(const word *r, long *result) {
#ifdef LINXNU_QT
    if (r[8] == 291 || (r[8] == 222 && r[3] == 1)) {
        word fd = r[8] == 291 ? r[0] : r[4];
        if (fd >= FILE_BASE && fd < FILE_BASE + MAX_IMAGES && files[fd - FILE_BASE].image) {
            *result = plugin_metadata(files[fd - FILE_BASE].image, r);
            return 1;
        }
    }
#endif
    if (r[8] == 56 && (int)r[0] == -100 && !(r[2] & ~02000000ul)) {
#if defined(BUNDLE) && defined(LINXNU_THREADS)
        if (glibc_initial == active_count) return 0;
        word site = thread_call_site(r);
        if (site < (word)bundle_ld_begin || site >= (word)bundle_ld_end) return 0;
#endif
        for (word i = glibc_initial; i < active_count; ++i) {
            const char *path = module_path(i);
            if (glibc_path(r[1], path) || (!strchr(path + 9, '/') && glibc_path(r[1], path + 4))) {
                *result = open_image((int)i);
                return 1;
            }
        }
    } else if (r[8] == 215) {
        for (word i = glibc_initial; i < active_count; ++i) {
            struct mapped_image *m = &images[i];
            if (r[0] != m->text || r[1] != m->mem_end - m->text || !module_data[i]) continue;
            if ((m->state & SEALED) && m->spec->relro &&
                mprotect((void *)m->data, m->spec->relro, PROT_READ | PROT_WRITE)) {
                *result = -12;
                return 1;
            }
            memcpy((void *)m->data, module_data[i], m->mem_end - m->data);
            free(module_data[i]);
            module_data[i] = NULL;
            m->state = 0;
            libraries_ready = 0;
            *result = 0;
            return 1;
        }
    }
    return 0;
}

static void glibc_fini(void) {
    for (word i = glibc_initial; i < active_count; ++i) {
        free(module_data[i]);
        module_data[i] = NULL;
    }
}
#endif

static long read_image(struct mapped_image *m, word dst, word length, word pos) {
    if (pos >= m->spec->size || !length) return 0;
    if (pos >= m->spec->code_size) return -5;
    if (length > m->spec->code_size - pos) length = m->spec->code_size - pos;
    if (!valid(dst, length, 1)) return -14;
    memcpy((void *)dst, (const void *)(m->text + pos), length);
    return (long)length;
}

static long image_op(struct library_fd *f, const word *r) {
    struct mapped_image *m = f->image;
    const struct image_spec *s = m->spec;
    switch (r[8]) {
    case 57:
        if (!s->relro && (m->state & m->required) == m->required) m->state |= SEALED;
        f->image = NULL;
        return 0;
    case 63: {
        long rc = read_image(m, r[1], r[2], f->pos);
        if (rc > 0) f->pos += (word)rc;
        return rc;
    }
    case 67: return read_image(m, r[1], r[2], r[3]);
    case 80: return glibc_stat(r[1], FILE_BASE + (word)(m - images), s);
    case 222: {
        word addr = r[0], size = r[1], prot = r[2], flags = r[3], offset = r[5];
        if ((flags & ~0x810ul) != 2 || (m->state & SEALED)) return -13;
        if (prot == 5 && !offset && (!(flags & 0x10) || addr == m->text) &&
            (size == m->mem_end - m->text || size == m->text_end - m->text)) {
#if defined(BUNDLE) || defined(LINXNU_MODULES)
            word i = (word)(m - images);
            if (i >= glibc_initial && !module_data[i]) {
                module_data[i] = malloc(m->mem_end - m->data);
                if (!module_data[i]) return -12;
                memcpy(module_data[i], (void *)m->data, m->mem_end - m->data);
            }
#endif
            m->state |= HAVE_RX;
            return (long)m->text;
        }
        if (addr == m->data && size == m->file_end - m->data && prot == 3 && (flags & 0x10) &&
            offset == s->data_offset - s->displacement) {
            m->state |= HAVE_RW;
            return (long)m->data;
        }
        return -13;
    }
    default: return -38;
    }
}

static int image_memory(const word *r, long *result) {
    word addr = r[0], length = r[1], prot = r[2];
    for (word i = 0; i < active_count; ++i) {
        struct mapped_image *m = &images[i];
        if (r[8] == 226 && addr == m->data) {
            if (prot != 1 || length != m->spec->relro) *result = -13;
            else if ((m->state & m->required) != m->required) *result = -12;
            else if (mprotect((void *)addr, length, PROT_READ)) *result = -12;
            else {
                m->state |= SEALED;
                if (i < 2) distro_relro |= 1u << i;
                *result = 0;
            }
            return 1;
        }
        if (i < 2 || !(m->state & HAVE_RX) || (m->state & SEALED)) continue;
        if (r[8] == 226 && !prot && addr == m->text_end && length == m->data - m->text_end) {
            *result = 0;
            return 1;
        }
        if (r[8] == 222 && m->mem_end > m->file_end && addr == m->file_end &&
            length == m->mem_end - m->file_end && prot == 3 && r[3] == 0x32 && (int)r[4] == -1 && !r[5]) {
            m->state |= HAVE_BSS;
            *result = (long)addr;
            return 1;
        }
    }
    return 0;
}

#ifdef BUNDLE
static long program_link(word dst, int size) {
    if (size <= 0) return -22;
    const char *path = module_path(0);
    const char *end = memchr(path, 0, sizeof bundle_files[0].path);
    if (!end || strncmp(path, "/usr/bin/", 9) || strcmp(path + 9, images[0].spec->name)) return -8;
    word length = (word)(end - path);
    if (length > (word)size) length = (word)size;
    if (!valid(dst, length, 1)) return -14;
    memcpy((void *)dst, path, length);
    return (long)length;
}
#endif

static int glibc_call(const word *r, long *result) {
    word nr = r[8], fd = nr == 222 ? r[4] : r[0];
#ifdef BUNDLE
    if (nr == 78 && glibc_path(r[1], "/proc/self/exe")) {
        *result = program_link(r[2], (int)r[3]);
        return 1;
    }
#endif
#if defined(BUNDLE) || defined(LINXNU_MODULES)
    if (module_call(r, result)) return 1;
#endif
    if (nr != 48 && nr != 56 && nr != 57 && nr != 63 && nr != 67 && nr != 80 &&
        nr != 222 && nr != 226 && nr != 278) return 0;
    if (nr == 80 && fd < 3) {
        *result = glibc_console_stat(r);
    } else if (nr == 278) {
        if (r[2] & ~3ul) *result = -22;
        else if (r[1] > 256 || !valid(r[0], r[1], 1)) *result = -14;
        else {
            arc4random_buf((void *)r[0], r[1]);
            *result = (long)r[1];
        }
    } else if (libraries_ready || (libraries_ready = glibc_complete())) {
        return 0;
    } else if (nr == 48 && (int)fd == -100 && glibc_path(r[1], "/etc/ld.so.preload")) {
        *result = -2;
    } else if (nr == 56 && (int)fd == -100 && (r[2] & ~02000000ul) == 0) {
        if (glibc_path(r[1], "/etc/ld.so.cache")) *result = -2;
        else {
            int i = lookup_library(r[1]);
            if (i < 0) return 0;
            *result = open_image(i);
        }
    } else if (fd >= FILE_BASE && fd < FILE_BASE + MAX_IMAGES && files[fd - FILE_BASE].image &&
               (nr == 57 || nr == 63 || nr == 67 || nr == 80 || nr == 222)) {
        *result = image_op(&files[fd - FILE_BASE], r);
    } else if (nr == 222 || nr == 226) return image_memory(r, result);
    else return 0;
    return 1;
}

static int glibc_complete(void) {
    for (word i = 0; i < active_count; ++i) {
#if defined(BUNDLE) || defined(LINXNU_MODULES)
        if (i >= glibc_initial && !images[i].state) continue;
#endif
        if (!(images[i].state & SEALED)) return 0;
    }
    for (word i = 0; i < MAX_IMAGES; ++i)
        if (files[i].image) return 0;
    return 1;
}
