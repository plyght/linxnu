import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from pty_bridge import PanelInput, Screen

START = b"\x1b[?1049h"
STOP = b"\x1b[?1049l"


def check(ok, message):
    if not ok:
        raise ValueError(message)


def update(screen, data):
    state = json.loads(screen.update(data))
    check(len(state) == 4 and state[:3] == [[], "", 0], "Grid leaked into Bash history")
    page = state[3]
    check(len(page["lines"]) == 24 and 0 <= page["row"] < 24, "Invalid terminal row count")
    check(all(s.isprintable() for s in page["lines"]), "Control bytes reached the screen")
    return page


def editor():
    screen = Screen()
    update(screen, b"linxnu> nano note\r\n" + START)
    data = (b"\x1b[1;24r\x1b(B\x1b[m\x1b[?1h\x1b=\x1b[?25l"
            b"\x1b[H\x1b[2J\x1b[7m  nano\x1b[m\x1b[23;14H^O Write Out\r\x1b[24d^X Exit"
            b"\r\x1b[2dFirst\r\x1b[3dLast\r\x1b[A")
    for byte in data:
        screen.update(bytes([byte]))
    page = update(screen, b"")
    check(not page["visible"] and page["application"], "Application mode or hidden cursor lost")
    check(all(len(line) == 80 for line in page["lines"]), "Wrong terminal width")
    check([line.rstrip() for line in page["lines"][:3]] == ["  nano", "First", "Last"], "Lost editor text")
    check(page["lines"][-2].index("^O") == 13 and page["lines"][-1].startswith("^X"), "Lost editor commands")
    page = update(screen, b"\x1b[?25hHi!First\rHi!")
    check(page["visible"] and (page["row"], page["column"]) == (1, 3), "Incorrect edit cursor")
    check(page["lines"][1].rstrip() == "Hi!First", "Incorrect line edit")
    page = update(screen, b"\x1b[3;5H\x1b7\x1b[22;1HWrite to File: note\x1b[K\x1b8")
    check(page["lines"][21].rstrip() == "Write to File: note" and (page["row"], page["column"]) == (2, 4),
          "Lost editor prompt or restored position")
    check(json.loads(screen.update(STOP + b"\x1b[?1l\x1b>\x1b[?2004llinxnu> ")) ==
          [["linxnu> nano note"], "linxnu> ", 8], "Bash prompt failed to return")
    check(json.loads(screen.update(b"echo 2\b42\b\x1b[C\b\x1b[K")) == [[], "linxnu> echo 4", 14],
          "Readline cursor mismatch after editor")
    for mode in (b"47", b"1047", b"1049"):
        prefix = b"\x1b[?" + mode
        page = update(screen, prefix + b"h")
        check(page["visible"] and not page["application"] and not any(s.strip() for s in page["lines"]),
              "New alternate screen inherited old content")
        check(json.loads(screen.update(prefix + b"l")) == [[], "linxnu> echo 4", 14], "Lost main buffer")


def edits():
    screen = Screen()
    page = update(screen, START + b"ABEF\x1b[3G\x1b[2@CD\x1b[2D\x1b[P\x1b[4hC\x1b[4l")
    check(page["lines"][0].rstrip() == "ABCDEF", "Insert or delete failed")
    page = update(screen, b"\x1b[2X\x1b[1K")
    check(page["lines"][0].rstrip() == "     F", "Erase characters or erase left failed")
    page = update(screen, b"\x1b[H1\r\n2\r\n3\r\n4\r\n5\x1b[2;4r\x1b[4;1H\n6")
    check([s[0] for s in page["lines"][:5]] == list("13465"), "Scroll region escaped margins")
    page = update(screen, b"\x1b[2;1H\x1bM7\x1b[3;1H\x1b[M8\x1b[L9")
    check([s[0] for s in page["lines"][:5]] == list("17985"), "Reverse index, insert or delete lines failed")
    page = update(screen, b"\x1b[?6h\x1b[1;3H#\x1b[999B\x1b[?1h\x1b[?1l")
    check(page["lines"][1][2] == "#" and page["row"] == 3 and not page["application"], "Origin mode")
    page = update(screen, b"\x1b[?6l\x1b[r\x1b[2J\x1b[H" + b"x" * 80 + b"y\x1b[2b")
    check(page["lines"][0] == "x" * 80 and page["lines"][1].rstrip() == "yyy", "Delayed wrap or repeat")
    page = update(screen, b"\x1b[?7l\x1b[24;80Hxy")
    check(page["lines"][-1][-1] == "y" and page["lines"][0] == "x" * 80, "Ignored wrap mode")


