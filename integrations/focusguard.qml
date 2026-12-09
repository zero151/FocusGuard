import QtQuick
import Quickshell
import Quickshell.Io
import Quickshell.Wayland

Item {
    id: root

    property var bar
    property string moduleName
    property var settings

    property var state: ({})
    property string home: Quickshell.env("HOME")

    implicitWidth: label.implicitWidth + 16
    implicitHeight: bar ? bar.barSize : 26

    property var idleMonitor: null
    property int monitorTimeout: -1

    Component {
        id: idleFactory

        IdleMonitor {
            respectInhibitors: false
        }
    }

    function refreshMonitor() {
        let seconds = Math.max(
            1, root.state.idle_timeout ?? 180
        )

        if (idleMonitor && monitorTimeout === seconds)
            return

        if (idleMonitor)
            idleMonitor.destroy()

        idleMonitor = idleFactory.createObject(root, {
            "timeout": seconds
        })

        monitorTimeout = seconds
    }

    Process {
        id: poll
        command: []

        stdout: StdioCollector {
            onStreamFinished: {
                try {
                    root.state = JSON.parse(text)
                } catch (e) {
                    // Keep the last valid idle threshold during a TOML edit.
                }
            }
        }
    }

    Timer {
        interval: 2000
        repeat: true
        running: true
        triggeredOnStart: true
        onTriggered: {
            if (!poll.running) {
                root.refreshMonitor()

                poll.command = [
                    root.home + "/.local/bin/focusguard",
                    "ui-state",
                    (!root.idleMonitor ||
                     root.idleMonitor.isIdle)
                        ? "idle" : "active"
                ]

                poll.running = true
            }
        }
    }

    Text {
        id: label
        anchors.centerIn: parent
        font.pixelSize: 12
        font.family: bar ? bar.fontFamily : "monospace"

        color: {
            let s = root.state
            if (s.mode === "report") return "#e5c07b"
            if (s.mode === "paused" || s.auto_paused)
                return "#e5c07b"
            if (s.mode === "studying") return "#61afef"
            if (s.rest_day) return "#a0a0a0"
            if (s.can_launch) return "#98c379"
            return "#e06c75"
        }

        text: {
            let s = root.state

            if (!s.mode) return "FG ..."
            if (s.mode === "report") return "FG: Отчёт"

            if (s.mode === "studying" || s.mode === "paused") {
                let t = Math.floor(s.elapsed || 0)
                let m = Math.floor(t / 60)
                let sec = String(t % 60).padStart(2, "0")

                return (
                    (s.auto_paused || s.mode === "paused")
                        ? "Ⅱ " : "▶ "
                ) + m + ":" + sec + "/" +
                    Math.floor(s.target / 60)
            }

            if (s.rest_day) return "FG: Отдых"
            if (s.reconnect_allowed) return "FG: Переподключение"
            if (s.can_launch)
                return "FG: " + s.credits + " кат."

            return "FG: Закрыто"
        }
    }

    MouseArea {
        anchors.fill: parent

        onClicked: Quickshell.execDetached([
            root.home + "/.local/bin/focusguard-gui"
        ])
    }
}
