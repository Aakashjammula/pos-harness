import QtQuick
import org.kde.layershell as LayerShell

// The bubble as an overlay (KDE, Hyprland and other wlroots desktops): above
// every window, full-screen ones included, and without the keyboard until
// the text field is clicked.
Window {
    id: win
    title: "POS"
    color: "transparent"
    flags: Qt.FramelessWindowHint
    width: bubble.width
    height: bubble.height
    visible: bubble.linked && !handingBack

    property int right: 24
    property int bottom: 72
    property bool handingBack: false

    LayerShell.Window.scope: "pos-bubble"
    LayerShell.Window.layer: LayerShell.Window.LayerOverlay
    LayerShell.Window.anchors: LayerShell.Window.AnchorRight | LayerShell.Window.AnchorBottom
    LayerShell.Window.exclusionZone: -1  // measured from the screen's edge, whatever panels there are
    LayerShell.Window.activateOnShow: false
    LayerShell.Window.margins.right: Math.max(0, Math.min(right, Screen.width - width))
    LayerShell.Window.margins.bottom: Math.max(0, Math.min(bottom, Screen.height - height))
    // Exclusive hands over the keyboard at once; on-demand then lets a click
    // on another window take it back.
    LayerShell.Window.keyboardInteractivity: !bubble.typing ? LayerShell.Window.KeyboardInteractivityNone
        : active ? LayerShell.Window.KeyboardInteractivityOnDemand : LayerShell.Window.KeyboardInteractivityExclusive
    onActiveChanged: if (!active) bubble.leaveField()

    // Told to pos, so the agent's mouse can be kept off this window.
    function where() { bubble.act({ do: "where", x: Screen.virtualX + Screen.width - win.LayerShell.Window.margins.right - width, y: Screen.virtualY + Screen.height - win.LayerShell.Window.margins.bottom - height, width: width, height: height, screen: Screen.name }); }
    Timer { id: told; interval: 30; onTriggered: win.where() }
    onVisibleChanged: if (visible) told.restart()
    onWidthChanged: told.restart()
    onHeightChanged: told.restart()
    onRightChanged: told.restart()
    onBottomChanged: told.restart()
    Timer { id: back; interval: 30; onTriggered: win.handingBack = false }

    Bubble {
        id: bubble
        focus: true
        roomHeight: Screen.height - 24
        // KWin leaves the keyboard here even once it is refused. Showing the
        // window afresh gives it back to the app that had it.
        onTypingChanged: if (!typing && win.active) { win.handingBack = true; back.start(); }
        onPlaced: (r, b) => { win.right = r; win.bottom = b; }
        onMoved: (dx, dy) => {
            win.right = Math.max(0, Math.min(win.right - dx, Screen.width - win.width));
            win.bottom = Math.max(0, Math.min(win.bottom - dy, Screen.height - win.height));
        }
        onDropped: act({ do: "move", right: win.right, bottom: win.bottom })
    }
}
