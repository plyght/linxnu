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
    property var labels: []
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
        const label = labels[commands.indexOf(name)]
        if (label && label.toLowerCase() !== name.toLowerCase())
            return label + " (" + name + ")"
        switch (name) {
        case "foot": return "Foot terminal"
        case "mg": return "Mg text editor"
        case "nano": return "Nano text editor"
        case "nnn": return "Files (nnn)"
        case "vim": return "Vim text editor"
        case "pcmanfm": return "PCManFM file manager"
        case "l3afpad": return "L3afpad text editor"
        case "gnome-calendar": return "GNOME Calendar"
        case "gnome-chess": return "GNOME Chess"
        case "kgx": return "GNOME Console"
        case "ghex": return "GHex hex editor"
        case "loupe": return "Image Viewer (Loupe)"
        case "nautilus": return "Files (Nautilus)"
        case "gnome-text-editor": return "GNOME Text Editor"
        case "baobab": return "Disk Usage Analyzer"
        case "gnome-clocks": return "GNOME Clocks"
        case "gnome-font-viewer": return "GNOME Fonts"
        case "weston-simple-shm": return "Wayland demo"
        case "weston-simple-egl": return "OpenGL ES demo"
        case "vkcube": return "Vulkan cube"
        case "weston-simple-vulkan": return "Vulkan triangle"
        case "es2gears_wayland": return "OpenGL ES gears"
        case "vkgears": return "Vulkan gears"
        default: return name
        }
    }

    function problem(reason) {
        switch (reason) {
        case "start": return "The app couldn't start."
        case "exit": return "The app quit unexpectedly."
        case "limit": return "8 apps are already open. Close one and try again."
        case "display": return "The X11 display couldn't start."
        case "settings": return "The Linux installation is missing required GNOME settings."
        default: return ""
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
        if (commands.length) {
            if (!apps || typeof apps !== "object" || Array.isArray(apps) || Object.keys(apps).length !== 2
                    || !commands.includes(apps.app) || !problem(apps.reason)) {
                link.connected = false
                return
            }
            notice.name = title(apps.app)
            notice.message = problem(apps.reason)
            timeout.restart()
            return
        }
        if (!Array.isArray(apps) || !apps.length || apps.length > 32) {
            link.connected = false
            return
        }
        const entries = apps.map(app => Array.isArray(app) ? app : [app, ""])
        const names = entries.map(entry => entry[0])
        if (!entries.every((entry, i) => (entry.length === 2 || entry.length === 3) && typeof entry[0] === "string"
                           && /^[a-zA-Z0-9][a-zA-Z0-9._+-]{0,62}$/.test(entry[0]) && names.indexOf(entry[0]) === i
                           && typeof entry[1] === "string" && /^[a-z0-9 ]{0,320}$/.test(entry[1])
                           && (entry.length === 2 || (typeof entry[2] === "string"
                               && /^[^<>&/\\\x00-\x1f\x7f]{1,64}$/.test(entry[2]))))) {
            link.connected = false
            return
        }
        labels = entries.map(entry => entry[2] || "")
        keywords = entries.map(entry => entry[1])
        commands = names
    }

    function canQuickLaunch(name) {
        return ready && !menu.visible && commands.includes(name)
    }

    function quickLaunch(name) {
        if (!canQuickLaunch(name))
            return false
        link.write(name + "\n")
        link.flush()
        return true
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
            if (!connected) {
                timeout.stop()
                button.dismiss()
            }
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

    Timer {
        id: timeout
        interval: 8000
    }

    PanelWindow {
        id: notice
        property string name
        property string message
        readonly property int inset: Theme.sidebarOuterMargin
        readonly property int occupied: button.sidebar ? button.bar.exclusiveZone : 0
        screen: button.bar.screen
        visible: button.ready && timeout.running
        implicitWidth: Math.max(1, Math.min(344, (screen?.width ?? 344) - occupied - 2 * inset))
        implicitHeight: details.implicitHeight + 24
        color: "transparent"
        anchors { bottom: true; right: true }
        margins { bottom: inset; right: inset }
        WlrLayershell.layer: WlrLayer.Overlay
        WlrLayershell.namespace: "linxnu-app-error-" + (screen ? screen.name : "unknown")
        WlrLayershell.keyboardFocus: WlrKeyboardFocus.None
        WlrLayershell.exclusionMode: ExclusionMode.Ignore
        mask: Region { item: noticeCard; radius: noticeCard.radius }

        Card {
            id: noticeCard
            anchors.fill: parent
            color: Theme.colors.menuSurface
            border.width: 1
            border.color: Theme.colors.menuBorder
            Accessible.role: Accessible.Button
            Accessible.name: notice.name + ". " + notice.message + " Dismiss"
            Accessible.onPressAction: timeout.stop()

            Column {
                id: details
                x: 14
                y: 12
                spacing: 4
                width: Math.max(1, parent.width - 50)

                Text {
                    width: parent.width
                    text: notice.name
                    textFormat: Text.PlainText
                    elide: Text.ElideRight
                    color: Theme.colors.accent
                    font.family: Theme.fontFamily
                    font.pixelSize: 14
                    font.weight: Font.Medium
                }

                Text {
                    width: parent.width
                    text: notice.message
                    textFormat: Text.PlainText
                    wrapMode: Text.Wrap
                    maximumLineCount: 4
                    elide: Text.ElideRight
                    color: Theme.colors.text
                    font.family: Theme.fontFamily
                    font.pixelSize: 13
                }
            }

            Text {
                anchors.right: parent.right
                anchors.rightMargin: 14
                y: 9
                text: "×"
                color: closeNotice.containsMouse ? Theme.colors.accent : Theme.colors.text
                font.family: Theme.fontFamily
                font.pixelSize: 18
            }

            MouseArea {
                id: closeNotice
                anchors.fill: parent
                hoverEnabled: true
                cursorShape: Qt.PointingHandCursor
                onClicked: timeout.stop()
            }
        }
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
