pragma ComponentBehavior: Bound
import QtQuick
import Quickshell
import Quickshell.Io

FloatingWindow {
    id: files
    title: "Files"
    visible: false
    color: Theme.colors.menuSurface
    implicitWidth: 660
    implicitHeight: 510

    property var entries: []
    property bool previous: false
    property bool following: false
    property string directory: "~"
    property bool writable: false
    property string mode: "list"
    property string pending: ""
    property string problem: ""
    property string notice: ""
    property string leaving: ""
    property string filename: ""
    property string original: ""
    property string lineEnding: "\n"
    property bool preserved: true
    property var chosen: null

    readonly property bool editing: mode === "edit" || mode === "create"
    readonly property bool naming: mode === "rename" || mode === "mkdir" || mode === "create"
    readonly property bool dirty: editing && (editor.text !== original || (mode === "create" && nameField.text.length > 0))
    readonly property bool ready: link.connected && !pending && !leaving
    readonly property bool canEdit: ready && writable && preserved
    readonly property bool canSave: canEdit && dirty && (mode !== "create" || nameField.text.length > 0)

    function request(message) {
        if (!ready)
            return
        pending = message.op
        problem = ""
        notice = ""
        link.write(JSON.stringify(message) + "\n")
        link.flush()
    }

    function show() {
        if (minimized)
            minimized = false
        if (!visible) {
            visible = true
            if (!dirty && !pending)
                request({op: "list"})
        }
        Qt.callLater(refocus)
    }

    function refocus() {
        if (!visible)
            return
        if (leaving)
            keep.forceActiveFocus()
        else if (naming && (!editing || !nameField.text))
            nameField.forceActiveFocus()
        else if (editing)
            editor.forceActiveFocus()
        else
            list.forceActiveFocus()
    }

    function clearForm() {
        mode = "list"
        filename = ""
        nameField.text = ""
        editor.text = ""
        original = ""
        chosen = null
        preserved = true
        lineEnding = "\n"
        problem = ""
        notice = ""
    }

    function leave(destination) {
        if (pending || leaving)
            return
        if (dirty) {
            leaving = destination
            refocus()
        } else {
            finish(destination)
        }
    }

    function finish(destination) {
        const reload = editing
        leaving = ""
        clearForm()
        if (destination === "close") {
            visible = false
        } else {
            if (reload)
                request({op: "list"})
            refocus()
        }
    }

    function stay() {
        leaving = ""
        refocus()
    }

    onClosed: {
        if (pending || dirty) {
            if (!pending)
                leaving = "close"
            Qt.callLater(() => {
                visible = true
                refocus()
            })
        } else {
            finish("close")
        }
    }

    function begin(action, entry) {
        if (!ready || !writable || mode !== "list")
            return
        clearForm()
        mode = action
        if (action === "rename") {
            chosen = entry
            nameField.text = entry.name
        }
        nameField.forceActiveFocus()
        nameField.selectAll()
    }

    function utf8Bytes(value) {
        try {
            return encodeURIComponent(value).replace(/%[0-9A-F]{2}/g, ".").length
        } catch (error) {
            return -1
        }
    }

    function commit() {
        if (!canEdit || (editing && !canSave))
            return
        const name = nameField.text
        if (naming && (!name || name[0] === "." || /[\/\x00-\x1f\x7f]/.test(name)
                || utf8Bytes(name) < 0 || utf8Bytes(name) > 255)) {
            problem = "Use a visible name of up to 255 bytes without a slash."
            nameField.forceActiveFocus()
            return
        }
        if (editing) {
            const text = editor.text.replace(/\n/g, lineEnding)
            const bytes = utf8Bytes(text)
            if (bytes < 0 || bytes > 65536) {
                problem = "Use valid UTF-8 text up to 64 KiB."
                return
            }
            request(mode === "create" ? {op: "create", name, text} : {op: "save", text})
        } else if (mode === "mkdir") {
            request({op: "mkdir", name})
        } else if (mode === "rename" && chosen) {
            request({op: "rename", id: chosen.id, name})
        }
    }

    function openEntry(index) {
        if (mode !== "list" || !ready || index < 0 || index >= entries.length)
            return
        const entry = entries[index]
        if (!entry.dir && entry.size > 65536) {
            problem = "Choose a text file up to 64 KiB."
            return
        }
        request({op: "open", id: entry.id})
    }

    function receive(line) {
        const op = pending
        pending = ""
        let result
        try {
            result = JSON.parse(line)
        } catch (error) {
            link.connected = false
            return
        }
        if (!op || !result || typeof result !== "object") {
            link.connected = false
            return
        }
        if (typeof result.error === "string") {
            problem = result.error
            refocus()
            return
        }
        const folder = Array.isArray(result.items) && typeof result.next === "boolean"
                && typeof result.prev === "boolean" && result.items.every(item => item
                && Number.isSafeInteger(item.id) && item.id >= 0 && typeof item.name === "string"
                && typeof item.dir === "boolean" && Number.isFinite(item.size))
        const document = typeof result.text === "string" && typeof result.name === "string"
                         && result.text.length <= 65536
        if (typeof result.writable !== "boolean" || typeof result.dir !== "string"
                || folder === document || (op !== "open" && document !== (op === "save" || op === "create"))) {
            link.connected = false
            return
        }
        writable = result.writable
        directory = result.dir
        if (folder) {
            const wanted = op === "rename" || op === "mkdir" ? nameField.text : ""
            clearForm()
            entries = result.items
            previous = result.prev
            following = result.next
            list.currentIndex = entries.length ? Math.max(0, entries.findIndex(item => item.name === wanted)) : -1
            list.positionViewAtBeginning()
            if (list.currentIndex > 0)
                list.positionViewAtIndex(list.currentIndex, ListView.Contain)
            if (wanted)
                notice = op === "rename" ? "Renamed" : "Folder created"
        } else {
            const saving = op === "save" || op === "create"
            const text = result.text.replace(/\r\n/g, "\n")
            lineEnding = result.text.includes("\r\n") ? "\r\n" : "\n"
            mode = "edit"
            filename = result.name
            if (!saving || editor.text !== text) {
                editor.text = text
                editor.cursorPosition = 0
                page.contentY = 0
            }
            original = editor.text
            preserved = original.replace(/\n/g, lineEnding) === result.text
            if (!preserved)
                problem = "Viewing only. The editor cannot preserve this text exactly."
            else if (saving)
                notice = "Saved"
        }
        Qt.callLater(refocus)
    }

    function sizeLabel(bytes) {
        if (bytes < 1024)
            return bytes + " B"
        if (bytes < 1048576)
            return Math.ceil(bytes / 1024) + " KiB"
        return (bytes / 1048576).toFixed(1) + " MiB"
    }

    Socket {
        id: link
        path: Quickshell.env("LINXNU_FILES") || ""
        connected: path.length > 0
        onConnectedChanged: {
            if (!connected) {
                files.writable = false
                files.pending = ""
            } else if (files.visible && !files.dirty && !files.pending) {
                files.request({op: "list"})
            }
        }
        parser: SplitParser {
            onRead: line => files.receive(line)
        }
    }

    component Caption: Text {
        font.family: Theme.fontFamily
        font.pixelSize: 13
        verticalAlignment: Text.AlignVCenter
        textFormat: Text.PlainText
        elide: Text.ElideRight
        maximumLineCount: 1
        color: Theme.colors.text
    }

    component Action: Rectangle {
        id: action
        required property string label
        property bool primary: false
        signal invoked()
        width: Math.max(48, caption.implicitWidth + 22)
        height: 30
        radius: 8
        opacity: enabled ? 1 : 0.4
        color: primary ? Theme.colors.accent : hit.containsMouse || activeFocus ? Theme.colors.controlHover : Theme.colors.controlFill
        border.width: activeFocus ? 1 : 0
        border.color: Theme.colors.accent
        activeFocusOnTab: true
        Accessible.role: Accessible.Button
        Accessible.name: label
        Accessible.onPressAction: if (enabled) invoked()
        Keys.onReturnPressed: invoked()
        Keys.onEnterPressed: invoked()
        Keys.onSpacePressed: invoked()
        Caption {
            id: caption
            anchors.centerIn: parent
            text: action.label
            color: action.primary ? Theme.sidebarBackground : Theme.colors.text
        }
        MouseArea {
            id: hit
            anchors.fill: parent
            hoverEnabled: true
            cursorShape: Qt.PointingHandCursor
            onClicked: action.invoked()
        }
    }

    Item {
        anchors.fill: parent
        focus: true
        Keys.onPressed: event => {
            if (event.key === Qt.Key_Escape) {
                if (files.leaving)
                    files.stay()
                else
                    files.leave(files.mode === "list" ? "close" : "list")
            } else if (!files.ready) {
                return
            } else if (event.key === Qt.Key_S && event.modifiers === Qt.ControlModifier && files.editing) {
                files.commit()
            } else if (files.mode !== "list") {
                return
            } else if (event.key === Qt.Key_R && event.modifiers === Qt.ControlModifier) {
                files.request({op: "list"})
            } else if (event.key === Qt.Key_N && event.modifiers === Qt.ControlModifier) {
                files.begin("create")
            } else if (event.key === Qt.Key_N && event.modifiers === (Qt.ControlModifier | Qt.ShiftModifier)) {
                files.begin("mkdir")
            } else {
                return
            }
            event.accepted = true
        }

        Item {
            id: topBar
            width: parent.width
            height: 56

            Caption {
                id: heading
                x: 16
                height: parent.height
                text: "Files"
                font.pixelSize: 18
                font.weight: Font.DemiBold
            }
            Caption {
                anchors.left: heading.right
                anchors.leftMargin: 16
                anchors.right: access.left
                anchors.rightMargin: 8
                height: parent.height
                text: files.directory
                elide: Text.ElideLeft
                opacity: 0.8
            }
            Caption {
                id: access
                anchors.right: closeButton.left
                anchors.rightMargin: 12
                height: parent.height
                text: !link.connected ? "Offline" : !files.writable || !files.preserved ? "Read only"
                      : files.dirty ? "Unsaved" : ""
                color: Theme.colors.accent
            }
            Action {
                id: closeButton
                anchors.right: parent.right
                anchors.rightMargin: 14
                anchors.verticalCenter: parent.verticalCenter
                label: "Close"
                enabled: !files.leaving && !files.pending
                onInvoked: files.leave("close")
            }
            Rectangle {
                anchors.bottom: parent.bottom
                width: parent.width
                height: 1
                color: Theme.colors.menuBorder
            }
        }

        Item {
            id: tools
            y: topBar.height
            width: parent.width
            height: 52
            visible: !files.leaving
            enabled: files.ready

            Row {
                x: 14
                y: 11
                spacing: 6
                visible: files.mode === "list"
                Action {
                    label: "Up"
                    enabled: files.directory !== "~" && files.directory !== "~/"
                    onInvoked: files.request({op: "up"})
                }
                Action {
                    label: "Refresh"
                    onInvoked: files.request({op: "list"})
                }
            }
            Row {
                anchors.right: parent.right
                anchors.rightMargin: 14
                y: 11
                spacing: 6
                visible: files.mode === "list" && files.writable
                Action {
                    label: "New folder"
                    onInvoked: files.begin("mkdir")
                }
                Action {
                    label: "New file"
                    primary: true
                    onInvoked: files.begin("create")
                }
            }
            Action {
                id: back
                x: 14
                y: 11
                visible: files.mode !== "list"
                label: files.mode === "edit" ? "Back" : "Cancel"
                onInvoked: files.leave("list")
            }
            Caption {
                visible: files.mode === "edit"
                anchors.left: back.right
                anchors.leftMargin: 14
                anchors.right: submit.left
                anchors.rightMargin: 10
                height: parent.height
                text: files.filename
                font.weight: Font.DemiBold
                elide: Text.ElideMiddle
            }
            Rectangle {
                visible: files.naming
                anchors.left: back.right
                anchors.leftMargin: 10
                anchors.right: submit.left
                anchors.rightMargin: 10
                y: 10
                height: 32
                radius: 8
                color: Theme.colors.backSurface
                border.color: nameField.activeFocus ? Theme.colors.accent : Theme.colors.menuBorder
                Caption {
                    x: 10
                    height: parent.height
                    opacity: 0.6
                    visible: !nameField.text
                    text: files.mode === "mkdir" ? "Folder name" : "File name"
                }
                TextInput {
                    id: nameField
                    anchors.fill: parent
                    anchors.leftMargin: 10
                    anchors.rightMargin: 10
                    text: ""
                    clip: true
                    selectByMouse: true
                    maximumLength: 255
                    color: Theme.colors.text
                    selectionColor: Theme.colors.accent
                    selectedTextColor: Theme.sidebarBackground
                    font.family: Theme.fontFamily
                    font.pixelSize: 14
                    verticalAlignment: TextInput.AlignVCenter
                    Accessible.name: files.mode === "mkdir" ? "Folder name" : "File name"
                    onAccepted: {
                        if (files.mode === "create" && text.length)
                            editor.forceActiveFocus()
                        else
                            files.commit()
                    }
                }
            }
            Action {
                id: submit
                anchors.right: parent.right
                anchors.rightMargin: 14
                y: 11
                width: visible ? implicitWidth : 0
                implicitWidth: Math.max(72, label.length * 9 + 18)
                visible: files.mode !== "list" && files.writable && files.preserved
                enabled: files.editing ? files.canSave : nameField.text.length > 0
                primary: true
                label: files.mode === "rename" ? "Rename" : files.mode === "mkdir" ? "Create" : "Save"
                onInvoked: files.commit()
            }
        }

        Row {
            x: 14
            y: topBar.height + 11
            spacing: 8
            visible: files.leaving !== ""
            Caption {
                text: "Discard changes?"
                height: 30
            }
            Action {
                id: keep
                label: "Keep editing"
                primary: true
                onInvoked: files.stay()
            }
            Action {
                label: "Discard"
                onInvoked: files.finish(files.leaving)
            }
        }

        Rectangle {
            id: body
            anchors.top: tools.bottom
            anchors.left: parent.left
            anchors.right: parent.right
            anchors.bottom: footer.top
            anchors.leftMargin: 12
            anchors.rightMargin: 12
            color: Theme.colors.backSurface
            radius: 12
            border.color: Theme.colors.menuBorder
            enabled: !files.leaving

            Caption {
                anchors.centerIn: parent
                visible: !files.editing && !list.count
                text: files.pending ? "Opening…" : files.problem || !link.connected ? "No listing" : "Empty folder"
                opacity: 0.65
            }

            ListView {
                id: list
                visible: !files.editing
                enabled: files.ready && files.mode === "list"
                opacity: files.naming ? 0.5 : 1
                anchors.fill: parent
                anchors.margins: 6
                clip: true
                focus: true
                model: files.entries
                boundsBehavior: Flickable.StopAtBounds
                Keys.onReturnPressed: files.openEntry(currentIndex)
                Keys.onEnterPressed: files.openEntry(currentIndex)
                Keys.onBackPressed: if (files.directory !== "~") files.request({op: "up"})
                Keys.onPressed: event => {
                    if (event.key === Qt.Key_Backspace && files.directory !== "~")
                        files.request({op: "up"})
                    else if (event.key === Qt.Key_F2 && currentIndex >= 0)
                        files.begin("rename", files.entries[currentIndex])
                    else
                        return
                    event.accepted = true
                }

                delegate: Rectangle {
                    id: row
                    required property int index
                    required property var modelData
                    width: list.width
                    height: 42
                    radius: 8
                    color: choose.containsMouse || row.ListView.isCurrentItem ? Theme.colors.controlHover : "transparent"

                    Rectangle {
                        x: 12
                        y: row.modelData.dir ? 15 : 12
                        width: row.modelData.dir ? 19 : 15
                        height: row.modelData.dir ? 14 : 18
                        radius: 3
                        color: row.modelData.dir ? Theme.colors.accent : Theme.colors.controlFill
                        border.color: row.modelData.dir ? "transparent" : Theme.colors.text
                        opacity: row.modelData.dir ? 1 : 0.7
                        Rectangle {
                            visible: row.modelData.dir
                            y: -3
                            width: 9
                            height: 6
                            radius: 2
                            color: parent.color
                        }
                        Rectangle {
                            visible: !row.modelData.dir
                            x: 4
                            y: 6
                            width: 7
                            height: 1
                            color: Theme.colors.text
                        }
                    }

                    Caption {
                        x: 43
                        width: Math.max(0, detail.x - x - 10)
                        height: parent.height
                        font.pixelSize: 14
                        text: row.modelData.name
                        elide: Text.ElideMiddle
                    }
                    Caption {
                        id: detail
                        x: rename.x - width - 12
                        height: parent.height
                        text: row.modelData.dir ? "Folder" : files.sizeLabel(row.modelData.size)
                        opacity: 0.65
                        font.pixelSize: 12
                    }
                    MouseArea {
                        id: choose
                        anchors.fill: parent
                        hoverEnabled: true
                        cursorShape: Qt.PointingHandCursor
                        Accessible.role: Accessible.ListItem
                        Accessible.name: row.modelData.name
                        Accessible.onPressAction: files.openEntry(row.index)
                        onClicked: {
                            list.currentIndex = row.index
                            files.openEntry(row.index)
                        }
                    }
                    Action {
                        id: rename
                        anchors.right: parent.right
                        anchors.rightMargin: 6
                        y: 6
                        label: "Rename"
                        visible: files.writable
                        width: visible ? 76 : 0
                        Accessible.name: "Rename " + row.modelData.name
                        onInvoked: {
                            list.currentIndex = row.index
                            files.begin("rename", row.modelData)
                        }
                    }
                }
            }

            Flickable {
                id: page
                anchors.fill: parent
                anchors.margins: 14
                visible: files.editing
                clip: true
                contentWidth: width
                contentHeight: editor.height
                boundsBehavior: Flickable.StopAtBounds
                function follow() {
                    if (!visible)
                        return
                    const cursor = editor.cursorRectangle
                    if (cursor.y < contentY)
                        contentY = cursor.y
                    else if (cursor.y + cursor.height > contentY + height)
                        contentY = cursor.y + cursor.height - height
                }
                onHeightChanged: Qt.callLater(follow)
                Caption {
                    visible: files.mode === "create" && editor.length === 0
                    text: "Start typing here"
                    font.pixelSize: 14
                    opacity: 0.5
                }
                TextEdit {
                    id: editor
                    width: page.width
                    height: Math.max(page.height, implicitHeight)
                    textFormat: TextEdit.PlainText
                    wrapMode: TextEdit.Wrap
                    readOnly: !files.canEdit
                    selectByMouse: true
                    persistentSelection: true
                    font.family: "DejaVu Sans Mono"
                    font.pixelSize: 14
                    color: Theme.colors.text
                    selectionColor: Theme.colors.accent
                    selectedTextColor: Theme.sidebarBackground
                    Accessible.name: files.filename || "New file"
                    onCursorRectangleChanged: Qt.callLater(page.follow)
                    Keys.onPressed: event => {
                        if (event.modifiers === Qt.ControlModifier && event.key === Qt.Key_S) {
                            files.commit()
                            event.accepted = true
                        } else if (event.key === Qt.Key_Escape) {
                            files.leave("list")
                            event.accepted = true
                        }
                    }
                }
            }

            Rectangle {
                readonly property var view: files.editing ? page : list
                anchors.right: parent.right
                anchors.rightMargin: 3
                y: 8 + (parent.height - 16 - height) * Math.min(1, Math.max(0, (view.contentY - view.originY)
                       / Math.max(1, view.contentHeight - view.height)))
                visible: view.contentHeight > view.height
                width: 3
                height: Math.max(24, (parent.height - 16) * view.height / Math.max(view.height, view.contentHeight, 1))
                color: Theme.colors.text
                radius: 2
                opacity: 0.35
            }
        }

        Item {
            id: footer
            anchors.bottom: parent.bottom
            width: parent.width
            height: Math.max(46, message.implicitHeight + 16)
            Caption {
                id: message
                x: 16
                width: Math.max(0, (buttons.visible ? buttons.x : footer.width - 6) - x - 10)
                anchors.verticalCenter: parent.verticalCenter
                maximumLineCount: 3
                wrapMode: Text.Wrap
                font.pixelSize: 12
                color: files.problem || !link.connected ? Theme.colors.accent : Theme.colors.text
                opacity: files.problem || !link.connected ? 1 : 0.8
                text: !link.connected ? "Disconnected. Files are unavailable."
                    : files.pending ? (["save", "create"].includes(files.pending) ? "Saving…" : "Working…")
                    : files.problem || (files.editing
                        ? (files.dirty ? "Unsaved changes" : files.notice || "Plain text")
                          + (files.writable && files.preserved ? "   ·   Ctrl+S to save" : "")
                        : files.mode === "rename" ? "Renaming " + files.chosen?.name
                        : files.mode === "mkdir" ? "Choose a name for the new folder."
                        : files.notice || (files.previous || files.following ? "Open a folder or text file"
                            : list.count + (list.count === 1 ? " item" : " items")))
            }
            Row {
                id: buttons
                anchors.right: parent.right
                anchors.rightMargin: 14
                anchors.verticalCenter: parent.verticalCenter
                spacing: 6
                visible: files.mode === "list" && (files.previous || files.following)
                enabled: files.ready
                Action {
                    label: "Previous"
                    enabled: files.previous
                    onInvoked: files.request({op: "prev"})
                }
                Action {
                    label: "Next"
                    enabled: files.following
                    onInvoked: files.request({op: "next"})
                }
            }
        }
    }
}
