"""Email, for scheduled tasks that send their result (schedules.py).

Optional. Set up by hand in .env, like everything else (see .env.example):

    POS_SMTP_HOST      the mail server; nothing is sent without it
    POS_SMTP_PORT      default 587
    POS_SMTP_SECURITY  starttls (default), ssl (usual for port 465) or none
    POS_SMTP_USER      sign-in name, if the server wants one
    POS_SMTP_PASSWORD
    POS_SMTP_FROM      the sender; defaults to POS_SMTP_USER
    POS_SMTP_TO        where results go; defaults to POS_SMTP_FROM

Read when sending, not at import, so a change to the environment needs no
code reload (and tests can point it at a local fake server).
"""

from __future__ import annotations

import os
import smtplib
import ssl
from dataclasses import dataclass
from email.message import EmailMessage

TIMEOUT = 30


class MailError(RuntimeError):
    """Sending failed; the message says why, without the password."""


@dataclass(frozen=True)
class Settings:
    host: str
    port: int
    security: str
    user: str
    password: str
    sender: str
    to: str


def settings() -> Settings | None:
    """The SMTP settings, or None when email isn't set up."""
    env = os.environ
    host = env.get("POS_SMTP_HOST", "").strip()
    user = env.get("POS_SMTP_USER", "").strip()
    sender = env.get("POS_SMTP_FROM", "").strip() or user
    to = env.get("POS_SMTP_TO", "").strip() or sender
    if not host or not sender or not to:
        return None
    port_text = env.get("POS_SMTP_PORT", "").strip()
    try:
        port = int(port_text) if port_text else 587
    except ValueError:
        return None
    security = env.get("POS_SMTP_SECURITY", "").strip().lower() or ("ssl" if port == 465 else "starttls")
    if security not in ("starttls", "ssl", "none"):
        security = "starttls"
    return Settings(host, port, security, user, env.get("POS_SMTP_PASSWORD", ""), sender, to)


def configured() -> bool:
    return settings() is not None


def send(subject: str, body: str) -> str:
    """Sends a plain-text email to POS_SMTP_TO. Returns the address.

    Raises:
        MailError: not set up, or the server refused.
    """
    s = settings()
    if s is None:
        raise MailError("Email isn't set up: set POS_SMTP_HOST and POS_SMTP_FROM (or POS_SMTP_USER) in .env.")
    msg = EmailMessage()
    msg["Subject"] = " ".join(subject.split())[:200]
    msg["From"] = s.sender
    msg["To"] = s.to
    msg.set_content(body)
    try:
        if s.security == "ssl":
            server: smtplib.SMTP = smtplib.SMTP_SSL(s.host, s.port, timeout=TIMEOUT, context=ssl.create_default_context())
        else:
            server = smtplib.SMTP(s.host, s.port, timeout=TIMEOUT)
        with server:
            if s.security == "starttls":
                server.starttls(context=ssl.create_default_context())
            if s.user and s.password:
                server.login(s.user, s.password)
            server.send_message(msg)
    except (OSError, smtplib.SMTPException) as e:
        # Never the password: only the server's own words.
        raise MailError(f"Couldn't send email via {s.host}:{s.port}: {e}") from e
    return s.to
