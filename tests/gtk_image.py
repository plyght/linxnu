import argparse
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "loader"))
from catalog import PACKAGES
from compose import TRACKER_PARSER, include_elf, link_library, root_files
from elf import Elf, require
from fetch import CACHE, KEYRING, LIMIT, checked, download, members, verify
from roots import BASE, BYTES, describe, make_image, materialize

INDEX = "8d3fe4e8879922eaf299acf921644b1d063430ebbcbbb8c3a3a8f10fc606f6e2"
IMAGE = Path("build/desktop-roots/gtk.img")
SIZE = 4 * BYTES
HOME = Path("home/linxnu")
NOTE = HOME / "notes.txt"
SILENCE = HOME / "silence.pcm"
SCHEMAS = Path("usr/share/glib-2.0/schemas")
MIME = Path("usr/share/mime")
APPS = Path("usr/share/applications")
ICONS = Path("usr/share/icons/hicolor")
ASSOCIATIONS = b"inode/directory=pcmanfm.desktop;\ntext/plain=l3afpad.desktop;\n"
CACHES = {
    SCHEMAS / "gschemas.compiled": (".gschemas", 56013,
                                    "7850540d224ed8bd45683d953dd0d017d01f38600a3b9f45b27c63e57b60aaea"),
    MIME / "mime.cache": (".mime", 192688,
                          "fe560a0e224705e02ea582565ebe542f6fc55cd65c7606beaec338c1c6d11d57"),
}


def data_file(files, path, data):
    require(path not in files and data, "duplicate or empty GTK fixture file " + str(path))
    entry = tarfile.TarInfo(str(path))
    entry.mode = 0o644
    entry.size = len(data)
    files[path] = entry, data


def archive(work, key, digest, directories):
    if not directories:
        return download(work, key, digest)
    for folder in directories:
        path = folder / Path(key).name
        require(not path.is_symlink(), "redirected GTK package")
        if path.exists():
            require(path.is_file() and 0 < path.stat().st_size <= LIMIT, "invalid GTK package " + key)
            return checked(path.read_bytes(), digest, key)
    raise FileNotFoundError("Missing pinned GTK fixture package " + key)


def verified_files(files, directories):
    raw = Path(__file__).with_name("gtk_files.json").read_bytes()
    inputs = json.loads(checked(raw, INDEX, "GTK test installation"))
    require(KEYRING not in inputs, "unexpected GTK keyring")
    for folder in directories or [CACHE]:
        require(folder.is_dir() and not any(p.is_symlink() for p in (folder, *folder.parents)),
                "expected an existing GTK package directory")
    with tempfile.TemporaryDirectory(dir=BASE) as folder:
        work = Path(folder).resolve()
        for key, (digest, sig, *entries) in {KEYRING: PACKAGES[KEYRING][:2], **inputs}.items():
            payload = archive(work, key, digest, directories)
            verify(work, key, payload, archive(work, key + ".sig", sig, directories))
            if not entries:
                continue
            extracted = members(payload, [source for source, _, _ in entries])
            for source, name, expected in entries:
                path = Path(source).parent / name
                data = checked(extracted[source], expected, source)
                require(not path.is_absolute() and ".." not in path.parts and path not in files,
                        "unsafe or duplicate GTK path")
                if path == TRACKER_PARSER:
                    parser = Elf(name, data)
                    require(not parser.soname and not parser.interp and not parser.runpath, "incorrect GTK parser")
                    include_elf(files, path, data)
                elif path.parent in (Path("usr/bin"), Path("usr/lib")):
                    elf = Elf(name, data)
                    require(path.parent == Path("usr/bin") or elf.soname == name, "incorrect GTK library name")
                    include_elf(files, path, data)
                    if name == "libstemmer.so.0":
                        link_library(files, path, Path(source))
                else:
                    data_file(files, path, data)


def generated_caches(files, create):
    with tempfile.TemporaryDirectory(dir=IMAGE.parent) as folder:
        work = Path(folder)
        if create:
            for path in sorted(files):
                if path.parent in (SCHEMAS, MIME / "packages") and path.suffix == ".xml":
                    (work / path).parent.mkdir(exist_ok=True, parents=True)
                    (work / path).write_bytes(files[path][1])
            env = dict(os.environ, LC_ALL="C", XDG_DATA_HOME=str((work / "usr/share").resolve()))
            subprocess.run(["glib-compile-schemas", "--strict", work / SCHEMAS], env=env, check=True, timeout=30)
            subprocess.run(["update-mime-database", work / MIME], env=env, check=True, timeout=30)
        for path, (suffix, size, digest) in CACHES.items():
            target = IMAGE.with_suffix(suffix)
            source = work / path if create else target
            require(not source.is_symlink() and source.is_file() and source.stat().st_size == size,
                    "bad or missing generated GTK cache " + path.name)
            data_file(files, path, checked(source.read_bytes(), digest, path.name))
            if create:
                source.replace(target)


