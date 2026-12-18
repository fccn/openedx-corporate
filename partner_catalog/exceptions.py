"""Custom API exceptions for catalog enrollment and limits flows."""

from django.utils.translation import gettext_lazy as _
from rest_framework import status
from rest_framework.exceptions import APIException


class CatalogEnrollmentError(APIException):
    status_code = status.HTTP_400_BAD_REQUEST
    default_code = "catalog_enrollment_error"
    default_detail = "Catalog enrollment error."


class InactiveCatalogEnrollment(CatalogEnrollmentError):
    status_code = status.HTTP_400_BAD_REQUEST
    default_code = "catalog_unavailable"
    default_detail = (
        "The catalog is not currently available. "
        "It can only be accessed within its configured availability period."
    )


class NotAllowedToEnroll(CatalogEnrollmentError):
    status_code = status.HTTP_403_FORBIDDEN
    default_code = "not_allowed_to_enroll"
    default_detail = "User is not allowed to enroll in this catalog course."


class InvitationRequired(CatalogEnrollmentError):
    """The user can open the catalog but has no invitation, and the catalog does not allow self enrollment."""

    status_code = status.HTTP_403_FORBIDDEN
    default_code = "invitation_required"
    default_detail = _("An invitation is needed to join this catalog.")


class EmailDomainNotAllowed(CatalogEnrollmentError):
    """Without an invitation, the user's email is not at one of the catalog's allowed email domains."""

    status_code = status.HTTP_403_FORBIDDEN
    default_code = "email_domain_not_allowed"
    default_detail = _(
        "Only users with an email address from one of the allowed domains can join this catalog "
        "without an invitation."
    )


class AccountNotActivated(CatalogEnrollmentError):
    """
    Without an invitation, a catalog with allowed email domains needs an activated account.

    The activation is what confirms that the user owns the email address.
    """

    status_code = status.HTTP_403_FORBIDDEN
    default_code = "account_not_activated"
    default_detail = _(
        "Activate your account to join this catalog: use the link in the activation email we sent you."
    )


class UserNotEnrolled(CatalogEnrollmentError):
    status_code = status.HTTP_404_NOT_FOUND
    default_code = "user_not_enrolled"
    default_detail = "User is not enrolled in the specified catalog course."


class HonorSelfEnrollment(CatalogEnrollmentError):
    status_code = status.HTTP_200_OK
    default_code = "honor_self_enrollment"
    default_detail = "User already has honor enrollment; no catalog license is consumed."


class UnsupportedEnrollmentMode(CatalogEnrollmentError):
    status_code = status.HTTP_400_BAD_REQUEST
    default_code = "unsupported_enrollment_mode"
    default_detail = "Unsupported enrollment mode for LMS enrollment."


class UserLimitReached(CatalogEnrollmentError):
    status_code = status.HTTP_409_CONFLICT
    default_code = "user_limit_reached"
    default_detail = "User limit reached for this catalog."


class CourseLimitReached(CatalogEnrollmentError):
    status_code = status.HTTP_409_CONFLICT
    default_code = "course_limit_reached"
    default_detail = "Course enrollment limit reached for this catalog."
