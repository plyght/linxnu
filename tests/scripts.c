#include "../macos/session.h"
#include <assert.h>
#include <stdio.h>

static void accept_script(const char *data, const char *shell, const char *argument) {
    struct script_command command;
    assert(session_script_header((const unsigned char *)data, strlen(data), &command));
    assert(!strcmp(command.interpreter, shell) && !strcmp(command.argument, argument) && !command.path[0]);
}

int main(void) {
    accept_script("#!/bin/sh -\n", "/bin/sh", "-");
    accept_script("#! \t/usr/bin/bash\t-eu \n", "/usr/bin/bash", "-eu");
    accept_script("#!/usr/bin/sh\n", "/usr/bin/sh", "");
    accept_script("#!/bin/bash\n", "/bin/bash", "");
    accept_script("#!/usr/bin/env bash\n", "/usr/bin/env", "bash");
    accept_script("#!/usr/bin/env sh\n", "/usr/bin/env", "sh");
    const char *invalid[] = {
        "", "#", "#!", "#! \t\n", "#!/bin/bash", "#!/bin/sh\r\n", "#!/bin/sh -c\n",
        "#!/bin/sh -s\n", "#!/bin/sh -e -u\n", "#!/tmp/bash\n", "#!/usr/bin/env\n",
        "#!/usr/bin/env -S bash\n", "#!/usr/bin/env zsh\n", "#!/bin/bash -eeeeeeeeeeeeeeee\n"
    };
    struct script_command command;
    for (size_t i = 0; i < sizeof invalid / sizeof *invalid; ++i)
        assert(!session_script_header((const unsigned char *)invalid[i], strlen(invalid[i]), &command));
    const unsigned char embedded[] = "#!/bin/sh\0arg\n";
    assert(!session_script_header(embedded, sizeof embedded - 1, &command));
    unsigned char line[257];
    memset(line, ' ', sizeof line);
    memcpy(line, "#!/bin/sh", 9);
    line[256] = '\n';
    assert(!session_script_header(line, sizeof line, &command));
    line[255] = '\n';
    assert(session_script_header(line, sizeof line, &command));
    puts("PASS bounded shell script interpreters, option parsing and malformed header rejection");
    return 0;
}
