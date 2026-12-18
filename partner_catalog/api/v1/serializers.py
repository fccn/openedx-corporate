"""Serializer for partner catalog API v1."""

from __future__ import annotations

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from rest_framework import serializers

from flex_catalog.serializers import CourseOverviewSimpleSerializer
from partner_catalog.edxapp_wrapper.course_module import course_overview
from partner_catalog.helpers.email import clean_email_domain, normalize_email
from partner_catalog.models import (
    CatalogCourse,
    CatalogCourseEnrollment,
    CatalogLearner,
    CatalogLearnerInvitation,
    Partner,
    PartnerCatalog,
)
from partner_catalog.policies.catalogs import catalog_join_blocker
from partner_catalog.services.catalog_courses import CatalogCourseService
from partner_catalog.services.catalogs import PartnerCatalogService
from partner_catalog.services.certificates import user_has_certificate
from partner_catalog.services.progress import (
    compute_catalog_completion_rate,
    compute_catalog_course_completion_rate,
    compute_progress_percent_by_user,
)

User = get_user_model()

CourseOverview = course_overview()


class BasicCourseOverviewSerializer(serializers.ModelSerializer):
    """Minimal serializer for CourseOverview with only id and display_name."""

    class Meta:
        model = CourseOverview
        fields = ["id", "display_name"]
        read_only_fields = ["display_name"]


class UserSimpleSerializer(serializers.ModelSerializer):
    """Minimal serializer for user data."""

    full_name = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = ["id", "username", "email", "full_name", "last_login"]

    def get_full_name(self, obj):
        """Return the user's full name, or username/email if full name is not set."""
        first = getattr(obj, "first_name", "") or ""
        last = getattr(obj, "last_name", "") or ""
        full = (first + " " + last).strip()

        if not full:
            full = getattr(obj, "username", "") or getattr(obj, "email", "") or ""

        return full or None


class PartnerSerializer(serializers.ModelSerializer):
    """Serializer for Partner data."""

    id = serializers.IntegerField(read_only=True)
    name = serializers.CharField(source="organization.name", read_only=True)
    slug = serializers.CharField(source="organization.short_name", read_only=True)
    logo = serializers.SerializerMethodField()

    catalogs = serializers.IntegerField(source="catalogs_count", read_only=True)
    courses = serializers.IntegerField(source="courses_count", read_only=True)
    enrollments = serializers.IntegerField(source="learners_count", read_only=True)
    certified = serializers.IntegerField(source="certified_count", read_only=True)

    class Meta:
        model = Partner
        fields = [
            "id",
            "slug",
            "name",
            "homepage_url",
            "logo",
            "catalogs",
            "courses",
            "enrollments",
            "certified",
        ]
        read_only_fields = ["id", "org_id", "org_name", "org_short_name"]
        extra_kwargs = {
            "homepage_url": {"required": False, "allow_null": True},
        }

    def get_logo(self, obj):
        """Return the URL of the corporate partner organization's logo.

        In development environments, prepends LMS_ROOT_URL to produce an absolute URL.
        In other environments, returns the relative logo path.
        """
        try:
            if obj.organization and obj.organization.logo:
                if settings.DEBUG:
                    return f"{settings.LMS_ROOT_URL}{obj.organization.logo.url}"
                return obj.organization.logo.url
        except (ValueError, AttributeError):
            pass
        return None


class SimpleCatalogCourseSerializer(serializers.ModelSerializer):
    """Simplified serializer for courses in a corporate partner catalog."""
    order = serializers.IntegerField(source='position', read_only=True)
    course_key = serializers.SerializerMethodField()

    class Meta:
        model = CatalogCourse
        ordering = ["position"]
        fields = [
            "order",
            "course_key",
        ]

    def get_course_key(self, obj):
        return str(obj.course_overview.id)


