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
        property string requestedTheme: ""
        property bool themeFailed: false
        property bool writeFailed: false
        property bool confirmed: false
        path: Quickshell.env("LINXNU_PREFERENCES") || ""
        connected: path.length > 0
        onConnectedChanged: {
            if (!connected) {
                if (requestedTheme !== "") {
                    themeFailed = true
                    requestedTheme = ""
                } else if (pending) {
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
            if (requestedTheme !== "") {
                themeFailed = next.error === true || next.theme !== requestedTheme
                requestedTheme = ""
            } else {
                writeFailed = next.error === true || (pending && format.checked !== confirmed)
            }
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

        function chooseTheme(key) {
            if (pending || (connected && !ready) || !Object.keys(Theme.schemes).includes(key))
                return
            themeFailed = false
            if (key !== Theme.name) {
                if (canWrite && connected) {
                    requestedTheme = key
                    pending = true
                    write("theme " + key + "\n")
                    flush()
                } else {
                    Theme.name = key
                }
            }
            sidebar.popup = ""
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
        id: documents
        active: !!Quickshell.env("LINXNU_FILES")
        source: "HomeFiles.qml"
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

    Loader {
        active: sidebar.popup === "appearance"
        source: "Appearance.qml"
        onStatusChanged: {
            if (status === Loader.Error) {
                preferences.themeFailed = true
                sidebar.popup = ""
            }
        }
        onLoaded: {
            item.screen = sidebar.screen
            item.writable = Qt.binding(() => preferences.canWrite)
            item.chosen.connect(key => preferences.chooseTheme(key))
            item.dismissed.connect(() => sidebar.popup = "")
            item.visible = true
        }
    }

    PanelWindow {
        id: sidebar
        property string popup: ""
        property bool collapsed: false
        readonly property bool constrained: !!screen && (screen.width < 660 || screen.height < 300)
        readonly property bool compact: constrained || collapsed
        property real collapseProgress: compact ? 1 : 0
        Behavior on collapseProgress {
            enabled: !sidebar.constrained
            Motion {}
        }
        readonly property bool expanded: !compact && collapseProgress === 0
        readonly property real cardWidth: Theme.lerp(Theme.sidebarCardExpandedWidth, Theme.sidebarCardCollapsedWidth,
                                                     Theme.collapseWidth(collapseProgress))
        readonly property bool launcherReady: launcher.item?.ready ?? false
        readonly property real notificationCardCenterY: stack.y + alerts.y + alerts.height / 2
        color: "transparent"
        implicitWidth: Theme.sidebarOuterMargin + Theme.sidebarCardExpandedWidth
        anchors { left: true; top: true; bottom: true }
        WlrLayershell.layer: WlrLayer.Top
        WlrLayershell.namespace: "pond-sidebar"
        WlrLayershell.keyboardFocus: map.dragSession.active ? WlrKeyboardFocus.Exclusive : WlrKeyboardFocus.None
        WlrLayershell.exclusionMode: ExclusionMode.Normal
        exclusiveZone: Theme.sidebarOuterMargin +
                       (compact ? Theme.sidebarCardCollapsedWidth : Theme.sidebarCardExpandedWidth)
        mask: Region { item: stack }

        readonly property bool shortcutsReady: popup === "" && !map.dragSession.active && !documents.item?.leaving

        Shortcut {
            sequence: "Alt+B"
            context: Qt.ApplicationShortcut
            autoRepeat: false
            enabled: sidebar.shortcutsReady && !sidebar.constrained
            onActivated: sidebar.collapsed = !sidebar.collapsed
        }

        Shortcut {
            sequence: "Alt+E"
            context: Qt.ApplicationShortcut
            autoRepeat: false
            enabled: sidebar.shortcutsReady && (!!documents.item || !!launcher.item?.canQuickLaunch("nautilus"))
            onActivated: {
                if (!launcher.item?.quickLaunch("nautilus"))
                    access.openHome()
            }
        }

        Shortcut {
            sequence: "Alt+Return"
            context: Qt.ApplicationShortcut
            autoRepeat: false
            enabled: sidebar.shortcutsReady && !!launcher.item?.canQuickLaunch("foot")
            onActivated: launcher.item.quickLaunch("foot")
        }

        Shortcut {
            sequence: "Ctrl+Shift+Space"
            context: Qt.ApplicationShortcut
            autoRepeat: false
            enabled: sidebar.launcherReady && !map.dragSession.active && !documents.item?.leaving &&
                     (sidebar.popup === "" || sidebar.popup === "apps")
            onActivated: launcher.item.toggle()
        }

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

        Repeater {
            model: [clock, map, actions, options, windows, alerts, access, appearance]
            delegate: Rectangle {
                required property Rectangle modelData
                visible: Theme.translucent && modelData.visible
                x: stack.x + modelData.x
                y: stack.y + modelData.y
                width: modelData.width
                height: modelData.height
                radius: modelData.radius
                color: Theme.sidebarBackground
            }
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
                collapseProgress: sidebar.collapseProgress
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
                collapseProgress: sidebar.collapseProgress
                launcherReady: sidebar.launcherReady
                maximumHeight: Math.max(48, sidebar.height - stack.y * 2 -
                    (clock.visible ? clock.height + stack.spacing : 0) -
                    (actions.visible ? actions.height + stack.spacing : 0) -
                    (options.visible ? options.height + stack.spacing : 0) -
                    (windows.visible ? windows.height + stack.spacing : 0) -
                    (alerts.visible ? alerts.height + stack.spacing : 0) -
                    (access.visible ? access.height + stack.spacing : 0) -
                    (appearance.visible ? appearance.height + stack.spacing : 0))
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
                visible: sidebar.expanded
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
                    text: (sidebar.expanded ? "Notifications  " : "") + alerts.count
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
                visible: sidebar.expanded && preferences.ready && preferences.homeMode !== ""
                Accessible.role: Accessible.Button
                Accessible.name: "Home files, " + (preferences.homeMode === "rw" ? "read/write" : "read-only")
                Accessible.onPressAction: openHome()
                function openHome() {
                    if (!documents.item || map.dragSession.active)
                        return
                    sidebar.popup = ""
                    if (documents.item.visible) {
                        const win = Object.values(NiriMsg._windows).find(w =>
                            w.appId === "org.quickshell" && w.title === "Files")
                        if (win && !win.isFocused)
                            NiriMsg.focusWindow(win.id)
                    }
                    documents.item.show()
                }
                Text {
                    anchors.centerIn: parent
                    color: Theme.sidebarForeground
                    font.family: Theme.fontFamily
                    font.pixelSize: 12
                    text: (documents.item ? "Files" : "Home") +
                          (preferences.homeMode === "rw" ? " · Read/write" : " · Read-only")
                }
                MouseArea {
                    anchors.fill: parent
                    enabled: !!documents.item
                    cursorShape: Qt.PointingHandCursor
                    onClicked: access.openHome()
                }
            }

            Card {
                id: appearance
                width: sidebar.cardWidth
                height: 40
                visible: sidebar.expanded && sidebar.height >= 490 &&
                    Quickshell.env("QSG_RHI_BACKEND") === "opengl"
                enabled: !preferences.pending && (!preferences.connected || preferences.ready)
                Accessible.role: Accessible.Button
                Accessible.name: "Appearance, " + Theme.name
                Accessible.onPressAction: show()
                onVisibleChanged: {
                    if (!visible && sidebar.popup === "appearance")
                        sidebar.popup = ""
                }
                function show() {
                    if (enabled && visible)
                        sidebar.popup = "appearance"
                }
                Rectangle {
                    x: Theme.sidebarRowHorizontalPadding
                    anchors.verticalCenter: parent.verticalCenter
                    width: 14
                    height: 14
                    radius: 7
                    color: Theme.colors.notificationCloseFill
                }
                Column {
                    x: Theme.sidebarRowHorizontalPadding + 24
                    anchors.verticalCenter: parent.verticalCenter
                    Text {
                        color: Theme.sidebarForeground
                        font.family: Theme.fontFamily
                        font.pixelSize: 13
                        text: "Appearance"
                    }
                    Text {
                        color: Theme.sidebarForeground
                        opacity: 0.8
                        font.family: Theme.fontFamily
                        font.pixelSize: 11
                        text: preferences.themeFailed ? "Change failed"
                            : Theme.name.charAt(0).toUpperCase() + Theme.name.slice(1)
                    }
                }
                MouseArea {
                    anchors.fill: parent
                    cursorShape: Qt.PointingHandCursor
                    onClicked: appearance.show()
                }
            }
        }
    }
}
