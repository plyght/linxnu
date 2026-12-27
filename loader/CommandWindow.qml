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

    readonly property bool interactive: Quickshell.env("LINXNU_TERMINAL") === "1"
    property bool inputBlocked: false
    property string line: ""
    property int column: 0
    property var commands: []
    property int position: 0
    property string draft: ""
    property var selectedRow: null

    function selection(row) {
        if (row.selectedText.length) {
            if (selectedRow && selectedRow !== row)
                selectedRow.deselect()
            selectedRow = row
        } else if (selectedRow === row)
            selectedRow = null
    }

    function clipboardKey(event) {
        if (event.modifiers !== (Qt.ControlModifier | Qt.ShiftModifier) ||
            (event.key !== Qt.Key_C && event.key !== Qt.Key_V))
            return false
        event.accepted = true
        if (event.isAutoRepeat || inputBlocked || !shell.connected)
            return true
        if (event.key === Qt.Key_C) {
            if (selectedRow)
                selectedRow.copy()
            return true
        }
        pasteBuffer.paste()
        const value = pasteBuffer.text
        pasteBuffer.text = ""
        if (!value || value.length > 4095 || /[\x00-\x1f\x7f-\x9f\u2028\u2029]/.test(value))
            return true
        if (interactive) {
            shell.write(value)
            shell.flush()
        } else if (input.length - input.selectedText.length + value.length <= input.maximumLength) {
            input.remove(input.selectionStart, input.selectionEnd)
            input.insert(input.cursorPosition, value)
        }
        return true
    }

    TextEdit {
        id: pasteBuffer
        visible: false
        textFormat: TextEdit.PlainText
    }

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

    function receive(data) {
        if (!interactive) {
            append(data, false)
            return
        }
        const update = JSON.parse(data)
        for (const row of update[0])
            append(row, false)
        line = update[1]
        column = update[2]
        Qt.callLater(output.positionViewAtEnd)
    }

    function sendKey(event) {
        if (!shell.connected || !interactive || inputBlocked || clipboardKey(event))
            return
        let key = event.text
        if ((event.modifiers & Qt.ControlModifier) && event.key >= Qt.Key_A && event.key <= Qt.Key_Z) {
            key = String.fromCharCode(event.key - Qt.Key_A + 1)
            if (event.key === Qt.Key_L)
                history.clear()
        } else {
            switch (event.key) {
                case Qt.Key_Enter:
                case Qt.Key_Return: key = "\r"; break
                case Qt.Key_Backspace: key = "\x7f"; break
                case Qt.Key_Delete: key = "\x1b[3~"; break
                case Qt.Key_Escape: key = "\x1b"; break
                case Qt.Key_Tab: key = "\t"; break
                case Qt.Key_Home: key = "\x01"; break
                case Qt.Key_End: key = "\x05"; break
                case Qt.Key_Left: key = "\x02"; break
                case Qt.Key_Right: key = "\x06"; break
                case Qt.Key_Up: key = "\x10"; break
                case Qt.Key_Down: key = "\x0e"; break
            }
        }
        if (!key)
            return
        shell.write(key)
        shell.flush()
        event.accepted = true
    }

    Socket {
        id: shell
        path: Quickshell.env("LINXNU_SHELL")
        connected: true
        parser: SplitParser {
            onRead: data => terminal.receive(data)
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

    Component {
        id: currentLine
        TextEdit {
            width: output.width
            font.family: "DejaVu Sans Mono"
            font.pixelSize: 14
            textFormat: TextEdit.PlainText
            wrapMode: TextEdit.WrapAnywhere
            readOnly: true
            activeFocusOnPress: false
            selectByMouse: true
            persistentSelection: true
            onSelectedTextChanged: terminal.selection(this)
            Keys.onPressed: event => terminal.sendKey(event)
            color: "#f1f5ff"
            text: terminal.line
            cursorPosition: Math.min(length, terminal.column)
            cursorVisible: shell.connected
            cursorDelegate: Rectangle {
                color: "#50dcb6"
                width: 2
                height: 16
            }
        }
    }

    ListView {
        id: output
        focus: terminal.interactive
        Keys.onPressed: event => terminal.sendKey(event)
        footer: terminal.interactive ? currentLine : null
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
        delegate: TextEdit {
            required property string content
            required property bool command
            width: output.width
            font.family: "DejaVu Sans Mono"
            font.pixelSize: 14
            textFormat: TextEdit.PlainText
            wrapMode: TextEdit.WrapAnywhere
            readOnly: true
            activeFocusOnPress: false
            selectByMouse: true
            persistentSelection: true
            onSelectedTextChanged: terminal.selection(this)
            Keys.onPressed: event => terminal.sendKey(event)
            color: command ? "#50dcb6" : "#dce7ff"
            text: command ? "$ " + content : content
        }
    }

    Rectangle {
        id: entry
        visible: !terminal.interactive
        width: parent.width
        height: visible ? 42 : 0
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
            focus: !terminal.interactive
            readOnly: !shell.connected || terminal.inputBlocked
            Keys.enabled: !terminal.inputBlocked
            maximumLength: 4095
            font.family: "DejaVu Sans Mono"
            font.pixelSize: 14
            color: "#f1f5ff"
            selectionColor: "#2c5d89"
            selectByMouse: true
            onSelectedTextChanged: terminal.selection(this)
            Keys.onUpPressed: terminal.recall(-1)
            Keys.onDownPressed: terminal.recall(1)
            Keys.onPressed: event => {
                if (terminal.clipboardKey(event) || event.modifiers !== Qt.ControlModifier)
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
                if (!shell.connected || terminal.inputBlocked)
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
