import QtQuick

Item {
    id: dial
    required property real progress
    required property color accent
    required property bool available

    Accessible.role: Accessible.ProgressBar
    Accessible.name: "Цель занятия"
    Accessible.description: value.text

    // The longer marks divide the dial into quarters, starting at twelve o’clock.
    Repeater {
        model: 48
        delegate: Item {
            id: mark
            required property int index
            anchors.fill: parent
            rotation: index * 7.5
            Rectangle {
                anchors.horizontalCenter: parent.horizontalCenter
                width: mark.index % 12 === 0 ? 3 : 2
                height: dial.width * (mark.index % 12 === 0 ? 0.105 : 0.065)
                radius: 1
                color: dial.available && mark.index < Math.round(dial.progress * 48)
                    ? dial.accent : "#405367"
            }
        }
    }
    Text {
        id: value
        anchors.centerIn: parent
        color: dial.available ? dial.accent : "#a2b1c2"
        font.pixelSize: dial.width * 0.22
        font.weight: Font.DemiBold
        text: dial.available ? Math.round(dial.progress * 100) + "%" : "—"
    }
}
