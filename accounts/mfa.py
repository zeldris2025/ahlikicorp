"""Two-step sign-in (MFA) for administrators.

After their password, admins enter a 6-digit code from an authenticator app
(Google Authenticator, Microsoft Authenticator, 1Password...) or one of the
single-use recovery codes they were given at set-up. Nobody else is asked:
see requires_mfa. The rule is enforced on every page by
accounts.middleware.AdminMFAMiddleware, and on password-authenticated API
calls by accounts.authentication.

django-otp stores the devices, refuses a code that was already used, and
makes each wrong guess wait longer than the last.
"""

import math
import re
import time
from base64 import b32encode

from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone
from django_otp import verify_token
from django_otp.oath import TOTP
from django_otp.plugins.otp_static.models import StaticDevice, StaticToken
from django_otp.plugins.otp_totp.models import TOTPDevice

from .permissions import is_admin

RECOVERY_CODE_COUNT = 10


def requires_mfa(user):
    """Admins, plus anyone else let into Django Admin (is_staff)."""
    return user.is_authenticated and (user.is_staff or is_admin(user))


def has_authenticator(user):
    return TOTPDevice.objects.devices_for_user(user, confirmed=True).exists()


def clean_code(code):
    return re.sub(r'[\s-]', '', code or '').lower()


def check_code(user, code):
    """Return (device, seconds to wait).

    ``device`` is the one that accepted the code, or None. The wait is above
    zero when the code was not even looked at, after too many wrong ones.
    """
    code = clean_code(code)
    if not code:
        return None, 0
    # Only the matching kind is tried, so a mistyped app code does not also
    # count as a wrong recovery code.
    model = TOTPDevice if re.fullmatch(r'[0-9]{6}', code) else StaticDevice
    wait = 0
    for device in model.objects.devices_for_user(user, confirmed=True):
        allowed, details = device.verify_is_allowed()
        if not allowed:
            remaining = (details['locked_until'] - timezone.now()).total_seconds()
            wait = max(wait, math.ceil(remaining), 1)
            continue
        verified = verify_token(user, device.persistent_id, code)
        if verified:
            return verified, 0
    return None, wait


def readable_key(key):
    """The secret as authenticator apps expect it typed: base32, in fours."""
    text = b32encode(bytes.fromhex(key)).decode().rstrip('=')
    return ' '.join(text[i:i + 4] for i in range(0, len(text), 4))


def enrol(user, key, code, replace=False):
    """Save the authenticator if ``code`` proves the app has the key.

    Returns (device, recovery codes), or (None, []) for a wrong code. Any
    earlier authenticator and recovery codes stop working. Without
    ``replace``, an account that already has an authenticator is left alone.
    """
    code = clean_code(code)
    if not re.fullmatch(r'[0-9]{6}', code):
        return None, []
    totp = TOTP(bytes.fromhex(key))
    totp.time = time.time()
    if not totp.verify(int(code), tolerance=1):
        return None, []

    with transaction.atomic():
        # One at a time per account, so two set-ups cannot both succeed.
        get_user_model().objects.select_for_update().get(pk=user.pk)
        if not replace and has_authenticator(user):
            return None, []
        remove_devices(user)
        device = TOTPDevice.objects.create(
            user=user, name='Authenticator app', key=key, confirmed=True,
            # This code is spent: it cannot be used again to sign in.
            last_t=totp.t(), drift=totp.drift,
        )
        recovery = StaticDevice.objects.create(user=user, name='Recovery codes', confirmed=True)
        codes = [StaticToken.random_token() for _ in range(RECOVERY_CODE_COUNT)]
        StaticToken.objects.bulk_create(StaticToken(device=recovery, token=c) for c in codes)
    return device, [f'{c[:4]}-{c[4:]}' for c in codes]


def remove_devices(user):
    """Forget the user's authenticator and recovery codes."""
    TOTPDevice.objects.filter(user=user).delete()
    StaticDevice.objects.filter(user=user).delete()
