#pragma once
#include "../threads/runtime.h"
#include <stddef.h>

int desktop_events_start(void);
void desktop_identity(int, int);
const char *desktop_runtime_relative(const char *);
void desktop_events_reset(void);
int desktop_events_call(const unsigned long *, thread_range, long *);
int desktop_events_signal(int);
int desktop_events_valid(unsigned long, unsigned long, int);
int desktop_wayland_pair(int *);
#ifdef LINXNU_DESKTOP_COMMANDS
void desktop_command_requests(int, int, int);
enum document_editor { DOCUMENT_L3AFPAD = 'L', DOCUMENT_GNOME = 'G' };
int desktop_open_document(const char *, enum document_editor);
int desktop_audio_open(void);
void desktop_session_duplicate(int, int);
void desktop_session_close(int);
void desktop_session_io(int, int, long);
int desktop_shm_open(int);
long desktop_wal_map(int, unsigned long);
long session_tcp_duplicate(int, int, int);
long session_pipe_duplicate(int, int, int);
int session_tcp_handle(int);
int session_shm_detached(int);
void session_shm_close(int);
int desktop_terminal_master(unsigned long);
int desktop_terminal_active(void);
unsigned long session_terminal_handler(int);
int session_terminal_pending(unsigned long, unsigned long);
struct session_child_change {
    int pid, code, status;
    unsigned long block;
};
int session_child_change(unsigned long, int, struct session_child_change *);
int session_child_details(void);
int session_child_waiting(unsigned long);
int session_glibc_spawn(unsigned long, unsigned long);
long session_spawn(const unsigned long *, unsigned long);
long session_spawn_parallel(unsigned long);
void session_spawn_exit(long);
unsigned desktop_user_id(void);
void desktop_terminal_fork(int);
#if defined(LINXNU_CLIENT_EGL) || defined(LINXNU_SPAWN)
void desktop_terminal_exec(int *, int);
#endif
int desktop_terminal_session(void);
int desktop_terminal_slave(const char *, unsigned long);
#endif
#if defined(LINXNU_QT) || defined(LINXNU_BUS)
enum desktop_stream {
    STREAM_NIRI, STREAM_SHELL, STREAM_BUS, STREAM_ACTIONS, STREAM_APPS, STREAM_PREFERENCES, STREAM_FILES, STREAM_COUNT
};
int desktop_import(enum desktop_stream, int);
int desktop_bus_import(int, int);
#endif
#ifdef LINXNU_BUS
#include "port.h"
int desktop_bus_accept(int, int);
int bus_files(syscall_fn, int, int);
int bus_owner(syscall_fn, int, int);
int bus_start(int);
void bus_stop(void);
long bus_action(const unsigned long *, thread_range);
long bus_interrupt(void);
#endif
#ifdef LINXNU_QT
#include "port.h"
int desktop_wayland_attach(int, int);
long desktop_sendfile(const unsigned long *, syscall_fn, service_fn, thread_range);
#endif
#ifdef LINXNU_CLIENT_EGL
int desktop_egl_start(void);
int desktop_egl_stop(void);
#ifdef LINXNU_VULKAN
int desktop_vulkan_start(void);
void *desktop_vulkan_symbol(const char *);
int desktop_vulkan_stop(void);
#endif
int desktop_client_frame(int, size_t, int (*)(int, long), size_t *);
#endif
int desktop_wayland_allowed(void *, int);
int desktop_wayland_import(int);
void desktop_wayland_stop(void);

enum desktop_endpoint { DESKTOP_WAYLAND = 1, DESKTOP_NIRI_IPC = 2, DESKTOP_QS_IPC = 3, DESKTOP_BUS = 4,
                        DESKTOP_PRIVATE = 5 };
int desktop_listener_connect(enum desktop_endpoint, int);
int desktop_wayland_pool(int, size_t);
int desktop_wayland_frame_pool(int, size_t);
#ifdef LINXNU_WINIT
struct desktop_pixels {
    void *alias;
    size_t span;
    unsigned long peer;
    int first;
};
int desktop_wayland_defer(unsigned long, void *, int (*)(void *), int (*)(void *));
int desktop_wayland_defer_replies(unsigned long, void *, int (*)(void *), int (*)(void *));
int desktop_wayland_progress(void);
int desktop_wayland_reap(void);
int desktop_wayland_complete(unsigned long);
int desktop_wayland_frame(const void *);
int desktop_wayland_pixels(const void *, size_t, struct desktop_pixels *);
#endif
int desktop_wayland_keymap(int, int);
void desktop_wayland_disconnect(int);
