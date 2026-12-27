import Quickshell
import QtQuick

ShellRoot {
    Loader {
        active: !!Quickshell.env("LINXNU_SHELL")
        source: "CommandWindow.qml"
        onLoaded: item.inputBlocked = Qt.binding(() => panel.popup !== "" || !!apps.item?.pressing)
    }

    Loader {
        active: format.active && !!Quickshell.env("DBUS_SESSION_BUS_ADDRESS")
        source: "Notifications.qml"
        onLoaded: item.hour12 = Qt.binding(() => !!format.item?.checked)
    }

    SystemClock {
        id: clock
        precision: SystemClock.Seconds
    }

    Loader {
        id: calendar
        active: false
    }

    PanelWindow {
        id: panel
        property string popup: ""
        readonly property bool launcherReady: apps.item?.ready ?? false
        anchors {
            top: true
            left: true
            right: true
        }
        implicitHeight: 32
        color: "#152337"

        Loader {
            id: apps
            active: format.active && !!Quickshell.env("LINXNU_APPS")
            Component.onCompleted: {
                if (active)
                    setSource("AppMenu.qml", { bar: panel })
            }
        }

        Loader {
            id: workspaces
            active: format.active && !!Quickshell.env("NIRI_SOCKET")
            source: "Workspaces.qml"
            anchors.verticalCenter: parent.verticalCenter
            x: panel.width >= 640 ? 164 : (panel.width - width) / 2
            onLoaded: {
                item.capacity = Qt.binding(() => panel.width >= 760 ? 6 : 2)
                item.windowsRequested.connect(() => {
                    if (!format.controls) {
                        windows.item?.toggle()
                        return
                    }
                    if (!overview.active) {
                        overview.setSource("WorkspaceMap.qml", { bar: panel })
                        overview.active = true
                    }
                    panel.popup = panel.popup === "map" ? "" : "map"
                })
            }
        }

        Loader {
            id: overview
            active: false
        }

        Loader {
            id: windows
            active: workspaces.active && !!Quickshell.env("LINXNU_NIRI_ACTIONS")
            x: panel.width >= 760 ? Math.round(panel.width / 2) + 68 : workspaces.x + workspaces.width + 10
            width: Math.max(0, Math.min(304, panel.width - x - 220))
            height: panel.height
            Component.onCompleted: {
                if (active)
                    setSource("WindowPicker.qml", { bar: panel })
            }
        }

        Loader {
            id: format
            visible: !workspaces.active || panel.width >= 480
            active: Quickshell.env("LINXNU_POND") === "1"
            readonly property bool controls: Quickshell.env("QSG_RHI_BACKEND") === "opengl"
            source: controls ? "ClockSwitch.qml" : "Toggle.qml"
            anchors.verticalCenter: parent.verticalCenter
            x: panel.width >= 480 ? panel.width - 180 : (panel.width - width) / 2
            onLoaded: if (!controls) item.toggled.connect(value => item.checked = value)
        }

        Text {
            anchors.right: format.left
            anchors.rightMargin: 8
            anchors.verticalCenter: parent.verticalCenter
            visible: format.active && panel.width >= 480
            color: "#bfcee0"
            font.family: "DejaVu Sans"
            font.pixelSize: 13
            text: "12h"
        }

        Rectangle {
            x: 12
            y: 9
            width: 16
            height: 11
            radius: 2
            color: "transparent"
            border.width: 2
            border.color: "#50dcb6"
        }

        Rectangle {
            x: 16
            y: 21
            width: 8
            height: 2
            color: "#50dcb6"
        }

        Text {
            x: 36
            anchors.verticalCenter: parent.verticalCenter
            visible: !apps.item?.ready
            color: "#e9f1ff"
            font.family: "DejaVu Sans"
            font.pixelSize: format.active && panel.width < 320 ? 11 : 13
            text: panel.screen.width + " × " + panel.screen.height
        }

        Text {
            anchors.centerIn: parent
            visible: panel.width >= (workspaces.active ? 760 : format.active ? 600 : 480)
            color: "#bfcee0"
            font.family: "DejaVu Sans"
            font.pixelSize: 13
            text: Qt.formatDate(clock.date, "ddd, d MMM")
            MouseArea {
                anchors.fill: parent
                anchors.margins: -6
                enabled: format.active
                cursorShape: Qt.PointingHandCursor
                onClicked: {
                    if (!calendar.active) {
                        calendar.setSource("calendar/Window.qml", { bar: panel })
                        calendar.active = true
                    }
                    panel.popup = panel.popup === "calendar" ? "" : "calendar"
                }
            }
        }

        Text {
            anchors.right: parent.right
            anchors.rightMargin: 12
            anchors.verticalCenter: parent.verticalCenter
            color: "#50dcb6"
            font.family: "DejaVu Sans Mono"
            font.pixelSize: format.active && panel.width < 320 ? 12 : 14
            text: Qt.formatTime(clock.date, format.item?.checked ? "h:mm:ss AP" : "hh:mm:ss")
        }
    }
}
