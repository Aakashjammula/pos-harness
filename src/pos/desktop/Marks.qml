import QtQuick

// Circles, boxes, arrows and notes, read from the file named last on the
// command line. Places are on a grid of 0 to 1000 over the whole screen.
Item {
    id: root
    property bool ready: false
    property var marks: []
    readonly property color accent: "#10a37f"

    function px(v) { return v / 1000 * width; }
    function py(v) { return v / 1000 * height; }

    Component.onCompleted: {
        const args = Qt.application.arguments;
        const r = new XMLHttpRequest();
        r.onreadystatechange = () => {
            if (r.readyState !== XMLHttpRequest.DONE) return;
            const body = JSON.parse(r.responseText);
            marks = body.marks;
            gone.interval = body.seconds * 1000;
            ready = true;
            gone.start();
        };
        r.open("GET", "file://" + args[args.length - 1]);
        r.send();
    }
    Timer { id: gone; onTriggered: Qt.quit() }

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
            readonly property real below: kind === "circle" ? y1 + 34 : kind === "arrow" ? y1 + 74 : Math.max(y1, y2)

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
