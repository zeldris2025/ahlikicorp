"""Serving uploaded files, minus the private ones.

Product photos and logos are public. Customer application documents are not:
they are served only through accounts.manage_views.application_document,
to administrators.
"""

import posixpath

from django.conf import settings
from django.http import Http404
from django.views.static import serve

from accounts.storage import PRIVATE_PREFIX


def is_private(path):
    return posixpath.normpath('/' + path.replace('\\', '/')).lstrip('/').lower().startswith(PRIVATE_PREFIX)


def public_media(request, path):
    if is_private(path):
        raise Http404
    return serve(request, path, document_root=settings.MEDIA_ROOT)