class PartnerCatalogSerializer(serializers.ModelSerializer):
    """Serializer for Corporate Partner Catalog data."""

    image = serializers.ImageField(read_only=True)
    allowed_email_domains = serializers.ListField(
        child=serializers.CharField(max_length=255),
        required=False,
        allow_empty=True,
        help_text=(
            "Email domains, such as empresa.com, whose users can join the catalog without an invitation "
            "when it allows self enrollment. Empty: anyone can. Invitations are not affected."
        ),
    )
    org = serializers.SerializerMethodField()
    courses = serializers.IntegerField(source="courses_count", read_only=True)
    enrollments = serializers.IntegerField(read_only=True)
    total_learners = serializers.IntegerField(read_only=True)
    active_learners = serializers.IntegerField(read_only=True)
    pending_invitations = serializers.IntegerField(read_only=True)
    certified = serializers.IntegerField(source="certified_count", read_only=True)
    completion_rate = serializers.SerializerMethodField()
    status = serializers.SerializerMethodField(read_only=True)

    MANAGER_EDITABLE_FIELDS = [
        "allowed_email_domains",
        "authorization_message",
        "alternative_link",
        "support_email",
    ]

    class Meta:
        model = PartnerCatalog
        fields = [
            "id",
            "name",
            "slug",
            "partner",
            "allowed_email_domains",
            "course_enrollments_limit",
            "user_limit",
            "is_self_enrollment",
            "visibility",
            "available_start_date",
            "available_end_date",
            "authorization_message",
            "courses",
            "enrollments",
            "total_learners",
            "active_learners",
            "pending_invitations",
            "certified",
            "completion_rate",
            "org",
            "image",
            "status",
            "support_email",
            "alternative_link",
        ]
        read_only_fields = [
            "id",
            "courses",
            "slug",
            "image",
        ]
        extra_kwargs = {
            "authorization_message": {
                "required": False,
                "allow_blank": True,
            },
        }

    def validate(self, attrs):
        start = attrs.get("available_start_date", None)
        end = attrs.get("available_end_date", None)
        if start and end and end < start:
            raise serializers.ValidationError(
                "Available end date cannot be before available start date."
            )

        # Same rule as PartnerCatalog.clean, on the values the catalog will have after this
        # request: a PATCH may send only one of the two fields.
        visibility = attrs.get(
            "visibility",
            getattr(self.instance, "visibility", PartnerCatalog.Visibility.INVITATION_ONLY),
        )
        is_self_enrollment = attrs.get(
            "is_self_enrollment", getattr(self.instance, "is_self_enrollment", False)
        )
        if is_self_enrollment and visibility == PartnerCatalog.Visibility.INVITATION_ONLY:
            raise serializers.ValidationError(
                {"is_self_enrollment": [PartnerCatalog.SELF_ENROLLMENT_NOT_ALLOWED]}
            )
        return attrs

    def get_fields(self):
        fields = super().get_fields()
        request = self.context.get('request')
        user = getattr(request, 'user', None)

        if user and (user.is_staff or user.is_superuser):
            return fields

        if request and request.method in ['PUT', 'PATCH']:
            for field_name in fields:
                if field_name not in self.MANAGER_EDITABLE_FIELDS:
                    fields[field_name].read_only = True

        return fields

    def get_org(self, obj):
        return obj.partner.organization.short_name

    def validate_allowed_email_domains(self, value):
        """Store each domain lowercase and without "@", once; refuse values that are not domains."""
        domains = []
        errors = []
        for item in value:
            try:
                domain = clean_email_domain(item)
            except DjangoValidationError as exc:
                errors.extend(exc.messages)
                continue
            if domain not in domains:
                domains.append(domain)
        if errors:
            raise serializers.ValidationError(errors)
        return domains

    def get_completion_rate(self, obj):
        rate_statistics = compute_catalog_completion_rate(obj.id)
        return rate_statistics.get("completion_rate")

    def get_status(self, obj):
        """Return the catalog status for the current user."""
        request = self.context.get("request")
        if not request or not request.user.is_authenticated:
            return None
        return PartnerCatalogService.get_user_catalog_invitation_status(
            catalog=obj,
            user=request.user
        )

    def create(self, validated_data):
        """Create a PartnerCatalog instance, with its allowed email domains."""
        allowed_email_domains = validated_data.pop("allowed_email_domains", None)
        with transaction.atomic():
            instance = super().create(validated_data)
            if allowed_email_domains:
                PartnerCatalogService.update_email_domains(instance, allowed_email_domains)

        return instance

    def update(self, instance, validated_data):
        """Update PartnerCatalog instance, including its allowed email domains."""
        allowed_email_domains = validated_data.pop("allowed_email_domains", None)
        with transaction.atomic():
            instance = super().update(instance, validated_data)
            if allowed_email_domains is not None:
                PartnerCatalogService.update_email_domains(instance, allowed_email_domains)

        return instance

    def to_representation(self, instance):
        data = super().to_representation(instance)
        data["allowed_email_domains"] = [email_domain.domain for email_domain in instance.email_domains.all()]
        return data


