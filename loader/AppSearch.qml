import QtQuick
import "settings" as Settings

FocusScope {
    id: root
    property var options: []
    readonly property var terms: query.text.trim().toLowerCase().split(/\s+/)
    readonly property var matches: options.filter(option => {
        const text = (option.label + " " + option.value + " " + option.keywords).toLowerCase()
        return terms.every(term => text.includes(term))
    })
    property int selection: 0
    signal selected(string value)
    signal dismissed()

    function focusQuery() {
        query.focusEditor()
    }

    function move(step) {
        if (matches.length)
            selection = (selection + step + matches.length) % matches.length
    }

    Keys.onEscapePressed: dismissed()
    Keys.onDownPressed: move(1)
    Keys.onUpPressed: move(-1)

    Rectangle {
        width: parent.width
        height: query.height
        radius: PanelStyle.rowRadius
        color: "#1d1d1d"
    }

    Field {
        id: query
        width: parent.width
        placeholderText: "Search applications"
        Accessible.name: placeholderText
        onTextChanged: root.selection = 0
        onAccepted: {
            if (root.matches.length)
                results.pick(root.matches[root.selection])
        }
    }

    Settings.Dropdown {
        id: results
        y: query.height + 6
        width: parent.width
        maximumHeight: Math.max(56, parent.height - y)
        currentValue: root.matches[root.selection]?.value ?? ""
        options: root.matches.length ? root.matches
                 : [{ label: "No matching applications", value: "", disabled: true }]
        onSelected: value => root.selected(value)
        onDismissed: root.dismissed()
    }
}
