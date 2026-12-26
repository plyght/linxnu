import Quickshell
import Quickshell.Io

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
