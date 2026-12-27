import hashlib
import io
import os
import stat
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

RELEASE = "https://github.com/KhronosGroup/MoltenVK/releases/download/v1.4.2/MoltenVK-macos.tar"
ARCHIVE = (59563008, "f95765a6229cb7b915990a2890ce12ebe36a730b021545d3d52ae69ce4c4024e")
MEMBER = "MoltenVK/MoltenVK/dynamic/dylib/macOS/libMoltenVK.dylib"
LIBRARY = (10925552, "aef00b13bcc808adf15b85bef9ae67393d92be7ed5dfe41cad16fa809e4a4c5f")
TARGET = Path("build/libMoltenVK.dylib")
INCLUDE = Path("build/vulkan-headers")
HEADERS = {
    "vk_video/vulkan_video_codec_av1std.h": (16694, "c75c1d324b97d247aef0008024bc7f3adb98c741ab7f66c882ec38fdacc7ee33"),
    "vk_video/vulkan_video_codec_av1std_decode.h": (4257, "7e3a1ce177c12546d410f3179ce1b81f2da7a8eba4f525b29cd563ab4099c0e5"),
    "vk_video/vulkan_video_codec_av1std_encode.h": (5986, "8d166b4543260a38347860443b1a59c7a5e86cdb0d0facaf4c704f667de030e3"),
    "vk_video/vulkan_video_codec_h264std.h": (13961, "fded484cef9f90fbbd089e0647268f36e5f4292179fbc5428a2c9e8d7709bbe9"),
    "vk_video/vulkan_video_codec_h264std_decode.h": (2730, "37b970c3d80536ad1ac074cfe19b58ee03c3075378e02179e1dc5e4351266821"),
    "vk_video/vulkan_video_codec_h264std_encode.h": (6885, "227e092b53c4e7ca1a948ed021704511c1ed16040cd6188ff6703e5ae66db64d"),
    "vk_video/vulkan_video_codec_h265std.h": (23446, "0b81f8986ada015ef2e127449eff9d9634899bb59a0a9277a4054e9ec4416c12"),
    "vk_video/vulkan_video_codec_h265std_decode.h": (2436, "879a0dd370a1b1ad184638906c52bdfe7d80d639fbc5a5baa8b02d7c5b60b147"),
    "vk_video/vulkan_video_codec_h265std_encode.h": (7469, "abb3e72af22e4e0a3dbe5dff7be1b275949388809fb3987830341e8f495ea1c7"),
    "vk_video/vulkan_video_codec_vp9std.h": (5391, "0a47125865376a3fe7014b69ff6db9d04e30ebf8c4d15664f1d894649ad5c09d"),
    "vk_video/vulkan_video_codec_vp9std_decode.h": (2378, "1ceb1a8d0e3370e508cf688a6e57dc314cd82186b60f3cef420ea4b1b483865d"),
    "vk_video/vulkan_video_codecs_common.h": (667, "d2e7caa396c521d03d491a269572b1d31b925b5127d22fda14199951ebae89f8"),
    "vulkan/vk_platform.h": (2832, "a2cd9085c66776845d2524c3b0e73ccf4827ba046aa6f676c4b8ddbed47d6552"),
    "vulkan/vulkan_core.h": (1355514, "a7ac0d7e35e77f642c175af5d36729cfdae2d626d2aaa9145c030a42bd44edc6"),
    "vulkan/vulkan_wayland.h": (1959, "6c4146149d45bcbb5a22c7540feaa396ee9a49f077737c7a343c62de5199fbc7"),
}


def checked(path, size, digest):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size != size:
        raise ValueError("Unexpected file or size for " + path.name)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        if not os.path.samestat(info, os.fstat(fd)):
            raise ValueError("File replaced during verification " + path.name)
        data = stream.read(size + 1)
    if len(data) != size or hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("Unexpected SHA-256 for " + path.name)
    return data


def verify(path):
    checked(path, *LIBRARY)
    if sys.platform == "darwin":
        subprocess.run(["codesign", "--verify", "--strict", "--all-architectures", path], check=True)


def verify_headers(root):
    if root.is_symlink() or not root.is_dir() or set(os.listdir(root)) != {"vulkan", "vk_video"}:
        raise ValueError("Unexpected Vulkan header directory")
    for folder in root.iterdir():
        names = {name for name in HEADERS if name.startswith(folder.name + "/")}
        if folder.is_symlink() or not folder.is_dir() or {folder.name + "/" + f for f in os.listdir(folder)} != names:
            raise ValueError("Unexpected Vulkan header set in " + folder.name)
        for name in names:
            checked(root / name, *HEADERS[name])


def extract(package, name, target, size):
    member = package.getmember(name)
    if not member.isfile() or member.size != size:
        raise ValueError("Unexpected MoltenVK archive member " + name)
    with package.extractfile(member) as source:
        target.write_bytes(source.read(size + 1))


def prepare(offline=False, headers_only=False):
    if TARGET.parent.is_symlink():
        raise ValueError("Redirected build directory")
    need_headers = not os.path.lexists(INCLUDE)
    need_library = not headers_only and not os.path.lexists(TARGET)
    if not need_headers:
        verify_headers(INCLUDE)
    if not headers_only and not need_library:
        verify(TARGET)
    if not need_headers and not need_library:
        return
    if offline:
        raise ValueError("Missing " + str(INCLUDE if need_headers else TARGET))
    TARGET.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=TARGET.parent) as folder:
        archive = Path(folder) / "MoltenVK-macos.tar"
        subprocess.run(["curl", "-qfsSL", "--proto", "=https", "--proto-redir", "=https",
                        "--max-redirs", "3", "--connect-timeout", "10", "--max-time", "90",
                        "--retry", "2", "--retry-max-time", "180", "--max-filesize", str(ARCHIVE[0]),
                        "-o", archive, RELEASE], check=True)
        staged = Path(folder) / TARGET.name
        headers = Path(folder) / INCLUDE.name
        with tarfile.open(fileobj=io.BytesIO(checked(archive, *ARCHIVE)), mode="r:") as package:
            if need_headers:
                for name, (size, _) in HEADERS.items():
                    target = headers / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    extract(package, "MoltenVK/MoltenVK/include/" + name, target, size)
                verify_headers(headers)
            if need_library:
                extract(package, MEMBER, staged, LIBRARY[0])
                staged.chmod(0o700)
                verify(staged)
        if need_headers:
            headers.rename(INCLUDE)
        if need_library:
            os.link(staged, TARGET, follow_symlinks=False)


if __name__ == "__main__":
    options = sys.argv[1:]
    if len(set(options)) != len(options) or set(options) - {"--offline", "--headers"}:
        raise SystemExit("Use python3 gpu/moltenvk.py [--headers] [--offline]")
    headers_only = "--headers" in options
    try:
        prepare("--offline" in options, headers_only)
    except (OSError, ValueError, KeyError, tarfile.TarError, subprocess.CalledProcessError) as error:
        raise SystemExit(str(error)) from error
    print("PASS verified MoltenVK v1.4.2 Vulkan headers" + ("" if headers_only else " and macOS library"))
