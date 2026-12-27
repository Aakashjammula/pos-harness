import QtQuick

// A button: an icon, or words.
Rectangle {
    id: root
    property var look
    property string icon
    property string label
    property string hint: label
    property color ink: look.muted
    property color fill: "transparent"
    signal pressed

    implicitWidth: label ? words.implicitWidth + 24 : 28
    implicitHeight: 28
    radius: label ? 8 : 14
    color: area.containsMouse && enabled ? Qt.tint(fill.a ? fill : look.sunken, Qt.alpha(look.text, 0.08)) : fill
    opacity: enabled ? 1 : 0.4

    Accessible.role: Accessible.Button
    Accessible.name: hint
    Accessible.onPressAction: if (enabled) root.pressed()

    Glyph { anchors.centerIn: parent; visible: !root.label; name: root.icon; color: root.ink }
    Text {
        id: words
        anchors.centerIn: parent
        text: root.label
        textFormat: Text.PlainText
        color: root.ink
        font.pixelSize: 13
        font.weight: Font.Medium
    }
    MouseArea {
        id: area
        anchors.fill: parent
        hoverEnabled: true
        cursorShape: Qt.PointingHandCursor
        onClicked: root.pressed()
    }
}
