import contextlib
import socket
import sqlite3
import tempfile
import time
from pathlib import Path

from applications import fork_connection
from home_files import Info
from session import command_stream, filesystem_request
from shared_root import CWD, call
from winit import require

TAGS = b"/home/linxnu/.local/share/nautilus/tags/meta.db"
DATABASE = b"/home/linxnu/notes.db"
CLI = b"exec /usr/bin/sqlite3 -batch -bail -init /dev/null "


@contextlib.contextmanager
def client(root, command, cwd, errors):
    with fork_connection(root.shell) as peer, command_stream(
            command, root._replace(shell=peer), cwd, errors) as pair:
        pair[0].settimeout(30)
        yield pair


def finish(stream, process, line):
    stream.sendall(line + b"\n")
    stream.shutdown(socket.SHUT_WR)
    with stream.makefile("rb") as output:
        data = output.read(8192)
    return process.wait(timeout=20), data


def uncommitted(peer):
    fd, _ = filesystem_request(peer, 56, CWD, 0, body=b"/tmp/transaction-ready\0")
    if fd == -2:
        return False
    require(fd >= 0, "Could not open the writer's transaction marker")
    try:
        count, data = filesystem_request(peer, 63, fd, 16, limit=16)
        require(count == len(data), "Could not read the transaction marker")
        return data == b"42\n"
    finally:
        call(peer, 57, fd)


def transaction(root, command, cwd, errors):
    call(root.shell, 437, CWD, 0o4000, 5, DATABASE + b"\0", expected=-2)
    with client(root, command, cwd, errors) as (stream, writer):
        stream.sendall(CLI + b"-cmd 'PRAGMA journal_mode=WAL; CREATE TABLE notes (value INTEGER); "
                       b"INSERT INTO notes VALUES (41); BEGIN IMMEDIATE; UPDATE notes SET value=42;' "
                       b"-cmd '.once /tmp/transaction-ready' -cmd 'SELECT value FROM notes;' " + DATABASE + b"\n")
        deadline = time.monotonic() + 30
        while not uncommitted(root.shell):
            require(time.monotonic() < deadline and writer.poll() is None, "SQLite writer did not start a transaction")
            time.sleep(0.04)
        with client(root, command, cwd, errors) as reader:
            query = CLI + b"-readonly " + DATABASE + b" 'SELECT value FROM notes; PRAGMA integrity_check;'"
            require(finish(*reader, query) == (0, b"41\nok\n"), "SQLite reader saw the uncommitted update")
        with client(root, command, cwd, errors) as competing:
            query = CLI + DATABASE + b" 'BEGIN IMMEDIATE; UPDATE notes SET value=3; COMMIT;'"
            code, output = finish(*competing, query)
            require(code == 1 and b"database is locked" in output, "A second SQLite writer failed to report contention")
        require(finish(stream, writer, b"COMMIT; SELECT value FROM notes; PRAGMA integrity_check;") ==
                (0, b"wal\n42\nok\n"), "SQLite writer did not commit cleanly")
    print("PASS installed SQLite reader saw 41, concurrent writer blocked, original writer committed 42", flush=True)


@contextlib.contextmanager
def database(peer, name):
    for suffix in (b"-journal", b"-wal", b"-shm"):
        call(peer, 437, CWD, 0o4000, 5, name + suffix + b"\0", expected=-2)
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder).resolve() / "check.db"
        fd, _ = filesystem_request(peer, 437, CWD, 0o4000, 5, body=name + b"\0")
        require(fd >= 0, "Missing database after reopening the Linux filesystem")
        try:
            info = Info.parse(call(peer, 80, fd))
            require(info.mode in (0o100600, 0o100640, 0o100644) and (info.links, info.uid, info.gid) == (1, 1100, 1101),
                    "Unexpected database ownership or permissions")
            require(100 <= info.size <= 4 << 20, "Unexpected size for a fresh database")
            with path.open("xb") as output:
                for offset in range(0, info.size, 32768):
                    size = min(32768, info.size - offset)
                    data = call(peer, 67, fd, size, offset, expected=size)
                    require(len(data) == size, "Short database read")
                    if not offset:
                        require(data[:16] == b"SQLite format 3\0" and data[18:20] == b"\x02\x02",
                                "Expected a WAL-mode SQLite database")
                    output.write(data)
        finally:
            call(peer, 57, fd)
        with contextlib.closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            yield db


def check_databases(peer):
    with database(peer, TAGS) as db:
        for table in ("Resource", "metadata", "Graph", "nautilus:File"):
            result = db.execute(f'PRAGMA integrity_check("{table}")').fetchall()
            require(result == [("ok",)], f"SQLite found a damaged {table} table")
        prefix = "https://gitlab.gnome.org/GNOME/nautilus#"
        resources = db.execute("SELECT count(*) FROM Resource WHERE Uri IN (?, ?)",
                               (prefix + "File", prefix + "starred")).fetchone()
        columns = db.execute('PRAGMA table_info("nautilus:File")')
        require(resources == (2,) and any(column[1] == "nautilus:starred" for column in columns),
                "The Nautilus database lost its starred-file schema")
    print("PASS Nautilus SQLite tag tables survived a read-only remount without journal or WAL sidecars")
    with database(peer, DATABASE) as db:
        require(db.execute("PRAGMA integrity_check").fetchall() == [("ok",)], "SQLite integrity check failed")
        require(db.execute("SELECT value FROM notes").fetchall() == [(42,)], "SQLite lost its committed update")
    print("PASS installed SQLite commit and integrity check after a read-only remount")
