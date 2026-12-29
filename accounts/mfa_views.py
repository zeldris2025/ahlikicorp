"""The pages of the admins' second sign-in step. See accounts/mfa.py."""

import django_otp
import segno
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import redirect, render, resolve_url
from django.utils.safestring import mark_safe
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django_otp.plugins.otp_static.models import StaticDevice, StaticToken
from django_otp.plugins.otp_totp.models import TOTPDevice, default_key

from . import mfa
from .views import _safe_redirect_target

SETUP_KEY = 'mfa_setup_key'


def _next(request):
    return request.POST.get('next') or request.GET.get('next', '')


def _redirect_keeping_next(request, view_name):
    response = redirect(view_name)
    if request.GET.urlencode():
        response['Location'] += '?' + request.GET.urlencode()
    return response


def _complete(request, device):
    """Mark this session as having passed the second step."""
    request.session.cycle_key()
    django_otp.login(request, device)


@sensitive_post_parameters('code')
@never_cache
@login_required
def verify_view(request):
    user = request.user
    if user.is_verified() or not mfa.requires_mfa(user):
        return redirect(_safe_redirect_target(request))
    if not mfa.has_authenticator(user):
        return _redirect_keeping_next(request, 'accounts:mfa_setup')

    error = ''
    if request.method == 'POST':
        device, wait = mfa.check_code(user, request.POST.get('code'))
        if device is not None:
            _complete(request, device)
            if isinstance(device, StaticDevice):
                left = StaticToken.objects.filter(device=device).count()
                messages.warning(
                    request,
                    f'You used a recovery code; {left} left. If you have a new phone, '
                    'open "Two-step verification" in your account menu to set it up.',
                )
            return redirect(_safe_redirect_target(request))
        if wait:
            error = f'Too many wrong codes. Wait {wait} second{"" if wait == 1 else "s"} and try again.'
        else:
            error = 'That code is not right. Enter the newest code shown in your app.'

    return render(request, 'accounts/mfa_verify.html', {'next': _next(request), 'error': error})


@sensitive_variables('key', 'codes', 'device')
@sensitive_post_parameters('code')
@never_cache
@login_required
def setup_view(request):
    """First set-up, and moving to a new phone once signed in fully."""
    user = request.user
    if not mfa.requires_mfa(user):
        return redirect('core:home')
    replacing = mfa.has_authenticator(user)
    if replacing and not user.is_verified():
        # A password alone must never be enough to swap the authenticator.
        return _redirect_keeping_next(request, 'accounts:mfa_verify')

    # Kept in this session, not on the account, so a key shown to someone
    # else who knew the password can never become the real one later.
    key = request.session.get(SETUP_KEY)
    error = ''
    if request.method == 'POST' and key:
        device, codes = mfa.enrol(user, key, request.POST.get('code'), replace=replacing)
        if device is not None:
            del request.session[SETUP_KEY]
            _complete(request, device)
            return render(request, 'accounts/mfa_recovery_codes.html', {
                'codes': codes,
                'continue_url': resolve_url(_safe_redirect_target(request)),
            })
        error = ('That code is not right. Enter the newest code shown in your app, and check '
                 'that your phone sets its time automatically.')
    if not key:
        key = request.session[SETUP_KEY] = default_key()

    device = TOTPDevice(user=user, key=key)  # only to build the QR code; not saved
    return render(request, 'accounts/mfa_setup.html', {
        'next': _next(request),
        'error': error,
        'replacing': replacing,
        'qr_code': mark_safe(segno.make(device.config_url).svg_inline(scale=5, light='#fff')),
        'manual_key': mfa.readable_key(key),
    })
