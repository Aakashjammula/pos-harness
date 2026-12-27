import QtQuick

// A small line icon, drawn here so the bubble needs no icon theme or SVG plugin.
Canvas {
    id: root
    property string name
    property color color
    width: 16
    height: 16
    onNameChanged: requestPaint()
    onColorChanged: requestPaint()
    onPaint: {
        const c = getContext("2d");
        c.reset();
        c.strokeStyle = root.color;
        c.fillStyle = root.color;
        c.lineWidth = 1.6;
        c.lineCap = "round";
        c.lineJoin = "round";
        c.beginPath();
        if (name === "send") {
            c.moveTo(8, 13); c.lineTo(8, 3); c.moveTo(4, 7); c.lineTo(8, 3); c.lineTo(12, 7);
        } else if (name === "stop") {
            c.fillRect(4, 4, 8, 8);
        } else if (name === "new") {
            c.moveTo(8, 3); c.lineTo(8, 13); c.moveTo(3, 8); c.lineTo(13, 8);
        } else if (name === "small") {
            c.moveTo(4, 6); c.lineTo(8, 10); c.lineTo(12, 6);
        } else if (name === "close") {
            c.moveTo(4, 4); c.lineTo(12, 12); c.moveTo(12, 4); c.lineTo(4, 12);
        } else if (name === "mic") {
            c.moveTo(6, 4); c.arc(8, 4, 2, Math.PI, 0); c.lineTo(10, 8); c.arc(8, 8, 2, 0, Math.PI); c.closePath();
            c.moveTo(3.5, 8); c.arc(8, 8, 4.5, Math.PI, 0, true);
            c.moveTo(8, 12.5); c.lineTo(8, 14.5);
        }
        c.stroke();
    }
}
