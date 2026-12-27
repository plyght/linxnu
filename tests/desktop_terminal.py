import json
import os
import sys
import tempfile
import termios
import time
from pathlib import Path

from desktop_commands import KEYS, captures, dismiss, locked, output_rows, send_input, type_line
from pty_bridge import Screen, terminal_socket
from session import command_terminal, desktop, root_image, shared_root
from volumes import digest
from wayland_text import text_selection
from winit import require, same_text_pixels


def same_line(left, right):
    return len(left) == len(right) and bool(left) and same_text_pixels(b"".join(left), b"".join(right))


class Transcript(Screen):
    def __init__(self):
        super().__init__()
        self.text = ()
        self.prompt = ""
        self.page = None

    def update(self, data):
        encoded = super().update(data)
        rows, line, _, *extra = json.loads(encoded)
        self.page = extra[0] if extra else None
        self.text = (*self.text, *rows)[-16:]
        self.prompt = line
        return encoded


def check_screen():
    pixel = bytes.fromhex("ffe7dcff")
    rounded = bytes.fromhex("fee8dbff")
    require(same_line([pixel], [rounded]) and same_line([rounded], [pixel]), "Text rounding")
    for changed in (b"", pixel + pixel, bytes.fromhex("fde7dcff"), bytes.fromhex("ffe7dcfe")):
        require(not same_line([pixel], [changed]), "Changed glyph, opacity or geometry accepted")
    require(not same_line([pixel * 5], [rounded * 5]), "Widespread text changes accepted")
    display = Screen()
    text = json.loads(display.update(b"test\b \bX\r\nabc\r1\x1b[K\n\x1b[31mplain\x1b[0m"))
    require(text == [["tesX", "1"], "plain", 5], "Terminal cursor and formatting")
    display.update(b"\r\n\xc3")
    require(json.loads(display.update(b"\xa9")) == [[], "é", 1], "Split UTF-8 character")
    require(len(json.loads(display.update(b"\n" * 600))[0]) == 512, "Unbounded terminal update")


def press(seat, *codes):
    send_input(seat, [(1, key, state) for key in codes for state in (1, 0)])


