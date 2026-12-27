#define _GNU_SOURCE
#include <errno.h>
#include <linux/futex.h>
#include <signal.h>
#include <spawn.h>
#include <stdio.h>
#include <string.h>
#include <sys/syscall.h>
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

static int child_notifications(void) {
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
        int status;
        if (waitpid(child, &status, WNOHANG | WUNTRACED | WCONTINUED) != child ||
            !WIFEXITED(status) || WEXITSTATUS(status) != code || delivered != i + 1) return 36;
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

int main(int argc, char **argv) {
    if (argc == 2 && !strcmp(argv[1], "signal")) return child_notifications();
    if (argc == 2 && !strcmp(argv[1], "spawn")) return launch();
    return 64;
}
