import QtQuick
import Quickshell
import Quickshell.Wayland
import "settings/appearance" as Appearance

PanelWindow {
    id: window
    property bool writable: false
    signal chosen(string key)
    signal dismissed()
    visible: false
    color: "transparent"
    anchors { left: true; right: true; top: true; bottom: true }
    WlrLayershell.layer: WlrLayer.Overlay
    WlrLayershell.namespace: "pond-appearance"
    WlrLayershell.keyboardFocus: WlrKeyboardFocus.Exclusive
    WlrLayershell.exclusionMode: ExclusionMode.Ignore

    MouseArea {
        anchors.fill: parent
        acceptedButtons: Qt.LeftButton | Qt.MiddleButton | Qt.RightButton
        onClicked: window.dismissed()
    }

    Rectangle {
        anchors.centerIn: parent
        width: picker.implicitWidth
        height: 392
        radius: 24
        color: Theme.colors.panelSurface
        gradient: Theme.colors.panelGradient
        border.width: 1
        border.color: Theme.colors.panelBorder
        focus: true
        Keys.onEscapePressed: window.dismissed()
        MouseArea { anchors.fill: parent }
        Text {
            anchors.horizontalCenter: parent.horizontalCenter
            y: 22
            color: Theme.colors.text
            font.family: Theme.fontFamily
            font.pixelSize: 18
            font.weight: Font.DemiBold
            text: "Appearance"
        }
        Appearance.Panel {
            id: picker
            y: 57
            onChosen: key => window.chosen(key)
        }
        Text {
            anchors.horizontalCenter: parent.horizontalCenter
            anchors.bottom: parent.bottom
            anchors.bottomMargin: 20
            color: Theme.colors.text
            opacity: 0.75
            font.family: Theme.fontFamily
            font.pixelSize: 13
            text: window.writable ? "Changes apply to your Linux account" : "Preview for this session"
        }
    }
}
