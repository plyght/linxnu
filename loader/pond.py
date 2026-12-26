import os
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
    "shell/Card.qml": (982, "9eeabd7fa77bbe8466688b560d04af7a1ffb75a403ca7777eb882d79cdac961e"),
    "shell/IconButton.qml": (1142, "5cd5b5bcfd8ab1609f9ba9f4d1992308fc3885e635b8b8eb4562ed5676ccbf16"),
    "shell/PanelBackground.qml": (661, "02eed120e5f17ba93a52dc6c7df4626d26f8a5083247e106dc0ddca5c3903942"),
    "shell/Field.qml": (2727, "1de3bbe027362371caeca4a75b775fc28f467e5695210940742e1bb459469c54"),
    "shell/HoverAnimation.qml": (83, "f35b3ad2e965f4095c486eaf1892777a8e7952fc75153eafce5a6f8b6e6c5005"),
    "shell/calendar/Card.qml": (5754, "2ff05493acf43c91a1bb3ddfe2bef7f2ccef43be808dd3776449c8b5d02cd2ca"),
    "shell/calendar/Dates.js": (935, "a47e0b15ac11b0cdc0e9726442d0a408d6f63642fde6b044d2be1bbc3722acf7"),
    "shell/calendar/Window.qml": (1683, "6eaa1e89afe1a41895b89803d5741c341e0decb496dc39a238a3759c8bafb20b"),
    "shell/Motion.qml": (130, "7d47cdde0b90364f1a7a841168ad2bf28a4578a45a3c4d0f35702861cdde11f3"),
    "shell/notifications/Card.qml": (4713, "161b5421056c35faff0cc96e20bf91cfbd491f662483f82912f26aec9ffe0a25"),
    "shell/notifications/CloseButton.qml": (1364, "d414013c9df85648b52e8754242349bd823cb0ac0f89459f99d46485f1c139eb"),
    "shell/notifications/State.qml": (8908, "ad914c6a3307363bc764022c23a8deb5b2eec5b6f03c5b66f88e8bc2e4353f24"),
    "shell/notifications/Style.qml": (978, "9cc9d31362617a1041b9fe631cc21884fb22dc503cb10c60ae9a49e93b90f366"),
    "shell/NiriMsg.qml": (18444, "66d82feffe3304eb667be868dcd0a8139f50b47aea742299cb2046e6222b550c"),
    "shell/ScrollWheel.qml": (1387, "0c0f42eb5b128b2dda8731009a438ca88d936d444d8363f3399facc8fccc2a65"),
    "shell/Shadow.qml": (605, "f370b3e46e64d9b10f49c538ccecd410c0f0c5aee25f8a7aa724bc69a2f2b488"),
    "shell/settings/Dropdown.qml": (3768, "d1eb745a91aa28cdd9ae0810d5646e79a37ea77a04b5da8ee1cd41055c7e885c"),
    "shell/settings/Switcher.qml": (1999, "ad2b411cdb00455309b026114a14b485b6ec093c0e68ccfbde3e445f88a6bd42"),
    "shell/Toggle.qml": (2567, "50a4357f330c54b1710292e56f38edb77a7d2d7d82218ba7eab0896a843658b8"),
    "shell/PanelStyle.qml": (3787, "8f367d757dd9a417688142a99f31e170b2db59ad81d6bb960465d7e86baf2586"),
    "shell/Theme.qml": (5519, "6c39271c15ebfdd5bf6699d86e863d3080051cfafd349832f6b3691e51d5c380"),
    "shell/themes/Daylight.qml": (2242, "28b4bdde70215e1933bfbb9c769aa6fd82a9ddb9f517aaa2f7522f3326665943"),
    "shell/themes/Hazel.qml": (1099, "8d7d91fd64a62e4cc995f93b24433e150a9691cfec50fb84cb0ed7205e87d8de"),
    "shell/themes/North.qml": (1354, "56452f73274bd1ad17ba4b1fc45a326e93935d848f6ff3e76280cacfb00da157"),
    "shell/themes/Unthemed.qml": (4720, "45846be3dc92c8d2927ae6f9ee9baf4f62ae180af0fe364294bcab3f03f68f13"),
    "shell/themes/Wisteria.qml": (1341, "7e60bab85284e4d9b3d793cc0cb3947932e1c9375678415aa1fc3c9b994dcdba"),
}


