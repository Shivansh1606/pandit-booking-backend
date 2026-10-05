#backend/pandit_registration/admin.py
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.shortcuts import get_object_or_404
from django.urls import path, reverse
from django.utils import timezone
from django.utils.html import format_html

from .models import DocumentAccessLog, PanditDocument, PanditProfile
from .documents import can_review_documents, document_response
from .visibility import listing_status


@admin.action(description="Mark selected profiles as verified", permissions=["review"])
def mark_verified(modeladmin, request, queryset):
    if not modeladmin.has_review_permission(request):
        raise PermissionDenied
    skipped = 0
    for profile in queryset:
        profile.verification_status = PanditProfile.VerificationStatus.VERIFIED
        profile.reviewed_at = timezone.now()
        profile.review_note = ""
        try:
            profile.save(update_fields=["verification_status", "reviewed_at", "review_note", "updated_at"])
            modeladmin.log_change(request, profile, "Profile verified after identity review.")
        except ValidationError:
            skipped += 1
    if skipped:
        modeladmin.message_user(
            request,
            f"{skipped} profile(s) skipped because verified identity proof is required.",
            level=messages.WARNING,
        )


@admin.action(description="Mark selected profiles as rejected", permissions=["review"])
def mark_rejected(modeladmin, request, queryset):
    if not modeladmin.has_review_permission(request):
        raise PermissionDenied
    for profile in queryset:
        profile.verification_status = PanditProfile.VerificationStatus.REJECTED
        profile.reviewed_at = timezone.now()
        profile.save(update_fields=["verification_status", "reviewed_at", "updated_at"])
        modeladmin.log_change(request, profile, "Profile rejected; review details in profile.")


@admin.register(PanditProfile)
class PanditProfileAdmin(admin.ModelAdmin):
    list_display = (
        "user",
        "location",
        "experience",
        "verification_status",
        "is_active",
        "public_listing",
        "rating",
        "created_at",
    )
    list_filter = ("verification_status", "is_active", "location")
    search_fields = ("user__email", "user__full_name", "contact_email", "contact_phone")
    readonly_fields = ("created_at", "updated_at", "reviewed_at", "listing_explanation")
    actions = (mark_verified, mark_rejected)
    list_select_related = ("user",)

    @admin.display(boolean=True, description="Public listing")
    def public_listing(self, obj):
        return listing_status(obj)["is_public"]

    @admin.display(description="Listing visibility")
    def listing_explanation(self, obj):
        if not obj or not obj.pk or obj._state.adding:
            return "Save the application before checking visibility."
        state = listing_status(obj)
        if state["is_public"]:
            return "Visible in the public directory. Booking requests also need active offerings and working windows."
        return " ".join(reason["message"] for reason in state["reasons"])

    def has_review_permission(self, request):
        return self.has_change_permission(request) and request.user.has_perm("pandits.review_panditprofile")

    def get_readonly_fields(self, request, obj=None):
        fields = super().get_readonly_fields(request, obj)
        return fields if self.has_review_permission(request) else (*fields, "verification_status", "review_note")

    def save_model(self, request, obj, form, change):
        if "verification_status" in form.changed_data:
            if not self.has_review_permission(request):
                raise PermissionDenied
            obj.reviewed_at = timezone.now()
        super().save_model(request, obj, form, change)


@admin.action(description="Mark selected documents as verified", permissions=["review"])
def mark_documents_verified(modeladmin, request, queryset):
    _review_documents(modeladmin, request, queryset, PanditDocument.VerificationStatus.VERIFIED)


@admin.action(description="Mark selected documents as rejected", permissions=["review"])
def mark_documents_rejected(modeladmin, request, queryset):
    _review_documents(modeladmin, request, queryset, PanditDocument.VerificationStatus.REJECTED)


def _review_documents(modeladmin, request, queryset, status):
    if not modeladmin.has_review_permission(request):
        raise PermissionDenied
    for document in queryset:
        with transaction.atomic():
            PanditProfile.objects.select_for_update().get(pk=document.profile_id)
            document.refresh_from_db()
            document.verification_status = status
            document.reviewed_at = timezone.now()
            if status == PanditDocument.VerificationStatus.VERIFIED:
                document.review_note = ""
            document.save(update_fields=["verification_status", "reviewed_at", "review_note", "updated_at"])
            modeladmin.log_change(request, document, f"Document review status: {status}.")


@admin.register(PanditDocument)
class PanditDocumentAdmin(admin.ModelAdmin):
    list_display = (
        "original_name",
        "pandit_name",
        "document_type",
        "identity_proof_kind",
        "verification_status",
        "created_at",
    )
    list_filter = ("document_type", "identity_proof_kind", "verification_status")
    search_fields = ("profile__user__full_name", "profile__user__phone", "original_name")
    readonly_fields = (
        "profile",
        "document_type",
        "identity_proof_kind",
        "original_name",
        "content_type",
        "file_size",
        "sha256",
        "secure_download",
        "created_at",
        "updated_at",
        "reviewed_at",
    )
    exclude = ("file",)
    actions = (mark_documents_verified, mark_documents_rejected)
    list_select_related = ("profile__user",)

    def has_add_permission(self, request):
        return False

    def has_review_permission(self, request):
        return self.has_change_permission(request) and request.user.has_perm("pandits.review_panditdocument")

    def get_readonly_fields(self, request, obj=None):
        fields = super().get_readonly_fields(request, obj)
        return fields if self.has_review_permission(request) else (*fields, "verification_status", "review_note")

    def save_model(self, request, obj, form, change):
        if "verification_status" in form.changed_data:
            if not self.has_review_permission(request):
                raise PermissionDenied
            obj.reviewed_at = timezone.now()
        super().save_model(request, obj, form, change)

    @admin.display(description="Pandit")
    def pandit_name(self, obj):
        return obj.profile.user.full_name

    @admin.display(description="Private file")
    def secure_download(self, obj):
        if not obj.pk:
            return "—"
        url = reverse("admin:pandit-document-download", args=[obj.pk])
        return format_html('<a href="{}">Download document securely</a>', url)

    def get_urls(self):
        return [
            path(
                "<uuid:pk>/download/",
                self.admin_site.admin_view(self.download_document),
                name="pandit-document-download",
            )
        ] + super().get_urls()

    def download_document(self, request, pk):
        if not can_review_documents(request.user):
            raise PermissionDenied
        document = get_object_or_404(PanditDocument, pk=pk)
        return document_response(document, request.user)

    def delete_queryset(self, request, queryset):
        for document in queryset:
            document.delete()


@admin.register(DocumentAccessLog)
class DocumentAccessLogAdmin(admin.ModelAdmin):
    list_display = ("actor", "document_id", "accessed_at")
    readonly_fields = ("actor", "document_id", "accessed_at")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