class CatalogLearnerSerializer(serializers.ModelSerializer):
    """Minimal serializer for learners in a catalog."""

    user_id = serializers.PrimaryKeyRelatedField(
        source="user",
        queryset=User.objects.all(),
        write_only=True,
    )
    catalog_id = serializers.PrimaryKeyRelatedField(
        source="catalog",
        queryset=PartnerCatalog.objects.all(),
        write_only=True,
    )

    user = UserSimpleSerializer(read_only=True)
    active = serializers.BooleanField(read_only=True)
    invite_sent_at = serializers.DateTimeField(
        read_only=True,
        source="current_invitation.invited_at"
    )
    accepted_at = serializers.DateTimeField(
        read_only=True,
        source="current_invitation.accepted_at"
    )
    removed_at = serializers.DateTimeField(
        read_only=True,
        source="current_invitation.removed_at"
    )
    enrollments = serializers.IntegerField(source="enrollments_count", read_only=True)
    certified = serializers.IntegerField(source="certified_count", read_only=True)

    class Meta:
        model = CatalogLearner
        fields = [
            "id",
            "active",
            "user",
            "catalog_id",
            "user_id",
            "invite_sent_at",
            "accepted_at",
            "removed_at",
            "enrollments",
            "certified",
        ]
        read_only_fields = ["id"]


class CatalogCourseSerializer(serializers.ModelSerializer):
    """Serializer for courses in a corporate partner catalog."""

    course_overview = serializers.PrimaryKeyRelatedField(
        queryset=CourseOverview.objects.all(),
        write_only=True,
    )
    catalog_id = serializers.PrimaryKeyRelatedField(
        source="catalog",
        queryset=PartnerCatalog.objects.all(),
    )
    course_run = CourseOverviewSimpleSerializer(
        source="course_overview", read_only=True
    )
    enrollments = serializers.IntegerField(source="enrollments_count", read_only=True)
    certified = serializers.IntegerField(source="certified_count", read_only=True)
    completion_rate = serializers.SerializerMethodField()

    class Meta:
        model = CatalogCourse
        fields = [
            "id",
            "course_overview",
            "position",
            "catalog_id",
            "course_run",
            "enrollments",
            "certified",
            "completion_rate",
        ]
        read_only_fields = ["id"]

    def get_fields(self):
        """Make course_overview and catalog_id read-only on update."""
        fields = super().get_fields()

        if self.instance is not None:
            fields["course_overview"].read_only = True
            fields["catalog_id"].read_only = True

        return fields

    def update(self, instance, validated_data):
        """Update catalog course position if changed."""
        new_position = validated_data.get("position")

        if new_position is not None and new_position != instance.position:
            return CatalogCourseService.update_course_position(instance, new_position)

        return super().update(instance, validated_data)

    def get_completion_rate(self, obj):
        rate_statistics = compute_catalog_course_completion_rate(obj.id)
        return rate_statistics.get("completion_rate")


