import QtQuick
import QtQuick.Controls.Basic

Button {
    id: control
    property bool primary: false
    property string label: text
    Accessible.name: label
    horizontalPadding: 13
    verticalPadding: 7
    implicitHeight: Math.max(32, implicitContentHeight + verticalPadding * 2)
    font.pixelSize: 13
    font.weight: Font.DemiBold

    contentItem: Text {
        text: control.label
        font: control.font
        color: !control.enabled ? control.palette.placeholderText
            : control.primary ? control.palette.highlightedText
            : control.flat ? control.palette.placeholderText : control.palette.buttonText
        horizontalAlignment: Text.AlignHCenter
        verticalAlignment: Text.AlignVCenter
    }
    background: Rectangle {
        radius: height / 2
        color: !control.enabled ? control.palette.alternateBase
            : control.primary ? Qt.lighter(control.palette.highlight, control.down ? 0.88 : control.hovered ? 1.07 : 1)
            : control.down || control.hovered ? control.palette.mid
            : control.flat ? "transparent" : control.palette.button
        border.color: control.visualFocus ? control.palette.windowText : "transparent"
        border.width: 2
    }
}
