import QtQuick
import org.kde.layershell as LayerShell

// The drawing as an overlay over the whole screen (KDE, wlroots desktops).
Window {
    title: "POS"
    color: "transparent"
    flags: Qt.FramelessWindowHint | Qt.WindowTransparentForInput
    visible: marks.ready
    width: Screen.width
    height: Screen.height

    LayerShell.Window.scope: "pos-marks"
    LayerShell.Window.layer: LayerShell.Window.LayerOverlay
    LayerShell.Window.anchors: LayerShell.Window.AnchorTop | LayerShell.Window.AnchorBottom | LayerShell.Window.AnchorLeft | LayerShell.Window.AnchorRight
    LayerShell.Window.exclusionZone: -1
    LayerShell.Window.activateOnShow: false
    LayerShell.Window.keyboardInteractivity: LayerShell.Window.KeyboardInteractivityNone

    Marks { id: marks; anchors.fill: parent }
}
