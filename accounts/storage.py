"""Where customer application documents (business licences, photo IDs) are kept.

The files stay in the media folder, but their links point at a staff-only
view instead of the public /media/ address, and core.media refuses to serve
them publicly.
"""

from django.core.files.storage import FileSystemStorage

PRIVATE_PREFIX = 'applications/'
DOCUMENT_URL = '/manage/application-documents/'


def application_document_storage():
    return FileSystemStorage(base_url=DOCUMENT_URL)
