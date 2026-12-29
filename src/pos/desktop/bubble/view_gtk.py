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
        self.window = Gtk.ApplicationWindow(application=app, title=TITLE, default_width=360, resizable=False)
        self.window.connect("close-request", lambda *_: self.act({"do": "quit"}) or False)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin_top=12, margin_bottom=12, margin_start=12, margin_end=12)
        top = Gtk.Box(spacing=6)
        self.line = self.label(hexpand=True, ellipsize=3, wrap=False)
        self.stop = self.button("Stop", lambda: self.act({"do": "stop"}), "destructive-action")
        top.append(self.line)
        top.append(self.stop)
        top.append(self.button("New chat", lambda: self.act({"do": "new"})))
        self.steps = self.label()
        self.reply = self.label(selectable=True)
        self.scroll = Gtk.ScrolledWindow(child=self.reply, max_content_height=200, propagate_natural_height=True, hscrollbar_policy=Gtk.PolicyType.NEVER)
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
        self.go = self.button("Send", self.send, "suggested-action")
        for part in (self.field, self.mic, self.go):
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
        return Gtk.Label(**{"xalign": 0, "wrap": True, "wrap_mode": 2, "max_width_chars": 44, **options})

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

    def key(self, _controller, key, *_):
        if key != Gdk.KEY_Escape:
            return False
        if self.view.get("busy"):
            self.act({"do": "stop"})
        else:
            self.window.minimize()
        return True

    def show(self, state):
        if state.get("closed"):
            self.window.get_application().quit()
            return
        before, self.view = self.view, state
        approval, busy, hearing = state["approval"], state["busy"], state["voice"] != "off"
        self.line.set_text("Waiting for you" if approval else state["line"] if busy else state["asked"] or "pos")
        self.stop.set_visible(busy)
        self.stop.set_sensitive(not state["stopping"])
        marks = {"run": "›", "ok": "✓", "bad": "✕"}
        done = [f"{marks.get(s['state'], '–')} {s['text']}" + (f"\n   {s['note']}" if s["note"] else "") for s in state["steps"][-5:]]
        self.steps.set_text("\n".join([*done, *([state["thought"]] if busy and state["thought"] else [])]))
        self.steps.set_visible(bool(self.steps.get_text()))
        self.reply.set_text(state["reply"])
        self.scroll.set_visible(bool(state["reply"]) and not approval)
        self.asks.set_text("\n\n".join(["Allow this?", *(f"{i['title']}\n{i['detail']}" for i in approval["items"])]) if approval else "")
        self.asks_scroll.set_visible(bool(approval))
        self.answers.set_visible(bool(approval))
        self.always.set_visible(bool(approval and approval["always"]))
        if approval and approval["id"] != (before.get("approval") or {}).get("id"):
            # So a click meant for what was there a moment ago can't approve.
            self.answers.set_sensitive(False)
            GLib.timeout_add(600, lambda: self.answers.set_sensitive(True) or False)
        note = state["error"] or state["notice"]
        self.note.set_text(note)
        self.note.set_visible(bool(note))
        self.row.set_visible(not approval)
        self.mic.set_visible(state["mic"])
        self.mic.set_label("Listening…" if hearing else "Speak")
        if hearing and state["heard"]:
            self.line.set_text(state["heard"])
        if state["open"] != self.open_asked:
            self.open_asked = state["open"]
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
