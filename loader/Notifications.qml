pragma ComponentBehavior: Bound
import QtQuick
import Quickshell
import Quickshell.Wayland
import Quickshell.Services.Notifications
import "notifications" as Pond

PanelWindow {
    id: root
    property bool hour12: false
    property bool centerOpen: false
    readonly property int notificationCount: arrivals.count
    readonly property var messages: server.trackedNotifications
    visible: notificationCount > 0 && !centerOpen
    implicitWidth: Pond.Style.interactiveWidth
    implicitHeight: Math.max(76, cards.implicitHeight)
    color: "transparent"
    anchors {
        top: true
        right: true
    }
    margins {
        top: 44
        right: 12
    }
    WlrLayershell.layer: WlrLayer.Overlay
    WlrLayershell.namespace: "pond-notification-toast-" + (screen ? screen.name : "unknown")
    WlrLayershell.exclusionMode: ExclusionMode.Ignore

    function details(index, message) {
        const card = arrivals.itemAt(index)
        return card?.modelData === message ? card.notification : message
    }

    function clearAll() {
        const active = Array.from(messages.values)
        for (const message of active)
            message.dismiss()
    }

    NotificationServer {
        id: server
        keepOnReload: false
        persistenceSupported: false
        bodySupported: true
        bodyMarkupSupported: false
        actionsSupported: false
        imageSupported: false
        onNotification: notification => {
            const active = trackedNotifications.values
            if (!notification.tracked && active.length >= 8)
                active[0].expire()
            notification.tracked = true
        }
    }

    Column {
        id: cards
        Repeater {
            id: arrivals
            model: server.trackedNotifications
            delegate: Pond.Card {
                id: card
                required property var modelData
                required property int index
                readonly property date received: new Date()
                visible: index === arrivals.count - 1
                notification: ({
                    summary: modelData.summary,
                    body: modelData.body,
                    appName: modelData.appName,
                    time: Qt.formatTime(received, root.hour12 ? "h:mm AP" : "HH:mm")
                })
                onActivated: modelData.dismiss()
                onDismissed: modelData.dismiss()

                Timer {
                    id: timeout
                    interval: card.modelData.expireTimeout < 0
                        ? [3000, 8000, 15000][card.modelData.urgency] || 8000
                        : card.modelData.expireTimeout
                    running: interval > 0
                    onTriggered: card.modelData.expire()
                }
                Connections {
                    target: card.modelData
                    function onSummaryChanged() { if (timeout.interval > 0) timeout.restart() }
                    function onBodyChanged() { if (timeout.interval > 0) timeout.restart() }
                }
            }
        }
    }
}