class CatalogLearnerInvitationSerializer(serializers.ModelSerializer):
    """Serializer for CatalogLearnerInvitation data."""

    id = serializers.IntegerField(read_only=True)
    status = serializers.SerializerMethodField()
    catalog_id = serializers.PrimaryKeyRelatedField(
        source="catalog",
        queryset=PartnerCatalog.objects.all(),
        required=False,
    )
    invite_email = serializers.ListField(
        child=serializers.EmailField(),
        min_length=1,
        help_text="List of email addresses to invite. Can be a single email string or a list of emails."
    )

    class Meta:
        model = CatalogLearnerInvitation
        fields = [
            "id",
            "catalog_id",
            "invite_email",
            "invited_at",
            "accepted_at",
            "declined_at",
            "status"
        ]
        read_only_fields = [
            "id",
            "invited_at",
            "accepted_at",
            "declined_at",
        ]

    def validate_invite_email(self, value):
        """Normalize input: convert single email string to list if needed."""
        if isinstance(value, str):
            return [value]
        if isinstance(value, list):
            return value
        raise serializers.ValidationError("invite_email must be a string or a list of strings.")

    def to_representation(self, instance):
        """
        Represent invite_email as a single string for each invitation.

        The write-time API accepts a list of emails so the view can create
        multiple invitations in one request, but each individual
        CatalogLearnerInvitation instance only stores a single email address.
        DRF's ListField would normally iterate over that string and return a
        list of characters, so we override the representation to expose the
        actual stored email value.
        """
        data = super().to_representation(instance)
        # Ensure the response shows the stored email string, not a char list.
        data["invite_email"] = getattr(instance, "invite_email", None)
        return data

    def get_status(self, obj):
        """Return the display string for the invitation status."""
        return obj.get_status_display()


class _InvitationPageSerializer(serializers.ListSerializer):  # pylint: disable=abstract-method
    """
    ListSerializer that resolves every unlinked invitee in a single query.

    Without this, each row whose ``user_id`` is NULL (the "registered after being
    invited" case) would trigger its own ``User`` lookup, making the list endpoint
    an N+1.
    """

    def to_representation(self, data):
        instances = list(data.all()) if hasattr(data, "all") else list(data)
        self.child.prime_email_user_cache(instances)
        return super().to_representation(instances)


