"""Transactional email for the quote workflow.

Each message is sent as multipart: a plain-text part built from the HTML, plus
the HTML alternative. That keeps them readable in clients that refuse HTML and
improves deliverability over an HTML-only body.
"""

import logging

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string
from django.utils.html import strip_tags

from core.notifications import customer_prices_visible, quote_recipients

logger = logging.getLogger('quotes')


def _send(subject, template, context, to, attachments=None):
    """Render and send one message, never letting email break the request.

    A failure here must not lose a submitted quote, so problems are logged
    rather than raised — including template errors, which `fail_silently` on
    the send call does not cover because rendering happens first.
    """
    recipients = [addr for addr in (to if isinstance(to, (list, tuple)) else [to]) if addr]
    if not recipients:
        return False

    try:
        html_body = render_to_string(template, context)
        message = EmailMultiAlternatives(
            subject=subject,
            body=strip_tags(html_body),
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=recipients,
        )
        message.attach_alternative(html_body, 'text/html')

        for filename, content, mimetype in (attachments or []):
            message.attach(filename, content, mimetype)

        message.send(fail_silently=False)
        return True
    except Exception:
        logger.exception('Failed to send %s to %s', template, recipients)
        return False


def send_quote_confirmation_email(quote):
    """Acknowledge a submitted request; prices only if customers may see them."""
    return _send(
        subject=f'Quote request received — {quote.reference}',
        template='quotes/email_confirmation.html',
        context={'quote': quote, 'show_prices': customer_prices_visible()},
        to=quote.email,
    )


def notify_finance_team(quote):
    """Alert the internal team to a new request, priced from LS Central.

    Prices always show here; GST is added only while customers see prices,
    so both emails agree.
    """
    return _send(
        subject=f'New quote request — {quote.reference}',
        template='quotes/email_finance_notification.html',
        context={'quote': quote, 'show_prices': customer_prices_visible()},
        to=quote_recipients(),
    )
