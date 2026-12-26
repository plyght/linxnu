import Quickshell
import Quickshell.Wayland
import QtQuick
import "minimap" as Minimap

PanelWindow {
    id: menu
    required property var bar
    visible: bar.popup === "map"
    screen: bar.screen
    color: "transparent"
    anchors { left: true; right: true; top: true; bottom: true }
    WlrLayershell.layer: WlrLayer.Overlay
    WlrLayershell.namespace: "linxnu-map-" + (screen ? screen.name : "unknown")
    WlrLayershell.keyboardFocus: WlrKeyboardFocus.Exclusive
    WlrLayershell.exclusionMode: ExclusionMode.Ignore

    function dismiss() {
        if (grid.dragSession.active)
            grid.dragSession.cancel()
        else if (visible)
            bar.popup = ""
    }

    function select(id, launch) {
        const workspace = NiriMsg.workspaces.find(space => space.id === id)
        if (!visible || grid.dragSession.active || !workspace)
            return
        if (!launch) {
            NiriMsg.focusWorkspace(id)
            dismiss()
            return
        }
        function openLauncher(ok) {
            if (visible && ok)
                bar.popup = bar.launcherReady ? "apps" : ""
        }
        if (workspace.isFocused)
            openLauncher(true)
        else
            NiriMsg._move([{ FocusWorkspace: { reference: { Id: id } } }], openLauncher)
    }

    onVisibleChanged: if (visible) {
        sheet.forceActiveFocus()
        Qt.callLater(sheet.reveal)
    }

    MouseArea {
        anchors.fill: parent
        acceptedButtons: Qt.LeftButton | Qt.MiddleButton | Qt.RightButton
        onClicked: menu.dismiss()
    }

    Flickable {
        id: sheet
        x: menu.width >= 640 ? 154 : Math.round((menu.width - width) / 2)
        y: menu.bar.height + Theme.sidebarOuterMargin
        width: grid.width + 20
        height: Math.min(contentHeight, menu.height - y - Theme.sidebarOuterMargin)
        contentWidth: width
        contentHeight: grid.height
        boundsBehavior: Flickable.StopAtBounds
        interactive: contentHeight > height && !grid.dragSession.active
        clip: true
        focus: true
        Keys.onEscapePressed: menu.dismiss()
        ScrollWheel { view: sheet }
        Connections {
            target: grid.dragSession
            function onActiveChanged() {
                if (!grid.dragSession.active && menu.visible)
                    sheet.forceActiveFocus()
            }
        }

        function reveal() {
            if (!interactive)
                return
            for (let i = 0; i < NiriMsg.workspaceRows.count; ++i) {
                const row = NiriMsg.workspaceRows.get(i)
                if (!row.isActive || row.outputName !== grid.outputName)
                    continue
                const center = Theme.workspaceContentPadding + i * Theme.workspaceRowPitch + Theme.workspaceControlSize / 2
                contentY = Math.min(contentHeight - height, Math.max(0, center - height / 2))
                return
            }
        }

        Rectangle {
            anchors.fill: grid
            radius: grid.radius
            color: Theme.colors.menuSurface
        }

        Minimap.Map {
            id: grid
            x: 10
            screen: menu.screen
            launcherReady: menu.bar.launcherReady
            onFocusRequested: id => menu.select(id, false)
            onAddRequested: id => menu.select(id, true)
            onWindowRequested: id => {
                if (menu.visible && !dragSession.active && NiriMsg.windowExists(id)) {
                    NiriMsg.focusWindow(id)
                    menu.dismiss()
                }
            }
        }
    }
}
