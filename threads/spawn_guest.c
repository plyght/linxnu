#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <linux/futex.h>
#include <pthread.h>
#include <signal.h>
#include <spawn.h>
#include <stdio.h>
#include <string.h>
#include <sys/eventfd.h>
#include <sys/resource.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/time.h>
#include <sys/wait.h>
#include <ucontext.h>
#include <unistd.h>

static volatile sig_atomic_t delivered, sender, result;

static int mask_matches(const sigset_t *mask, int handling) {
    return sigismember(mask, SIGTERM) == 1 && sigismember(mask, SIGUSR1) == handling &&
           sigismember(mask, SIGCHLD) == handling;
}

static void changed(int number, siginfo_t *info, void *context) {
    int saved = errno;
    const ucontext_t *before = context;
    sigset_t current;
    if (number != SIGCHLD || !info || info->si_signo != SIGCHLD || info->si_errno ||
        info->si_code != CLD_EXITED || info->si_uid != getuid() || !before ||
        !mask_matches(&before->uc_sigmask, 0) || sigprocmask(SIG_SETMASK, NULL, &current) ||
        !mask_matches(&current, 1)) _exit(32);
    sender = info->si_pid;
    result = info->si_status;
    ++delivered;
    errno = saved;
}

static int pipe_info(void) {
    int fds[2];
    int notify = eventfd(0, EFD_NONBLOCK | EFD_CLOEXEC);
    if (notify < 0 || pipe2(fds, O_CLOEXEC) || close(notify)) return 61;
    int copy = fcntl(fds[0], F_DUPFD_CLOEXEC, 10);
    if (copy < 10 || close(fds[0])) return 62;
    struct stat st;
    struct statx sx;
    if (fstatat(copy, "", &st, AT_EMPTY_PATH) || !S_ISFIFO(st.st_mode) ||
        statx(copy, "", AT_EMPTY_PATH, STATX_BASIC_STATS, &sx) || !(sx.stx_mask & STATX_TYPE) ||
        !S_ISFIFO(sx.stx_mode) || sx.stx_ino != st.st_ino) return 63;
    if (statx(copy, "", 0, STATX_TYPE, &sx) != -1 || errno != ENOENT ||
        statx(copy, "child", 0, STATX_TYPE, &sx) != -1 || errno != ENOTDIR) return 65;
    char payload[5];
    if (write(fds[1], "hello", 5) != 5 || close(fds[1]) || read(copy, payload, 5) != 5 ||
        memcmp(payload, "hello", 5) || read(copy, payload, 1) != 0 || close(copy)) return 66;
    puts("PASS fstatat and statx on the duplicated end of a pipe");
    return 0;
}

static int valid_usage(const struct rusage *u) {
    return u->ru_utime.tv_sec >= 0 && (unsigned long)u->ru_utime.tv_usec < 1000000 &&
           u->ru_stime.tv_sec >= 0 && (unsigned long)u->ru_stime.tv_usec < 1000000 &&
           u->ru_maxrss >= 0 && u->ru_minflt >= 0 && u->ru_nivcsw >= 0;
}

static int child_notifications(void) {
    struct rusage self, previous;
    if (getrusage(RUSAGE_SELF, &self) || !valid_usage(&self) ||
        getrusage(RUSAGE_CHILDREN, &previous) || !valid_usage(&previous) ||
        syscall(SYS_getrusage, RUSAGE_SELF, NULL) != -1 || errno != EFAULT ||
        syscall(SYS_getrusage, 42, &self) != -1 || errno != EINVAL) return 37;
    sigset_t mask;
    sigemptyset(&mask);
    sigaddset(&mask, SIGTERM);
    struct sigaction action = {.sa_sigaction = changed, .sa_flags = SA_SIGINFO | SA_RESTART};
    sigemptyset(&action.sa_mask);
    sigaddset(&action.sa_mask, SIGUSR1);
    if (sigprocmask(SIG_SETMASK, &mask, NULL) || sigaction(SIGCHLD, &action, NULL)) return 30;
    for (int i = 0; i < 2; ++i) {
        int code = i ? 93 : 42;
        pid_t child = fork();
        if (child < 0) return 31;
        if (!child) _exit(code);
        while (delivered == i) {
            long rc = syscall(SYS_futex, &delivered, FUTEX_WAIT_BITSET_PRIVATE, i, NULL, NULL, FUTEX_BITSET_MATCH_ANY);
            if (rc != -1 || (errno != EINTR && errno != EAGAIN)) return 33;
        }
        if (delivered != i + 1 || sender != child || result != code) return 34;
        if (sigprocmask(SIG_SETMASK, NULL, &mask) || !mask_matches(&mask, 0)) return 35;
        struct rusage usage, total;
        memset(&usage, -1, sizeof usage);
        int status, options = WNOHANG | WUNTRACED | WCONTINUED;
        if ((i ? wait4(child, &status, options, &usage) : waitpid(child, &status, options)) != child ||
            !WIFEXITED(status) || WEXITSTATUS(status) != code || delivered != i + 1) return 36;
        if ((i && !valid_usage(&usage)) || getrusage(RUSAGE_CHILDREN, &total) || !valid_usage(&total) ||
            timercmp(&total.ru_utime, &previous.ru_utime, <) ||
            timercmp(&total.ru_stime, &previous.ru_stime, <)) return 38;
        previous = total;
    }
    puts("PASS two SIGCHLD notifications, masks, identity and exit status");
    return 0;
}

