import QtQuick

// Persistent click-through overlay for circles, boxes, arrows, notes, numbers,
// and the AI pointer / click-ripple indicator. Places are on a 0 to 1000 grid.
Item {
    id: root
    property bool ready: false
    property var marks: []
    property int version: 0
    property int fails: 0
    property string url: ""
    property string key: ""
    readonly property color accent: "#10a37f"

    function px(v) { return v / 1000 * width; }
    function py(v) { return v / 1000 * height; }

    function poll() {
        const r = new XMLHttpRequest();
        r.onreadystatechange = () => {
            if (r.readyState !== XMLHttpRequest.DONE) return;
            if (r.status !== 200) {
                if (++fails > 5) Qt.quit(); else again.start();
                return;
            }
            fails = 0;
            const body = JSON.parse(r.responseText);
            if (body.closed) { Qt.quit(); return; }
            if (body.v !== version) {
                version = body.v;
                const next = body.marks || [];
                marks = [];
                marks = next;
                if (next.length > 0 && body.seconds > 0) {
                    ready = true;
                    gone.interval = Math.max(50, body.seconds * 1000);
                    gone.restart();
                } else {
                    gone.stop();
                    ready = false;
                }
            }
            again.start();
        };
        r.open("GET", url + "/?after=" + version);
        r.setRequestHeader("X-Marks-Key", key);
        r.send();
    }

    Component.onCompleted: {
        const args = Qt.application.arguments;
        const r = new XMLHttpRequest();
        r.onreadystatechange = () => {
            if (r.readyState !== XMLHttpRequest.DONE) return;
            const link = JSON.parse(r.responseText);
            url = link.url;
            key = link.key;
            poll();
        };
        r.open("GET", "file://" + args[args.length - 1]);
        r.send();
    }

    Timer { id: again; interval: root.fails ? 300 : 10; onTriggered: root.poll() }
    Timer { id: gone; onTriggered: { root.marks = []; root.ready = false; } }

    Repeater {
        model: root.marks
        Item {
            id: mark
            required property var modelData
            readonly property string kind: modelData.kind
            readonly property real x1: root.px(modelData.at[0])
            readonly property real y1: root.py(modelData.at[1])
            readonly property real x2: kind === "box" ? root.px(modelData.at[2]) : x1
            readonly property real y2: kind === "box" ? root.py(modelData.at[3]) : y1
            readonly property real above: kind === "circle" ? y1 - 34 : kind === "box" ? Math.min(y1, y2) : y1
            readonly property real below: kind === "circle" ? y1 + 34 : kind === "arrow" ? y1 + 74 : kind === "pointer" ? y1 + 36 : Math.max(y1, y2)

            Rectangle {
                visible: mark.kind === "circle" || mark.kind === "box"
                x: mark.kind === "circle" ? mark.x1 - 34 : Math.min(mark.x1, mark.x2)
                y: mark.above
                width: mark.kind === "circle" ? 68 : Math.abs(mark.x2 - mark.x1)
                height: mark.kind === "circle" ? 68 : Math.abs(mark.y2 - mark.y1)
                radius: mark.kind === "circle" ? 34 : 8
                color: "transparent"
                border { color: root.accent; width: 4 }
                SequentialAnimation on opacity {
                    loops: 3
                    NumberAnimation { from: 1; to: 0.35; duration: 350 }
                    NumberAnimation { from: 0.35; to: 1; duration: 350 }
                }
            }
            // Expanding click ripple ring centered at (x1, y1).
            Rectangle {
                id: ripple
                visible: mark.kind === "ripple"
                x: mark.x1 - 36
                y: mark.y1 - 36
                width: 72
                height: 72
                radius: 36
                color: "transparent"
                border { color: root.accent; width: 3 }
                scale: 0.25
                opacity: 0.95
                ParallelAnimation {
                    running: ripple.visible
                    NumberAnimation { target: ripple; property: "scale"; from: 0.25; to: 1.5; duration: 550; easing.type: Easing.OutCubic }
                    NumberAnimation { target: ripple; property: "opacity"; from: 0.95; to: 0.0; duration: 550; easing.type: Easing.OutQuad }
                }
            }
            // Sleek AI pointer arrow with tip at (x1, y1) that fades smoothly.
            Canvas {
                id: pointer
                visible: mark.kind === "pointer"
                x: mark.x1 - 2
                y: mark.y1 - 2
                width: 40
                height: 44
                opacity: 1.0
                onPaint: {
                    const c = getContext("2d");
                    c.reset();
                    c.beginPath();
                    c.moveTo(2, 2);
                    c.lineTo(2, 30);
                    c.lineTo(11, 22);
                    c.lineTo(18, 35);
                    c.lineTo(24, 32);
                    c.lineTo(17, 19);
                    c.lineTo(28, 18);
                    c.closePath();
                    c.fillStyle = root.accent;
                    c.fill();
                    c.lineWidth = 2.2;
                    c.strokeStyle = "#ffffff";
                    c.stroke();
                }
                SequentialAnimation {
                    running: pointer.visible
                    PauseAnimation { duration: 450 }
                    NumberAnimation { target: pointer; property: "opacity"; from: 1.0; to: 0.0; duration: 400; easing.type: Easing.OutQuad }
                }
            }
            // The tip is at the place itself; the shaft comes from below right.
            Canvas {
                visible: mark.kind === "arrow"
                x: mark.x1; y: mark.y1
                width: 80; height: 80
                onPaint: {
                    const c = getContext("2d");
                    c.reset();
                    c.strokeStyle = root.accent;
                    c.lineWidth = 6;
                    c.lineCap = "round";
                    c.beginPath();
                    c.moveTo(70, 70); c.lineTo(5, 5);
                    c.moveTo(30, 5); c.lineTo(5, 5); c.lineTo(5, 30);
                    c.stroke();
                }
            }
            // A number on a button (pos's own "show numbers").
            Rectangle {
                visible: mark.kind === "number"
                x: Math.max(0, Math.min(root.width - width, mark.x1))
                y: Math.max(0, Math.min(root.height - height, mark.y1))
                width: digits.implicitWidth + 10
                height: digits.implicitHeight + 4
                radius: 5
                color: root.accent
                Text {
                    id: digits
                    anchors.centerIn: parent
                    color: "white"
                    font { pixelSize: 13; bold: true }
                    text: mark.kind === "number" ? mark.modelData.text : ""
                }
            }
            Rectangle {
                visible: !!mark.modelData.text && mark.kind !== "number"
                width: words.width + 20
                height: words.height + 14
                x: Math.max(8, Math.min(root.width - width - 8, (mark.x1 + mark.x2) / 2 - width / 2))
                y: mark.below + 10 + height > root.height ? Math.max(8, mark.above - height - 10) : mark.below + 10
                radius: 10
                color: "#212121"
                border { color: root.accent; width: 1 }
                Text {
                    id: words
                    x: 10; y: 7
                    width: Math.min(320, implicitWidth)
                    wrapMode: Text.Wrap
                    textFormat: Text.PlainText
                    color: "#ececec"
                    font.pixelSize: 15
                    text: mark.modelData.text
                }
            }
        }
    }
}
