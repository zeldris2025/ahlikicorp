"""Password (HTTP Basic) sign-in for the REST API, except for administrators."""

from rest_framework.authentication import BasicAuthentication
from rest_framework.exceptions import AuthenticationFailed

from .mfa import requires_mfa


class NonAdminBasicAuthentication(BasicAuthentication):
    """Basic auth has no second step, so an admin's password alone must not
    open the API. Admins can use it from a signed-in browser session."""

    def authenticate_credentials(self, userid, password, request=None):
        user, auth = super().authenticate_credentials(userid, password, request)
        if requires_mfa(user):
            raise AuthenticationFailed('Administrators must sign in on the website with two-step verification.')
        return user, auth