class CatalogInvitationListSerializer(serializers.ModelSerializer):
    """Read-shaped serializer for the invitations list endpoint."""

    STATUS_KEY_MAP = {
        CatalogLearnerInvitation.Status.SENT: "pending",
        CatalogLearnerInvitation.Status.ACCEPTED: "accepted",
        CatalogLearnerInvitation.Status.DECLINED: "declined",
        CatalogLearnerInvitation.Status.REMOVED: "removed",
        CatalogLearnerInvitation.Status.CANCELLED: "cancelled",
    }

    status = serializers.SerializerMethodField()
    status_display = serializers.SerializerMethodField()
    is_registered = serializers.SerializerMethodField()
    username = serializers.SerializerMethodField()
    full_name = serializers.SerializerMethodField()
    invited_by = serializers.SerializerMethodField()

    class Meta:
        model = CatalogLearnerInvitation
        fields = [
            "id",
            "invite_email",
            "status",
            "status_display",
            "is_registered",
            "username",
            "full_name",
            "invited_at",
            "resend_count",
            "last_resent_at",
            "accepted_at",
            "declined_at",
            "cancelled_at",
            "removed_at",
            "invited_by",
        ]
        read_only_fields = fields
        list_serializer_class = _InvitationPageSerializer

    def prime_email_user_cache(self, invitations):
        """
        Resolve the accounts for a whole page of invitations in one query.

        ``invite_email`` is stored normalized (see ``normalize_email``), so this
        matches the exact lookup ``CatalogLearnerInvitationService`` uses when it
        links an account at invite time.
        """
        cache = self.context.setdefault("_email_user_cache", {})
        pending = {
            normalize_email(obj.invite_email)
            for obj in invitations
            if not obj.user_id and obj.invite_email
        }
        pending -= set(cache)
        if not pending:
            return
        for user in User.objects.filter(email__in=pending):
            cache[normalize_email(user.email)] = user
        for email in pending:
            cache.setdefault(email, None)

    def _resolved_user(self, obj):
        """
        Return the platform account for invite_email, resolving via DB lookup
        when invitation.user is NULL (registration-after-invite case).
        """
        if obj.user_id:
            return obj.user
        cache = self.context.setdefault("_email_user_cache", {})
        email = normalize_email(obj.invite_email)
        if email not in cache:
            cache[email] = User.objects.filter(email__iexact=obj.invite_email or "").first()
        return cache[email]

    def get_status(self, obj):
        return self.STATUS_KEY_MAP.get(obj.status, "pending")

    def get_status_display(self, obj):
        return obj.get_status_display()

    def get_is_registered(self, obj):
        return self._resolved_user(obj) is not None

    def get_username(self, obj):
        resolved = self._resolved_user(obj)
        return resolved.username if resolved else None

    def get_full_name(self, obj):
        """Return the full name of the resolved user, falling back to username."""
        resolved = self._resolved_user(obj)
        if not resolved:
            return None
        first = getattr(resolved, "first_name", "") or ""
        last = getattr(resolved, "last_name", "") or ""
        return (first + " " + last).strip() or resolved.username or None

    def get_invited_by(self, obj):
        if not obj.invited_by_id:
            return None
        invited_by = obj.invited_by
        return getattr(invited_by, "username", None) or getattr(invited_by, "email", None)


class CatalogCourseEnrollmentSerializer(serializers.ModelSerializer):
    """Serializer for enrollments in a catalog course."""

    user = UserSimpleSerializer(read_only=True)
    catalog_course = serializers.PrimaryKeyRelatedField(read_only=True)
    course_overview = BasicCourseOverviewSerializer(
        source="catalog_course.course_overview", read_only=True
    )
    progress = serializers.SerializerMethodField()
    has_certificate = serializers.SerializerMethodField()

    class Meta:
        model = CatalogCourseEnrollment
        fields = [
            "id",
            "user",
            "catalog_course",
            "active",
            "progress",
            "course_overview",
            "has_certificate",
        ]
        read_only_fields = ["id", "user", "catalog_course", "course_overview", "has_certificate"]

    def get_progress(self, obj):
        """Return user's progress percent in this course run."""
        key = self._course_key_str(obj)
        if not key:
            return None
        return compute_progress_percent_by_user(course_key_str=key, user=obj.user)

    def get_has_certificate(self, obj):
        """Return whether the user has a certificate for this course run."""
        key = self._course_key_str(obj)
        if not key:
            return False
        return user_has_certificate(course_id=key, user_id=obj.user.id)

    def _course_key_str(self, obj):
        co = getattr(obj.catalog_course, "course_overview", None)
        return str(co.id)


class InvitationActionSerializer(serializers.Serializer):
    """
    Input schema for invitation action endpoints (accept/decline/remove).
    No fields required as these actions only use the invitation ID from the URL.
    Kept for future extensibility (e.g., consent flags, reason for revocation).
    """

    id = serializers.IntegerField(read_only=True)
    status = serializers.SerializerMethodField(read_only=True)
    catalog_id = serializers.IntegerField(read_only=True)
    invite_email = serializers.EmailField(read_only=True)

    def create(self, validated_data):
        """No-op: this serializer is not used to create DB objects."""
        return validated_data

    def update(self, instance, validated_data):
        """No-op: this serializer does not mutate instances directly."""
        return instance

    def get_status(self, obj):
        """Return the display string for the invitation status."""
        return obj.get_status_display()


