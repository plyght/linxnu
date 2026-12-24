import hashlib
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

UPSTREAM = "https://raw.githubusercontent.com/google/angle/c053bf85793bbb83016b1196d04e5df3594b9bcc/include/"
RELEASE = ("https://github.com/EdgeFirstAI/angle-package/releases/download/"
           "v2.1.28252/angle-xcframeworks-v2.1.28252.zip")
PACKAGE = "59e4b1f68956c92441cde4dca0e9eb1a835bbccd107cefdd1d3d3d60e27410be"
HEADERS = {
    "EGL/egl.h": "b9669499729432653659b99ec9e92f3defed9207c480ec7926024f424e693f9a",
    "EGL/eglext.h": "92fe2e491f9374afb88e9c8d96be7288f33f27db97d06610ba5671ea732f8aae",
    "EGL/eglplatform.h": "b748729767798d85ecf8e1923552879328a76d572327b641ce737549b391cc9c",
    "EGL/eglext_angle.h": "85c92699d39526c9157c939e46e1a49c5016495713182d21ebd78fc1ef5292e4",
    "GLES2/gl2.h": "822ced52b4cb67bb36446c82b3ca049dc1df5b3f7a011c7d77085a05efb9194e",
    "GLES2/gl2ext.h": "53c564985d35b7ca4b744a0a8b81f120aa0c114c319b3b98d3223bf599bc815b",
    "GLES2/gl2platform.h": "f5da0747540a50be5f44aad264aae45bdf157a192c40f17487dd9a2f99c71b6c",
    "GLES2/gl2ext_angle.h": "fc79db5efea28282b30d7686215bc951140d24a89307dc7ead438c9d0d21de98",
    "KHR/khrplatform.h": "e206a6931f98ffe1c5c7ece69c4f94bbe1c9279243f40cbe7782848a0d3fa2de",
}
LIBS = {
    "EGL": "659cc4e703d4de11f23ac0ba324a739bdd744be93c2cbd43f07254b0f1aa4ffb",
    "GLESv2": "4d4d7f336fe216ed53a4393db133cd2b81fe62d7bd935eb36f621ca7797e25c3",
}


def verify(file, digest):
    if hashlib.sha256(file.read_bytes()).hexdigest() != digest:
        raise ValueError(f"Unexpected SHA-256 for {file.name}")


def fetch(url, file, digest):
    file.parent.mkdir(exist_ok=True, parents=True)
    subprocess.run(["curl", "-qfsSL", "--proto", "=https", "--retry", "2", "--max-time", "90",
                    url, "-o", file], check=True)
    verify(file, digest)


def verify_privacy(privacy):
    if (privacy.get("NSPrivacyTracking") is not False or
            any(privacy.get(key) != [] for key in ("NSPrivacyTrackingDomains",
                                                   "NSPrivacyCollectedDataTypes",
                                                   "NSPrivacyAccessedAPITypes"))):
        raise ValueError("Unexpected privacy declaration")


def extract(archive, work, component, digest):
    folder = "lib" + component + ".framework"
    source = f"dist/{component}.xcframework/macos-arm64/{folder}/"
    target = work / folder
    for entry in ("Info.plist", "PrivacyInfo.xcprivacy", "_CodeSignature/CodeResources", "lib" + component):
        dest = target / entry
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(archive.read(source + entry))
    privacy = plistlib.loads((target / "PrivacyInfo.xcprivacy").read_bytes())
    verify_privacy(privacy)
    binary = target / ("lib" + component)
    verify(binary, digest)
    binary.chmod(0o700)
    return binary


def embed(work, libraries, root):
    requirement = 'anchor apple generic and certificate leaf[subject.OU] = "F39422DDCA"'
    for binary in libraries:
        subprocess.run(["codesign", "--verify", "--strict", "-R=" + requirement, binary.parent], check=True)
    print("PASS verified ANGLE hashes and Apple Developer ID signatures", flush=True)
    staged = []
    for binary in libraries:
        dest = work / (binary.name + ".dylib")
        shutil.copyfile(binary, dest)
        verify(dest, LIBS[binary.name[3:]])
        dest.chmod(0o700)
        subprocess.run(["codesign", "--force", "--timestamp=none", "--sign", "-",
                        "--identifier", "org.linxnu." + binary.name, dest], check=True)
        subprocess.run(["codesign", "--verify", "--strict", dest], check=True)
        staged.append(dest)
    shutil.copytree(work / "include", root / "include", dirs_exist_ok=True)
    for file in staged:
        os.replace(file, root / file.name)
    print("PASS signed and verified both standalone libraries for the local test build")


def prepare(inspect):
    root = Path("build/angle")
    root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        work = Path(tmp)
        for name, digest in HEADERS.items():
            fetch(UPSTREAM + name, work / "include" / name, digest)
        fetch(RELEASE, work / "angle.zip", PACKAGE)
        with zipfile.ZipFile(work / "angle.zip") as archive:
            libraries = [extract(archive, work, name, digest) for name, digest in LIBS.items()]
        if inspect:
            print("PASS pinned ANGLE package, both dylib hashes, headers and privacy declarations")
            return
        embed(work, libraries, root)


if __name__ == "__main__":
    if sys.argv[1:] not in ([], ["--inspect"]):
        raise SystemExit("Expected no argument or --inspect")
    prepare("--inspect" in sys.argv)
