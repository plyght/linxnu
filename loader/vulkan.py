import argparse
import tempfile
from pathlib import Path

from catalog import PACKAGES
from clients import WESTON
from compose import include_elf, root_files
from desktop_packages import DESKTOP
from elf import require
from fetch import KEYRING, fetch
from roots import BASE, BYTES, describe, make_image, materialize

CURL = "core/curl-8.24.0-1-aarch64.pkg.tar.xz"
XCB = "extra/libxcb-1.17.0-1-aarch64.pkg.tar.xz"

VULKAN = {
    KEYRING: PACKAGES[KEYRING],
    CURL: (
        DESKTOP[CURL]["sha256"],
        DESKTOP[CURL]["signature_sha256"],
        ("usr/bin/curl", "curl", "003ec10953decc80ab7984a15f7e2a9d64f2e12cce5e8f10b3e319d9e4929895"),
    ),
    WESTON[0]: (
        *WESTON[2:],
        ("usr/bin/weston-simple-vulkan", "weston-simple-vulkan",
         "9ed5086484fa2c85e556e36d353318d9574e981863ae04043a036ec82eaaf06c"),
    ),
    "extra/mesa-utils-9.0.0-7-aarch64.pkg.tar.xz": (
        "65d0fc2ec994ad130a252552ed33b676d3a1e95846e36010e65875b680c3660a",
        "f1511fd114448802f67f07938629169df0c1a315f3e3841936cad19356682e7e",
        ("usr/bin/es2gears_wayland", "es2gears_wayland",
         "76f1e9bec5f214d098e3d310521bcd71812b97b608156b458824a24897b93c79"),
        ("usr/bin/vkgears", "vkgears", "1c5ac15e07167094e6da32a08bfe62ea2708f317c1de1da40b0eaf1a9e0ef57f"),
    ),
    "extra/libdecor-0.2.5-1-aarch64.pkg.tar.xz": (
        "af8fc60c81c611bc74935468fb99b6651f69a1cdf67a7f84eb09fee6fb664016",
        "920eacb95309b7b3c7270af6adb707c0a1477d262a99d639633485fb8f9c1d96",
        ("usr/lib/libdecor-0.so.0.200.5", "libdecor-0.so.0",
         "45cb33d962df0552c79d7bc802019095ec9a77270aa8dcefb30b394077da23a5"),
    ),
    XCB: (
        DESKTOP[XCB]["sha256"],
        DESKTOP[XCB]["signature_sha256"],
        ("usr/lib/libxcb-xkb.so.1.0.0", "libxcb-xkb.so.1",
         "aabeecc2eb05464db2135fea96a7ff5120c19e481ce01343833ce52548b31fba"),
    ),
    "extra/libxkbcommon-x11-1.13.3-1-aarch64.pkg.tar.xz": (
        "8efb2dca08c7dc1ddcd568f51bdcad47dc8c6e3408331ecd482174585cd297fc",
        "9f346a461cb312ed05be4571cdf5f6bad51888f688a301f01ca58ec4c5e5a6fb",
        ("usr/lib/libxkbcommon-x11.so.0.13.3", "libxkbcommon-x11.so.0",
         "7e9de2a29c9c2abb7af72ab5af54598a4c3442467a6a2c3a575a044b95be1eec"),
    ),
    "extra/wmenu-0.2.0-1-aarch64.pkg.tar.xz": (
        "c0d2fddc959bb812320376782268181869fe272c312531669485e31ec870cb9d",
        "6278acf30d5b1bee4c4ed6e553aaf1de99ca5c2212432ea49bd6025b701bb5d0",
        ("usr/bin/wmenu", "wmenu", "a0d0728bd7d41a20c91979094062f2168d1e081501e48c42c3088c1c1dcb3368"),
    ),
    "extra/grim-1.5.0-2-aarch64.pkg.tar.xz": (
        "d4acbdb9a4001587f6edb5f8019908cc8ea3290926862509b445b46286d24b77",
        "8bfa8eee804d494c20d855aeed1eaaa3b63b4ff5ae9094cb43e202d1a9ea505d",
        ("usr/bin/grim", "grim", "a979302d6e2eee18889406c36ddd3ac1adf9f894b4eb47a9f990eafeb080e6d7"),
    ),
    "extra/fuzzel-1.15.1-1-aarch64.pkg.tar.xz": (
        "870dd544e614caa841854ff705ea259a1c47e3f320b687cb67829144538caf45",
        "f017c0de93580c022d65df3b4292bd2a8099ef2cce7f75bc62e2bbcdf381ccc8",
        ("usr/bin/fuzzel", "fuzzel", "9b79ec2896dac272177e6ddf6f1a9c0011cebd6785790f0bd754df584400a72b"),
    ),
    "extra/resvg-0.51.0-1-aarch64.pkg.tar.xz": (
        "102cf922852a9e50f0559683056e75c240451dc51406e40c62942ddb936d0108",
        "61fce150f153692d6a3b9765483e5484117e115224131c1b665572c431a52d2c",
        ("usr/lib/libresvg.so.0.51.0", "libresvg.so.0.51",
         "bcf280d38551331297841efe4cffbd5397e0378a3b7681f1ee33e5b922fc1a2a"),
    ),
    "extra/vulkan-tools-1.4.370.0-1-aarch64.pkg.tar.xz": (
        "83f2eee1041f1adf3733b4dcab961863b520d9a65a05e60238f261f07af26632",
        "d8e852a5210c5d29aef6910f767b1c8994dcd065f8d50b67f856a9f405cbc43c",
        ("usr/bin/vkcube", "vkcube", "72e020441fc7317c72251f7624d5759f7dc563081bd8f9698ddfbd6dae3974e9"),
        ("usr/bin/vulkaninfo", "vulkaninfo", "042850f6302e1cbe0dc3589c7cde031e8d359f74232d0d23cbc1ce0d2efaec8f"),
    ),
    "extra/vulkan-icd-loader-1.4.370.0-1-aarch64.pkg.tar.xz": (
        "329756a986c77068fea61588dd2e2228574be4ab1e37e2a0f6d55b7896d55e1b",
        "1ef8cba0c1026ae9cf49c96a801f72d52749bb075bd51c165c85228ea29a9359",
        ("usr/lib/libvulkan.so.1.4.370", "libvulkan.so.1",
         "03bb028e0528d7b480b072b23e116aa9851a6a572fd8c7d535ef2cab2df2bf7b"),
    ),
}


