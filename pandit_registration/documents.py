from django.core.exceptions import PermissionDenied
from django.http import FileResponse, Http404

from .models import DocumentAccessLog


def can_review_documents(user):
    return user.is_active and user.is_staff and user.has_perm("pandits.download_panditdocument")


def document_response(document, user):
    if not user.is_authenticated or not user.is_active:
        raise PermissionDenied
    if document.profile.user_id != user.pk and not can_review_documents(user):
        raise PermissionDenied
    try:
        stream = document.file.open("rb")
    except FileNotFoundError as exc:
        raise Http404("This document is currently unavailable.") from exc
    try:
        DocumentAccessLog.objects.create(actor=user, document_id=document.pk)
    except Exception:
        stream.close()
        raise
    response = FileResponse(stream, as_attachment=True, filename=document.original_name, content_type=document.content_type)
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    return response
