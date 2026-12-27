pragma ComponentBehavior: Bound
import QtQuick
import Quickshell
import Quickshell.Wayland
import "settings" as Settings

Item {
    id: picker
    required property var bar
    property bool sidebarMode: false
    readonly property bool pressing: hit.pressed
    readonly property bool compact: sidebarMode && width < 80
    onVisibleChanged: if (sidebarMode && !visible) dismiss()
    readonly property var workspace: NiriMsg.workspaces.find(space => space.isFocused)
    readonly property var windows: Object.values(NiriMsg._windows)
        .filter(win => NiriMsg.onFocusedOutput(win.workspaceId))
        .sort((a, b) => NiriMsg._compareWindows(a, b))
    readonly property var current: windows.find(win => win.isFocused) ??
                                   windows.find(win => win.id === workspace?.activeWindowId)
    readonly property var shown: menu.scope === "all" ? windows
        : windows.filter(win => win.workspaceId === workspace?.id)
    onWindowsChanged: {
        if (!windows.length)
            dismiss()
    }

    function toggle() {
        if (windows.length)
            bar.popup = bar.popup === "windows" ? "" : "windows"
    }

    function dismiss() {
        if (bar && bar.popup === "windows")
            bar.popup = ""
    }

    function activate(win) {
        if (!menu.visible || !win || !NiriMsg.windowExists(win.id))
            return
        dismiss()
        NiriMsg.focusWindow(win.id)
    }

    function title(win) {
        return win ? (win.title || win.appId || "Window " + win.id) : "Windows"
    }

    Item {
        anchors.fill: parent
        visible: (picker.sidebarMode || picker.bar.width >= 640) && picker.windows.length > 0
        Accessible.role: Accessible.Button
        Accessible.name: "Show windows, " + windowTitle.text
        Accessible.onPressAction: picker.toggle()

        Rectangle {
            id: count
            x: picker.compact ? (parent.width - width) / 2 : picker.sidebarMode ? Theme.sidebarRowHorizontalPadding : 0
            width: 24
            height: 20
            anchors.verticalCenter: parent.verticalCenter
            radius: 6
            color: hit.containsMouse || menu.visible ? Theme.colors.accent : "#32415d"
            Text {
                anchors.centerIn: parent
                text: picker.windows.length
                font.family: Theme.fontFamily
                font.pixelSize: 12
                color: hit.containsMouse || menu.visible ? Theme.sidebarBackground : Theme.sidebarForeground
            }
        }
        Text {
            id: windowTitle
            visible: !picker.compact
            anchors.left: count.right
            anchors.leftMargin: 8
            anchors.right: parent.right
            anchors.rightMargin: picker.sidebarMode && !picker.compact ? Theme.sidebarRowHorizontalPadding : 0
            anchors.verticalCenter: parent.verticalCenter
            text: picker.title(picker.current)
            textFormat: Text.PlainText
            elide: Text.ElideRight
            maximumLineCount: 1
            color: "#e9f1ff"
            font.family: Theme.fontFamily
            font.pixelSize: 13
        }
        MouseArea {
            id: hit
            anchors.fill: parent
            hoverEnabled: true
            cursorShape: Qt.PointingHandCursor
            onClicked: picker.toggle()
        }
    }

    PanelWindow {
        id: menu
        property string scope: "all"
        visible: picker.bar.popup === "windows" && picker.windows.length > 0
        screen: picker.bar.screen
        color: "transparent"
        anchors { left: true; right: true; top: true; bottom: true }
        WlrLayershell.layer: WlrLayer.Overlay
        WlrLayershell.namespace: "linxnu-windows-" + (screen ? screen.name : "unknown")
        WlrLayershell.keyboardFocus: WlrKeyboardFocus.Exclusive
        WlrLayershell.exclusionMode: ExclusionMode.Ignore
        function selectScope(key) {
            scope = key
            list.currentIndex = Math.max(0, picker.shown.findIndex(win => win.id === picker.current?.id))
            list.forceActiveFocus()
        }
        onVisibleChanged: {
            if (visible)
                selectScope("all")
        }

        MouseArea {
            anchors.fill: parent
            acceptedButtons: Qt.LeftButton | Qt.MiddleButton | Qt.RightButton
            onClicked: picker.dismiss()
        }

        Card {
            x: Math.round((menu.width - width) / 2)
            y: (picker.sidebarMode ? 0 : picker.bar.height) + Theme.sidebarOuterMargin
            width: Math.min(340, menu.width - 2 * Theme.sidebarOuterMargin)
            height: 65 + Math.min(Math.max(1, list.count), Math.max(1, Math.floor((menu.height - y - 75) / 42))) * 42
            color: Theme.colors.menuSurface
            border.color: Theme.colors.menuBorder
            Keys.onEscapePressed: picker.dismiss()

            Settings.Switcher {
                readonly property int optionWidth: Math.floor((parent.width - 20) / 2)
                x: 8
                y: 8
                model: [
                    { key: "all", label: "All windows", width: optionWidth },
                    { key: "here", label: "This workspace", width: optionWidth }
                ]
                current: menu.scope
                onSelected: key => menu.selectScope(key)
            }

            ListView {
                id: list
                x: 8
                y: 57
                width: parent.width - 16
                height: parent.height - y - 8
                clip: true
                keyNavigationWraps: true
                model: picker.shown
                Keys.onReturnPressed: picker.activate(picker.shown[currentIndex])
                Keys.onEnterPressed: picker.activate(picker.shown[currentIndex])
                ScrollWheel { view: list }
                delegate: Rectangle {
                    id: row
                    required property var modelData
                    required property int index
                    readonly property bool chosen: ListView.isCurrentItem
                    width: list.width
                    height: 42
                    radius: 9
                    color: chosen ? Theme.colors.accent : "transparent"
                    Accessible.role: Accessible.MenuItem
                    Accessible.name: label.text
                    Accessible.onPressAction: picker.activate(row.modelData)

                    Text {
                        anchors.left: parent.left
                        anchors.leftMargin: 12
                        anchors.verticalCenter: parent.verticalCenter
                        text: NiriMsg.workspaces.find(space => space.id === row.modelData.workspaceId)?.idx ?? ""
                        color: row.chosen ? Theme.sidebarBackground : Theme.colors.accent
                        font.family: Theme.fontFamily
                        font.pixelSize: 13
                    }
                    Text {
                        id: label
                        anchors.fill: parent
                        anchors.leftMargin: 42
                        anchors.rightMargin: 12
                        verticalAlignment: Text.AlignVCenter
                        text: picker.title(row.modelData)
                        textFormat: Text.PlainText
                        elide: Text.ElideRight
                        maximumLineCount: 1
                        color: row.chosen ? Theme.sidebarBackground : Theme.sidebarForeground
                        font.family: Theme.fontFamily
                        font.pixelSize: 14
                    }
                    MouseArea {
                        anchors.fill: parent
                        hoverEnabled: true
                        cursorShape: Qt.PointingHandCursor
                        onEntered: list.currentIndex = row.index
                        onClicked: picker.activate(row.modelData)
                    }
                }
            }
            Text {
                anchors.centerIn: list
                visible: !list.count
                text: "No windows on this workspace"
                color: Theme.sidebarForeground
                font.family: Theme.fontFamily
                font.pixelSize: 13
            }
        }
    }
}
