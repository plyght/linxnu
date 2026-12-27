pragma ComponentBehavior: Bound
import QtQuick
import Quickshell
import Quickshell.Io
import Quickshell.Wayland

Item {
    id: button
    required property var bar
    property bool sidebar: false
    property var commands: []
    property var keywords: []
    readonly property bool ready: link.connected && commands.length > 0
    readonly property bool pressing: hit.pressed
    width: sidebar ? parent.width : 92
    height: sidebar ? parent.height : bar.height
    visible: ready
    Accessible.role: Accessible.Button
    Accessible.name: "Applications"
    Accessible.onPressAction: toggle()

    function toggle() {
        if (ready)
            bar.popup = bar.popup === "apps" ? "" : "apps"
    }

    function dismiss() {
        if (bar.popup === "apps")
            bar.popup = ""
    }

    function title(name) {
        switch (name) {
        case "foot": return "Foot terminal"
        case "mg": return "Mg text editor"
        case "nano": return "Nano text editor"
        case "nnn": return "Files (nnn)"
        case "weston-simple-shm": return "Wayland demo"
        case "weston-simple-egl": return "OpenGL ES demo"
        case "vkcube": return "Vulkan cube"
        case "weston-simple-vulkan": return "Vulkan triangle"
        case "es2gears_wayland": return "OpenGL ES gears"
        case "vkgears": return "Vulkan gears"
        default: return name
        }
    }

    function accept(line) {
        let apps
        try {
            apps = JSON.parse(line)
        } catch (error) {
            link.connected = false
            return
        }
        if (commands.length || !Array.isArray(apps) || !apps.length || apps.length > 32) {
            link.connected = false
            return
        }
        const entries = apps.map(app => Array.isArray(app) ? app : [app, ""])
        const names = entries.map(entry => entry[0])
        if (!entries.every((entry, i) => entry.length === 2 && typeof entry[0] === "string"
                           && /^[a-zA-Z0-9][a-zA-Z0-9._+-]{0,62}$/.test(entry[0]) && names.indexOf(entry[0]) === i
                           && typeof entry[1] === "string" && /^[a-z0-9 ]{0,320}$/.test(entry[1]))) {
            link.connected = false
            return
        }
        keywords = entries.map(entry => entry[1])
        commands = names
    }

    readonly property bool hasTerminal: ready && commands.includes("foot")

    function launchTerminal() {
        if (!hasTerminal || menu.visible)
            return
        link.write("foot\n")
        link.flush()
    }

    function launch(index) {
        if (!menu.visible || index < 0 || index >= commands.length)
            return
        dismiss()
        link.write(commands[index] + "\n")
        link.flush()
    }

    Socket {
        id: link
        path: Quickshell.env("LINXNU_APPS")
        connected: true
        onConnectedChanged: {
            if (!connected)
                button.dismiss()
        }
        parser: SplitParser {
            onRead: line => button.accept(line)
        }
    }

    Text {
        x: button.sidebar ? (parent.width - width) / 2 : 36
        anchors.verticalCenter: parent.verticalCenter
        color: hit.containsMouse || menu.visible ? "#50dcb6" : "#e9f1ff"
        font.family: Theme.fontFamily
        font.pixelSize: 13
        text: button.sidebar && button.width < 80 ? "Apps" : "Apps ▾"
    }

    MouseArea {
        id: hit
        anchors.fill: parent
        cursorShape: Qt.PointingHandCursor
        hoverEnabled: true
        onClicked: button.toggle()
    }

    PanelWindow {
        id: menu
        readonly property bool controls: Quickshell.env("QSG_RHI_BACKEND") === "opengl"
        screen: button.bar.screen
        visible: button.ready && button.bar.popup === "apps"
        color: "transparent"
        anchors { left: true; right: true; top: true; bottom: true }
        WlrLayershell.layer: WlrLayer.Overlay
        WlrLayershell.namespace: "linxnu-apps-" + (screen ? screen.name : "unknown")
        WlrLayershell.keyboardFocus: WlrKeyboardFocus.Exclusive
        WlrLayershell.exclusionMode: ExclusionMode.Ignore
        onVisibleChanged: {
            if (visible && !controls) {
                list.currentIndex = 0
                list.forceActiveFocus()
            }
        }

        MouseArea {
            anchors.fill: parent
            acceptedButtons: Qt.LeftButton | Qt.MiddleButton | Qt.RightButton
            onClicked: button.dismiss()
        }

        Loader {
            x: Theme.sidebarOuterMargin + (button.sidebar && menu.width >= button.bar.width +
                PanelStyle.fieldWidth + 2 * Theme.sidebarOuterMargin ? button.bar.width : 0)
            y: (button.sidebar ? 0 : button.bar.height) + Theme.sidebarOuterMargin
            width: Math.min(PanelStyle.fieldWidth, menu.width - x - Theme.sidebarOuterMargin)
            height: menu.height - y - Theme.sidebarOuterMargin
            active: menu.controls && menu.visible
            source: "AppSearch.qml"
            onLoaded: {
                item.options = button.commands.map((value, i) => ({
                    value, label: button.title(value), keywords: button.keywords[i]
                }))
                item.selected.connect(value => button.launch(button.commands.indexOf(value)))
                item.dismissed.connect(button.dismiss)
                item.focusQuery()
            }
        }

        Card {
            visible: !menu.controls
            x: Theme.sidebarOuterMargin
            y: button.bar.height + Theme.sidebarOuterMargin
            width: Math.min(244, menu.width - 2 * x)
            height: 16 + Math.min(list.count, Math.max(1, Math.floor((menu.height - y - 26) / 36))) * 36
            color: Theme.colors.menuSurface
            border.color: Theme.colors.menuBorder
            ListView {
                id: list
                anchors.fill: parent
                anchors.margins: 8
                clip: true
                keyNavigationWraps: true
                model: button.commands
                Keys.onReturnPressed: button.launch(currentIndex)
                Keys.onEnterPressed: button.launch(currentIndex)
                Keys.onEscapePressed: button.dismiss()
                delegate: Rectangle {
                    id: row
                    required property string modelData
                    required property int index
                    width: list.width
                    height: 36
                    radius: 9
                    color: ListView.isCurrentItem ? Theme.colors.accent : "transparent"
                    Accessible.role: Accessible.MenuItem
                    Accessible.name: label.text
                    Accessible.onPressAction: button.launch(index)

                    Text {
                        id: label
                        anchors.fill: parent
                        anchors.leftMargin: 12
                        anchors.rightMargin: 12
                        verticalAlignment: Text.AlignVCenter
                        color: row.ListView.isCurrentItem ? Theme.sidebarBackground : Theme.sidebarForeground
                        font.family: Theme.fontFamily
                        font.pixelSize: 14
                        elide: Text.ElideRight
                        text: button.title(row.modelData)
                    }

                    MouseArea {
                        anchors.fill: parent
                        hoverEnabled: true
                        cursorShape: Qt.PointingHandCursor
                        onEntered: list.currentIndex = row.index
                        onClicked: button.launch(row.index)
                    }
                }
            }
        }
    }
}
