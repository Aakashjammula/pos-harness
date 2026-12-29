import QtQuick

// What the bubble shows. The two window files around it (BubbleLayer,
// BubbleWindow) differ only in how they float, move and take the keyboard.
Item {
    id: root

    property var view: ({ v: 0 })
    property bool open: false
    property bool typing: false       // the text field has the keyboard
    property bool linked: false
    property int fails: 0
    property int seenOpen: 0
    property int seenApproval: 0
    property bool settled: false      // an approval has been on screen for a moment
    property int roomHeight: 800
    property var steps: []            // apart from view, so a list that stays the same isn't redrawn
    property int waited: 0            // seconds since the line last changed
    property string waitedFor: ""
    readonly property string busyLine: (view.line || "") + (waited > 2 ? "  " + waited + " s" : "")
    readonly property var approval: view.approval || null
    readonly property bool hearing: !!view.voice && view.voice !== "off"

    signal moved(real dx, real dy)    // while dragging
    signal dropped                    // the drag ended
    signal placed(int right, int bottom)

    width: open ? 360 : Math.min(300, pill.implicitWidth + 24)
    height: open ? Math.min(roomHeight, sheet.implicitHeight + 24) : 40

    readonly property bool dark: Qt.styleHints.colorScheme === Qt.Dark
    // The web page's colours (frontend/src/app/globals.css).
    readonly property var look: dark
        ? { bg: "#212121", sunken: "#2f2f2f", border: "#383838", text: "#ececec", muted: "#9b9b9b", accent: "#19c37d", danger: "#f0665f" }
        : { bg: "#ffffff", sunken: "#f4f4f5", border: "#e5e5e5", text: "#0d0d0d", muted: "#6e6e80", accent: "#10a37f", danger: "#d93025" }

    // -- talking to the helper ------------------------------------------------

    property string url
    property string key

    function request(method, path, body, done) {
        const r = new XMLHttpRequest();
        r.onreadystatechange = () => { if (r.readyState === XMLHttpRequest.DONE) done(r.status, r.responseText); };
        r.open(method, url + path);
        r.setRequestHeader("X-Bubble-Key", key);
        r.setRequestHeader("Content-Type", "application/json");
        r.send(body ? JSON.stringify(body) : undefined);
    }
    function act(body) { request("POST", "/", body, () => {}); }

    function poll() {
        request("GET", "/?after=" + view.v, null, (status, text) => {
            if (status !== 200) {  // the helper has gone
                if (++fails > 3) Qt.quit(); else again.start();
                return;
            }
            fails = 0;
            const next = JSON.parse(text);
            if (next.closed) { Qt.quit(); return; }
            show(next);
            again.start();
        });
    }
    function show(next) {
        const first = !linked;
        view = next;
        if (JSON.stringify(next.steps) !== JSON.stringify(steps)) steps = next.steps;
        if (next.line !== waitedFor) { waitedFor = next.line; waited = 0; }
        if (first) { linked = true; seenOpen = next.open; placed(next.right, next.bottom); }
        if (next.open !== seenOpen) { seenOpen = next.open; open = true; }
        if (next.approval && next.approval.id !== seenApproval) {
            seenApproval = next.approval.id;
            settled = false;
            settle.restart();
            open = true;  // shown without taking the keyboard
        }
    }
    Timer { id: again; interval: root.fails ? 300 : 40; onTriggered: root.poll() }
    Timer { interval: 1000; repeat: true; running: !!root.view.busy; onTriggered: root.waited++ }
    // So a click meant for what was there a moment ago can't approve anything.
    Timer { id: settle; interval: 600; onTriggered: root.settled = true }

    Component.onCompleted: {
        const file = Qt.application.arguments[Qt.application.arguments.length - 1];
        const r = new XMLHttpRequest();
        r.onreadystatechange = () => {
            if (r.readyState !== XMLHttpRequest.DONE) return;
            const link = JSON.parse(r.responseText);
            url = link.url;
            key = link.key;
            poll();
        };
        r.open("GET", "file://" + file);
        r.send();
    }

    // -- what the keys and buttons do -----------------------------------------

    function send() {
        if (!field.text.trim() || approval) return;
        act({ do: "send", text: field.text });
        field.text = "";
        leaveField();  // the app being used gets the keyboard back
    }
    function stop() { act({ do: "stop" }); }
    function leaveField() { typing = false; field.focus = false; }
    function shrink() { leaveField(); open = false; }
    function goBack() {
        if (view.busy) stop();
        else if (hearing) act({ do: "unlisten" });
        else shrink();
    }
    Keys.onEscapePressed: goBack()

    Rectangle {
        anchors.fill: parent
        radius: root.open ? 16 : 20
        color: root.look.bg
        border.color: root.approval ? root.look.accent : root.look.border
        border.width: 1
    }

    // Anywhere that isn't a button moves the bubble; a click on the pill opens it.
    MouseArea {
        property point from
        property bool dragging: false
        anchors.fill: parent
        cursorShape: dragging ? Qt.ClosedHandCursor : Qt.ArrowCursor
        onPressed: (m) => { from = Qt.point(m.x, m.y); dragging = false; }
        onPositionChanged: (m) => {
            const dx = m.x - from.x, dy = m.y - from.y;
            if (!dragging && Math.abs(dx) + Math.abs(dy) < 6) return;
            dragging = true;
            root.moved(dx, dy);
        }
        onReleased: {
            if (dragging) root.dropped();
            else if (!root.open) root.open = true;
            dragging = false;
        }
    }

    component Dot: Rectangle {
        width: 8; height: 8; radius: 4
        color: root.approval || root.view.busy || root.hearing ? root.look.accent : root.look.muted
        SequentialAnimation on opacity {
            running: !!root.view.busy || root.hearing
            loops: Animation.Infinite
            onStopped: parent.opacity = 1
            NumberAnimation { to: 0.3; duration: 700 }
            NumberAnimation { to: 1; duration: 700 }
        }
    }
    component Words: Text {
        color: root.look.text
        font.pixelSize: 14
        textFormat: Text.PlainText  // a reply can't load a picture from the web
        wrapMode: Text.Wrap
    }

    // -- small ----------------------------------------------------------------

    Row {
        id: pill
        visible: !root.open
        x: 12
        height: parent.height
        spacing: 8
        Dot { anchors.verticalCenter: parent.verticalCenter }
        Words {
            anchors.verticalCenter: parent.verticalCenter
            width: Math.min(implicitWidth, root.view.busy ? 220 : 260)
            elide: Text.ElideRight
            wrapMode: Text.NoWrap
            text: root.view.busy ? root.busyLine : root.hearing ? "Listening…" : "Ask pos"
        }
        Press {
            anchors.verticalCenter: parent.verticalCenter
            visible: !!root.view.busy
            look: root.look; icon: "stop"; hint: "Stop"; ink: "white"; fill: root.look.danger
            onPressed: root.stop()
        }
    }

    // -- opened up --------------------------------------------------------------

    Column {
        id: sheet
        visible: root.open
        x: 12; y: 12
        width: parent.width - 24
        spacing: 10

        Item {
            width: parent.width
            height: 28
            Dot { id: dot; anchors.verticalCenter: parent.verticalCenter }
            Words {
                anchors { left: dot.right; leftMargin: 8; right: tools.left; rightMargin: 8; verticalCenter: parent.verticalCenter }
                elide: Text.ElideRight
                wrapMode: Text.NoWrap
                color: root.look.muted
                text: root.approval ? "Waiting for you" : root.view.busy ? root.busyLine : root.view.asked || "pos"
                Accessible.role: Accessible.StaticText
                Accessible.name: text
            }
            Row {
                id: tools
                anchors.right: parent.right
                spacing: 2
                Press {
                    objectName: "stop"
                    visible: !!root.view.busy
                    enabled: !root.view.stopping
                    look: root.look; label: "Stop"; ink: "white"; fill: root.look.danger
                    onPressed: root.stop()
                }
                Press { objectName: "new"; look: root.look; icon: "new"; hint: "New chat"; onPressed: root.act({ do: "new" }) }
                Press { objectName: "small"; look: root.look; icon: "small"; hint: "Make small"; onPressed: root.shrink() }
                Press { objectName: "close"; look: root.look; icon: "close"; hint: "Close the bubble"; onPressed: root.act({ do: "quit" }) }
            }
        }

        // What pos did for this message, the newest at the bottom.
        Flickable {
            objectName: "steps"
            visible: root.steps.length > 0
            width: parent.width
            height: Math.min(root.approval ? 60 : 130, list.implicitHeight)
            contentHeight: list.implicitHeight
            clip: true
            boundsBehavior: Flickable.StopAtBounds
            onContentHeightChanged: contentY = Math.max(0, contentHeight - height)
            onHeightChanged: contentY = Math.max(0, contentHeight - height)
            Column {
                id: list
                width: parent.width
                spacing: 4
                Repeater {
                    model: root.steps
                    Row {
                        required property var modelData
                        spacing: 6
                        Words {
                            width: 12; font.pixelSize: 12
                            color: modelData.state === "bad" ? root.look.danger : modelData.state === "" ? root.look.muted : root.look.accent
                            text: ({ run: "›", ok: "✓", bad: "✕" })[modelData.state] || "–"
                        }
                        Words {
                            width: list.width - 18; font.pixelSize: 12
                            color: modelData.state === "run" ? root.look.text : root.look.muted
                            text: modelData.text + (modelData.note ? "\n" + modelData.note : "")
                        }
                    }
                }
            }
        }
        Words {
            objectName: "thought"
            visible: !!root.view.busy && !!text
            width: parent.width
            font { pixelSize: 12; italic: true }
            color: root.look.muted
            text: root.view.thought || ""
        }

        Flickable {
            id: scroll
            visible: !root.approval && !!root.view.reply
            width: parent.width
            height: Math.min(180, reply.implicitHeight)
            contentHeight: reply.implicitHeight
            clip: true
            boundsBehavior: Flickable.StopAtBounds
            onContentHeightChanged: if (root.view.busy) contentY = Math.max(0, contentHeight - height)
            Words { id: reply; width: parent.width; lineHeight: 1.25; text: root.view.reply || "" }
        }

        Column {
            visible: !!root.approval
            width: parent.width
            spacing: 8
            Words {
                width: parent.width
                font.weight: Font.DemiBold
                text: root.approval && root.approval.items.length > 1 ? "Allow these " + root.approval.items.length + " actions?" : "Allow this?"
            }
            Flickable {
                width: parent.width
                height: Math.min(220, asks.implicitHeight)
                contentHeight: asks.implicitHeight
                clip: true
                boundsBehavior: Flickable.StopAtBounds
                Column {
                    id: asks
                    width: parent.width
                    spacing: 6
                    Repeater {
                        model: root.approval ? root.approval.items : []
                        Rectangle {
                            required property var modelData
                            width: asks.width
                            height: what.implicitHeight + 16
                            radius: 8
                            color: root.look.sunken
                            Column {
                                id: what
                                x: 8; y: 8
                                width: parent.width - 16
                                spacing: 2
                                Words { width: parent.width; text: modelData.title }
                                Words { width: parent.width; visible: !!text; font.pixelSize: 12; color: root.look.muted; wrapMode: Text.WrapAnywhere; text: modelData.detail }
                            }
                        }
                    }
                }
            }
            Row {
                anchors.right: parent.right
                spacing: 8
                Press {
                    objectName: "reject"
                    look: root.look; label: "Reject"; ink: root.look.text; fill: root.look.sunken; enabled: root.settled
                    onPressed: root.act({ do: "answer", id: root.approval.id, decision: "reject" })
                }
                Press {
                    objectName: "always"
                    visible: !!root.approval && root.approval.always
                    look: root.look; label: "Allow in this chat"; ink: root.look.text; fill: root.look.sunken; enabled: root.settled
                    onPressed: root.act({ do: "answer", id: root.approval.id, decision: "always" })
                }
                Press {
                    objectName: "approve"
                    look: root.look; label: "Approve"; ink: "white"; fill: root.look.accent; enabled: root.settled
                    onPressed: root.act({ do: "answer", id: root.approval.id, decision: "approve" })
                }
            }
        }

        Words { width: parent.width; visible: !!text; color: root.look.danger; font.pixelSize: 13; text: root.view.error || "" }
        Words { width: parent.width; visible: !!text; color: root.look.muted; font.pixelSize: 13; text: root.view.notice || "" }

        Rectangle {
            visible: !root.approval
            width: parent.width
            height: 40
            radius: 12
            color: root.look.sunken
            border.color: root.typing ? root.look.accent : root.look.border

            TextInput {
                id: field
                objectName: "field"
                anchors { left: parent.left; leftMargin: 12; right: buttons.left; rightMargin: 6; verticalCenter: parent.verticalCenter }
                clip: true
                color: root.look.text
                selectionColor: root.look.accent
                selectByMouse: true
                font.pixelSize: 14
                maximumLength: 8000
                Accessible.name: "Ask pos"
                onAccepted: root.send()
                Keys.onEscapePressed: root.goBack()
                Words {
                    visible: !field.text
                    width: parent.width
                    elide: Text.ElideRight
                    wrapMode: Text.NoWrap
                    color: root.look.muted
                    text: root.view.voice === "starting" ? "Starting the microphone…" : root.hearing ? root.view.heard || "Listening…" : root.view.busy ? "Change what pos is doing" : "Ask pos to do something"
                }
                // Only a click here asks for the keyboard.
                TapHandler {
                    gesturePolicy: TapHandler.DragThreshold
                    onPressedChanged: if (pressed) { root.typing = true; field.forceActiveFocus(); }
                }
            }
            Row {
                id: buttons
                anchors { right: parent.right; rightMargin: 6; verticalCenter: parent.verticalCenter }
                spacing: 2
                Press {
                    objectName: "mic"
                    visible: !!root.view.mic
                    look: root.look; icon: "mic"; hint: root.hearing ? "Stop listening" : "Speak"
                    ink: root.hearing ? "white" : root.look.muted
                    fill: root.hearing ? root.look.danger : "transparent"
                    onPressed: root.act({ do: root.hearing ? "unlisten" : "listen" })
                }
                Press {
                    objectName: "send"
                    enabled: !!field.text.trim()
                    look: root.look; icon: "send"; hint: "Send"; ink: "white"; fill: root.look.accent
                    onPressed: root.send()
                }
            }
        }
    }
}
