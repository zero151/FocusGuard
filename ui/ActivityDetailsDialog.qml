import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import Quickshell.Io

FocusDialog {
    id: dialog
    required property string cli
    required property var studyDuration
    property bool sport: false
    readonly property Palette studyPalette: FocusPalette {}
    readonly property Palette sportPalette: SportPalette {}
    palette: sport ? sportPalette : studyPalette
    property string exercise: ""
    property var week: null
    property string weekLabel: ""
    property bool savedPlan: false
    property var periods: []
    property bool failed: false
    readonly property bool viewingWeek: !!week && periodTabs.currentIndex === 0
    readonly property var selected: viewingWeek ? week : periods[periodTabs.currentIndex - (week ? 1 : 0)]

    readonly property bool hasRecords: (viewingWeek || !failed) && !!selected && selected.count > 0
    readonly property color valueColor: sport ? palette.windowText : "#acd6ff"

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
            visible: dialog.viewingWeek || (dialog.sport && dialog.exercise.length > 0)
            Layout.fillWidth: true
            text: dialog.viewingWeek ? dialog.weekLabel + " · "
                + (dialog.week.scope || (dialog.sport ? "Все упражнения" : "Все направления")) : dialog.exercise
            textFormat: Text.PlainText
            wrapMode: Text.Wrap
        }
        FocusTabBar {
            id: periodTabs
            Layout.fillWidth: true
            Repeater {
                model: dialog.week ? ["Неделя", "30 дней", "90 дней", "Всё время"] : ["30 дней", "90 дней", "Всё время"]
                FocusTab {
                    required property string modelData
                    text: modelData
                }
            }
        }
        Label {
            visible: dialog.viewingWeek
            Layout.fillWidth: true
            wrapMode: Text.Wrap
            font.weight: Font.DemiBold
            text: dialog.viewingWeek ? (dialog.savedPlan ? "Цель недели" : "По текущей цели")
                + " · " + dialog.formatTotal(dialog.week.target) + " · " + dialog.week.percent_label : ""
            color: dialog.sport ? "#9de1be" : "#acd6ff"
        }

        Pane {
            Layout.fillWidth: true
            visible: dialog.hasRecords || dialog.viewingWeek
            padding: 14
            background: Rectangle {
                radius: 12
                color: dialog.sport ? "#1c2834" : "#213348"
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
            text: dialog.hasRecords ? "По дням" : dialog.viewingWeek ? "За неделю нет записей по этой цели."
                : dialog.failed ? "Не удалось загрузить статистику."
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
            model: dialog.hasRecords ? dialog.selected.days : []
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
                    spacing: 16
                    Label {
                        Layout.fillWidth: true
                        text: modelData.date.split("-").reverse().join(".")
                    }
                    Label {
                        visible: dialog.viewingWeek
                        text: (dialog.sport ? "Подходов · " : "Занятий · ") + modelData.count
                        color: palette.placeholderText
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
