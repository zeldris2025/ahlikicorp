"""Where the website's alert emails go.

The lists are edited in the admin under "Website settings". While a list is
empty the environment settings are used instead, so a new site still sends
its alerts somewhere. The same page decides whether customers see prices.
"""

import logging

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string
from django.utils.html import strip_tags

logger = logging.getLogger(__name__)


def _recipients(field, fallback):
    from .models import NotificationSettings

    try:
        addresses = NotificationSettings.split(getattr(NotificationSettings.load(), field))
    except Exception:
        # A missing table (before migrate) must not stop the alert.
        logger.exception('Could not read notification recipients')
        addresses = []
    return addresses or NotificationSettings.split(fallback)


def customer_prices_visible():
    """Whether customers may see prices, as chosen in Website settings."""
    from .models import NotificationSettings

    try:
        return NotificationSettings.load().show_prices
    except Exception:
        # Before migrate, fall back to the default rather than break the page.
        logger.exception('Could not read the customer price setting')
        return True


def quote_recipients():
    return _recipients('quote_recipients', getattr(settings, 'QUOTE_NOTIFICATION_EMAIL', ''))


def contact_recipients():
    fallback = getattr(settings, 'CONTACT_NOTIFICATION_EMAIL', '') or getattr(settings, 'QUOTE_NOTIFICATION_EMAIL', '')
    return _recipients('contact_recipients', fallback)


def notify_contact_message(message):
    """Email a new Get in Touch message to the team. Never raises."""
    recipients = contact_recipients()
    if not recipients:
        return False
    try:
        html_body = render_to_string('core/email_contact_notification.html', {'msg': message})
        email = EmailMultiAlternatives(
            subject=f'Get in Touch: {message.subject}',
            body=strip_tags(html_body),
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=recipients,
            reply_to=[message.email],
        )
        email.attach_alternative(html_body, 'text/html')
        email.send(fail_silently=False)
        return True
    except Exception:
        logger.exception('Failed to send contact message %s to %s', message.pk, recipients)
        return False
