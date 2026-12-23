"""Email and SMS. Every message goes to the outbox first, so none is lost.

Without an email or SMS service configured, messages stay in the outbox with the
status "not_configured", where the system administrator can read them.
"""

import json
import logging
import smtplib
import urllib.request
from email.message import EmailMessage

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import clock
from app.config import settings
from app.models import Channel, OutboxMessage, OutboxStatus

logger = logging.getLogger("uvicorn.error")


def queue(
    db: Session,
    channel: Channel,
    recipient: str,
    subject: str,
    body: str,
    organisation_id: int | None = None,
) -> OutboxMessage:
    """Add a message to the outbox. It is sent after the request is saved."""
    configured = settings.smtp_host if channel is Channel.EMAIL else settings.sms_api_url
    message = OutboxMessage(
        organisation_id=organisation_id,
        channel=channel,
        recipient=recipient,
        subject=subject[:200],
        body=body,
        status=OutboxStatus.PENDING if configured else OutboxStatus.NOT_CONFIGURED,
    )
    db.add(message)
    return message


def _send_email(message: OutboxMessage) -> None:
    email = EmailMessage()
    email["From"] = settings.smtp_from
    email["To"] = message.recipient
    email["Subject"] = message.subject
    email.set_content(message.body)
    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=15) as server:
        if settings.smtp_tls:
            server.starttls()
        if settings.smtp_user:
            server.login(settings.smtp_user, settings.smtp_password or "")
        server.send_message(email)


def _send_sms(message: OutboxMessage) -> None:
    request = urllib.request.Request(
        settings.sms_api_url,
        data=json.dumps(
            {
                "to": message.recipient,
                "message": message.body,
                "sender": settings.sms_sender,
            }
        ).encode(),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {settings.sms_api_key or ''}",
        },
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=15) as response:
        if response.status >= 300:
            raise RuntimeError(f"SMS gateway answered {response.status}")


def deliver_pending(db: Session, limit: int = 100) -> int:
    """Send waiting messages. Run by the scheduler every minute."""
    pending = db.scalars(
        select(OutboxMessage)
        .where(OutboxMessage.status == OutboxStatus.PENDING)
        .order_by(OutboxMessage.id)
        .limit(limit)
        .with_for_update(skip_locked=True)
    ).all()
    for message in pending:
        try:
            if message.channel is Channel.EMAIL:
                _send_email(message)
            else:
                _send_sms(message)
        except Exception as error:  # noqa: BLE001 - any failure is recorded
            logger.warning("Could not send message %s: %s", message.id, error)
            message.status = OutboxStatus.FAILED
            message.error = str(error)[:500]
        else:
            message.status = OutboxStatus.SENT
            message.sent_at = clock.now()
    db.commit()
    return len(pending)
