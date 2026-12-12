import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import Quickshell
import Quickshell.Io

ShellRoot {
    FloatingWindow {
        id: win

        title: "FocusGuard"
        implicitWidth: 620
        implicitHeight: 780
        minimumSize: Qt.size(480, 650)
        visible: true
        color: "#10161d"

        property var state: ({})
        property string home: Quickshell.env("HOME")
        property string fg: home + "/.local/bin/focusguard"
        property string message: ""
        property string helpText: ""
        property bool dashboardFailed: false
        readonly property Palette sportPalette: SportPalette {}
        readonly property bool sportSelected: activityTabs.currentIndex === 1
        readonly property bool inArchive: state.chart_week?.today_index === -1
        readonly property var weekResult: sportSelected ? state.chart_week?.sport : state.chart_week?.study
        readonly property bool studyReportVisible: state.mode === "report"
        readonly property bool gameDataReady: !!state.mode && !dashboardFailed

        readonly property bool sessionPaused: state.mode === "paused" ||
            (state.mode === "studying" && state.auto_paused === true)
        readonly property color sessionAccent: !gameDataReady ? "#a2b1c2"
            : sessionPaused ? "#f5c780" : "#92caff"

        onVisibleChanged: {
            if (!visible) Qt.quit()
        }

        function duration(seconds) {
            let t = Math.floor(seconds || 0)
            return Math.floor(t / 60) + ":" +
                String(t % 60).padStart(2, "0")
        }

        function studyDuration(total) {
            const seconds = Number(total)
            const hours = Math.floor(seconds / 3600)
            const minutes = Math.floor(seconds / 60) % 60
            if (hours > 0) return hours + " ч " + minutes + " мин"
            return seconds >= 60 ? minutes + " мин" : seconds + " с"
        }

        function reportTime(stamp) {
            if (!stamp) return "Дата неизвестна"
            const [day, time] = stamp.split(" ")
            if (!time) return stamp
            const label = day === state.date ? "Сегодня" : day.split("-").reverse().join(".")
            return label + ", " + time.slice(0, 5)
        }

        function run(args) {
            if (!action.running) {
                action.command = [fg].concat(args)
                action.running = true
            }
        }

        function statusText() {
            if (dashboardFailed) return "Состояние недоступно"
            if (!state.mode) return "Загрузка…"
            if (state.mode === "report") return "Время сдать отчёт"
            if (sessionPaused) return state.mode === "paused" ? "На паузе" : "Автопауза"
            if (state.mode === "studying") return "Идёт занятие"
            return state.rest_day ? "День отдыха" : "Можно начинать"
        }

        component SectionCard: Pane {
            Layout.fillWidth: true
            padding: 16
            background: Rectangle {
                color: "#19222d"
                radius: 14
                border.color: "#2b3846"
            }
        }

        component Heading: Label {
            color: palette.windowText
            font.pixelSize: 17
            font.weight: Font.DemiBold
        }

        function matchCountLabel(count) {
            if (count === 0) return "Нет матчей"
            const units = count % 10
            const teens = count % 100 >= 11 && count % 100 <= 14
            if (!teens && units === 1) return count + " матч"
            if (!teens && units >= 2 && units <= 4) return count + " матча"
            return count + " матчей"
        }

        function gameTimeLabel(seconds) {
            if (seconds <= 0) return "Нет игрового времени"
            const minutes = Math.floor(seconds / 60)
            const remainder = seconds % 60
            if (!minutes) return remainder + " с"
            return minutes + " мин" + (remainder ? " " + remainder + " с" : "")
        }

        component WeekFilter: ComboBox {
            id: filter
            Layout.fillWidth: true
            leftPadding: 10
            background: FieldBackground { focused: filter.activeFocus }
            textRole: "label"
            valueRole: "key"

            function refresh(options) {
                if (count === options.length && options.every((option, i) =>
                    model[i].key === option.key && model[i].label === option.label))
                    return
                const selected = currentValue
                model = options
                currentIndex = options.length ? Math.max(0, indexOfValue(selected)) : -1
            }
        }

        component GameRow: RowLayout {
            id: row
            required property string name
            required property string balance
            property bool highlight: false
            property string hint: ""
            Layout.fillWidth: true
            spacing: 12

            Label {
                Layout.fillWidth: true
                text: row.name
                textFormat: Text.PlainText
                wrapMode: Text.Wrap
                color: palette.windowText
                font.pixelSize: 14
                font.weight: Font.DemiBold
            }
            Label {
                Layout.maximumWidth: win.width < 540 ? 195 : 235
                text: win.gameDataReady ? row.balance : win.dashboardFailed ? "Нет данных" : "Загрузка…"
                textFormat: Text.PlainText
                wrapMode: Text.Wrap
                horizontalAlignment: Text.AlignRight
                color: win.gameDataReady && row.highlight ? "#9de1be" : palette.placeholderText
                font.pixelSize: 14
                font.weight: Font.DemiBold
                activeFocusOnTab: row.hint.length > 0
                Accessible.description: row.hint
                ToolTip.visible: row.hint.length > 0 && (hover.hovered || activeFocus)
                ToolTip.delay: activeFocus ? 0 : 350
                ToolTip.text: row.hint
                HoverHandler { id: hover }
            }
        }

        Process {
            id: helpProcess
            command: [win.fg, "help"]

            stdout: StdioCollector {
                onStreamFinished: {
                    win.helpText = text
                }
            }
        }

        Process {
            id: poll
            property string week: "current"

            function refresh() {
                if (!running) {
                    command = [win.fg, "dashboard", "--week", week]
                    running = true
                }
            }

            function selectWeek(selection) {
                week = selection
                refresh()
            }

            onExited: {
                if (command[3] !== week)
                    Qt.callLater(refresh)
            }

            stdout: StdioCollector {
                onStreamFinished: {
                    if (poll.command[3] !== poll.week) return
                    try {
                        const snapshot = JSON.parse(text)
                        directionBox.refresh(snapshot.directions || [])
                        const exercises = (snapshot.sport_week || []).map(series => series.exercise)
                        exerciseBox.refresh(exercises)
                        chartExercise.refresh(exercises.map(name => ({key: name, label: name})))
                        const all = {key: null, label: "Все направления"}
                        const directions = (snapshot.study_totals || []).map(series => {
                            const name = series.direction
                            const reserved = name === all.label || name === "Без направления"
                            return {key: name, label: reserved ? "«" + name + "»" : name || "Без направления"}
                        })
                        chartDirection.refresh([all, ...directions])
                        if (win.state.mode === "report" && ["locked", "unlocked"].includes(snapshot.mode)) {
                            summary.clear()
                            directionBox.currentIndex = 0
                            customDirection.clear()
                        }
                        win.state = snapshot
                        win.dashboardFailed = false
                    } catch (e) {
                        win.dashboardFailed = true
                    }
                }
            }
        }

        Process {
            id: action

            stdout: StdioCollector {
                onStreamFinished: {
                    if (action.command[1] === "add-direction") {
                        directionBox.pendingName = text.trim()
                        win.message = directionBox.pendingName
                            ? "Направление сохранено: " + directionBox.pendingName
                            : "Не удалось сохранить направление."
                    } else if (action.command[1] !== "add-sport" || text.trim()) {
                        win.message = text.trim()
                    }
                }
            }

            onExited: (exitCode, exitStatus) => {
                if (action.command[1] === "add-sport") {
                    if (exitCode === 0 && exitStatus === 0) {
                        repetitions.clear()
                        if (exerciseBox.custom) {
                            customExercise.clear()
                            exerciseBox.currentIndex = 0
                        }
                    } else
                        win.message = "Не удалось записать упражнение. Проверь число повторений и попробуй снова."
                }
                poll.refresh()
            }
        }

        Timer {
            interval: 1500
            repeat: true
            running: true
            triggeredOnStart: true

            onTriggered: poll.refresh()
        }

        ColumnLayout {
            anchors.fill: parent
            palette: FocusPalette {}
            anchors.margins: win.width < 540 ? 14 : 20
            spacing: 12

            RowLayout {
                Layout.fillWidth: true

                Rectangle {
                    implicitWidth: 30
                    implicitHeight: 30
                    radius: 9
                    color: "#263c51"
                    Row {
                        anchors.centerIn: parent
                        spacing: 2
                        Repeater {
                            model: [7, 13, 19]
                            Rectangle {
                                required property int modelData
                                anchors.verticalCenter: parent.verticalCenter
                                width: 3
                                height: modelData
                                radius: 1.5
                                color: "#a9d5ff"
                            }
                        }
                    }
                }

                Label {
                    text: "FocusGuard"
                    color: "#edf2f8"
                    font.pixelSize: 24
                    font.letterSpacing: -0.8
                    font.bold: true
                    Layout.fillWidth: true
                }

                FocusButton {
                    text: "Команды"
                    onClicked: helpDialog.open()
                }

                FocusButton {
                    text: "Настройки"
                    onClicked: Quickshell.execDetached([
                        "foot", "nano",
                        win.home + "/.config/focusguard/config.toml"
                    ])
                }
            }

            ScrollView {
                id: page
                Layout.fillWidth: true
                Layout.fillHeight: true
                implicitHeight: 0
                clip: true
                contentWidth: availableWidth
                contentHeight: body.height
                ScrollBar.horizontal.policy: ScrollBar.AlwaysOff

                ColumnLayout {
                    id: body
                    width: page.availableWidth
                    height: Math.max(page.availableHeight, implicitHeight)
                    spacing: 14

                    SectionCard {
                        padding: win.width < 540 ? 16 : 20
                        background: Rectangle {
                            radius: 16
                            border.color: "#384a5c"
                            gradient: Gradient {
                                orientation: Gradient.Horizontal
                                GradientStop { position: 0; color: "#233548" }
                                GradientStop { position: 1; color: "#192531" }
                            }
                        }

                        contentItem: ColumnLayout {
                            spacing: 12
                            RowLayout {
                                Layout.fillWidth: true
                                ColumnLayout {
                                    spacing: 3
                                    RowLayout {
                                        spacing: 7
                                        Rectangle { width: 7; height: 7; radius: 4; color: win.sessionAccent }
                                        Label {
                                            text: win.statusText()
                                            color: win.sessionAccent
                                            font.weight: Font.DemiBold
                                        }
                                    }
                                    Label {
                                        text: win.gameDataReady ? win.duration(win.state.elapsed) : "—"
                                        color: palette.windowText
                                        font.family: "monospace"
                                        font.pixelSize: win.width < 540 ? 40 : 48
                                        font.weight: Font.DemiBold
                                    }
                                    Label {
                                        text: "Цель · " + ((win.state.target || 1500) % 60 === 0
                                            ? win.studyDuration(win.state.target || 1500) : win.duration(win.state.target))
                                        visible: win.gameDataReady
                                        color: palette.placeholderText
                                    }
                                }
                                Item { Layout.fillWidth: true }
                                SessionDial {
                                    Layout.preferredWidth: win.width < 540 ? 82 : 94
                                    Layout.preferredHeight: Layout.preferredWidth
                                    accent: win.sessionAccent
                                    available: win.gameDataReady
                                    progress: Math.max(0, Math.min(1, (win.state.elapsed || 0) / (win.state.target || 1500)))
                                }
                            }
                            RowLayout {
                                spacing: 8
                                FocusButton {
                                    visible: win.state.mode !== "report" && win.state.mode !== "studying"
                                    primary: true
                                    text: win.state.mode === "paused" ? "Продолжить" : "Начать занятие"
                                    enabled: win.gameDataReady && !action.running
                                    onClicked: win.run(["start"])
                                }
                                FocusButton {
                                    visible: win.state.mode === "studying"
                                    primary: true
                                    text: "Пауза"
                                    enabled: win.gameDataReady && !action.running
                                    onClicked: win.run(["pause"])
                                }
                                FocusButton {
                                    visible: win.state.mode === "report"
                                    text: win.state.early_report ? "Вернуться к занятию"
                                        : "Ещё " + (win.state.extension_minutes || 10) + " мин"
                                    enabled: win.gameDataReady && !action.running
                                    onClicked: win.run(["continue"])
                                }
                                FocusButton {
                                    id: finishButton
                                    visible: win.state.can_finish_early === true ||
                                        (win.state.study_goal_met === true &&
                                         (win.state.mode === "studying" || win.state.mode === "paused"))
                                    text: win.state.can_finish_early ? "Завершить досрочно" : "Завершить занятие"
                                    enabled: win.gameDataReady && !action.running
                                    onClicked: win.run(["finish"])
                                }
                            }
                        }
                    }

                    SectionCard {
                        visible: win.studyReportVisible
                        contentItem: ColumnLayout {
                            spacing: 9
                            Heading { text: "Отчёт о занятии" }
                            Label {
                                visible: win.state.early_report === true
                                Layout.fillWidth: true
                                wrapMode: Text.Wrap
                                color: "#f5c780"
                                text: "Время войдёт в статистику. Новых матчей и игровых минут за короткое занятие не будет."
                            }
                            TextField {
                                id: summary
                                background: FieldBackground { focused: summary.activeFocus }
                                leftPadding: 10
                                Layout.fillWidth: true
                                placeholderText: "Что изучил за занятие?"
                            }

                            Label {
                                text: "Направление"
                                color: "#e1eaf3"
                            }

                            ComboBox {
                                id: directionBox
                                background: FieldBackground { focused: directionBox.activeFocus }
                                leftPadding: 10
                                Layout.fillWidth: true
                                property string pendingName: ""
                                readonly property bool adding: count > 0 && currentIndex === count - 1
                                Accessible.name: "Направление"
                                enabled: count > 0 && !action.running

                                function refresh(names) {
                                    if (count !== names.length + 2 || names.some((name, i) => textAt(i + 1) !== name)) {
                                        const wasAdding = adding
                                        const index = currentIndex > 0 ? names.indexOf(currentText) + 1 : 0
                                        model = ["Без направления", ...names, "Добавить направление…"]
                                        currentIndex = wasAdding ? count - 1 : index
                                    }
                                    const saved = names.indexOf(pendingName)
                                    if (saved >= 0) {
                                        currentIndex = saved + 1
                                        pendingName = ""
                                        customDirection.clear()
                                    }
                                }
                            }

                            RowLayout {
                                Layout.fillWidth: true
                                visible: directionBox.adding
                                TextField {
                                    id: customDirection
                                    background: FieldBackground { focused: customDirection.activeFocus }
                                    leftPadding: 10
                                    Layout.fillWidth: true
                                    enabled: !action.running
                                    placeholderText: "Название нового направления"
                                    onAccepted: if (addDirectionButton.enabled) addDirectionButton.clicked()
                                }
                                FocusButton {
                                    id: addDirectionButton
                                    text: "Добавить"
                                    enabled: !action.running && customDirection.text.trim().length > 0
                                    onClicked: win.run(["add-direction", customDirection.text])
                                }
                            }

                            FocusButton {
                                id: saveReportButton
                                primary: true
                                Layout.fillWidth: true
                                text: "Сохранить отчёт"
                                enabled: !action.running &&
                                    summary.text.trim().length > 0 &&
                                    (!directionBox.adding || customDirection.text.trim().length > 0)

                                onClicked: {
                                    win.run([
                                        "report",
                                        "--direction=" + (directionBox.adding ? customDirection.text :
                                            directionBox.currentIndex > 0 ? directionBox.currentText : ""),
                                        "--",
                                        summary.text
                                    ])
                                }
                            }
                        }
                    }

                    SectionCard {
                        id: gamesCard
                        readonly property var timedGames: addGameDialog.games.filter(game => game.connected && game.mode === "time")
                        readonly property int newMatches: win.gameDataReady ? Math.max(0,
                            Math.min(win.state.credits, win.state.daily_limit - win.state.matches_today)) : 0
                        contentItem: ColumnLayout {
                            spacing: 9
                            RowLayout {
                                Layout.fillWidth: true
                                Heading {
                                    Layout.fillWidth: true
                                    text: "Игры"
                                    color: "#e1eaf3"
                                    font.bold: true
                                }
                                FocusButton {
                                    flat: true
                                    text: "Добавить игру"
                                    onClicked: addGameDialog.open()
                                }
                            }

                            Label {
                                Layout.fillWidth: true
                                visible: text.length > 0
                                wrapMode: Text.Wrap
                                color: "#a2b1c2"
                                text: {
                                    if (addGameDialog.libraryError) return addGameDialog.libraryError
                                    if (!addGameDialog.loaded) return "Загрузка игр…"
                                    if (!addGameDialog.games.some(game => game.connected)) return "Пока нет подключённых игр"
                                    return ""
                                }
                            }

                            GameRow {
                                visible: addGameDialog.games.some(game => game.mode === "matches" && game.connected)
                                name: "Dota 2"
                                balance: {
                                    if (win.state.rest_day) return "Без лимита · отдых"
                                    if (win.state.reconnect_allowed) return "Можно переподключиться"
                                    if (win.state.matches_today >= win.state.daily_limit) return "Дневной лимит исчерпан"
                                    return win.matchCountLabel(gamesCard.newMatches)
                                }
                                highlight: !win.state.rest_day && win.state.reconnect_allowed === true
                                hint: !win.gameDataReady ? "" : win.state.rest_day
                                    ? "Начато сегодня: " + win.state.matches_today
                                    : "Начато сегодня: " + win.state.matches_today + "/" + win.state.daily_limit
                                        + " · Новых матчей: " + gamesCard.newMatches
                            }

                            GameRow {
                                visible: gamesCard.timedGames.length > 0
                                name: gamesCard.timedGames.length > 1 ? "Общее время на сегодня"
                                    : gamesCard.timedGames[0]?.name || ""
                                balance: win.state.rest_day ? "Без лимита · отдых" : win.gameTimeLabel(win.state.game_seconds_left || 0)
                            }
                            Label {
                                visible: gamesCard.timedGames.length > 1
                                Layout.fillWidth: true
                                text: gamesCard.timedGames.map(game => game.name).join(" · ")
                                textFormat: Text.PlainText
                                wrapMode: Text.Wrap
                                color: palette.placeholderText
                                font.pixelSize: 13
                            }
                        }
                    }

                    FocusTabBar {
                        id: activityTabs
                        Layout.fillWidth: true
                        FocusTab { text: "Учёба" }
                        FocusTab {
                            text: "Спорт"
                            palette: win.sportPalette
                        }
                    }

                    SectionCard {
                        id: goalCard
                        readonly property var goal: win.sportSelected ? win.state.sport_goal : win.state.weekly_goal
                        visible: win.gameDataReady && !!goal
                        readonly property bool sport: goal?.target_repetitions !== undefined
                        readonly property real fraction: !goal ? 0 : sport ? goal.percent / 100
                            : Math.min(1, goal.done_seconds / goal.target_seconds)
                        readonly property color accent: sport ? win.sportPalette.highlight
                            : fraction >= 1 ? "#9de1be" : "#acd6ff"

                        contentItem: ColumnLayout {
                            spacing: 8
                            RowLayout {
                                Heading {
                                    Layout.fillWidth: true
                                    text: win.inArchive ? "Цель текущей недели" : "Цель недели"
                                }
                                Label {
                                    color: palette.placeholderText
                                    text: goalCard.goal ? goalCard.goal.start + " – " + goalCard.goal.end : ""
                                }
                            }
                            Label {
                                Layout.fillWidth: true
                                text: goalCard.sport ? (goalCard.goal.exercise || "Все упражнения")
                                    : (goalCard.goal?.direction || "Все направления")
                                textFormat: Text.PlainText
                                wrapMode: Text.Wrap
                                color: palette.placeholderText
                            }
                            RowLayout {
                                Label {
                                    Layout.fillWidth: true
                                    color: goalCard.sport ? palette.windowText : goalCard.accent
                                    font.weight: Font.DemiBold
                                    font.pixelSize: 16
                                    id: goalProgress
                                    wrapMode: Text.Wrap
                                    text: {
                                        const g = goalCard.goal
                                        if (!g) return ""
                                        if (goalCard.sport)
                                            return g.done_repetitions + " из " + g.target_repetitions + " повт."
                                        return win.studyDuration(g.done_seconds) + " из " + win.studyDuration(g.target_seconds)
                                    }
                                }
                                Label {
                                    id: goalPercent
                                    text: goalCard.goal?.percent_label ?? ""
                                    textFormat: Text.PlainText
                                    color: goalCard.accent
                                    font.weight: Font.DemiBold
                                }
                            }
                            Rectangle {
                                Layout.fillWidth: true
                                implicitHeight: 7
                                radius: 4
                                color: "#304050"
                                Rectangle {
                                    height: parent.height
                                    width: parent.width * goalCard.fraction
                                    radius: parent.radius
                                    color: goalCard.accent
                                }
                            }
                            RowLayout {
                                Layout.fillWidth: true
                                spacing: 14
                                Label {
                                    id: goalPace
                                    Layout.fillWidth: true
                                    Layout.minimumWidth: 0
                                    wrapMode: Text.Wrap
                                    color: !goalCard.sport && goalCard.fraction >= 1 ? goalCard.accent : palette.buttonText
                                    text: {
                                        const g = goalCard.goal
                                        if (!g) return ""
                                        if (goalCard.fraction >= 1) return "Цель выполнена"
                                        const left = goalCard.sport ? g.remaining_repetitions + " повт."
                                            : win.studyDuration(Math.ceil(g.remaining_seconds / 60) * 60)
                                        if (g.days_left === 1) return "Осталось сегодня " + left
                                        const pace = goalCard.sport ? g.repetitions_per_day + " повт." : g.minutes_per_day + " мин"
                                        return "Осталось " + left + "\nПо " + pace + " в день, включая сегодня"
                                    }
                                }
                                RowLayout {
                                    Layout.alignment: Qt.AlignRight | Qt.AlignBottom
                                    Layout.fillWidth: false
                                    Layout.maximumWidth: goalCard.availableWidth * 0.55
                                    spacing: 6
                                    Label {
                                        id: dailyPlanTitle
                                        Layout.alignment: Qt.AlignBaseline
                                        text: "План на день"
                                        color: palette.placeholderText
                                    }
                                    Label {
                                        id: dailyPlan
                                        Layout.alignment: Qt.AlignBaseline
                                        Layout.fillWidth: true
                                        Layout.minimumWidth: 0
                                        horizontalAlignment: Text.AlignRight
                                        wrapMode: Text.Wrap
                                        color: goalCard.sport ? palette.windowText : goalCard.accent
                                        font.weight: Font.DemiBold
                                        text: {
                                            const g = goalCard.goal
                                            if (!g) return ""
                                            return goalCard.sport ? g.daily_plan_repetitions + " повт."
                                                : g.daily_plan_minutes + " мин"
                                        }
                                    }
                                }
                            }
                        }
                    }

                    SectionCard {
                        id: lifetimeCard
                        visible: totalRows.count > 0
                        readonly property color accent: win.sportSelected ? "#9de1be" : "#acd6ff"
                        background: Rectangle {
                            radius: 14
                            border.color: win.sportSelected ? "#39564e" : "#3c536a"
                            gradient: Gradient {
                                orientation: Gradient.Horizontal
                                GradientStop { position: 0; color: win.sportSelected ? "#20342e" : "#21364b" }
                                GradientStop { position: 1; color: "#1a242e" }
                            }
                        }
                        contentItem: ColumnLayout {
                            spacing: 8
                            Heading {
                                text: "Итоги за всё время"
                                font.pixelSize: 19
                            }
                            Repeater {
                                id: totalRows
                                model: (win.sportSelected ? win.state.sport_week : win.state.study_totals) || []
                                delegate: ColumnLayout {
                                    required property var modelData
                                    Layout.fillWidth: true
                                    spacing: 6
                                    Rectangle {
                                        Layout.fillWidth: true
                                        implicitHeight: 1
                                        color: lifetimeCard.accent
                                        opacity: 0.18
                                    }
                                    RowLayout {
                                        Layout.fillWidth: true
                                        spacing: 12
                                        Label {
                                            Layout.fillWidth: true
                                            textFormat: Text.PlainText
                                            wrapMode: Text.Wrap
                                            text: modelData.exercise ?? (modelData.direction || "Без направления")
                                            color: palette.windowText
                                            font.pixelSize: 14
                                        }
                                        Label {
                                            Layout.maximumWidth: lifetimeCard.availableWidth * 0.55
                                            text: win.sportSelected ? modelData.total + " повт." : win.studyDuration(modelData.seconds)
                                            textFormat: Text.PlainText
                                            wrapMode: Text.Wrap
                                            horizontalAlignment: Text.AlignRight
                                            color: lifetimeCard.accent
                                            font.pixelSize: 19
                                            font.weight: Font.DemiBold
                                        }
                                    }
                                }
                            }
                        }
                    }

                    ColumnLayout {
                        visible: win.sportSelected
                        palette: win.sportPalette
                        Layout.fillWidth: true
                        ComboBox {
                            id: exerciseBox
                            background: FieldBackground { focused: exerciseBox.activeFocus }
                            leftPadding: 10
                            Layout.fillWidth: true
                            Accessible.name: "Упражнение для записи"
                            enabled: !action.running && count > 0
                            readonly property bool custom: count > 1 && currentIndex === count - 1
                            readonly property string nameToSave: custom ? customExercise.text.trim()
                                : currentIndex > 0 ? currentText : ""

                            function refresh(names) {
                                if (count === names.length + 2 && names.every((name, i) => textAt(i + 1) === name))
                                    return
                                const wasCustom = custom
                                const index = currentIndex > 0 ? names.indexOf(currentText) + 1 : 0
                                model = ["Выбери упражнение", ...names, "Свой вариант…"]
                                currentIndex = wasCustom ? count - 1 : index
                            }
                        }
                        TextField {
                            id: customExercise
                            background: FieldBackground { focused: customExercise.activeFocus }
                            leftPadding: 10
                            Layout.fillWidth: true
                            visible: exerciseBox.custom
                            enabled: !action.running
                            placeholderText: "Название упражнения"
                            Accessible.name: placeholderText
                            onAccepted: repetitions.forceActiveFocus()
                        }
                        RowLayout {
                            Layout.fillWidth: true
                            TextField {
                                id: repetitions
                                background: FieldBackground { focused: repetitions.activeFocus }
                                leftPadding: 10
                                Layout.fillWidth: true
                                enabled: !action.running
                                placeholderText: "Повторения"
                                Accessible.name: placeholderText
                                inputMethodHints: Qt.ImhDigitsOnly
                                validator: RegularExpressionValidator { regularExpression: /[1-9][0-9]{0,18}/ }
                                onAccepted: if (addSportButton.enabled) addSportButton.clicked()
                            }
                            FocusButton {
                                id: addSportButton
                                text: "Записать"
                                enabled: !action.running && exerciseBox.nameToSave.length > 0 && repetitions.acceptableInput
                                onClicked: win.run(["add-sport", exerciseBox.nameToSave, repetitions.text])
                            }
                        }
                    }

                    SectionCard {
                        id: chartCard
                        readonly property var period: win.state.chart_week
                        visible: !!period
                        contentItem: ColumnLayout {
                            spacing: 9
                            RowLayout {
                                Layout.fillWidth: true
                                spacing: 8
                                FocusButton {
                                    id: previousWeek
                                    text: "←"
                                    font.pixelSize: 18
                                    horizontalPadding: 9
                                    verticalPadding: 4
                                    Accessible.name: "Предыдущая неделя"
                                    enabled: !!chartCard.period?.previous
                                    onClicked: poll.selectWeek(chartCard.period.previous)
                                }
                                Label {
                                    id: weekLabel
                                    text: chartCard.period?.label ?? ""
                                    font.pixelSize: win.width < 540 ? 14 : 16
                                    color: "#e1eaf3"
                                    font.bold: true
                                }
                                FocusButton {
                                    id: nextWeek
                                    text: "→"
                                    font.pixelSize: 18
                                    horizontalPadding: 9
                                    verticalPadding: 4
                                    Accessible.name: "Следующая неделя"
                                    enabled: !!chartCard.period?.next
                                    onClicked: poll.selectWeek(chartCard.period.next)
                                }
                                Item { Layout.fillWidth: true }
                                Label {
                                    id: chartToday
                                    visible: weeklyChart.todayIndex >= 0
                                    text: "Сегодня · " + (weeklyChart.values[weeklyChart.todayIndex] ?? 0)
                                        + (win.sportSelected ? " повт." : " мин")
                                    Layout.minimumWidth: 0
                                    wrapMode: Text.Wrap
                                    horizontalAlignment: Text.AlignRight
                                    color: "#a2b1c2"
                                }
                                FocusButton {
                                    id: currentWeek
                                    visible: !!chartCard.period && weeklyChart.todayIndex < 0
                                    text: "К текущей"
                                    Accessible.name: "К текущей неделе"
                                    onClicked: poll.selectWeek("current")
                                }
                            }

                            ColumnLayout {
                                visible: win.inArchive
                                Layout.fillWidth: true
                                spacing: 4
                                Label {
                                    Layout.fillWidth: true
                                    wrapMode: Text.Wrap
                                    textFormat: Text.PlainText
                                    text: (chartCard.period?.saved_plan ? "Цель недели" : "По текущей цели")
                                        + " · " + (win.weekResult?.scope || (win.sportSelected ? "Все упражнения" : "Все направления"))
                                    color: palette.placeholderText
                                }
                                RowLayout {
                                    Layout.fillWidth: true
                                    Label {
                                        id: archivedProgress
                                        Layout.fillWidth: true
                                        wrapMode: Text.Wrap
                                        font.pixelSize: 16
                                        font.weight: Font.DemiBold
                                        text: {
                                            const result = win.weekResult
                                            if (!result) return ""
                                            return win.sportSelected ? result.total + " из " + result.target + " повт."
                                                : win.studyDuration(result.total) + " из " + win.studyDuration(result.target)
                                        }
                                    }
                                    Label {
                                        id: archivedPercent
                                        text: win.weekResult?.percent_label ?? ""
                                        color: win.sportSelected ? "#9de1be" : "#acd6ff"
                                        font.pixelSize: 16
                                        font.weight: Font.DemiBold
                                    }
                                }
                            }
                            WeekFilter {
                                id: chartDirection
                                visible: !win.sportSelected
                                Accessible.name: "Направление для графика"
                            }
                            WeekFilter {
                                id: chartExercise
                                palette: win.sportPalette
                                visible: win.sportSelected && count > 0
                                Accessible.name: "Упражнение для графика"
                            }

                            RowLayout {
                                id: weeklyChart
                                Layout.fillWidth: true
                                Layout.preferredHeight: 116
                                readonly property int todayIndex: chartCard.period?.today_index ?? -1
                                readonly property var values: win.sportSelected
                                    ? (win.state.sport_week?.[chartExercise.currentIndex]?.repetitions || [])
                                    : chartDirection.currentIndex > 0
                                        ? (win.state.study_totals?.[chartDirection.currentIndex - 1]?.week_minutes || [])
                                        : (win.state.week || []).map(day => day.minutes)
                                readonly property real peak: Math.max(1, ...values.map(Number))

                                Repeater {
                                    id: chartColumns
                                    model: win.state.week || []

                                    delegate: Item {
                                        id: dayColumn
                                        required property int index
                                        required property var modelData
                                        readonly property var amount: weeklyChart.values[index] ?? 0
                                        readonly property bool today: index === weeklyChart.todayIndex
                                        readonly property bool future: weeklyChart.todayIndex >= 0 && index > weeklyChart.todayIndex
                                        Layout.fillWidth: true
                                        Layout.fillHeight: true

                                        Text {
                                            id: dayLabel
                                            anchors.bottom: parent.bottom
                                            anchors.horizontalCenter: parent.horizontalCenter
                                            text: ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"][index] + "\n" + modelData.date
                                            horizontalAlignment: Text.AlignHCenter
                                            color: dayColumn.today ? "#92caff" : dayColumn.future ? "#798da0" : "#a2b1c2"
                                            font.bold: dayColumn.today
                                            font.pixelSize: 11
                                        }

                                        Rectangle {
                                            id: chartBar
                                            anchors.bottom: dayLabel.top
                                            anchors.bottomMargin: 5
                                            anchors.horizontalCenter: parent.horizontalCenter
                                            width: parent.width * 0.6
                                            height: dayColumn.amount > 0
                                                ? Math.max(5, dayColumn.amount / weeklyChart.peak * 60) : 2
                                            radius: 4
                                            color: Number(dayColumn.amount) === 0 ? "#405367"
                                                : dayColumn.today ? "#92caff" : "#5985ac"
                                        }

                                        Text {
                                            anchors.bottom: chartBar.top
                                            anchors.horizontalCenter: parent.horizontalCenter
                                            text: dayColumn.future ? "" : dayColumn.amount
                                            color: "#e1eaf3"
                                            font.pixelSize: 11
                                        }
                                    }
                                }
                            }
                        }
                    }

                    RowLayout {
                        Layout.fillWidth: true
                        Heading {
                            Layout.fillWidth: true
                            text: win.inArchive ? (win.sportSelected ? "Подходы за неделю" : "Занятия за неделю")
                                : win.sportSelected ? "История упражнений" : "История занятий"
                            color: "#edf2f8"
                            font.bold: true
                        }
                        FocusButton {
                            id: detailsButton
                            text: win.inArchive ? "Итоги недели" : "Подробнее"
                            enabled: win.gameDataReady && !detailsLoader.active
                            onClicked: detailsLoader.active = true
                        }
                    }

                    Rectangle {
                        Layout.fillWidth: true
                        Layout.fillHeight: true
                        Layout.minimumHeight: !history.count ? 62 : win.sportSelected ? 126 : 24 + 74 * Math.min(history.count, 3)
                        radius: 10
                        color: "#19222d"
                        clip: true

                        ListView {
                            id: history
                            anchors.fill: parent
                            anchors.margins: 12
                            spacing: 12
                            clip: true
                            model: (win.sportSelected ? win.state.sport_history : win.state.history) || []
                            property string week: win.state.chart_week?.label ?? ""
                            onWeekChanged: Qt.callLater(positionViewAtBeginning)

                            ScrollBar.vertical: ScrollBar {}
                            delegate: win.sportSelected ? sportEntry : studyEntry

                            Component {
                                id: studyEntry
                                ColumnLayout {
                                    required property var modelData
                                    required property int index
                                    width: history.width - 12
                                    spacing: 5

                                    Rectangle {
                                        visible: index > 0
                                        Layout.fillWidth: true
                                        implicitHeight: 1
                                        color: "#304050"
                                    }
                                    Label {
                                        Layout.fillWidth: true
                                        text: (modelData.direction || "Без направления") + " · "
                                            + (modelData.seconds < 60 ? modelData.seconds + " с" : modelData.minutes + " мин")
                                            + (modelData.early_finish ? " · Досрочно" : "")
                                        textFormat: Text.PlainText
                                        wrapMode: Text.Wrap
                                        color: palette.windowText
                                        font.pixelSize: 15
                                        font.weight: Font.DemiBold
                                    }
                                    Label {
                                        Layout.fillWidth: true
                                        text: modelData.summary || ""
                                        textFormat: Text.PlainText
                                        wrapMode: Text.Wrap
                                        color: palette.buttonText
                                        font.pixelSize: 14
                                    }
                                    Label {
                                        Layout.fillWidth: true
                                        text: win.reportTime(modelData.date)
                                        color: palette.placeholderText
                                        font.pixelSize: 12
                                    }
                                }
                            }

                            Component {
                                id: sportEntry
                                Text {
                                    required property var modelData
                                    width: history.width - 12
                                    text: modelData.date + " · " + modelData.exercise + " · " + modelData.repetitions + " повт."
                                    textFormat: Text.PlainText
                                    wrapMode: Text.Wrap
                                    color: "#d8dee9"
                                }
                            }

                            Text {
                                anchors.centerIn: parent
                                text: win.inArchive ? "За неделю записей нет"
                                    : win.sportSelected ? "Упражнений пока нет" : "Отчётов пока нет"
                                color: "#a2b1c2"
                                visible: history.count === 0
                            }
                        }
                    }

                    Label {
                        Layout.fillWidth: true
                        text: win.dashboardFailed ? "Ошибка получения состояния" : win.message
                        textFormat: Text.PlainText
                        color: "#a2b1c2"
                        wrapMode: Text.Wrap
                        visible: text.length > 0
                    }
                }
            }

            RowLayout {
                Layout.fillWidth: true

                FocusButton {
                    text: win.state.rest_day
                        ? "Выключить отдых"
                        : "День отдыха"

                    onClicked: {
                        if (win.state.rest_day)
                            win.run(["rest-off"])
                        else
                            restDialog.open()
                    }
                }

                FocusButton {
                    text: "Отменить автовыход Dota"
                    visible: win.state.auto_close_pending === true
                    enabled: !action.running
                    onClicked: win.run(["cancel-close"])
                }

                Item { Layout.fillWidth: true }

                FocusButton {
                    text: "Закрыть"
                    onClicked: Qt.quit()
                }
            }
        }

        Loader {
            id: detailsLoader
            active: false
            onLoaded: {
                item.sport = win.sportSelected
                item.exercise = chartExercise.currentText
                if (win.inArchive) {
                    item.week = win.weekResult
                    item.weekLabel = win.state.chart_week.label
                    item.savedPlan = win.state.chart_week.saved_plan
                }
                item.open()
            }
            sourceComponent: ActivityDetailsDialog {
                parent: Overlay.overlay
                studyDuration: win.studyDuration
                anchors.centerIn: parent
                cli: win.fg
                width: Math.min(510, win.width - 40)
                height: Math.min(implicitHeight, 500, win.height - 60)
                onClosed: detailsLoader.active = false
            }
        }

        SteamLibraryDialog {
            id: addGameDialog
            cli: win.fg
            anchors.centerIn: parent
            width: Math.min(540, win.width - 40)
            height: Math.min(470, win.height - 60)
        }

        FocusDialog {
            id: helpDialog
            title: "Команды FocusGuard"
            anchors.centerIn: parent
            width: Math.min(550, win.width - 40)
            height: Math.min(680, win.height - 60)
            modal: true
            standardButtons: Dialog.Close

            onOpened: {
                if (!helpProcess.running)
                    helpProcess.running = true
            }

            contentItem: ScrollView {
                clip: true

                TextArea {
                    text: win.helpText
                    readOnly: true
                    selectByMouse: true
                    wrapMode: TextEdit.Wrap
                    textFormat: TextEdit.PlainText
                    font.family: "monospace"
                    font.pixelSize: 13
                }
            }
        }

        FocusDialog {
            id: restDialog
            title: "Включить день отдыха?"
            anchors.centerIn: parent
            standardButtons: Dialog.Yes | Dialog.No

            onAccepted: win.run(["rest"])
        }
    }
}
