import QtQuick
import Quickshell
import Quickshell.Io
import Quickshell.Wayland
import "calendar" as Calendar
import "minimap" as Minimap
import "wallpaper/desktop" as Wallpaper

ShellRoot {
    NiriEvents { id: events }

    Socket {
        id: preferences
        property bool ready: false
        property bool canWrite: false
        property string homeMode: ""
        property string picture: ""
        property bool pending: false
        property bool writeFailed: false
        property bool confirmed: false
        path: Quickshell.env("LINXNU_PREFERENCES") || ""
        connected: path.length > 0
        onConnectedChanged: {
            if (!connected) {
                if (pending) {
                    format.checked = confirmed
                    writeFailed = true
                }
                pending = false
                ready = false
                canWrite = false
                homeMode = ""
                picture = ""
            }
        }
        parser: SplitParser {
            onRead: line => preferences.accept(line)
        }

        function accept(line) {
            let next
            try {
                next = JSON.parse(line)
            } catch (error) {
                connected = false
                return
            }
            if ((ready && !pending) || !next || !Object.keys(Theme.schemes).includes(next.theme)
                    || (next.timeFormat !== undefined && !["12", "24"].includes(next.timeFormat))
                    || typeof next.writable !== "boolean"
                    || ![null, "ro", "rw"].includes(next.homeMode)
                    || (next.writable && next.homeMode !== "rw")
                    || (next.error !== undefined && typeof next.error !== "boolean")) {
                connected = false
                return
            }
            Theme.name = next.theme
            if (!ready && typeof next.wallpaper === "string" && next.wallpaper.length <= 11184834 &&
                    next.wallpaper.startsWith("data:image/png;base64,"))
                picture = next.wallpaper
            confirmed = next.timeFormat === "12"
            writeFailed = next.error === true || (pending && format.checked !== confirmed)
            format.checked = confirmed
            canWrite = next.writable
            homeMode = next.homeMode || ""
            ready = true
            pending = false
        }

        function changeClock(hour12) {
            if (!connected || !ready || !canWrite || pending)
                return
            pending = true
            write(hour12 ? "12\n" : "24\n")
            flush()
        }
    }

    Wallpaper.Window {
        screen: sidebar.screen
        custom: preferences.picture.length > 0
        imageSource: preferences.picture
    }

    Loader {
        active: !!Quickshell.env("LINXNU_SHELL")
        source: "CommandWindow.qml"
        onLoaded: item.inputBlocked = Qt.binding(() => sidebar.popup !== "" || map.dragSession.active ||
                                                  switcher.pressing || alertsPointer.pressed || !!launcher.item?.pressing)
    }

    Loader {
        id: notifications
        active: !!Quickshell.env("DBUS_SESSION_BUS_ADDRESS")
        source: "Notifications.qml"
        onLoaded: {
            item.hour12 = Qt.binding(() => format.checked)
            item.centerOpen = Qt.binding(() => sidebar.popup === "notifications")
        }
    }

    Loader {
        id: center
        active: false
    }

    Loader {
        id: calendar
        active: false
    }

    PanelWindow {
        id: sidebar
        property string popup: ""
        readonly property bool compact: screen && (screen.width < 660 || screen.height < 300)
        readonly property int cardWidth: compact ? Theme.sidebarCardCollapsedWidth : Theme.sidebarCardExpandedWidth
        readonly property bool launcherReady: launcher.item?.ready ?? false
        readonly property real notificationCardCenterY: stack.y + alerts.y + alerts.height / 2
        color: "transparent"
        implicitWidth: Theme.sidebarOuterMargin + Theme.sidebarCardExpandedWidth
        anchors { left: true; top: true; bottom: true }
        WlrLayershell.layer: WlrLayer.Top
        WlrLayershell.namespace: "pond-sidebar"
        WlrLayershell.keyboardFocus: map.dragSession.active ? WlrKeyboardFocus.Exclusive : WlrKeyboardFocus.None
        WlrLayershell.exclusionMode: ExclusionMode.Normal
        exclusiveZone: Theme.sidebarOuterMargin + cardWidth
        mask: Region { item: stack }

        function launch(id) {
            const space = NiriMsg.workspaces.find(row => row.id === id)
            if (!space || !launcherReady || map.dragSession.active)
                return
            if (space.isFocused)
                popup = "apps"
            else
                NiriMsg._move([{ FocusWorkspace: { reference: { Id: id } } }], ok => {
                    if (ok && sidebar.launcherReady)
                        sidebar.popup = "apps"
                })
        }

        Column {
            id: stack
            x: Theme.sidebarOuterMargin
            y: Theme.sidebarOuterMargin
            width: sidebar.cardWidth
            spacing: Theme.sidebarCardGap

            Calendar.Clock {
                id: clock
                visible: sidebar.height >= 286
                width: sidebar.cardWidth
                collapseProgress: sidebar.compact ? 1 : 0
                hour24: !format.checked
                onClicked: {
                    if (!calendar.active) {
                        calendar.setSource("calendar/Window.qml", { bar: sidebar })
                        calendar.active = true
                    }
                    sidebar.popup = sidebar.popup === "calendar" ? "" : "calendar"
                }
            }

            Minimap.Map {
                id: map
                visible: events.ready && events.connected
                screen: sidebar.screen
                collapseProgress: sidebar.compact ? 1 : 0
                launcherReady: sidebar.launcherReady
                maximumHeight: Math.max(48, sidebar.height - stack.y * 2 -
                    (clock.visible ? clock.height + stack.spacing : 0) -
                    (actions.visible ? actions.height + stack.spacing : 0) -
                    (options.visible ? options.height + stack.spacing : 0) -
                    (windows.visible ? windows.height + stack.spacing : 0) -
                    (alerts.visible ? alerts.height + stack.spacing : 0) -
                    (access.visible ? access.height + stack.spacing : 0))
                onFocusRequested: id => NiriMsg.focusWorkspace(id)
                onWindowRequested: id => {
                    if (!dragSession.active && NiriMsg.windowExists(id))
                        NiriMsg.focusWindow(id)
                }
                onAddRequested: id => sidebar.launch(id)
            }

            Card {
                id: actions
                width: sidebar.cardWidth
                height: 40
                visible: sidebar.launcherReady
                Loader {
                    id: launcher
                    anchors.fill: parent
                    active: !!Quickshell.env("LINXNU_APPS")
                    Component.onCompleted: {
                        if (active)
                            setSource("AppMenu.qml", { bar: sidebar, sidebar: true })
                    }
                }
            }

            Card {
                id: options
                width: sidebar.cardWidth
                height: 40
                visible: !sidebar.compact
                Text {
                    x: Theme.sidebarRowHorizontalPadding
                    anchors.verticalCenter: parent.verticalCenter
                    color: Theme.sidebarForeground
                    font.family: Theme.fontFamily
                    font.pixelSize: preferences.writeFailed ? 11 : 13
                    text: preferences.writeFailed ? "12-hour\nWrite failed" : "12-hour"
                }
                ClockSwitch {
                    id: format
                    enabled: !preferences.pending && (!preferences.connected || preferences.ready)
                    onToggled: preferences.changeClock(checked)
                    anchors.right: parent.right
                    anchors.rightMargin: Theme.sidebarRowHorizontalPadding
                    anchors.verticalCenter: parent.verticalCenter
                }
            }

            Card {
                id: windows
                width: sidebar.cardWidth
                height: 40
                visible: sidebar.height >= 160 && events.ready && events.connected &&
                         !!Quickshell.env("LINXNU_NIRI_ACTIONS") && switcher.windows.length > 0
                WindowPicker {
                    id: switcher
                    anchors.fill: parent
                    bar: sidebar
                    sidebarMode: true
                }
            }

            Card {
                id: alerts
                readonly property int count: notifications.item?.notificationCount ?? 0
                width: sidebar.cardWidth
                height: 40
                visible: count > 0 && sidebar.height >= 420
                Accessible.role: Accessible.Button
                Accessible.name: "Notifications, " + count
                Accessible.onPressAction: toggle()
                onVisibleChanged: {
                    if (!visible && sidebar.popup === "notifications")
                        sidebar.popup = ""
                }
                function toggle() {
                    if (!visible || map.dragSession.active)
                        return
                    if (!center.active) {
                        center.setSource("notifications/CenterWindow.qml", { bar: sidebar, inbox: notifications.item })
                        center.active = true
                    }
                    sidebar.popup = sidebar.popup === "notifications" ? "" : "notifications"
                }
                Text {
                    anchors.centerIn: parent
                    color: Theme.sidebarForeground
                    font.family: Theme.fontFamily
                    font.pixelSize: 13
                    text: (sidebar.compact ? "" : "Notifications  ") + alerts.count
                }
                MouseArea {
                    id: alertsPointer
                    anchors.fill: parent
                    cursorShape: Qt.PointingHandCursor
                    onClicked: alerts.toggle()
                }
            }

            Card {
                id: access
                width: sidebar.cardWidth
                height: 36
                visible: !sidebar.compact && preferences.ready && preferences.homeMode !== ""
                Text {
                    anchors.centerIn: parent
                    color: Theme.sidebarForeground
                    font.family: Theme.fontFamily
                    font.pixelSize: 12
                    text: preferences.homeMode === "rw" ? "Home · Read/write" : "Home · Read-only"
                }
            }
        }
    }
}
