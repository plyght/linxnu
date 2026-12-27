import argparse
import tempfile
from pathlib import Path

from catalog import PACKAGES
from clients import WESTON
from compose import include_elf, root_files
from elf import require
from fetch import KEYRING, fetch
from roots import BASE, BYTES, describe, make_image, materialize

VULKAN = {
    KEYRING: PACKAGES[KEYRING],
    WESTON[0]: (
        *WESTON[2:],
        ("usr/bin/weston-simple-vulkan", "weston-simple-vulkan",
         "9ed5086484fa2c85e556e36d353318d9574e981863ae04043a036ec82eaaf06c"),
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
