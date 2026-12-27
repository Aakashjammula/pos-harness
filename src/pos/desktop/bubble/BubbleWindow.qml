import QtQuick

// The bubble as an ordinary window. On X11 (and under XWayland) it stays on
// top and keeps its place; a Wayland desktop without layer shell decides both.
Window {
    id: win
    title: "POS"
    color: "transparent"
    readonly property bool x11: Qt.platform.pluginName === "xcb"
    // On X11 a window that refuses focus must ask for it itself, below.
    flags: Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | (x11 && !bubble.typing ? Qt.WindowDoesNotAcceptFocus : 0)
    width: bubble.width
    height: bubble.height
    visible: bubble.linked

    property int right: 24
    property int bottom: 72
    x: Screen.virtualX + Math.max(0, Screen.width - width - Math.min(right, Screen.width - width))
    y: Screen.virtualY + Math.max(0, Screen.height - height - Math.min(bottom, Screen.height - height))

    // Told to pos, so the agent's mouse can be kept off this window. Only X11 says where it is.
    function where() { if (x11) bubble.act({ do: "where", x: x, y: y, width: width, height: height, screen: Screen.name }); }
    Timer { id: told; interval: 30; onTriggered: win.where() }
    onVisibleChanged: if (visible) told.restart()
    onWidthChanged: told.restart()
    onHeightChanged: told.restart()
    onRightChanged: told.restart()
    onBottomChanged: told.restart()
    Component.onCompleted: Qt.application.name = "pos-bubble"
    onActiveChanged: if (!active) bubble.leaveField()

    Bubble {
        id: bubble
        focus: true
        roomHeight: Screen.height - 24
        onTypingChanged: if (typing) win.requestActivate()
        onPlaced: (r, b) => { win.right = r; win.bottom = b; }
        onMoved: (dx, dy) => {
            if (!win.x11) { win.startSystemMove(); return; }
            win.right = Math.max(0, Math.min(win.right - dx, Screen.width - win.width));
            win.bottom = Math.max(0, Math.min(win.bottom - dy, Screen.height - win.height));
        }
        onDropped: if (win.x11) act({ do: "move", right: win.right, bottom: win.bottom })
    }
}
