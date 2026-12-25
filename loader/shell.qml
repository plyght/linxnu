import Quickshell
import QtQuick

ShellRoot {
    SystemClock {
        id: clock
        precision: SystemClock.Seconds
    }

    PanelWindow {
        id: panel
        anchors {
            top: true
            left: true
            right: true
        }
        implicitHeight: 32
        color: "#152337"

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
            color: "#e9f1ff"
            font.family: "DejaVu Sans"
            font.pixelSize: 13
            text: panel.screen.width + " × " + panel.screen.height
        }

        Text {
            anchors.centerIn: parent
            visible: panel.width >= 480
            color: "#bfcee0"
            font.family: "DejaVu Sans"
            font.pixelSize: 13
            text: Qt.formatDate(clock.date, "ddd, d MMM")
        }

        Text {
            anchors.right: parent.right
            anchors.rightMargin: 12
            anchors.verticalCenter: parent.verticalCenter
            color: "#50dcb6"
            font.family: "DejaVu Sans Mono"
            font.pixelSize: 14
            text: Qt.formatTime(clock.date, "hh:mm:ss")
        }
    }
}
