import codecs
import contextlib
import errno
import fcntl
import json
import os
import select
import socket
import struct
import termios
import threading
import unicodedata
from collections import deque
from concurrent.futures import ThreadPoolExecutor

from session import command_terminal


def _offset(text):
    return len(text.encode("utf-16-le")) // 2


class _Grid:
    def __init__(self, height, width):
        self.width, self.height = width, height
        self.lines = [[" "] * self.width for _ in range(self.height)]
        self.row = self.col = self.top = 0
        self.bottom = self.height - 1
        self.saved = (0, 0)
        self.visible = self.autowrap = True
        self.application = self.insert = self.origin = self.wrap = False
        self.previous = " "

    def snapshot(self):
        line = self.lines[self.row]
        col = self.col if line[self.col] else self.col - 1
        return dict(lines=["".join(row) for row in self.lines], row=self.row, column=_offset("".join(line[:col])),
                    visible=self.visible, application=self.application, width=self.width)

    def resize(self, height, width):
        del self.lines[height:]
        for row in self.lines:
            if width < self.width and not row[width]:
                row[width - 1] = " "
            row[width:] = []
            row.extend([" "] * (width - len(row)))
        self.lines.extend([" "] * width for _ in range(height - len(self.lines)))
        self.height, self.width = height, width
        self.top, self.bottom = 0, height - 1
        self.move(self.row, self.col)

    def move(self, row, col):
        lo, hi = (self.top, self.bottom) if self.origin else (0, self.height - 1)
        self.row = min(hi, max(lo, row))
        self.col = min(self.width - 1, max(0, col))
        self.wrap = False

    def scroll(self, start, count):
        end = self.bottom + 1
        n = min(abs(count), end - start)
        blank = [[" "] * self.width for _ in range(n)]
        if count > 0:
            self.lines[start:end] = self.lines[start + n:end] + blank
        else:
            self.lines[start:end] = blank + self.lines[start:end - n]

    def index(self, step):
        self.wrap = False
        if self.row == (self.bottom if step == 1 else self.top):
            self.scroll(self.top, step)
        else:
            self.move(self.row + step, self.col)

    def split(self, edge):
        line = self.lines[self.row]
        if 0 < edge < self.width and not line[edge]:
            line[edge - 1:edge + 1] = [" ", " "]

    def replace(self, start, end, cells=None):
        self.split(start)
        self.split(end)
        self.lines[self.row][start:end] = [" "] * (end - start) if cells is None else cells

    def shift(self, count, insert):
        line = self.lines[self.row]
        n = min(count, self.width - self.col)
        self.split(self.col)
        if insert:
            self.split(self.width - n)
            line[self.col:] = [" "] * n + line[self.col:self.width - n]
        else:
            self.split(self.col + n)
            line[self.col:] = line[self.col + n:] + [" "] * n

    def write(self, char):
        if unicodedata.category(char) in ("Mn", "Me"):
            line = self.lines[self.row]
            i = self.col if self.wrap else self.col - 1
            if i >= 0 and not line[i]:
                i -= 1
            if i >= 0 and len(line[i]) < 8:
                line[i] += char
            return
        n = 2 if unicodedata.east_asian_width(char) in ("W", "F") else 1
        if self.wrap or self.col + n > self.width:
            if not self.autowrap:
                return
            self.col = 0
            self.index(1)
        if self.insert:
            self.shift(n, True)
        self.replace(self.col, self.col + n, [char, ""] if n == 2 else [char])
        self.previous = char
        self.col += n
        if self.col == self.width:
            self.col -= 1
            self.wrap = self.autowrap

    def character(self, char):
        if char in "\n\v\f":
            self.index(1)
        elif char == "\r":
            self.move(self.row, 0)
        elif char == "\b":
            self.move(self.row, self.col - 1)
        elif char == "\t":
            self.move(self.row, (self.col + 8) & ~7)
        elif char.isprintable():
            self.write(char)

    def erase(self, kind, mode):
        if mode not in (0, 1, 2):
            return
        self.replace(self.col if mode == 0 else 0, self.col + 1 if mode == 1 else self.width)
        if kind == "J":
            for i in range(self.height):
                if (i < self.row and mode != 0) or (i > self.row and mode != 1):
                    self.lines[i] = [" "] * self.width

    def control(self, code, args):
        a = args[0]
        b = args[1] if len(args) > 1 else 0
        n = min(max(self.width, self.height), a or 1)
        home = self.top if self.origin else 0
        if code in "Hf":
            self.move(home + (a or 1) - 1, (b or 1) - 1)
        elif code == "d":
            self.move(home + (a or 1) - 1, self.col)
        elif code in "G`":
            self.move(self.row, n - 1)
        elif code in "ABeEF":
            row = self.row + (n if code in "BeE" else -n)
            if self.top <= self.row <= self.bottom:
                row = min(self.bottom, max(self.top, row))
            self.move(row, 0 if code in "EF" else self.col)
        elif code in "CaD":
            self.move(self.row, self.col + (-n if code == "D" else n))
        elif code in "IZ":
            stop = self.col // 8 + n if code == "I" else (self.col + 7) // 8 - n
            self.move(self.row, stop * 8)
        elif code in "KJ":
            self.erase(code, a)
        elif code == "X":
            self.replace(self.col, min(self.col + n, self.width))
        elif code in "@P":
            self.shift(n, code == "@")
        elif code in "LM" and self.top <= self.row <= self.bottom:
            self.scroll(self.row, -n if code == "L" else n)
            self.move(self.row, 0)
        elif code in "ST":
            self.scroll(self.top, n if code == "S" else -n)
        elif code == "r" and (a or 1) < (b or self.height) <= self.height:
            self.top, self.bottom = (a or 1) - 1, (b or self.height) - 1
            self.move(self.top if self.origin else 0, 0)
        elif code == "b":
            for _ in range(n):
                self.write(self.previous)
        elif code == "s":
            self.saved = self.row, self.col
        elif code == "u":
            self.move(*self.saved)
        elif code in "hl" and 4 in args:
            self.insert = code == "h"


