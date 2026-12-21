"""Startup warnings for settings that leave the live site unprotected.

They show in Azure's log stream when the site starts, and in
`python manage.py check`.
"""

from django.conf import settings
from django.core.checks import Warning, register

# Google's published test keys: every check passes, so bots get through.
RECAPTCHA_TEST_SECRET = '6LeIxAcTAAAAAGG-vFI1TnRWxMZNFuojJ4WifJWe'


@register()
def recaptcha_keys(app_configs, **kwargs):
    if settings.ON_AZURE and settings.RECAPTCHA_ENABLED and settings.RECAPTCHA_SECRET_KEY == RECAPTCHA_TEST_SECRET:
        return [Warning(
            'reCAPTCHA is using Google\'s test keys, which let every bot through.',
            hint='Set RECAPTCHA_SITE_KEY and RECAPTCHA_SECRET_KEY in the Azure App Service '
                 'environment variables (from https://www.google.com/recaptcha/admin).',
            id='core.W001',
        )]
    return []
