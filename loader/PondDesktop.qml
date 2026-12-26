import QtQuick
import Quickshell
import Quickshell.Wayland
import "calendar" as Calendar
import "minimap" as Minimap
import "wallpaper/desktop" as Wallpaper

ShellRoot {
    NiriEvents { id: events }

    Wallpaper.Window {
        screen: sidebar.screen
    }

    Loader {
        active: !!Quickshell.env("LINXNU_SHELL")
        source: "CommandWindow.qml"
    }

    Loader {
        active: !!Quickshell.env("DBUS_SESSION_BUS_ADDRESS")
        source: "Notifications.qml"
        onLoaded: item.hour12 = Qt.binding(() => format.checked)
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
                    (options.visible ? options.height + stack.spacing : 0))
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
                    font.pixelSize: 13
                    text: "12-hour"
                }
                ClockSwitch {
                    id: format
                    anchors.right: parent.right
                    anchors.rightMargin: Theme.sidebarRowHorizontalPadding
                    anchors.verticalCenter: parent.verticalCenter
                }
            }
        }
    }
}
