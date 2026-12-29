"""Hold administrators at the second sign-in step until they complete it.

Checking here rather than in the login views covers every way in at once:
the site's login page, Django Admin's own login form, the staff portal, the
API, and sessions that were already open when this was introduced.
"""

from urllib.parse import urlencode

from django.http import JsonResponse
from django.shortcuts import redirect
from django.urls import reverse

from core.media import public_media

from .mfa import requires_mfa

# All an admin can reach with only a password.
ALLOWED_VIEWS = {
    'accounts:mfa_verify',
    'accounts:mfa_setup',
    'accounts:logout',
    'admin:logout',
}


class AdminMFAMiddleware:
    """Must come after django_otp.middleware.OTPMiddleware."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        # Public files do not need the user looked up at all.
        if view_func is public_media or request.resolver_match.view_name in ALLOWED_VIEWS:
            return None
        user = request.user
        if not user.is_authenticated or user.is_verified() or not requires_mfa(user):
            return None

        if request.path.startswith('/api/') or 'application/json' in request.headers.get('Accept', ''):
            return JsonResponse({'detail': 'Two-step verification is required.'}, status=403)

        # The verify page passes on to set-up when there is no authenticator yet.
        url = reverse('accounts:mfa_verify')
        if request.method == 'GET':
            url += '?' + urlencode({'next': request.get_full_path()})
        return redirect(url)
