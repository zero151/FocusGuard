import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import Quickshell.Io

FocusDialog {
    id: dialog
    required property string cli
    required property var studyDuration
    property bool sport: false
    property string exercise: ""
    property var periods: []
    property bool failed: false
    readonly property var selected: periods[periodTabs.currentIndex]

    readonly property bool hasRecords: !failed && !!selected && selected.count > 0
    readonly property color valueColor: sport ? "#9de1be" : "#acd6ff"

    title: sport ? "Статистика спорта" : "Статистика учёбы"
    modal: true
    standardButtons: Dialog.Close

    function formatTotal(total) {
        return sport ? total + " повт." : studyDuration(total)
    }

    onOpened: query.running = true
    Process {
        id: query
        command: dialog.sport ? [dialog.cli, "stats", "sport", dialog.exercise] : [dialog.cli, "stats", "study"]
        stdout: StdioCollector {
            onStreamFinished: {
                try {
                    dialog.periods = JSON.parse(text)
                } catch (e) {
                    dialog.failed = true
                }
            }
        }
        onExited: (exitCode, exitStatus) => {
            if (exitCode !== 0 || exitStatus !== 0) dialog.failed = true
        }
    }

    contentItem: ColumnLayout {
        spacing: 12
        Label {
            visible: dialog.sport && dialog.exercise.length > 0
            Layout.fillWidth: true
            text: dialog.exercise
            textFormat: Text.PlainText
            wrapMode: Text.Wrap
        }
        FocusTabBar {
            id: periodTabs
            Layout.fillWidth: true
            FocusTab { text: "30 дней" }
            FocusTab { text: "90 дней" }
            FocusTab { text: "Всё время" }
        }

        Pane {
            Layout.fillWidth: true
            visible: dialog.hasRecords
            padding: 14
            background: Rectangle {
                radius: 12
                color: dialog.sport ? "#20342e" : "#213348"
            }
            contentItem: RowLayout {
                spacing: 14
                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 3
                    Label {
                        text: dialog.sport ? "Повторения" : "Время учёбы"
                        color: palette.placeholderText
                    }
                    Label {
                        Layout.fillWidth: true
                        text: dialog.selected ? dialog.formatTotal(dialog.selected.total) : ""
                        textFormat: Text.PlainText
                        wrapMode: Text.Wrap
                        font.pixelSize: 24
                        font.weight: Font.DemiBold
                        color: dialog.valueColor
                    }
                }
                ColumnLayout {
                    spacing: 3
                    Label {
                        text: dialog.sport ? "Подходов" : "Занятий"
                        color: palette.placeholderText
                    }
                    Label {
                        text: dialog.selected?.count ?? ""
                        font.pixelSize: 22
                        font.weight: Font.DemiBold
                    }
                }
            }
        }

        Label {
            Layout.fillWidth: true
            text: dialog.hasRecords ? "По дням" : dialog.failed ? "Не удалось загрузить статистику."
                : dialog.selected ? "За этот период записей нет." : "Загрузка…"
            wrapMode: Text.Wrap
            color: dialog.hasRecords ? palette.windowText : palette.placeholderText
            font.weight: dialog.hasRecords ? Font.DemiBold : Font.Normal
        }
        ListView {
            id: dailyList
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.preferredHeight: Math.min(270, count * 34)
            clip: true
            spacing: 4
            model: dialog.failed ? [] : dialog.selected?.days || []
            onModelChanged: positionViewAtBeginning()
            ScrollBar.vertical: ScrollBar {}
            delegate: Pane {
                required property var modelData
                width: dailyList.width - 12
                verticalPadding: 7
                horizontalPadding: 12
                background: Rectangle {
                    color: "#1c2834"
                    radius: 8
                }
                contentItem: RowLayout {
                    Label {
                        Layout.fillWidth: true
                        text: modelData.date.split("-").reverse().join(".")
                    }
                    Label {
                        text: dialog.formatTotal(modelData.total)
                        color: dialog.valueColor
                        font.weight: Font.DemiBold
                    }
                }
            }
        }
    }
}
