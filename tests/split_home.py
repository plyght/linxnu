import subprocess
import sys
import tarfile
import tempfile
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
from roots import BYTES, archive, split_home
from session import root_env
from durability import digest


def prepare(root, files, variant):
    arch = variant == "arch" or variant.startswith("arch-")
    options = split_home(root, files, arch=arch, generated=variant.startswith("arch-generated"))
    table = root / ("@" if arch else "root") / "etc/fstab"
    text = table.read_text()
    system, home, _, _ = text.splitlines(True)
    if variant.startswith("arch-generated"):
        ids = {p.name: str(i) for i, p in enumerate(root.iterdir(), 256)}
        if variant == "arch-generated-ids":
            text = text.replace("subvol=/@ ", "subvolid=" + ids["@"] + ",subvol=/@ ")
            text = text.replace("subvol=/@home", "subvol=/@home,subvolid=" + ids["@home"])
        elif variant == "arch-generated-stale":
            text = text.replace("subvol=/@home", "subvolid=" + ids["@"] + ",subvol=/@home")
        elif variant == "arch-generated-overflow":
            text = text.replace("subvol=/@home", "subvol=/@home,subvolid=" + str(2**64 + int(ids["@home"])))
        elif variant == "arch-generated-default":
            text = text.replace("zstd:3", "zstd", 1).replace("relatime", "noatime")
        elif variant == "arch-generated-different":
            text = text.replace("zstd:3", "zstd:1", 1)
        elif variant == "arch-generated-incomplete":
            text = text.replace("rw,", "", 1)
        elif variant == "arch-generated-conflicting":
            text = text.replace("relatime", "relatime,noatime")
        elif variant == "arch-generated-readonly":
            text = text.replace("rw,", "ro,")
        elif variant == "arch-generated-unknown":
            text = text.replace("ssd", "degraded")
        elif variant != "arch-generated":
            raise ValueError(variant)
        table.write_text(text)
        options.extend(("--compress", "zstd:3"))
    elif variant == "arch-compressed":
        table.write_text(text.replace("subvol=/@", "compress=zstd:1,subvol=@")
                         .replace("subvol=@home", "subvol=/@home,compress=zstd:1"))
        options.extend(("--compress", "zstd:1"))
    elif variant == "arch-wrong-home":
        table.write_text(text.replace("subvol=@home", "subvol=home"))
    elif variant == "arch-mismatch":
        table.write_text(text.replace("subvol=@home", "subvol=@home,compress=zstd:1"))
    elif variant == "arch-duplicate-option":
        table.write_text(text.replace("subvol=@home", "subvol=@home,subvol=@home"))
    elif variant == "arch-double-slash":
        table.write_text(text.replace("subvol=@home", "subvol=//@home"))
    elif variant == "arch-ambiguous":
        (root / "home").mkdir()
        options.extend(("--subvol", "rw:home"))
    elif variant == "reordered":
        table.write_text(text.replace("subvol=root,compress=zstd:1", "compress=zstd:1,subvol=/root")
                         .replace("subvol=home", "subvol=/home"))
    elif variant == "no-compression":
        table.write_text(text.replace(",compress=zstd:1", ""))
    elif variant == "compressed":
        options.extend(("--compress", "zstd:1"))
    elif variant == "block-group-tree":
        options.extend(("--compress", "zstd:1", "-O", "block-group-tree"))
    elif variant in ("foreign", "arch-foreign"):
        other = text.splitlines()[2].split()[0]
        table.write_text(system + other + home[home.index(" "):])
    elif variant == "shared":
        table.write_text(text.replace("subvol=home", "subvol=root"))
    elif variant == "traversal":
        table.write_text(text.replace("subvol=home", "subvol=../home"))
    elif variant == "options":
        table.write_text(text.replace("subvol=home", "subvol=home,rw"))
    elif variant == "duplicate":
        table.write_text(text + home)
    elif variant == "duplicate-root":
        table.write_text(text + system)
    elif variant == "comment":
        table.write_text("# local mounts\n\n" + text.replace(" ", "\t") + "none none swap defaults 0 0\n")
    elif variant == "removable":
        table.write_text(text + "/dev/cdrom /media/cdrom iso9660 noauto,ro 0 0\n")
    elif variant == "nested":
        table.write_text(text + "LABEL=other /home/linxnu ext4 defaults 0 0\n")
    elif variant == "alias":
        table.write_text(text + home.replace(" /home ", " /mnt/../home "))
    elif variant == "escaped":
        table.write_text(text + home.replace(" /home ", " /h\\157me "))
    elif variant == "hidden":
        (root / "root/home/note").write_text("already here")
    elif variant == "symlink":
        table.rename(table.with_suffix(".actual"))
        table.symlink_to("fstab.actual")
    elif variant == "mount-link":
        target = root / "root/home"
        target.rmdir()
        target.symlink_to("tmp")
    elif variant == "directory":
        table.unlink()
        table.mkdir()
    elif variant == "missing":
        table.unlink()
    elif variant == "empty":
        table.write_text("")
    elif variant == "oversized":
        table.write_text(text + "#" * 16384)
    elif variant == "nul":
        table.write_text(text + "\0")
    elif variant == "ordinary":
        options = options[:-2]
    elif variant not in ("original", "first-boot", "stale-uuid", "arch"):
        raise ValueError(variant)
    return options