class Screen:
    def __init__(self):
        self.size = (24, 80)
        self.decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self.line = []
        self.cursor = 0
        self.escape = ""
        self.params = ""
        self.escaped_end = False
        self.grid = None
        self.complete = deque(maxlen=512)

    def resize(self, fd, height, width):
        if not (12 <= height <= 72 and 40 <= width <= 192):
            raise ValueError("Invalid panel geometry")
        if self.size != (height, width):
            fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", height, width, 0, 0))
            self.size = (height, width)
            if self.grid:
                self.grid.resize(height, width)

    def mode(self, number, active):
        if number in (47, 1047, 1049):
            if not active:
                self.grid = None
            elif self.grid is None:
                self.grid = _Grid(*self.size)
        elif self.grid:
            if number == 1:
                self.grid.application = active
            elif number == 25:
                self.grid.visible = active
            elif number == 7:
                self.grid.autowrap = active
                self.grid.wrap = False
            elif number == 6:
                self.grid.origin = active
                self.grid.move(self.grid.top if active else 0, 0)

    def csi(self, code):
        private = self.params.startswith("?")
        raw = self.params[1:] if private else self.params
        if any(ch not in "0123456789;" for ch in raw):
            return
        args = [int(part or 0) for part in raw.split(";")]
        if private:
            if code in "hl":
                for number in args:
                    self.mode(number, code == "h")
        elif self.grid:
            self.grid.control(code, args)
        elif code in "CDG":
            n = args[0] or 1
            index = n - 1 if code == "G" else self.cursor + (n if code == "C" else -n)
            self.cursor = min(len(self.line), max(0, index))
        elif code == "P":
            del self.line[self.cursor:self.cursor + (args[0] or 1)]
        elif code == "@":
            self.line[self.cursor:self.cursor] = [" "] * min(8192 - len(self.line), args[0] or 1)
        elif code == "K" and args[0] in (0, 1, 2):
            if args[0] != 1:
                del self.line[self.cursor:]
            if args[0]:
                end = min(len(self.line), self.cursor + 1)
                self.line[:end] = [" "] * end

    def consumed(self, char):
        if char in "\x18\x1a\x9c":
            self.escape = ""
        elif self.escape in ("string", "osc"):
            if (self.escape == "osc" and char == "\a") or (self.escaped_end and char == "\\"):
                self.escape = ""
            self.escaped_end = char == "\x1b"
        elif char == "\x1b":
            self.escape = "esc"
        elif char == "\x9b" or (self.escape == "esc" and char == "["):
            self.escape = "csi"
            self.params = ""
        elif char in "\x90\x98\x9d\x9e\x9f" or (self.escape == "esc" and char in "PX]^_"):
            self.escape = "osc" if char in "]\x9d" else "string"
            self.escaped_end = False
        elif self.escape == "esc":
            self.escape = "intermediate" if " " <= char <= "/" else ""
            if char == "c":
                self.grid = None
                self.line.clear()
                self.cursor = 0
            elif self.grid:
                if char in "78":
                    self.grid.control("s" if char == "7" else "u", [0])
                elif char in "DME":
                    if char == "E":
                        self.grid.col = 0
                    self.grid.index(-1 if char == "M" else 1)
        elif self.escape == "intermediate":
            if not " " <= char <= "/":
                self.escape = ""
        elif self.escape in ("csi", "skip"):
            if "@" <= char <= "~":
                if self.escape == "csi":
                    self.csi(char)
                self.escape = ""
            elif len(self.params) >= 128 or not " " <= char <= "?":
                self.escape = "skip"
            elif self.escape == "csi":
                self.params += char
        else:
            return False
        return True

    def update(self, data):
        for char in self.decoder.decode(data):
            if self.consumed(char):
                continue
            if self.grid:
                self.grid.character(char)
                continue
            if char == "\n":
                self.complete.append("".join(self.line))
                self.line.clear()
                self.cursor = 0
            elif char == "\r":
                self.cursor = 0
            elif char == "\b":
                self.cursor = max(0, self.cursor - 1)
            elif char == "\t":
                self.cursor = (self.cursor + 8) & ~7
                if self.cursor > len(self.line):
                    self.line.extend(" " * (self.cursor - len(self.line)))
            elif char.isprintable():
                if self.cursor == len(self.line):
                    self.line.append(char)
                else:
                    self.line[self.cursor] = char
                self.cursor += 1
            if self.cursor >= 8192:
                self.complete.append("".join(self.line))
                self.line.clear()
                self.cursor = 0
        if self.grid:
            update = [[], "", 0, self.grid.snapshot()]
        else:
            line = "".join(self.line)
            update = [list(self.complete), line, _offset(line[:self.cursor])]
            self.complete.clear()
        return json.dumps(update, separators=(",", ":")).encode() + b"\n"


