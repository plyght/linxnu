import QtQuick
import Quickshell
import Quickshell.Io

Card {
    id: root
    property int capacity: 6
    signal windowsRequested()
    readonly property var spaces: NiriMsg.workspaces.filter(space => space.output === NiriMsg.focusedOutputName)
    readonly property int active: spaces.findIndex(space => space.isFocused)
    readonly property int start: Math.max(0, Math.min(spaces.length - capacity, active - Math.floor(capacity / 2)))

    visible: events.connected && events.ready && active >= 0
    width: row.width + 4
    height: 28

    Socket {
        id: events
        property bool ready: false
        path: Quickshell.env("NIRI_SOCKET")
        connected: true
        onConnectedChanged: {
            ready = false
            if (connected) {
                write(JSON.stringify("EventStream") + "\n")
                flush()
            }
        }
        parser: SplitParser {
            onRead: line => {
                const message = JSON.parse(line)
                if (events.ready)
                    NiriMsg._handleEvent(message)
                else if (message.Ok === "Handled")
                    events.ready = true
                else
                    events.connected = false
            }
        }
    }

    Row {
        id: row
        x: 2
        y: 2
        spacing: 2
        Repeater {
            model: root.spaces.slice(root.start, root.start + root.capacity)
            delegate: Rectangle {
                id: chip
                required property var modelData
                width: 24
                height: 24
                radius: width / 2
                color: modelData.isFocused ? Theme.colors.accent : "transparent"
                function activate() {
                    if (!switcher.enabled)
                        return
                    if (modelData.isFocused)
                        root.windowsRequested()
                    else
                        NiriMsg.focusWorkspace(modelData.id)
                }
                Accessible.role: Accessible.Button
                Accessible.name: "Workspace " + modelData.idx + (modelData.isFocused ? ", focused" : "")
                Accessible.onPressAction: activate()
                MouseArea {
                    id: switcher
                    anchors.fill: parent
                    enabled: !!Quickshell.env("LINXNU_NIRI_ACTIONS") &&
                             (!chip.modelData.isFocused || root.spaces.some(space => space.hasWindows) ||
                              Quickshell.env("QSG_RHI_BACKEND") === "opengl")
                    cursorShape: Qt.PointingHandCursor
                    onClicked: chip.activate()
                }
                Text {
                    anchors.centerIn: parent
                    text: chip.modelData.idx
                    color: chip.modelData.isFocused ? Theme.colors.sidebarBackground : Theme.sidebarForeground
                    font.family: Theme.fontFamily
                    font.pixelSize: 13
                }
                Rectangle {
                    visible: !!chip.modelData.hasWindows
                    x: 9
                    y: 19
                    width: 6
                    height: 2
                    radius: 1
                    color: chip.modelData.isFocused ? Theme.colors.sidebarBackground : Theme.colors.accent
                }
            }
        }
    }
}