def first_boot(image, original, installed):
    subprocess.run(["btrfstune", "-M", str(installed), image], check=True, stdin=subprocess.DEVNULL, timeout=30)
    with image.open("rb") as handle:
        for offset in (64 << 10, 64 << 20):
            handle.seek(offset)
            block = handle.read(4096)
            if (original == installed or block[32:48] != installed.bytes or block[283:299] != original.bytes or
                    block[571:587] != original.bytes or not int.from_bytes(block[188:196], "little") & (1 << 10)):
                raise ValueError("Missing Aurora first-boot metadata UUID")


def verify(command, files, variant, accept):
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder, "contents")
        image = Path(folder, "test.img")
        options = prepare(root, files, variant)
        installed = None
        if variant in ("first-boot", "stale-uuid"):
            index = options.index("-U") + 1
            table_id = uuid.UUID(options[index])
            original = uuid.uuid4() if variant == "first-boot" else table_id
            installed = table_id if variant == "first-boot" else uuid.uuid4()
            options[index] = str(original)
        with image.open("xb") as output:
            output.truncate(2 * BYTES)
        subprocess.run(["mkfs.btrfs", "-q", "-s", "4096", "-n", "16384", "-d", "single", "-m", "dup",
                        "--rootdir", root, *options, image], check=True, stdout=subprocess.DEVNULL, timeout=30)
        if installed is not None:
            first_boot(image, original, installed)
        with image.open("rb") as handle:
            before = digest(handle.fileno())
            result = subprocess.run(command, env=root_env(handle), pass_fds=(handle.fileno(),),
                                    input=b"\0\0", capture_output=True, timeout=30)
            if (result.returncode != (0 if accept else 125) or result.stdout or
                    (b"PASS btrfs unmounted" in result.stderr) != accept or digest(handle.fileno()) != before):
                raise ValueError(f"Unexpected split home result for {variant}: {result.returncode}")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit("Expected an ARM64 filesystem reader")
    files = archive()
    for path in (Path("home"), Path("home/linxnu")):
        member = tarfile.TarInfo(path.as_posix())
        member.type = tarfile.DIRTYPE
        member.mode = 0o755
        files[path] = member, None
    accepted = ("original", "compressed", "block-group-tree", "comment", "removable", "first-boot",
                "reordered", "arch", "arch-compressed", "arch-generated", "arch-generated-ids", "arch-generated-default")
    refused = ("foreign", "shared", "traversal", "options", "duplicate", "duplicate-root", "hidden",
               "symlink", "mount-link", "directory", "missing", "empty", "oversized", "nul", "ordinary",
               "nested", "alias", "escaped", "stale-uuid", "no-compression", "arch-wrong-home", "arch-mismatch",
               "arch-duplicate-option", "arch-double-slash", "arch-ambiguous", "arch-foreign", "arch-generated-stale",
               "arch-generated-overflow", "arch-generated-different", "arch-generated-incomplete",
               "arch-generated-conflicting", "arch-generated-readonly", "arch-generated-unknown")
    for case in accepted:
        verify(sys.argv[1:], files, case, True)
    for case in refused:
        verify(sys.argv[1:], files, case, False)
    print("PASS Aurora first-boot UUID accepted and stale fstab UUID refused")
    print(f"PASS {len(accepted)} verified Btrfs layouts and {len(refused)} refusals, all images unchanged")