def text():
    screen = Screen()
    screen.update(START)
    for byte in "é中e\u0301🙂".encode():
        screen.update(bytes([byte]))
    page = update(screen, b"")
    check(page["lines"][0].rstrip() == "é中e\u0301🙂" and page["column"] == 6, "Split UTF-8 or UTF-16 cursor")
    page = update(screen, b"\x1b[4G")
    check(page["column"] == 2, "Wide character occupied one cell")
    page = update(screen, b"\x1b[3Gx\x1b[6G\x1b[X")
    check(page["lines"][0].rstrip() == "é xe\u0301", "Partial wide character survived overwrite")
    page = update(screen, b"\x1b[H\x1b[2Jz" + "\u0301".encode() * 10000)
    check(len(page["lines"][0].rstrip()) <= 8, "Unbounded combining characters")
    page = update(screen, b"\x1b[H\x1b[2JA\x1b]52;c;ignore\x1b[?1049l\x07B\x1bPignored\x1b")
    page = update(screen, b"\\C\x1b_ignore\x1b\\D\x1b[" + b"9" * 1024 + b"HE")
    check(page["lines"][0].rstrip() == "ABCDE" and page["column"] == 5, "Leaked terminal controls")
    page = update(screen, b"\x1b[999999999;999999999H\x1b[999999999@Y\x1b[999999999P")
    check(page["row"] == 23 and page["column"] == 79 and len(page["lines"][-1]) == 80, "Position overflow")


def geometry():
    master, slave = os.openpty()
    try:
        screen = Screen()
        parser = PanelInput()
        update(screen, START + b"\x1b[1;42H" + "中".encode() + b"\x1b[24;80H")
        keys = b"".join(parser.feed(bytes([c]), master, screen)
                        for c in b'[14,42]\n"\\u001bOB"\n"\\r"\n')
        check(keys == b"\x1bOB\r" and os.get_terminal_size(slave) == (42, 14), "PTY size or input mismatch")
        page = json.loads(screen.update(b""))[3]
        check(len(page["lines"]) == 14 and page["width"] == 42 and not page["lines"][0].strip() and
              (page["row"], page["column"]) == (13, 41), "Cursor or split wide character after shrinking")
        check(parser.feed(b'[36,100]\n"ab"\n"cd"\n', master, screen) == b"abcd", "Combined input dropped")
        screen.update(STOP)
        page = json.loads(screen.update(START + b"\x1b[36;100Hz"))[3]
        check(len(page["lines"]) == 36 and page["lines"][-1].endswith("z"), "Editor lost the new PTY dimensions")
        for bad in (b"[11,80]\n", b"[72,193]\n", b"[true,40]\n", b"null\n", b"a" * 32769):
            try:
                PanelInput().feed(bad, master, screen)
            except ValueError:
                continue
            raise ValueError("Invalid panel request accepted")
        check(os.get_terminal_size(slave) == (100, 36), "Bad request changed PTY geometry")
    finally:
        os.close(master)
        os.close(slave)


if __name__ == "__main__":
    editor()
    edits()
    text()
    geometry()
    print("PASS alternate-screen editing, scrolling, Unicode, bounded control sequences and Bash return")
