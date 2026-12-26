import codecs
import contextlib
import errno
import json
import os
import select
import socket
import threading
from concurrent.futures import ThreadPoolExecutor

from session import command_terminal


class Screen:
    def __init__(self):
        self.decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self.line = []
        self.cursor = 0
        self.escape = ""

    def update(self, data):
        complete = []
        for char in self.decoder.decode(data):
            if self.escape:
                if self.escape == "\x1b" and char in "[]":
                    self.escape = char
                elif self.escape == "]":
                    if char in "\a\x1b":
                        self.escape = ""
                elif self.escape == "[" and not "@" <= char <= "~":
                    continue
                else:
                    if self.escape == "[" and char == "K":
                        del self.line[self.cursor:]
                    self.escape = ""
            elif char == "\x1b":
                self.escape = char
            elif char == "\n":
                complete.append("".join(self.line))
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
                complete.append("".join(self.line))
                self.line.clear()
                self.cursor = 0
        line = "".join(self.line)
        position = len(line[:self.cursor].encode("utf-16-le")) // 2
        return json.dumps([complete[-512:], line, position], separators=(",", ":")).encode() + b"\n"


def relay(terminal, channel, closed, screen):
    fd = terminal.fileno()
    os.set_blocking(fd, False)
    channel.setblocking(False)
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
                    pending[fd] = data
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
def terminal_socket(terminal, *, screen=None):
    client, server = socket.socketpair()
    with client, server, ThreadPoolExecutor(max_workers=1) as pool:
        closed = threading.Event()
        job = pool.submit(relay, terminal, server, closed, Screen() if screen is None else screen)
        try:
            yield client
        finally:
            closed.set()
            job.result(timeout=5)


@contextlib.contextmanager
def terminal_stream(command, root, cwd, errors, *, bus=None, compositor=None):
    with command_terminal(command, root, cwd, errors, bus=bus, compositor=compositor) as (terminal, shell), \
            terminal_socket(terminal) as client:
        yield client, shell