def exercise(cwd, frames, errors, path, image, compositor, panel, bash):
    with shared_root(bash, image, cwd, errors) as root, desktop(
            compositor, cwd, None, frames, errors, root=root) as (session, niri):
        stream = captures(frames, niri)
        dismiss(session, stream, next(stream))
        transcript = Transcript()
        with command_terminal(bash, root, cwd, errors) as (terminal, shell), terminal_socket(
                terminal, screen=transcript, panel=True) as client, session.connection() as ipc:
            fd = terminal.fileno()
            channels = {"niri": ipc, "terminal": client}
            with session.application(panel, shell=True, channels=channels) as qs:
                client.close()
                ipc.close()

                def wait(description, ready, *, editor=False):
                    deadline = time.monotonic() + 50
                    for frame in stream:
                        rows = output_rows(frame, top=90, bottom=744) if editor else output_rows(frame)
                        require(time.monotonic() < deadline and shell.poll() is None and qs.poll() is None,
                                f"Missing {description}, saw {len(rows)} rows, PTY {transcript.text!r}, "
                                f"screen {transcript.page!r}")
                        if ready(rows):
                            print(f"PASS {description}", flush=True)
                            return rows

                wait("interactive Bash prompt", lambda rows: len(rows) == 1 and 5 <= len(rows[0]) <= 24
                     and os.tcgetpgrp(fd) == shell.pid)
                window, = session.request("Windows")["Windows"]
                require(window["title"] == "Bash" and window["is_focused"], "Interactive Bash lacks focus")
                locked(path)
                with text_selection(session) as clipboard:
                    paste = [(1, key, 1) for key in (29, 42, KEYS["v"])]
                    paste += [(1, key, 0) for key in (KEYS["v"], 42, 29)]
                    clipboard.offer(b"echo a\necho b")
                    send_input(session.seat, paste)
                    press(session.seat, *(KEYS[c] for c in "echo "))
                    wait("refused multiline terminal paste", lambda rows: len(rows) == 1 and
                         transcript.prompt == "linxnu> echo ")
                    clipboard.offer(b"2")
                    send_input(session.seat, paste)
                    wait("single line at the prompt before Enter", lambda rows: len(rows) == 1 and
                         transcript.prompt == "linxnu> echo 2")
                press(session.seat, 105, KEYS["4"], 106, 28)
                wait("Readline cursor edit", lambda rows: len(rows) == 3 and transcript.text[-1:] == ("42",))
                press(session.seat, 103, 28)
                history = wait("Readline history", lambda rows: len(rows) == 5 and
                               transcript.text[-4:] == ("linxnu> echo 42", "42") * 2 and
                               same_line(rows[0], rows[2]) and same_line(rows[1], rows[3]))
                value = history[1]
                type_line(session.seat, "read -p Ask answer; echo $answer")
                wait("read input mode", lambda rows: len(rows) >= 6 and transcript.prompt == "Ask"
                     and termios.tcgetattr(fd)[3] & termios.ICANON)
                type_line(session.seat, "42")
                wait("read result", lambda rows: len(rows) == 8 and same_line(rows[6], value))
                require(transcript.text[-2:] == ("Ask42", "42"), f"Unexpected read result {transcript.text!r}")
                type_line(session.seat, "tee")
                wait("foreground Linux command", lambda rows: os.tcgetpgrp(fd) != shell.pid)
                foreground = os.tcgetpgrp(fd)
                require(foreground > 0 and os.getsid(foreground) == shell.pid, "Foreign foreground group")
                type_line(session.seat, "42")
                wait("TTY echo and Linux tee output", lambda rows: len(rows) == 10 and
                     transcript.text[-2:] == ("42", "42") and all(same_line(row, value) for row in rows[-2:]))
                send_input(session.seat, ((1, 29, 1), (1, 46, 1), (1, 46, 0), (1, 29, 0)))
                wait("Ctrl-C returned to Bash", lambda rows: len(rows) >= 11 and os.tcgetpgrp(fd) == shell.pid)
                type_line(session.seat, "echo $?; echo 130; seq 42 42")
                wait("status 130 and next command", lambda rows: len(rows) >= 15 and
                     transcript.text[-3:] == ("130", "130", "42") and same_line(rows[-4], rows[-3]) and
                     not same_line(rows[-3], value) and same_line(rows[-2], value))

                def editor_line(text):
                    return transcript.page and any(text in row for row in transcript.page["lines"])

                type_line(session.seat, "mg -n /tmp/grid")
                wait("Mg in the Bash panel", lambda rows: len(rows) == 2 and editor_line("Mg: grid") and
                     os.get_terminal_size(fd) == (transcript.page["width"], len(transcript.page["lines"])) and
                     transcript.page["width"] != 80, editor=True)
                type_line(session.seat, "first")
                type_line(session.seat, "second")
                press(session.seat, 103, KEYS["2"])
                wait("editor cursor input", lambda rows: len(rows) == 3 and editor_line("2second") and
                     editor_line("first") and transcript.page["row"] == 1 and transcript.page["column"] == 1,
                     editor=True)
                send_input(session.seat, [(1, 29, 1), *((1, KEYS[c], value) for c in "xs" for value in (1, 0)),
                                          (1, 29, 0)])
                wait("write to the Linux file", lambda rows: len(rows) == 4 and editor_line("Wrote /tmp/grid"),
                     editor=True)
                send_input(session.seat, [(1, 29, 1), *((1, KEYS[c], value) for c in "xc" for value in (1, 0)),
                                          (1, 29, 0)])
                wait("terminal restored", lambda rows: transcript.page is None and transcript.prompt == "linxnu> "
                     and os.tcgetpgrp(fd) == shell.pid and len(rows) >= 10)
                type_line(session.seat, 'test "$(cat /tmp/grid)" = $\'first\\n2second\' && exit 0; exit 1')
                require(shell.wait(timeout=30) == 0, "Interactive shell failed to exit")
                require(niri.poll() is None and qs.poll() is None, "Shell exit stopped the desktop")
        require(session.request("Windows") == {"Windows": []}, "Bash window survived Quickshell")
        locked(path)


def run(path, *args):
    require(len(args) >= 3, "Expected Niri, Quickshell and Bash executables")
    commands = [[*args[:-3], Path(binary).resolve()] for binary in args[-3:]]
    with tempfile.TemporaryDirectory() as cwd, tempfile.TemporaryFile() as frames, tempfile.TemporaryFile() as errors:
        with root_image(path) as image:
            before = digest(path)
            try:
                exercise(cwd, frames, errors, path, image, *commands)
            finally:
                errors.seek(0)
                log = errors.read(16384)
                sys.stderr.buffer.write(log)
        require(not os.listdir(cwd) and before == digest(path), "Terminal changed the root or host")
        require(log.count(b" unmounted, ") == 1 and b"WARN scene" not in log, "Desktop shutdown failed")
    print("PASS interactive desktop terminal, one clean Linux unmount")


if __name__ == "__main__":
    check_screen()
    run(Path(sys.argv[1]), *sys.argv[2:])
