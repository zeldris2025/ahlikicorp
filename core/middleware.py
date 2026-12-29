"""Keep the site on one address, and sign inactive users out.

www.<SITE_DOMAIN> always redirects to the bare domain. The Azure default
address (*.azurewebsites.net) redirects too, but only when
REDIRECT_TO_SITE_DOMAIN is on, so it stays usable until DNS is confirmed.
"""

import time

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import SESSION_KEY, logout
from django.http import HttpResponsePermanentRedirect
from django.urls import Resolver404, resolve


class CanonicalDomainMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response
        domain = getattr(settings, 'SITE_DOMAIN', '')
        self.target = domain
        self.redirect_hosts = set()
        if domain:
            self.redirect_hosts.add(f'www.{domain}')
            azure_host = getattr(settings, 'AZURE_HOSTNAME', '').lower()
            if azure_host and getattr(settings, 'REDIRECT_TO_SITE_DOMAIN', False):
                self.redirect_hosts.add(azure_host)

    def __call__(self, request):
        if self.redirect_hosts:
            host = request.get_host().lower().rsplit(':', 1)[0]
            if host in self.redirect_hosts:
                return HttpResponsePermanentRedirect(f'https://{self.target}{request.get_full_path()}')
        return self.get_response(request)


IDLE_MESSAGE = 'You were signed out because you were inactive. Please sign in again.'

# Requests pages repeat by themselves. They must not count as the user being
# active, or a page left open on the chat inbox would never sign out.
BACKGROUND_VIEWS = {'chat:poll', 'chat:api_list', 'chat:api_detail'}

# Shows the QR code and then, at the same address, the recovery codes.
MFA_SETUP_VIEW = 'accounts:mfa_setup'


def idle_seconds_for(view_name):
    if view_name == MFA_SETUP_VIEW:
        return settings.MFA_SETUP_IDLE_SECONDS
    return settings.SESSION_IDLE_SECONDS


class IdleSignOutMiddleware:
    """Sign users out after SESSION_IDLE_SECONDS without activity.

    templates/components/idle_sign_out.html does the same in the browser, and
    reports typing and scrolling to accounts:keepalive so that someone busy on
    one page stays signed in. This is the check that cannot be bypassed.

    The sign-in cookie is also made to end with the browser. Only for signed-in
    users: a visitor's quote basket still survives closing the browser.
    """

    ACTIVITY_KEY = 'last_activity'
    # Set while the page last opened is the two-step set-up, which allows longer.
    MFA_SETUP_KEY = 'idle_on_mfa_setup'
    # Do not save the session again for every request in a burst.
    SAVE_EVERY = 10

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        # Reading the session makes a response uncacheable, so leave files alone.
        if not request.path.startswith(settings.MEDIA_URL) and SESSION_KEY in request.session:
            self.check(request)
        return self.get_response(request)

    def check(self, request):
        now = int(time.time())
        last = request.session.get(self.ACTIVITY_KEY)
        view_name = self.view_name(request)
        # The limit of the page they have been on, not the one they ask for now.
        limit = idle_seconds_for(MFA_SETUP_VIEW if request.session.get(self.MFA_SETUP_KEY) else '')
        if last is None:
            # Just signed in, or signed in before this was introduced.
            request.session.set_expiry(0)
            request.session[self.ACTIVITY_KEY] = now
        elif now - last >= limit:
            # The request carries on as an anonymous visitor's: public pages
            # still open and private ones ask for a sign-in.
            logout(request)
            messages.info(request, IDLE_MESSAGE)
            return
        elif now - last >= self.SAVE_EVERY and view_name not in BACKGROUND_VIEWS:
            request.session[self.ACTIVITY_KEY] = now

        if view_name == MFA_SETUP_VIEW:
            if not request.session.get(self.MFA_SETUP_KEY):
                request.session[self.MFA_SETUP_KEY] = True
        elif view_name and view_name not in BACKGROUND_VIEWS and view_name != 'accounts:keepalive':
            # They have opened another page, so the usual limit is back.
            if self.MFA_SETUP_KEY in request.session:
                del request.session[self.MFA_SETUP_KEY]

    @staticmethod
    def view_name(request):
        try:
            return resolve(request.path_info).view_name
        except Resolver404:
            return ''