def event_model(data):
    for start, end in (
        (b"import Pond.Screenshot", b"\n"),
        (b"  function openLauncher(", b"  function moveWindow("),
        (b"  function appMatches(", b"  function _handleEvent("),
        (b"    } else if (ev.ScreenshotCaptured)", b"    } else if (ev.OverviewOpenedOrClosed)"),
        (b"      if (a.focused && target", b"    } else if (ev.WorkspaceActiveWindowChanged)"),
        (b"    const focusedWorkspace =", b"    _recompute();"),
    ):
        first = data.index(start)
        last = data.index(end, first + len(start))
        data = data[:first] + data[last:]
    for before, after in (
        (b'Quickshell.execDetached(["niri", "msg", "action", "focus-window", "--id", String(id)]);',
         b'_move([{ FocusWindow: { id: id } }], () => {});'),
        (b'layout: w.layout, appId: w.app_id || ""', b'layout: w.layout, appId: w.app_id || "", title: w.title || ""'),
        (b'path: Quickshell.env("NIRI_SOCKET")', b'path: Quickshell.env("LINXNU_NIRI_ACTIONS")'),
        (b"    id: moveTimeout\n    interval: 1500", b"    id: moveTimeout\n    interval: 30000"),
        (b"    moveSocket.connected = true;", b"    if (moveSocket.connected) _nextMoveAction();\n"
                                           b"    else moveSocket.connected = true;"),
        (b"    moveSocket.connected = false;", b"    if (!success) moveSocket.connected = false;"),
    ):
        require(data.count(before) == 1, "unexpected Pond action socket")
        data = data.replace(before, after)
    require(b"execDetached" not in data and b"Process {" not in data, "unexpected process in Pond model")
    return data


def calendar_window(data):
    data = data.replace(b"Shell.Theme.sidebarOuterMargin + bar.cardWidth + 10",
                        b"Math.round((bar.width - calendar.width) / 2)")
    data = data.replace(b"panelTop: Shell.Theme.sidebarOuterMargin",
                        b"panelTop: bar.height + Shell.Theme.sidebarOuterMargin")
    for start, end in ((b"  BackgroundEffect.", b"  anchors"),
                       (b"  mask: Region", b"  onVisibleChanged"),
                       (b"  Shell.Shadow", b"  Calendar.Card")):
        first = data.index(start)
        data = data[:first] + data[data.index(end, first):]
    return data


def panel_background(data):
    data = data.replace(b"stacked || Theme.translucent ? 0 : 1", b"stacked ? 0 : 1")
    return data[:data.index(b"  GradientFill {")] + b"  gradient: stacked ? null : fill\n}\n"


def navigation_button(data):
    data = data[:data.index(b"  property alias iconSourceSize")] + data[data.index(b"  property url iconSource"):]
    glyph = """
  Text {
    anchors.centerIn: parent
    color: Theme.colors.text
    font.family: "DejaVu Sans"
    font.pixelSize: root.iconWidth === 14 ? 16 : 22
    opacity: root.glyphOpacity
    rotation: root.iconWidth === 14 ? 0 : 90
    text: root.iconSource.toString().endsWith("return.svg") ? "↺"
          : root.iconSource.toString().endsWith("chevron-up.svg") ? "‹" : "›"
  }

"""
    return data[:data.index(b"  Image {")] + glyph.encode() + data[data.index(b"  MouseArea {"):]


def notification_card(data):
    data = data.replace(b"import Quickshell.Widgets\n", b"")
    data = data[:data.index(b"    Shell.PanelBorder {")] + (
        b"    border.color: Shell.PanelStyle.panelBorder\n    border.width: 1\n"
    ) + data[data.index(b"    Behavior on color"):]
    data = data[:data.index(b"  IconImage {")] + data[data.index(b"  Text {"):]
    data = data.replace(b"root.padding + (root.inlinePreview ? 0 : root.iconSize + 4)", b"root.padding")
    return data[:data.index(b"    text: !root.notification")] + (
        b'    text: root.notification?.time || ""\n'
    ) + data[data.index(b"    color: Notifications.Style.foreground"):]


def notification_state(data):
    return data[:data.index(b"import Quickshell")] + b"\nQtObject {\n" + (
        data[data.index(b"  function title("):data.index(b"  function relativeTimeLabel(")]
    ) + b"}\n"


def notification_close(data):
    data = data.replace(b"import QtQuick.Effects\n", b"")
    glyph = """
  Text {
    anchors.centerIn: parent
    color: Notifications.Style.foreground
    font.family: "DejaVu Sans"
    font.pixelSize: Notifications.Style.closeIconSize
    text: "×"
  }

"""
    return data[:data.index(b"  Image {")] + glyph.encode() + data[data.index(b"  MouseArea {"):]


