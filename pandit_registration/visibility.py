"""One eligibility definition for the directory, detail page and owner dashboard."""
from .models import PanditProfile


def public_profiles():
    return PanditProfile.objects.select_related("user").filter(
        verification_status="verified", is_active=True, user__is_active=True,
        documents__document_type="identity", documents__verification_status="verified",
    ).distinct()


def listing_status(profile):
    identity_verified = profile.has_verified_identity_document
    reasons = []
    if not profile.user.is_active:
        reasons.append({"code": "account_inactive", "message": "Your account is inactive. Contact the platform team."})
    if not profile.is_active:
        reasons.append({"code": "listing_inactive", "message": "Your public listing is paused. Contact the platform team."})
    if not identity_verified:
        reasons.append({"code": "identity_pending", "message": "A verified identity document is required. Check your document review status."})
    if profile.verification_status == "pending":
        reasons.append({"code": "profile_pending", "message": "Your professional profile is awaiting approval. Identity approval alone does not publish your profile."})
    elif profile.verification_status != "verified":
        reasons.append({"code": "profile_changes_required", "message": "Your professional profile needs changes. Read the review note, update your application and resubmit."})
    return {"is_public": not reasons, "identity_verified": identity_verified, "profile_status": profile.verification_status, "reasons": reasons}
