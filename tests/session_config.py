import os
import struct
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

from shared_root import CWD, DIGEST, call, check_digests, digest, root_image, session_owner, shared_root
from session import client_env

LOADER = Path(__file__).resolve().parents[1] / "loader"
sys.path.insert(0, str(LOADER))
from assets import CONFIG, FONTS, RESOURCES
from elf import file_digests


def check_file(peer, shell, path, expected, installed, write_error):
    directory, name = path.rsplit(b"/", 1)
    call(peer, 437, CWD, 0o4000, 5, path)
    stats = call(peer, 44)
    if struct.unpack_from("<I", stats)[0] != 0x858458f6 or struct.unpack_from("<Q", stats, 80)[0] & 15 != 15:
        raise ValueError("Expected read-only session configuration on ramfs")
    if call(peer, DIGEST, 0, len(expected)) != file_digests(expected):
        raise ValueError("Wrong session configuration digest")
    call(peer, 57)
    call(peer, 56, CWD, 1, body=path, expected=write_error)
    call(peer, 437, CWD, 0o200000, 5, directory + b"\0")
    call(peer, 50)
    call(peer, 57)
    if call(peer, 17, 0, len(directory) + 1, expected=len(directory) + 1) != directory + b"\0":
        raise ValueError("Wrong configuration directory")
    call(peer, 56, CWD, body=name)
    for pos in range(0, len(expected), 32768):
        part = expected[pos:pos + 32768]
        if call(peer, 63, 0, len(part), expected=len(part)) != part:
            raise ValueError("Relative configuration read changed")
    call(peer, 57)
    call(peer, 49, CWD, body=b"/\0")
    actual = path.replace(b"/etc/", b"/run/").replace(b"/usr/share/", b"/run/fonts/")
    call(peer, 437, CWD, 0o4000, 5, actual, -18)
    call(shell, 56, CWD, 1, body=actual, expected=write_error)
    if installed is None:
        call(shell, 56, CWD, body=path, expected=-2)
    else:
        call(shell, 437, CWD, 0o4000, 5, path)
        if call(shell, 63, 0, len(installed) + 1, expected=len(installed)) != installed:
            raise ValueError("Session configuration covered the installed file")
        call(shell, 57)


def check_config(root, original, user):
    check_digests(root)
    for peer, path, data, local in (
            (root.compositor, b"/etc/xdg/niri/config.kdl\0", (LOADER / "niri.kdl").read_bytes(), b"local-profile\n"),
            (root.panel, b"/etc/xdg/quickshell/shell.qml\0", (LOADER / "shell.qml").read_bytes(), b"local-panel\n"),
            (root.panel, b"/etc/fonts/fonts.conf\0", CONFIG, b"local-fonts\n")):
        check_file(peer, root.shell, path, data, {"matching": data, "missing": None, "different": local}[original],
                   -13 if user else -30)
    if original != "matching":
        for peer in root:
            call(peer, 437, CWD, 0o4000, 5, b"/etc/xdg/other.conf\0")
            if call(peer, 63, 0, 16, expected=10) != b"unrelated\n":
                raise ValueError("Unexpected change to another installed file")
            call(peer, 57)


def verify(root, original="matching", *, user=None):
    timeouts = [peer.gettimeout() for peer in root]
    try:
        for peer in root:
            peer.settimeout(20)
        check_config(root, original, user)
    finally:
        for peer, timeout in zip(root, timeouts, strict=True):
            peer.settimeout(timeout)


