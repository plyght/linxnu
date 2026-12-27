import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "loader"))
from assets import FONTS, RESOURCES
from aurora import compare, package_builds, report, requirements
from compose import root_files, split_libraries
from desktop_packages import PROFILE, require
from roots import populate


def check(root):
    fd = os.open(root, os.O_PATH | os.O_DIRECTORY)
    try:
        return report(*compare(fd))
    finally:
        os.close(fd)


def verify(source):
    for profile, paths in requirements().items():
        require(package_builds(profile).keys() == paths.keys(), "Incomplete desktop package diagnostics")
    files = split_libraries(root_files("desktop", source, offline=True))
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder) / "linux"
        populate(root, files)
        status, lines = check(root)
        require(status == 0 and f"LINXNU_DESKTOP_PACKAGES={PROFILE}." in lines[0], repr(lines))
        print("PASS", lines[0])
        for name in RESOURCES[FONTS]:
            (root / name).unlink()
        require(check(root) == (status, lines), "Private session fonts affected the installation check")
        (root / "usr/bin/niri").unlink()
        panel = root / "usr/bin/quickshell"
        panel.unlink()
        panel.write_bytes(b"changed")
        library = root / "usr/lib/libQt6QmlCore.so.6"
        require(library.is_symlink() and library.resolve().is_file(), "Missing Qt library link")
        library.unlink()
        library.symlink_to("unrecognized")
        status, lines = check(root)
        require(status == 1 and all(any(reason in line and name in line for line in lines)
                                    for reason, name in (("Missing", "niri"), ("Different", "quickshell"),
                                                         ("Could not verify", library.name))), repr(lines))
        require(all(any(package in line for line in lines) for package in ("niri-", "quickshell-", "qt6-declarative-")),
                "Missing adapter package builds")
        print("PASS identified absent Niri, changed Quickshell and unexpected Qt library target")


if __name__ == "__main__":
    verify(sys.argv[1])
