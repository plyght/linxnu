import QtQuick
import QtQuick.Controls as Controls

Controls.Switch {
    id: clockSwitch
    Accessible.name: "Use 12-hour clock"
    implicitWidth: indicator.implicitWidth
    implicitHeight: indicator.implicitHeight
    padding: 0
    hoverEnabled: true
    background: null
    contentItem: null
    indicator: Toggle {
        checked: clockSwitch.checked
        enabled: false
        trackAlpha: clockSwitch.hovered ? 0.12 : 0.06
    }
    HoverHandler { cursorShape: Qt.PointingHandCursor }
}