static int launch(void) {
    pid_t child;
    int status;
    char *missing[] = {"linxnu-absent-program", NULL};
    if (posix_spawn(&child, "/usr/bin/linxnu-absent-program", NULL, NULL, missing, environ) != ENOENT) return 40;
    if (waitpid(-1, &status, WNOHANG) != -1 || errno != ECHILD) return 41;
    char *shell[] = {"bash", "-c", "echo 'spawned Bash'; exit 127", NULL};
    if (posix_spawn(&child, "/usr/bin/bash", NULL, NULL, shell, environ)) return 42;
    if (waitpid(child, &status, 0) != child || !WIFEXITED(status) || WEXITSTATUS(status) != 127) return 43;
    char *cat[] = {"cat", "/usr/lib/os-release", NULL};
    if (posix_spawn(&child, "/usr/bin/cat", NULL, NULL, cat, environ)) return 44;
    if (waitpid(child, &status, 0) != child || !WIFEXITED(status) || WEXITSTATUS(status)) return 45;
    if (waitpid(-1, &status, WNOHANG) != -1 || errno != ECHILD) return 46;
    puts("PASS posix_spawn, ENOENT, exit 127 and no unreaped children");
    return 0;
}

static pthread_mutex_t gate = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t ready = PTHREAD_COND_INITIALIZER;
static int waiting, finished;

static int expected_mask(int child) {
    sigset_t current;
    return !pthread_sigmask(SIG_SETMASK, NULL, &current) && sigismember(&current, SIGUSR1) == child &&
           sigismember(&current, SIGTERM) == !child;
}

static void *sleeper(void *unused) {
    pthread_mutex_lock(&gate);
    waiting = 1;
    pthread_cond_signal(&ready);
    while (!finished) pthread_cond_wait(&ready, &gate);
    pthread_mutex_unlock(&gate);
    return expected_mask(0) ? unused : &waiting;
}

static int reaped(pid_t child) {
    int status;
    if (waitpid(child, &status, 0) != child || !WIFEXITED(status) || WEXITSTATUS(status)) return 0;
    return waitpid(-1, &status, WNOHANG) == -1 && errno == ECHILD;
}

static int launch_while_waiting(const char *self) {
    posix_spawnattr_t attr;
    posix_spawn_file_actions_t actions;
    sigset_t mask;
    sigemptyset(&mask);
    sigaddset(&mask, SIGUSR1);
    if (posix_spawnattr_init(&attr) || posix_spawnattr_setsigmask(&attr, &mask) ||
        posix_spawnattr_setflags(&attr, POSIX_SPAWN_SETSIGMASK)) return 52;
    pid_t child;
    char *check[] = {"spawn-guest", "mask", NULL};
    if (posix_spawn(&child, self, NULL, &attr, check, environ) || !reaped(child)) return 53;
    int pipefd[2];
    if (pipe2(pipefd, O_CLOEXEC | O_NONBLOCK) || posix_spawn_file_actions_init(&actions) ||
        posix_spawn_file_actions_addclose(&actions, pipefd[0]) ||
        posix_spawn_file_actions_adddup2(&actions, pipefd[1], STDOUT_FILENO) ||
        posix_spawn_file_actions_addclose(&actions, pipefd[1])) return 54;
    char *cat[] = {"cat", "/usr/lib/os-release", NULL};
    int status;
    if (posix_spawn(&child, "/usr/bin/linxnu-absent-program", &actions, &attr, cat, environ) != ENOENT ||
        waitpid(-1, &status, WNOHANG) != -1 || errno != ECHILD || !expected_mask(0)) return 55;
    if (posix_spawn(&child, "/usr/bin/cat", &actions, &attr, cat, environ)) return 56;
    posix_spawn_file_actions_destroy(&actions);
    posix_spawnattr_destroy(&attr);
    if (!reaped(child) || close(pipefd[1])) return 57;
    int input = open(cat[1], O_RDONLY);
    char expected[4096], output[4096];
    ssize_t count = read(input, expected, sizeof expected);
    if (count <= 0 || count == sizeof expected || read(input, output, 1) || close(input) ||
        read(pipefd[0], output, sizeof output) != count || memcmp(expected, output, (size_t)count) ||
        read(pipefd[0], output, 1) || close(pipefd[0]) || !expected_mask(0)) return 58;
    return 0;
}

static int threaded(const char *self) {
    sigset_t mask;
    sigemptyset(&mask);
    sigaddset(&mask, SIGTERM);
    if (pthread_sigmask(SIG_SETMASK, &mask, NULL)) return 50;
    pthread_t thread;
    if (pthread_create(&thread, NULL, sleeper, NULL)) return 51;
    pthread_mutex_lock(&gate);
    while (!waiting) pthread_cond_wait(&ready, &gate);
    int code = launch_while_waiting(strchr(self, '/') ? self : "/usr/bin/spawn-guest");
    finished = 1;
    pthread_cond_signal(&ready);
    pthread_mutex_unlock(&gate);
    void *result;
    if (pthread_join(thread, &result) || result) return 59;
    if (!code) puts("PASS posix_spawn with a waiting pthread, signal mask, redirected cat and no unreaped children");
    return code;
}

int main(int argc, char **argv) {
    if (argc == 2 && !strcmp(argv[1], "pipe")) return pipe_info();
    if (argc == 2 && !strcmp(argv[1], "signal")) return child_notifications();
    if (argc == 2 && !strcmp(argv[1], "spawn")) return launch();
    if (argc == 2 && !strcmp(argv[1], "threaded")) return threaded(argv[0]);
    if (argc == 2 && !strcmp(argv[1], "mask")) return expected_mask(1) ? 0 : 60;
    return 64;
}
