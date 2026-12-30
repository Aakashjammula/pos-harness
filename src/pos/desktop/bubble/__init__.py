"""The bubble: a small window that floats over other apps and talks to pos.

    process.py   pos's side: starts it, stops it, says why it can't run
    __main__.py  the helper process pos starts
    talk.py      the conversation: /chat/stream events in, what to show out
    labels.py    tool calls as plain words
    mic.py       listening, through pos's own /voice/session
    views.py     picks a window program and serves it the state
    *.qml        the window (Qt); view_gtk.py is the fallback (GTK 4)

pos's own Python has no window toolkit, so the window is drawn by one the
system already has. It holds no login: it gets the state from the helper over
a private local address, and only the helper talks to pos.
"""
