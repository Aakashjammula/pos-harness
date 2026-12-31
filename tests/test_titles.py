"""titles.clean: keep a real title, drop one that only echoes the instructions."""

import pytest

from pos.titles import clean


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Read Notes.txt", "Read Notes.txt"),
        ('"Launch code revealed."', "Launch code revealed"),
        ("Title: Fox and the moon", "Fox and the moon"),
        ("**Lighthouse story**\nextra line", "Lighthouse story"),
        ("Name: Fox and the moon", "Fox and the moon"),
        ("login flow error", "Login flow error"),
        ("cart.js failure", "cart.js failure"),
        ("iPhone backup", "iPhone backup"),
        ("Three to six words on what the chat is about", None),
        ("for the conversation. The conversation is: User asks to read notes.txt", None),
        ("", None),
        ("word " * 12, None),
    ],
)
def test_clean(raw: str, expected: str | None):
    assert clean(raw) == expected


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("how is the weather today in hyderabad?", "How is the weather today in hyderabad?"),
        ("@src/app.py fix the bug where login fails", "Fix the bug where login fails"),
        ("hi", "Hi"),
        ("   \n\n  first line wins\nsecond line", "First line wins"),
        ("```python\nprint(1)\n```\nwhy does this print 1", "Why does this print 1"),
        ("**Refactor** the `db` module", "Refactor the db module"),
        ("use the write_file tool on __init__.py", "Use the write_file tool on __init__.py"),
        ("word " * 30, "Word word word word word word word word word word…"),
        ("@a.py @b.py", "New chat"),
        ("", "New chat"),
    ],
)
def test_title_from_message(message: str, expected: str):
    from pos.titles import from_message

    assert from_message(message) == expected
