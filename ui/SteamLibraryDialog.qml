import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import Quickshell.Io

FocusDialog {
    id: dialog
    required property string cli
    property var games: []
    property string libraryError: ""
    property bool loaded: false
    property bool refreshQueued: false
    property string resultMessage: ""
    property string pendingKey: ""
    property bool waiting: false

    title: "Добавить игру из Steam"
    modal: true
    standardButtons: Dialog.Close
    Component.onCompleted: refresh()
    onOpened: {
        resultMessage = ""
        search.clear()
        refresh()
    }
    onClosed: {
        waiting = false
        pendingKey = ""
    }

    function refresh() {
        if (scan.running) refreshQueued = true
        else scan.running = true
    }

    function connectGame(key) {
        if (save.running) return
        pendingKey = key
        waiting = false
        resultMessage = ""
        save.command = [cli, "steam-connect", key]
        save.running = true
    }

    Process {
        id: scan
        command: [dialog.cli, "steam-games"]
        onExited: {
            if (dialog.refreshQueued) {
                dialog.refreshQueued = false
                Qt.callLater(dialog.refresh)
            }
        }
        stdout: StdioCollector {
            onStreamFinished: {
                try {
                    const data = JSON.parse(text)
                    dialog.libraryError = data.message || ""
                    dialog.games = data.games || []
                } catch (e) {
                    dialog.libraryError = "Не удалось получить библиотеку Steam."
                    dialog.games = []
                }
                dialog.loaded = true
            }
        }
    }

    Process {
        id: save
        stdout: StdioCollector {
            onStreamFinished: {
                let result
                try {
                    result = JSON.parse(text)
                } catch (e) {
                    result = {status: "error", message: "Не удалось подключить игру."}
                }
                if (result.status === "waiting" && (!dialog.visible || !dialog.pendingKey)) return
                dialog.waiting = result.status === "waiting"
                if (!dialog.waiting) dialog.pendingKey = ""
                dialog.resultMessage = result.message
                if (result.status === "connected") dialog.refresh()
            }
        }
    }

    Timer {
        interval: 2000
        repeat: true
        running: dialog.visible && dialog.waiting
        onTriggered: {
            if (!save.running) {
                save.command = [dialog.cli, "steam-connect", dialog.pendingKey]
                save.running = true
            }
        }
    }

    contentItem: ColumnLayout {
        spacing: 10
        RowLayout {
            TextField {
                id: search
                background: FieldBackground { focused: search.activeFocus }
                leftPadding: 10
                Layout.fillWidth: true
                placeholderText: "Найти игру"
            }
            FocusButton {
                text: "Обновить"
                enabled: !scan.running && !save.running
                onClicked: dialog.refresh()
            }
        }
        Label {
            Layout.fillWidth: true
            wrapMode: Text.Wrap
            text: "Подключённые игры расходуют общий запас времени. В Dota 2 считаются матчи."
        }
        ListView {
            id: gameList
            Layout.fillWidth: true
            Layout.fillHeight: true
            clip: true
            spacing: 6
            ScrollBar.vertical: ScrollBar {}
            model: dialog.games.filter(game => game.name.toLowerCase().includes(search.text.trim().toLowerCase()))
            delegate: RowLayout {
                required property var modelData
                width: gameList.width - 12
                spacing: 10
                Label {
                    Layout.fillWidth: true
                    text: modelData.name
                    textFormat: Text.PlainText
                    wrapMode: Text.Wrap
                }
                Label {
                    visible: modelData.connected || modelData.mode === "matches"
                    text: modelData.connected
                        ? (modelData.mode === "matches" ? "По матчам" : "По времени")
                        : "Нужна настройка Dota"
                }
                FocusButton {
                    visible: !modelData.connected && modelData.mode === "time"
                    enabled: dialog.pendingKey === "" && !save.running
                    text: dialog.pendingKey === modelData.key ? "Подключение…" : "Подключить"
                    onClicked: dialog.connectGame(modelData.key)
                }
            }
        }
        Label {
            Layout.fillWidth: true
            wrapMode: Text.Wrap
            visible: text.length > 0
            text: {
                if (dialog.libraryError) return dialog.libraryError
                if (dialog.resultMessage) return dialog.resultMessage
                if (!dialog.loaded) return "Загрузка библиотеки…"
                if (!gameList.count && search.text.trim()) return "Совпадений нет."
                if (!dialog.games.some(game => game.mode === "time" && !game.connected))
                    return "Для подключения другой игры установи её или добавь сторонний ярлык в Steam, затем нажми «Обновить»."
                return ""
            }
        }
    }
}
