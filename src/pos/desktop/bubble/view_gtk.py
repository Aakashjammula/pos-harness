"""The bubble drawn with GTK 4, for desktops without Qt's `qml` program.

Run by the system's own Python (it has PyGObject; pos's doesn't), so it
imports nothing from pos. A plain window: GTK 4 can't ask to stay on top.
"""

import json
import sys
import threading
import time
import urllib.request

import gi

gi.require_version("Gdk", "4.0")
gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, Gio, GLib, Gtk  # noqa: E402

TITLE = "POS"
APP_ID = "pos-bubble"  # the window's class on X11 and its app id on Wayland


class Bubble:
    def __init__(self, app, link):
        self.link = link
        self.view = {}
        self.open_asked = None
        self.window = Gtk.ApplicationWindow(application=app, title=TITLE, default_width=420, resizable=False)
        self.window.connect("close-request", lambda *_: self.act({"do": "quit"}) or False)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin_top=12, margin_bottom=12, margin_start=12, margin_end=12)
        top = Gtk.Box(spacing=6)
        self.line = self.label(hexpand=True, ellipsize=3, wrap=False)
        self.stop = self.button("Stop", lambda: self.act({"do": "stop"}), "destructive-action")
        top.append(self.line)
        top.append(self.stop)
        top.append(self.button("New chat", lambda: self.act({"do": "new"})))
        top.append(self.button("↗", lambda: self.act({"do": "open_pos"})))
        self.steps = self.label()
        self.reply = self.label(selectable=True)
        self.scroll = Gtk.ScrolledWindow(child=self.reply, max_content_height=340, propagate_natural_height=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.asks = self.label()
        self.asks_scroll = Gtk.ScrolledWindow(child=self.asks, max_content_height=240, propagate_natural_height=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.answers = Gtk.Box(spacing=8, halign=Gtk.Align.END)
        self.answers.append(self.button("Reject", lambda: self.answer("reject")))
        self.always = self.button("Allow in this chat", lambda: self.answer("always"))
        self.answers.append(self.always)
        self.answers.append(self.button("Approve", lambda: self.answer("approve"), "suggested-action"))
        self.note = self.label()
        self.row = Gtk.Box(spacing=6)
        self.field = Gtk.Entry(hexpand=True, placeholder_text="Ask pos to do something", max_length=8000)
        self.field.connect("activate", lambda *_: self.send())
        self.mic = self.button("Speak", self.listen)
        self.live = self.button("Live", self.toggle_live)
        self.go = self.button("Send", self.send, "suggested-action")
        for part in (self.field, self.mic, self.live, self.go):
            self.row.append(part)
        for part in (top, self.steps, self.scroll, self.asks_scroll, self.answers, self.note, self.row):
            box.append(part)
        self.window.set_child(box)
        keys = Gtk.EventControllerKey()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self.key)
        self.window.add_controller(keys)
        threading.Thread(target=self.poll, daemon=True).start()

    def label(self, **options):
        return Gtk.Label(**{"xalign": 0, "wrap": True, "wrap_mode": 2, "max_width_chars": 52, **options})

    def button(self, words, run, style=None):
        b = Gtk.Button(label=words)
        if style:
            b.add_css_class(style)
        b.connect("clicked", lambda *_: run())
        return b

    # -- the helper ----------------------------------------------------------

    def ask(self, path, body=None):
        data = None if body is None else json.dumps(body).encode()
        headers = {"X-Bubble-Key": self.link["key"], "Content-Type": "application/json"}
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(urllib.request.Request(self.link["url"] + path, data=data, headers=headers), timeout=40) as r:
            return json.load(r)

    def act(self, body):
        def work():
            try:
                self.ask("/", body)
            except (OSError, ValueError):
                pass

        threading.Thread(target=work, daemon=True).start()

    def poll(self):
        after = 0
        while True:
            try:
                state = self.ask(f"/?after={after}")
            except (OSError, ValueError):
                state = {"closed": True}
            GLib.idle_add(self.show, state)
            if state.get("closed"):
                return
            after = state["v"]
            time.sleep(0.05)

    # -- what it does --------------------------------------------------------

    def send(self):
        text = self.field.get_text().strip()
        if text and not self.view.get("approval"):
            self.act({"do": "send", "text": text})
            self.field.set_text("")

    def answer(self, decision):
        if self.view.get("approval"):
            self.act({"do": "answer", "id": self.view["approval"]["id"], "decision": decision})

    def listen(self):
        self.act({"do": "listen" if self.view.get("voice") == "off" else "unlisten"})

    def toggle_live(self):
        self.act({"do": "live", "on": not bool(self.view.get("live_voice"))})

    def key(self, _controller, key, *_):
        if key != Gdk.KEY_Escape:
            return False
        if self.view.get("busy"):
            self.act({"do": "stop"})
        else:
            self.window.minimize()
        return True

    def _format_history(self, state):
        blocks = []
        for turn in state.get("turns") or []:
            text = (turn.get("text") or "").strip()
            steps = turn.get("steps") or []
            if turn.get("role") == "user":
                if text:
                    blocks.append(f"You: {text}")
            else:
                parts = []
                if steps:
                    parts.append(f"[{len(steps)} step{'s' if len(steps) != 1 else ''}]")
                if text:
                    parts.append(text)
                if parts:
                    blocks.append("\n".join(parts))
        if state.get("busy") and state.get("reply"):
            blocks.append(state["reply"])
        elif not blocks and state.get("reply"):
            blocks.append(state["reply"])
        if state.get("queued"):
            blocks.append(f"Queued: {state['queued']}")
        return "\n\n".join(blocks)

    def show(self, state):
        if state.get("closed"):
            self.window.get_application().quit()
            return
        before, self.view = self.view, state
        approval = state.get("approval")
        busy = bool(state.get("busy"))
        hearing = state.get("voice", "off") != "off"
        live = bool(state.get("live_voice"))
        header = state.get("session_title") or state.get("asked") or "pos"
        self.line.set_text("Waiting for you" if approval else state.get("line", "") if busy else header)
        self.stop.set_visible(busy)
        self.stop.set_sensitive(not state.get("stopping"))
        marks = {"run": "›", "ok": "✓", "bad": "✕"}
        steps = state.get("steps") or []
        done = [f"{marks.get(s.get('state'), '–')} {s.get('text', '')}" + (f"\n   {s['note']}" if s.get("note") else "") for s in steps[-5:]]
        thought = state.get("thought") or ""
        self.steps.set_text("\n".join([*done, *([thought] if busy and thought else [])]))
        self.steps.set_visible(bool(self.steps.get_text()))
        history = self._format_history(state)
        self.reply.set_text(history)
        self.scroll.set_visible(bool(history) and not approval)
        self.asks.set_text("\n\n".join(["Allow this?", *(f"{i['title']}\n{i['detail']}" for i in approval["items"])]) if approval else "")
        self.asks_scroll.set_visible(bool(approval))
        self.answers.set_visible(bool(approval))
        self.always.set_visible(bool(approval and approval["always"]))
        if approval and approval["id"] != (before.get("approval") or {}).get("id"):
            # So a click meant for what was there a moment ago can't approve.
            self.answers.set_sensitive(False)
            GLib.timeout_add(600, lambda: self.answers.set_sensitive(True) or False)
        note = state.get("error") or state.get("notice") or ""
        self.note.set_text(note)
        self.note.set_visible(bool(note))
        self.row.set_visible(not approval)
        has_mic = bool(state.get("mic"))
        self.mic.set_visible(has_mic)
        self.mic.set_label("Listening…" if hearing and not live else "Speak")
        self.live.set_visible(has_mic)
        if live:
            self.live.add_css_class("suggested-action")
        else:
            self.live.remove_css_class("suggested-action")
        if hearing and state.get("heard"):
            self.line.set_text(state["heard"])
        if state.get("open") != self.open_asked:
            self.open_asked = state.get("open")
            self.window.present()


def main():
    with open(sys.argv[-1], encoding="utf-8") as f:
        link = json.load(f)
    GLib.set_prgname(APP_ID)
    app = Gtk.Application(flags=Gio.ApplicationFlags.NON_UNIQUE)
    app.connect("activate", lambda a: setattr(a, "bubble", Bubble(a, link)))
    app.run([])


if __name__ == "__main__":
    main()
