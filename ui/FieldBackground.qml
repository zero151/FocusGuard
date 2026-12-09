import QtQuick

Rectangle {
    id: field
    required property bool focused
    implicitHeight: 34
    implicitWidth: 100
    radius: 7
    color: palette.base
    border.color: focused ? palette.highlight : palette.mid
    border.width: focused ? 2 : 1
}
