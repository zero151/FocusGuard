import QtQuick
import QtQuick.Controls.Basic

Dialog {
    id: dialog
    palette: FocusPalette {}
    padding: 18
    topPadding: 8
    bottomPadding: 8

    Overlay.modal: Rectangle { color: "#99081018" }

    header: Label {
        text: dialog.title
        leftPadding: dialog.padding
        rightPadding: dialog.padding
        topPadding: 18
        bottomPadding: 6
        font.pixelSize: 20
        font.weight: Font.DemiBold
        color: dialog.palette.windowText
        wrapMode: Text.Wrap
    }

    footer: DialogButtonBox {
        visible: count > 0
        alignment: Qt.AlignRight
        spacing: 8
        padding: 14
        background: null
        delegate: FocusButton {
            readonly property int role: DialogButtonBox.buttonRole
            primary: role === DialogButtonBox.YesRole
            label: role === DialogButtonBox.RejectRole ? "Закрыть"
                : role === DialogButtonBox.YesRole ? "Да"
                : role === DialogButtonBox.NoRole ? "Нет" : text
        }
    }

    background: Rectangle {
        color: dialog.palette.window
        border.color: dialog.palette.mid
        radius: 16
    }
}
