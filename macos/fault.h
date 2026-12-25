#include <sys/ucontext.h>

static void fault_write(const char *text) {
    size_t length = 0;
    while (text[length]) ++length;
    ssize_t sent = write(STDERR_FILENO, text, length);
    (void)sent;
}

static void fault_number(word n) {
    char buffer[19] = "0x0000000000000000";
    for (int i = 17; i >= 2; --i, n >>= 4) buffer[i] = "0123456789abcdef"[n & 15];
    fault_write(buffer);
}

static void fault_location(const char *label, word address) {
    fault_write(label);
    for (word i = 0; i < glibc_initial; ++i) {
        const struct mapped_image *m = &images[i];
        if (address >= m->text && address < m->text_end) {
            fault_write(m->spec->name);
            fault_write("+");
            fault_number(address - m->text);
            return;
        }
        if (address >= m->data && address < m->mem_end) {
            fault_write(m->spec->name);
            fault_write(" data+");
            fault_number(address - m->data);
            return;
        }
    }
    fault_write("external offset within 16K page ");
    fault_number(address & (PAGE - 1));
}

static void fault_report(int number, siginfo_t *info, void *context) {
    ucontext_t *u = context;
#ifdef __APPLE__
    word pc = u->uc_mcontext->__ss.__pc;
    word lr = u->uc_mcontext->__ss.__lr;
    word sp = u->uc_mcontext->__ss.__sp;
#else
    word pc = u->uc_mcontext.pc;
    word lr = u->uc_mcontext.regs[30];
    word sp = u->uc_mcontext.sp;
#endif
    fault_write("Hosted process signal ");
    fault_number((word)number);
    fault_write(" code ");
    fault_number((word)info->si_code);
    fault_location(" pc ", pc);
    fault_location(" caller ", lr);
    fault_location(" address ", (word)info->si_addr);
    fault_write(" stack mod 16 ");
    fault_number(sp & 15);
    fault_write("\n");
    _exit(128 + number);
}

static int fault_start(void) {
    const int numbers[] = {SIGBUS, SIGSEGV, SIGILL, SIGTRAP};
    struct sigaction report = {0};
    report.sa_flags = SA_SIGINFO;
    report.sa_sigaction = fault_report;
    sigfillset(&report.sa_mask);
    for (size_t i = 0; i < sizeof numbers / sizeof *numbers; ++i) {
        struct sigaction current;
        if (sigaction(numbers[i], NULL, &current)) return 0;
        if (current.sa_handler == SIG_DFL && sigaction(numbers[i], &report, NULL)) return 0;
    }
    return 1;
}
