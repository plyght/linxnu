import subprocess
import sys
import tempfile
from pathlib import Path

import assets
from desktop_packages import regular, require
from fetch import checked, members

REVISION = "259c8bdf6525ef02fb39860ad6ade832765e3aad"
PACKAGE = "extra/qt6-declarative-6.12.1-1-aarch64.pkg.tar.xz"
PLUGIN = Path("usr/lib/qt6/qml/QtCore/libqtqmlcoreplugin.so")
CORE = Path("usr/lib/libQt6QmlCore.so.6")
ELFS = {
    PLUGIN: "baed27d84e648a46f23d94041d92dbf7fccddc3868ec6d8f4622ad5aa84f1b1f",
    CORE: "44f397b3eeebc80414ebaf227b297fce402726bf369aa62a2cc66b166061f6d5",
}
FILES = {
    "LICENSE": (1512, "d951cdf848af5e6ba75e2c8b746cf3a0e928679c9fd8c5aac52da8446ccffb01"),
    "shell/Toggle.qml": (2567, "50a4357f330c54b1710292e56f38edb77a7d2d7d82218ba7eab0896a843658b8"),
    "shell/PanelStyle.qml": (3787, "8f367d757dd9a417688142a99f31e170b2db59ad81d6bb960465d7e86baf2586"),
    "shell/Theme.qml": (5519, "6c39271c15ebfdd5bf6699d86e863d3080051cfafd349832f6b3691e51d5c380"),
    "shell/themes/Daylight.qml": (2242, "28b4bdde70215e1933bfbb9c769aa6fd82a9ddb9f517aaa2f7522f3326665943"),
    "shell/themes/Hazel.qml": (1099, "8d7d91fd64a62e4cc995f93b24433e150a9691cfec50fb84cb0ed7205e87d8de"),
    "shell/themes/North.qml": (1354, "56452f73274bd1ad17ba4b1fc45a326e93935d848f6ff3e76280cacfb00da157"),
    "shell/themes/Unthemed.qml": (4720, "45846be3dc92c8d2927ae6f9ee9baf4f62ae180af0fe364294bcab3f03f68f13"),
    "shell/themes/Wisteria.qml": (1341, "7e60bab85284e4d9b3d793cc0cb3947932e1c9375678415aa1fc3c9b994dcdba"),
}


def components(root):
    root = Path(root)
    require(".." not in root.parts, "ambiguous Pond path")
    files = {}
    for src, spec in FILES.items():
        path = root / src
        require(not any(p.is_symlink() for p in path.parents), "redirected Pond component")
        data = regular(path, *spec)
        target = "usr/share/licenses/pond-interface/LICENSE" if src == "LICENSE" else (
            "etc/xdg/quickshell/" + src.removeprefix("shell/"))
        files[target] = data
    return files


def resources(work, root, offline):
    files = components(root)
    module = str(PLUGIN.parent / "qmldir")
    source = str(CORE) + ".12.1"
    qt = members(assets.package(work, PACKAGE, offline), [module, str(PLUGIN), source])
    files[module] = checked(qt[module], "00cc2a013380a0b98a2e218fa495dc12bf4d2be13c2788acf98fedd6b76c22e7", module)
    files[str(PLUGIN)] = checked(qt[str(PLUGIN)], ELFS[PLUGIN], str(PLUGIN))
    files[str(CORE)] = checked(qt[source], ELFS[CORE], source)
    return files


def retrieve():
    target = Path("build/pond")
    require(not target.parent.is_symlink(), "redirected build directory")
    target.parent.mkdir(exist_ok=True)
    if not target.exists() and not target.is_symlink():
        with tempfile.TemporaryDirectory(dir=target.parent) as folder:
            source = Path(folder) / "pond"
            for name, (size, digest) in FILES.items():
                url = f"https://raw.githubusercontent.com/bflycomputer/pond-interface/{REVISION}/{name}"
                path = source / name
                path.parent.mkdir(parents=True, exist_ok=True)
                subprocess.run(["curl", "-q", "-fsS", "--proto", "=https", "--max-time", "30",
                                "--retry", "2", "--max-filesize", str(size), "-o", path, url], check=True)
                regular(path, size, digest)
            source.rename(target)
    components(target)
    print(f"Verified Pond controls at {REVISION} in {target}")


if __name__ == "__main__":
    require(sys.argv[1:] == ["--fetch"], "Use --fetch")
    retrieve()
