
from django.db import IntegrityError, transaction

from chatbot.models import Profile


PROFILE_EMAIL_DOMAIN = "shikshalokam.org"


def normalize_device_id(device_id):
    """
    Returns the bare device id: no email domain, no dashes. Empty string if missing.

    Clients send either the raw UUID or the older email form
    ("<uuid without dashes>@shikshalokam.org", still sent by cached frontend builds).
    Both must map to the same profile, so the domain is dropped before the email is built.
    """
    return (device_id or "").split("@", 1)[0].replace("-", "").strip()


def get_profile_email(device_id, user_details):
    """
    Generates a unique profile email for a device/user combination.

    Guest:
        UUID@shikshalokam.org

    Authenticated:
        UUID_userId@shikshalokam.org

    Returns None when device_id has no usable id.
    """
    device_id = normalize_device_id(device_id)
    if not device_id:
        return None

    if user_details is not None:
        return (
            f"{device_id}_{user_details.userId}"
            f"@{PROFILE_EMAIL_DOMAIN}"
        )

    return f"{device_id}@{PROFILE_EMAIL_DOMAIN}"


def find_mitra_profile(company, device_id, user_details):
    """
    Finds the Mitra profile for this request. Never creates.

    Source of truth:
      - Authenticated user: userid
      - Guest user: email (device UUID)

    Logged in:
      1. Search by Elevate userid.
      2. If found, return the existing profile.
      3. If not found, search using UUID_userId email.
      4. If nothing is found, return None.

    Guest:
      1. Search using UUID email.
      2. Return the existing guest profile if found.
      3. Otherwise return None.

    Returns (profile, error).
    """

    # Authenticated user: userid is the source of truth.
    if user_details is not None:
        profile = Profile.objects.filter(
            userid=user_details.userId
        ).first()

        if profile is not None:
            return profile, None

    # Guest: device email is the source of truth.
    if not normalize_device_id(device_id):
        return None, None

    profile_email = get_profile_email(device_id, user_details)

    profile = Profile.objects.filter(
        email=profile_email,
        company=company,
    ).first()

    if profile is not None:
        return profile, None

    return None, None


def create_mitra_profile(company, device_id, user_details, defaults):
    """
    Creates a profile if no matching profile exists.

    Guest:
        UUID@shikshalokam.org

    Authenticated:
        UUID_userId@shikshalokam.org

    If another concurrent request creates the profile first,
    retrieves the existing profile.

    Returns (profile, error).
    """

    if not normalize_device_id(device_id):
        return None, (400, "device_id is required to create a profile")

    userid = (
        user_details.userId
        if user_details is not None
        else None
    )

    profile_email = get_profile_email(device_id, user_details)

    try:
        with transaction.atomic():
            profile = Profile.objects.create(
                userid=userid,
                email=profile_email,
                company=company,
                **defaults,
            )

        return profile, None

    except IntegrityError:
        # Another request might have created this profile already.
        profile, error = find_mitra_profile(
            company,
            device_id,
            user_details,
        )

        if profile is not None:
            return profile, None

        return None, error or (409, "Profile could not be created")


def resolve_request_profile(company, device_id, user_details):
    """
    Resolves the profile for session flows.

    Authenticated:
      1. Find profile using userid.
      2. If not found, create a new authenticated profile.
      3. Never reuse or claim the guest profile.

    Guest:
      1. Find profile using device UUID email.
      2. Return existing guest profile if found.
      3. Guest profile creation is handled by /api/profile/.

    Returns (profile, error).
    """

    if company is None:
        return None, None

    profile, error = find_mitra_profile(
        company,
        device_id,
        user_details,
    )

    if error or profile is not None:
        return profile, error

    # Create a new profile for an authenticated user.
    if user_details is not None:
        if not user_details.userProfile:
            # user/read failed. Do not create a row without profile data.
            return None, user_details.profileError or (503, "Profile data unavailable, please retry")
        data = user_details.userProfile

        preferred_language = data.get("preferred_language") or {}

        return create_mitra_profile(
            company,
            device_id,
            user_details,
            defaults={
                "first_name": data.get("name") or "",
                "preferred_route": preferred_language.get("value"),
            },
        )

    # Guest profile creation is handled by /api/profile/.
    return None, None


def session_owned_by_other_user(session, user_details):
    """
    True when the session is bound to a different Elevate user
    than the request's token.
    """
    return bool(
        user_details is not None
        and session.user_id
        and session.user_id != user_details.userId
    )


def bind_profile_to_session(session, profile):
    """
    Sets the session's profile once.
    An existing session profile is never overwritten.
    """
    if profile is not None and session.profile_id is None:
        session.profile = profile
        session.save(update_fields=["profile"])


def attach_user_to_session(session, user_details):
    """
    Saves the Elevate user ID and user profile snapshot on a session.

    - Guests: no-op.
    - Session bound to another user: no-op.
    - Session already has a user profile snapshot: no-op.
    - Session belongs to this user but snapshot is missing: retry.
    - New session: save user_id and user profile snapshot.

    Existing sessions are never reassigned to another user.
    """

    if user_details is None:
        return

    if session.user_id and session.user_id != user_details.userId:
        return

    if (
        session.user_id == user_details.userId
        and session.user_profile is not None
    ):
        return

    profile = user_details.userProfile

    if profile is None:
        if not session.user_id:
            session.user_id = user_details.userId
            session.save(update_fields=["user_id"])
        return

    session.user_id = user_details.userId
    session.user_profile = profile

    session.save(update_fields=["user_id", "user_profile"])
