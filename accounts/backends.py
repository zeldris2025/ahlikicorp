"""Sign-in with a limit on wrong passwords, for every login form.

Both the site's login page and Django Admin go through this backend, so
neither can be used to guess passwords endlessly. After too many wrong
attempts from one address, or against one username, sign-in is refused for
a while, even with the right password, so guessing gains nothing.
"""

from django.contrib.auth.backends import ModelBackend
from django.core.cache import cache
from django.core.exceptions import PermissionDenied

from core.client_ip import client_ip

WINDOW_SECONDS = 15 * 60
MAX_PER_IP = 20
MAX_PER_USERNAME = 10


def _keys(request, username):
    keys = [(f'login-fail:user:{(username or "").strip().lower()}', MAX_PER_USERNAME)]
    if request is not None:
        keys.append((f'login-fail:ip:{client_ip(request)}', MAX_PER_IP))
    return keys


def is_locked(request, username):
    return any(cache.get(key, 0) >= limit for key, limit in _keys(request, username))


def _record_failure(request, username):
    for key, _ in _keys(request, username):
        if cache.add(key, 1, WINDOW_SECONDS):
            continue
        try:
            cache.incr(key)
        except ValueError:  # expired in between
            cache.set(key, 1, WINDOW_SECONDS)


class ThrottledModelBackend(ModelBackend):
    def authenticate(self, request, username=None, password=None, **kwargs):
        if username is None:
            username = kwargs.get('username')
        if is_locked(request, username):
            # Stops any other backend from being tried as well.
            raise PermissionDenied('Too many failed sign-in attempts.')
        user = super().authenticate(request, username=username, password=password, **kwargs)
        if user is None:
            _record_failure(request, username)
        return user