class BulkRemoveInvitationSerializer(serializers.Serializer):
    """Serializer for bulk removal of invitations."""

    learner_ids = serializers.ListField(
        child=serializers.IntegerField(min_value=1),
        min_length=1,
        help_text="List of CatalogLearner IDs to remove"
    )

    def create(self, validated_data):
        """No-op: this serializer is not used to create DB objects."""
        return validated_data

    def update(self, instance, validated_data):
        """No-op: this serializer does not mutate instances directly."""
        return instance


class LearnerPartnerCatalogSerializer(serializers.ModelSerializer):
    """
    Serializer for catalogs from the learner's perspective.

    Provides essential catalog information without management fields.
    Includes status, enrollment info, and user-specific data.
    """
    partner = PartnerSerializer()
    steps = SimpleCatalogCourseSerializer(
        source='catalog_courses',
        many=True,
        read_only=True,
    )
    image = serializers.ImageField(read_only=True)
    courses = serializers.IntegerField(source="courses_count", read_only=True)
    enrollments = serializers.IntegerField(source="total_enrollments", read_only=True)
    status = serializers.SerializerMethodField(read_only=True)
    is_manager = serializers.SerializerMethodField(read_only=True)
    can_join = serializers.SerializerMethodField(read_only=True)
    join_blocker = serializers.SerializerMethodField(read_only=True)

    class Meta:
        model = PartnerCatalog
        fields = [
            "id",
            "name",
            "slug",
            "partner",
            "image",
            "is_self_enrollment",
            "visibility",
            "available_start_date",
            "available_end_date",
            "authorization_message",
            "user_limit",
            "course_enrollments_limit",
            "courses",
            "enrollments",
            "status",
            "is_manager",
            "steps",
            "can_join",
            "join_blocker",
        ]
        read_only_fields = fields

    def get_status(self, obj):
        """
        Check the invitation status for the requesting user on this catalog.
        """
        request = self.context.get("request")
        if not request or not request.user:
            return None

        return PartnerCatalogService.get_user_catalog_invitation_status(
            catalog=obj,
            user=request.user
        )

    def get_is_manager(self, obj):
        """
        Checks if the requesting user is a manager of this catalog.
        """
        request = self.context.get("request")
        if not request or not request.user:
            return False

        return PartnerCatalogService.is_user_catalog_manager(
            catalog=obj,
            user=request.user
        )

    def get_join_blocker(self, obj):
        """
        Return why the requesting user cannot join this catalog now, or None if they can.

        See partner_catalog.policies.catalogs.JoinBlocker for the values. The MFE uses it to hide
        the join button and to say, for example, that an invitation is needed.
        """
        request = self.context.get("request")
        if not request or not request.user:
            return None

        # can_join reads it too: compute it once per catalog.
        blockers = self.context.setdefault("_join_blockers", {})
        if obj.pk not in blockers:
            blockers[obj.pk] = catalog_join_blocker(user=request.user, catalog=obj)
        return blockers[obj.pk]

    def get_can_join(self, obj):
        """Whether the requesting user can join this catalog now (join_blocker is None)."""
        request = self.context.get("request")
        if not request or not request.user:
            return False

        return self.get_join_blocker(obj) is None


class LearnerCatalogCourseSerializer(serializers.ModelSerializer):
    """
    Serializer for catalog courses from the learner's perspective.
    """

    catalog_id = serializers.IntegerField(source="catalog.id", read_only=True)
    course_run = CourseOverviewSimpleSerializer(source="course_overview", read_only=True)
    enrollments = serializers.IntegerField(source="enrollments_count", read_only=True)

    class Meta:
        model = CatalogCourse
        fields = [
            "id",
            "catalog_id",
            "course_run",
            "enrollments",
            "position",
        ]
        read_only_fields = fields
