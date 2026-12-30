import QtQuick

// The drawing as an ordinary window that stays on top (X11, XWayland).
Window {
    title: "POS"
    color: "transparent"
    flags: Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.WindowTransparentForInput | Qt.WindowDoesNotAcceptFocus | Qt.BypassWindowManagerHint
    visible: marks.ready
    x: Screen.virtualX
    y: Screen.virtualY
    width: Screen.width
    height: Screen.height

    Marks { id: marks; anchors.fill: parent }
}