def desktop_files(source):
    files = root_files("desktop", source)
    with tempfile.TemporaryDirectory(dir=BASE) as folder:
        work = Path(folder)
        fetch(VULKAN, work)
        for package in VULKAN.values():
            for member, name, _ in package[2:]:
                path = Path(member).parent / name
                include_elf(files, path, (work / path).read_bytes())
    return files


def main():
    parser = argparse.ArgumentParser(description="Prepare the signed Arch Vulkan desktop test image")
    parser.add_argument("--create", action="store_true")
    parser.add_argument("--pond", required=True)
    args = parser.parse_args()
    image = Path("build/desktop-roots/vulkan.img")
    recipe = image.with_suffix(".json")
    for path in (*image.parents, image, recipe):
        require(not path.is_symlink(), "redirected Vulkan test path")
    for path in (image, recipe):
        require(not path.exists() or path.is_file(), "expected a regular Vulkan test file")
    image.parent.mkdir(parents=True, exist_ok=True)
    files = desktop_files(args.pond)
    size = 2 * BYTES
    if args.create:
        make_image("ext4", files, image, image_size=size)
        describe(image, files, image_size=size)
    materialize(image, files, image_size=size)
    print("Verified signed Arch files for the Vulkan desktop")


if __name__ == "__main__":
    main()