class PanelInput:
    def __init__(self):
        self.buffer = bytearray()

    def feed(self, data, fd, screen):
        self.buffer.extend(data)
        keys = bytearray()
        while True:
            end = self.buffer.find(b"\n")
            if end > 32768 or end < 0 and len(self.buffer) > 32768:
                raise ValueError("Oversized terminal request")
            if end < 0:
                return bytes(keys)
            request = json.loads(self.buffer[:end])
            del self.buffer[:end + 1]
            if isinstance(request, str) and 0 < len(request) <= 4095:
                keys.extend(request.encode())
            elif isinstance(request, list) and len(request) == 2 and all(type(n) is int for n in request):
                screen.resize(fd, *request)
            else:
                raise ValueError("Invalid terminal request")


def relay(terminal, channel, closed, screen, panel):
    fd = terminal.fileno()
    os.set_blocking(fd, False)
    channel.setblocking(False)
    parser = PanelInput() if panel else None
    pending = {channel: b"", fd: b""}
    try:
        while not closed.is_set():
            readers = [] if pending[fd] else [channel]
            if not pending[channel]:
                readers.append(fd)
            writers = [key for key, data in pending.items() if data]
            reads, writes, _ = select.select(readers, writers, [], 0.2)
            for item in reads:
                try:
                    data = channel.recv(4096) if item is channel else os.read(fd, 4096)
                except BlockingIOError:
                    continue
                if not data:
                    return
                if item is channel:
                    pending[fd] = parser.feed(data, fd, screen) if parser else data
                else:
                    pending[channel] = screen.update(data)
            for item in writes:
                try:
                    used = channel.send(pending[item]) if item is channel else os.write(fd, pending[item])
                except BlockingIOError:
                    continue
                if not used:
                    return
                pending[item] = pending[item][used:]
    except OSError as error:
        if error.errno not in (errno.EIO, errno.ECONNRESET, errno.EPIPE):
            raise
    finally:
        channel.close()


@contextlib.contextmanager
def terminal_socket(terminal, *, screen=None, panel=False):
    client, server = socket.socketpair()
    with client, server, ThreadPoolExecutor(max_workers=1) as pool:
        closed = threading.Event()
        job = pool.submit(relay, terminal, server, closed, Screen() if screen is None else screen, panel)
        try:
            yield client
        finally:
            closed.set()
            job.result(timeout=5)


@contextlib.contextmanager
def terminal_stream(command, root, cwd, errors, *, bus=None, compositor=None, panel=False):
    with command_terminal(command, root, cwd, errors, bus=bus, compositor=compositor) as (terminal, shell), \
            terminal_socket(terminal, panel=panel) as client:
        yield client, shell