def icon_theme(files):
    for name, source in (("apps/system-file-manager", "folder"), ("places/folder", "folder"),
                         ("mimetypes/unknown", "unknown")):
        data_file(files, ICONS / "48x48" / (name + ".png"),
                  files[Path("usr/share/libfm/images", source + ".png")][1])
    require(ICONS / "index.theme" in files, "missing hicolor icon theme")


def linux_files(source, create, directories, offline):
    files = root_files("desktop", source, offline=offline)
    verified_files(files, directories)
    generated_caches(files, create)
    icon_theme(files)
    data_file(files, APPS / "mimeinfo.cache", b"[MIME Cache]\n" + ASSOCIATIONS)
    data_file(files, Path("etc/xdg/mimeapps.list"), b"[Default Applications]\n" + ASSOCIATIONS)
    files[HOME][0].mode = 0o700
    data_file(files, NOTE, b"Afternoon notes\n")
    data_file(files, SILENCE, bytes(16384))
    return files


def ownership(image):
    commands = []
    paths = {path: ("directory", 0o755, 0, 0) for path in (
        Path("home"), Path("usr"), Path("usr/bin"), Path("usr/lib"), Path("usr/share"), APPS)}
    for name in ("l3afpad", "pcmanfm", "aplay", "nautilus", "gnome-text-editor", "sqlite3"):
        paths[Path("usr/bin", name)] = ("regular", 0o755, 0, 0)
    for name in ("l3afpad.desktop", "pcmanfm.desktop", "org.gnome.Nautilus.desktop",
                 "org.gnome.TextEditor.desktop", "mimeinfo.cache"):
        paths[APPS / name] = ("regular", 0o644, 0, 0)
    paths[HOME] = ("directory", 0o700, 1100, 1101)
    for path in (NOTE, SILENCE):
        paths[path] = ("regular", 0o644, 1100, 1101)
    for path, (_, _, uid, gid) in paths.items():
        commands.extend((f"set_inode_field /{path} uid {uid}", f"set_inode_field /{path} gid {gid}", f"stat /{path}"))
    result = subprocess.run(["debugfs", "-w", "-f", "-", image], input="\n".join(commands) + "\n",
                            text=True, capture_output=True, check=True, timeout=30)
    types = re.findall(r"^Inode:\s+\d+\s+Type:\s+(\w+)\s+Mode:\s+([0-7]+)", result.stdout, re.M)
    owners = re.findall(r"^User:\s+(\d+)\s+Group:\s+(\d+)\b", result.stdout, re.M)
    require(len(types) == len(owners) == len(paths), "missing GTK fixture inode")
    for path, (kind, mode), (uid, gid) in zip(paths, types, owners):
        require((kind, int(mode, 8), int(uid), int(gid)) == paths[path], "incorrect GTK inode " + str(path))


def create_recipe(files):
    with tempfile.TemporaryDirectory(dir=IMAGE.parent) as folder:
        image = Path(folder, "gtk.img")
        make_image("ext4", files, image, image_size=SIZE)
        ownership(image)
        subprocess.run(["e2fsck", "-fn", image], check=True, timeout=90)
        describe(image, files, image_size=SIZE)
        image.with_suffix(".json").replace(IMAGE.with_suffix(".json"))


def main():
    parser = argparse.ArgumentParser(description="Verify a signed Arch GTK and ALSA desktop fixture")
    parser.add_argument("--create", action="store_true")
    parser.add_argument("--pond", required=True)
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--archives", type=Path, action="append", help="Use only local signed GTK package directories")
    args = parser.parse_args()
    for path in IMAGE.parents:
        require(not path.is_symlink(), "redirected GTK fixture directory")
    for suffix in (".img", ".json", *(value[0] for value in CACHES.values())):
        path = IMAGE.with_suffix(suffix)
        require(not path.is_symlink() and (not path.exists() or path.is_file()), "invalid GTK fixture path")
    IMAGE.parent.mkdir(parents=True, exist_ok=True)
    directories = args.archives or ([CACHE] if args.offline else [])
    files = linux_files(args.pond, args.create, directories, args.offline)
    if args.create:
        create_recipe(files)
    materialize(IMAGE, files, image_size=SIZE)
    print("Verified signed L3afpad, PCManFM, aplay, Nautilus and GNOME Text Editor with schemas and icons")


if __name__ == "__main__":
    main()
