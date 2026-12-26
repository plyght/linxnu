import Quickshell
import Quickshell.Io
import QtQuick

FloatingWindow {
    id: terminal
    title: "Bash"
    color: "#101824"
    implicitWidth: 720
    implicitHeight: 460
    visible: true

    property var commands: []
    property int position: 0
    property string draft: ""

    function append(line, submitted) {
        if (history.count === 512)
            history.remove(0)
        history.append({ content: line.slice(0, 8192), command: submitted })
        Qt.callLater(output.positionViewAtEnd)
    }

    function recall(delta) {
        if (position === commands.length)
            draft = input.text
        position = Math.max(0, Math.min(commands.length, position + delta))
        input.text = position === commands.length ? draft : commands[position]
        input.cursorPosition = input.text.length
    }

    Socket {
        id: shell
        path: Quickshell.env("LINXNU_SHELL")
        connected: true
        parser: SplitParser {
            onRead: line => terminal.append(line, false)
        }
    }

    ListModel {
        id: history
    }

    Rectangle {
        id: bar
        width: parent.width
        height: 38
        color: "#1b293b"
        Text {
            x: 16
            anchors.verticalCenter: parent.verticalCenter
            font.family: "DejaVu Sans"
            font.pixelSize: 13
            color: "#d5e2f4"
            text: "Bash"
        }
        Text {
            anchors.right: parent.right
            anchors.rightMargin: 16
            anchors.verticalCenter: parent.verticalCenter
            font.family: "DejaVu Sans"
            font.pixelSize: 12
            color: "#a6b8cf"
            text: shell.connected ? "Arch Linux ARM" : "Disconnected"
        }
    }

    ListView {
        id: output
        anchors {
            top: bar.bottom
            bottom: entry.top
            left: parent.left
            right: parent.right
            margins: 14
        }
        clip: true
        spacing: 3
        model: history
        onHeightChanged: positionViewAtEnd()
        delegate: Text {
            required property string content
            required property bool command
            width: output.width
            font.family: "DejaVu Sans Mono"
            font.pixelSize: 14
            textFormat: Text.PlainText
            wrapMode: Text.WrapAnywhere
            color: command ? "#50dcb6" : "#dce7ff"
            text: command ? "$ " + content : content
        }
    }

    Rectangle {
        id: entry
        width: parent.width
        height: 42
        anchors.bottom: parent.bottom
        color: "#172334"
        Text {
            id: prompt
            x: 14
            anchors.verticalCenter: parent.verticalCenter
            font.family: "DejaVu Sans Mono"
            font.pixelSize: 14
            color: "#50dcb6"
            text: "$"
        }
        TextInput {
            id: input
            anchors {
                left: prompt.right
                leftMargin: 8
                right: parent.right
                rightMargin: 14
                verticalCenter: parent.verticalCenter
            }
            clip: true
            focus: true
            readOnly: !shell.connected
            maximumLength: 4095
            font.family: "DejaVu Sans Mono"
            font.pixelSize: 14
            color: "#f1f5ff"
            selectionColor: "#2c5d89"
            selectByMouse: true
            Keys.onUpPressed: terminal.recall(-1)
            Keys.onDownPressed: terminal.recall(1)
            Keys.onPressed: event => {
                if (event.modifiers !== Qt.ControlModifier)
                    return
                if (event.key === Qt.Key_L)
                    history.clear()
                else if (event.key === Qt.Key_U)
                    clear()
                else if (event.key === Qt.Key_D && !text)
                    shell.connected = false
                else
                    return
                event.accepted = true
            }
            onAccepted: {
                if (!shell.connected)
                    return
                if (text.length > 0) {
                    if (terminal.commands.length === 128)
                        terminal.commands.shift()
                    terminal.commands.push(text)
                }
                terminal.position = terminal.commands.length
                terminal.draft = ""
                terminal.append(text, true)
                shell.write(text + "\n")
                shell.flush()
                clear()
            }
        }
    }
}
