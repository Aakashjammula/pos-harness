"""Desktop control: reading and using the apps on the user's Linux desktop.

    atspi.py     talks to the desktop's accessibility bus (every Linux desktop)
    engine.py    snapshots, numbered controls, and acting on them
    guard.py     which actions ask, and which apps are never touched

The tools themselves are the `desktop` connector (pos/servers/desktop.py).
"""
