#include "../macos/session.h"
#include <assert.h>
#include <stdio.h>

static void accept_script(const char *data, const char *shell, const char *argument, const char *alias) {
    struct script_command command;
    assert(session_script_header((const unsigned char *)data, strlen(data), &command));
    assert(!strcmp(command.interpreter, shell) && !strcmp(command.argument, argument) && !command.path[0]);
    const char *resolved = session_python_alias(&command);
    assert(alias ? resolved && !strcmp(resolved, alias) : !resolved);
}

int main(void) {
    accept_script("#!/bin/sh -\n", "/bin/sh", "-", NULL);
    accept_script("#! \t/usr/bin/bash\t-eu \n", "/usr/bin/bash", "-eu", NULL);
    accept_script("#!/usr/bin/sh\n", "/usr/bin/sh", "", NULL);
    accept_script("#!/bin/bash\n", "/bin/bash", "", NULL);
    accept_script("#!/usr/bin/env bash\n", "/usr/bin/env", "bash", NULL);
    accept_script("#!/usr/bin/env sh\n", "/usr/bin/env", "sh", NULL);
    accept_script("#!/usr/bin/python3.14\n", "/usr/bin/python3.14", "", NULL);
    accept_script("#!/usr/bin/python\n", "/usr/bin/python", "", "/usr/bin/python");
    accept_script("#!/usr/bin/python3\n", "/usr/bin/python3", "", "/usr/bin/python3");
    accept_script("#!/usr/bin/env python\n", "/usr/bin/env", "python", "/usr/bin/python");
    accept_script("#!/usr/bin/env python3\n", "/usr/bin/env", "python3", "/usr/bin/python3");
    accept_script("#! \t/usr/bin/env\tpython3 \n", "/usr/bin/env", "python3", "/usr/bin/python3");
    const char *invalid[] = {
        "", "#", "#!", "#! \t\n", "#!/bin/bash", "#!/bin/sh\r\n", "#!/bin/sh -c\n",
        "#!/bin/sh -s\n", "#!/bin/sh -e -u\n", "#!/tmp/bash\n", "#!/usr/bin/env\n",
        "#!/usr/bin/env -S bash\n", "#!/usr/bin/env zsh\n", "#!/bin/bash -eeeeeeeeeeeeeeee\n",
        "#!/bin/python3.14\n", "#!/bin/python3\n", "#!/usr/bin/python3.14 -m\n",
        "#!/usr/bin/python -c\n", "#!/usr/bin/python3 -ISB\n", "#!/usr/bin/python3.13\n",
        "#!/usr/bin/python2\n", "#!/usr/bin/python3\r\n", "#!/usr/bin/env -S python\n",
        "#!/usr/bin/env python -m\n", "#!/usr/bin/env python3 -c\n", "#!/usr/bin/env /usr/bin/python\n",
        "#!/usr/bin/python3.14 -c\n", "#!/usr/bin/env python3.14\n", "#!/usr/bin/python3.14x\n"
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
    puts("PASS bounded shell and Python script interpreters, option parsing and malformed header rejection");
    return 0;
}
