import QtQuick
import QtQuick.Controls.Basic

TabButton {
    id: tab
    implicitHeight: Math.max(34, implicitContentHeight + 12)
    contentItem: Text {
        text: tab.text
        font.pixelSize: 14
        font.weight: Font.DemiBold
        color: tab.checked ? tab.palette.highlightedText : tab.palette.buttonText
        horizontalAlignment: Text.AlignHCenter
        verticalAlignment: Text.AlignVCenter
    }
    background: Rectangle {
        radius: height / 2
        color: tab.checked ? tab.palette.highlight : tab.hovered ? tab.palette.mid : tab.palette.button
        border.color: tab.visualFocus ? tab.palette.windowText : "transparent"
        border.width: 2
    }
}