def run(path, original, command, user=None, *, redirected=False, fonts=None):
    before = digest(path)
    with tempfile.TemporaryDirectory() as cwd, tempfile.TemporaryFile() as errors:
        try:
            with root_image(path) as image, shared_root(command, image, cwd, errors, user=user) as root:
                if user:
                    if session_owner(root, user) != (1100, 1101):
                        raise ValueError("Incorrect account with the private configuration")
                    root.shell.settimeout(20)
                    for alias, name in ((b"libQt6Core.so.6", b"libQt6Core.so.6.12.1"),
                                        (b"libxkbcommon.so.0", b"libxkbcommon.so.0.13.3")):
                        library = b"/usr/lib/" + alias + b"\0"
                        call(root.compositor, 437, CWD, 0o4000, 5, library, -40)
                        if call(root.compositor, 78, CWD, 96, body=library, expected=len(name)) != name:
                            raise ValueError("Wrong Arch library link")
                    call(root.shell, 56, CWD, body=b"installed-note\0")
                    data = b"existing home document\n"
                    if call(root.shell, 63, 0, 256, expected=len(data)) != data:
                        raise ValueError("Incorrect current directory or changed home file")
                    call(root.shell, 57)
                    call(root.shell, 56, CWD, 1, body=b"installed-note\0", expected=-30)
                verify(root, original, user=user)
                if fonts:
                    for name, data in fonts.items():
                        installed = None if original == "missing" else b"local-font\n"
                        check_file(root.panel, root.shell, b"/" + name.encode() + b"\0", data, installed, -30)
                if redirected:
                    fd = root.compositor.fileno()
                    check = [*command[:-1], Path("build/root-winit").resolve(), "--check-root-fd", str(fd)]
                    result = subprocess.run(check, pass_fds=[fd], cwd=cwd, env=client_env(), stdin=subprocess.DEVNULL,
                                            capture_output=True, timeout=90)
                    if not result.returncode or b"Unmatched desktop file /usr/lib/libinput.so.10\n" not in result.stderr:
                        raise ValueError("Expected rejection of a renamed library with identical bytes")
        finally:
            errors.seek(0)
            log = errors.read(1 << 20)
            sys.stderr.buffer.write(log[:2048])
        if os.listdir(cwd) or digest(path) != before or log.count(b" unmounted, ") != 1:
            raise ValueError("Expected one clean unmount and an unchanged image")
    print(f"PASS {path.stem} verified private configuration and {original} installed files")


def variants(command):
    from compose import BASE, BYTES, make_image, root_files
    files = root_files("desktop", os.environ.get("POND_SOURCE") or None, offline=True)
    files = {name: item for name, item in files.items()
             if not name.is_relative_to("etc/xdg") and not name.is_relative_to("etc/fonts")}
    fonts = {name: files.pop(Path(name))[1] for name in RESOURCES[FONTS]}

    def setting(path, data):
        entry = tarfile.TarInfo(path)
        entry.mode = 0o444
        files[Path(path)] = entry, data

    setting("etc/xdg/other.conf", b"unrelated\n")
    with tempfile.TemporaryDirectory(dir=BASE) as folder:
        path = Path(folder) / "ext4.img"
        library = Path("usr/lib/libinput.so.10")
        link = tarfile.TarInfo(library.as_posix())
        link.type = tarfile.SYMTYPE
        link.linkname = "libinput.so.10.other"
        redirected = files | {library: (link, None), library.with_name(link.linkname): files[library]}
        make_image("ext4", redirected, path, "@", 2 * BYTES)
        run(path, "missing", command, redirected=True, fonts=fonts)
        setting("etc/xdg/niri/config.kdl", b"local-profile\n")
        setting("etc/xdg/quickshell/shell.qml", b"local-panel\n")
        setting("etc/fonts/fonts.conf", b"local-fonts\n")
        for name in fonts:
            setting(name, b"local-font\n")
        path.unlink()
        path = Path(folder) / "btrfs-16.img"
        make_image("btrfs-16", files, path, "@", 4 * BYTES)
        run(path, "different", command, fonts=fonts)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--variants"]:
        variants([*sys.argv[2:-1], Path(sys.argv[-1]).resolve()])
    elif sys.argv[1:2] == ["--split-user"]:
        run(Path(sys.argv[2]), "matching", [*sys.argv[3:-1], Path(sys.argv[-1]).resolve()], "linxnu")
    else:
        run(Path(sys.argv[1]), sys.argv[2], [*sys.argv[3:-1], Path(sys.argv[-1]).resolve()])