def search_field(data):
    return data[:data.index(b"  IconButton {")] + b"}\n"


def application_options(data):
    return data.replace(b"source: Qt.resolvedUrl(", b'source: !visible ? "" : Qt.resolvedUrl(')


def components(root):
    root = Path(root)
    require(".." not in root.parts, "ambiguous Pond path")
    adapters = {"shell/Field.qml": search_field, "shell/settings/Dropdown.qml": application_options,
                "shell/NiriMsg.qml": event_model, "shell/calendar/Window.qml": calendar_window,
                "shell/notifications/Card.qml": notification_card,
                "shell/notifications/CloseButton.qml": notification_close,
                "shell/notifications/State.qml": notification_state,
                "shell/IconButton.qml": navigation_button, "shell/PanelBackground.qml": panel_background}
    files = {}
    for src, spec in FILES.items():
        path = root / src
        require(not any(p.is_symlink() for p in path.parents), "redirected Pond component")
        data = regular(path, *spec)
        if src.startswith("shell/notifications/"):
            data = data.replace(b'import ".." as Shell', b'import qs as Shell')
        target = "usr/share/licenses/pond-interface/LICENSE" if src == "LICENSE" else (
            "etc/xdg/quickshell/" + src.removeprefix("shell/"))
        files[target] = adapters[src](data) if src in adapters else data
    return files


def resources(work, root, offline):
    files = components(root)
    files["etc/xdg/quickshell/ClockSwitch.qml"] = regular(Path(__file__).with_name("ClockSwitch.qml"),
                                                         502, "f8e7b084f54d273f657a3fb76c50b15cd3f4b759ac72bfbd92faf364b42f066c")
    files["etc/xdg/quickshell/AppMenu.qml"] = regular(Path(__file__).with_name("AppMenu.qml"),
                                                     6320, "f955c46860f4f62664e09ee383ad3627de885530972a7e1d858d133d3ba2dded")
    files["etc/xdg/quickshell/AppSearch.qml"] = regular(Path(__file__).with_name("AppSearch.qml"),
                                                       1684, "a53c94b54e0427910e1cedbb739afe0a981a920ef0695f028ff3ec59692bc468")
    files["etc/xdg/quickshell/Workspaces.qml"] = regular(Path(__file__).with_name("Workspaces.qml"),
                                                        3323, "5d9b382db52f369b4a94c1191120dcb93474d7f6f6d4c40725a674c9fc96a77f")
    files["etc/xdg/quickshell/WindowPicker.qml"] = regular(Path(__file__).with_name("WindowPicker.qml"),
                                                          7759, "d34c5631323c9793b5b3f1ed2a6de241b7ed52909fea472856d986168356f0b0")
    files["etc/xdg/quickshell/Notifications.qml"] = regular(Path(__file__).with_name("Notifications.qml"),
                                                           2609, "bf01e96840ae8d67c39b9f3c892ab91b38dbe31e4a3e2b0c6c30c3c0b6aea564")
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
    with tempfile.TemporaryDirectory(dir=target.parent) as folder:
        for name, (size, digest) in FILES.items():
            destination = target / name
            require(not any(p.is_symlink() for p in destination.parents), "redirected Pond component")
            if destination.exists() or destination.is_symlink():
                regular(destination, size, digest)
                continue
            url = f"https://raw.githubusercontent.com/bflycomputer/pond-interface/{REVISION}/{name}"
            api = f"https://api.github.com/repos/bflycomputer/pond-interface/contents/{name}?ref={REVISION}"
            path = Path(folder) / name
            path.parent.mkdir(parents=True, exist_ok=True)
            fetch = ["curl", "-q", "-fsS", "--proto", "=https", "--max-time", "30",
                     "--retry", "2", "--max-filesize", str(size), "-o", path]
            if subprocess.run([*fetch, url]).returncode:
                path.unlink(missing_ok=True)
                subprocess.run([*fetch, "-H", "Accept: application/vnd.github.raw+json", api], check=True)
            regular(path, size, digest)
            destination.parent.mkdir(parents=True, exist_ok=True)
            os.link(path, destination)
    components(target)
    print(f"Verified Pond controls at {REVISION} in {target}")


if __name__ == "__main__":
    require(sys.argv[1:] == ["--fetch"], "Use --fetch")
    retrieve()
