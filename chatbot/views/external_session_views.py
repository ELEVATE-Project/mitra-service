"""
APIs for external applications (e.g. Saathi) that start a Mitra chat for a user,
hand the user over to Mitra and later read the result.

Routes (both under the "/api/external/chat-session/" prefix, which is listed in
AUTH_ROUTES in middleware/route_config.py):
  - PUT /api/external/chat-session/                 create a session (T03)
  - GET /api/external/chat-session/<session>/       session progress (T04)

Authentication is done before these views run:
  - JWTAuthMiddleware verifies the `x-auth-token` header and sets
    request.user_details (userId = token's data.id, as a string).
  - RouteGuardMiddleware returns 401 when the token is missing or invalid.
So the views can rely on request.user_details being set.

Specs: integration guide (External Application Integration Guide) and
mitra_changes.docx; plans in .claude/work/saathi-integration/plan/.
"""

import logging
import os
import uuid

from rest_framework.decorators import api_view
from rest_framework.response import Response

from chatbot.models import (
    ChatSession,
    ChatStatus,
    Company,
    Flow,
    MediaTypeChoices,
    Story,
    StoryLanguageChoices,
    StoryStatusChoices,
)
from chatbot.serializer.external_session_serializer import (
    ExternalChatSessionCreateSerializer,
    ExternalChatSessionProgressSerializer,
    ExternalChatSessionResponseSerializer,
)
from chatbot.utils.session_auth import attach_user_to_session, resolve_request_profile

logger = logging.getLogger(__name__)

DEFAULT_COMPANY_SLUG = "shikshalokamstaging"
DEFAULT_LANGUAGE = StoryLanguageChoices.ENGLISH.value


def _error(status_code, code, message):
    return Response({"status": code, "message": message}, status=status_code)


def _first_validation_message(errors):
    """Flattens DRF serializer errors into one 'field: message' string."""
    field, messages = next(iter(errors.items()))
    message = messages[0] if isinstance(messages, list) and messages else messages
    return f"{field}: {message}"


def _resolve_language(body_language, user_claims, flow):
    """
    Returns (language, error).

    Order: request body -> token data.language -> 'en'.
    A body language the flow does not support is rejected: the caller can fix it.
    A token language the flow does not support falls back to 'en': the caller can't.
    """
    if body_language:
        if body_language not in (flow.languages or []):
            return None, f"language '{body_language}' is not supported by this flow"
        return body_language, None

    token_language = ((user_claims or {}).get("data") or {}).get("language")
    if token_language:
        if token_language in StoryLanguageChoices.values and token_language in (
            flow.languages or []
        ):
            return token_language, None
        logger.warning(
            "Token language %s not supported by flow %s; falling back to %s",
            token_language,
            flow.flow_route,
            DEFAULT_LANGUAGE,
        )

    return DEFAULT_LANGUAGE, None


@api_view(["POST"])
def external_create_chat_session(request):
    """
    Creates a chat session on behalf of an external app (e.g. Saathi).

    The route guard guarantees a verified token, so request.user_details is set.
    A new session is created on every call; there is no idempotency by design.
    current_step is left empty: the /common websocket fills it on first connect.
    """
    details = request.user_details

    serializer = ExternalChatSessionCreateSerializer(data=request.data)
    if not serializer.is_valid():
        return _error(
            400, "ERR_VALIDATION", _first_validation_message(serializer.errors)
        )
    data = serializer.validated_data

    flow = (
        Flow.objects.select_related("bot")
        .filter(flow_route=data["flow_route"], active=True)
        .first()
    )
    if flow is None:
        return _error(
            404,
            "ERR_FLOW_NOT_FOUND",
            f"Flow '{data['flow_route']}' not found or inactive",
        )

    language, error_message = _resolve_language(
        data.get("language"), request.user_claims, flow
    )
    if error_message:
        return _error(400, "ERR_VALIDATION", error_message)

    company_slug = os.environ.get("COMPANY_SLUG") or DEFAULT_COMPANY_SLUG
    company = Company.objects.filter(slug=company_slug).first()
    if company is None:
        logger.error("Company with slug %s not found", company_slug)
        return _error(500, "ERR_CONFIG", "Company not configured")

    # A fresh device id gives the profile email "<uuid>_<userId>@shikshalokam.org".
    # An existing profile is found by userid first, so the id is only used on create.
    profile, error = resolve_request_profile(company, uuid.uuid4().hex, details)
    if error:
        status_code, message = error
        return _error(status_code, "ERR_PROFILE_UNAVAILABLE", message)

    chat_session = ChatSession.objects.create(
        session=uuid.uuid4().hex,
        profile=profile,
        company_bot=flow.bot,
        session_type=flow.flow_route,
        session_status=ChatStatus.IN_PROGRESS,
        language=language,
        reference_from=data["reference_from"],
        session_context={
            "context": data["context"],
            "return_url": data["return_url"],
        },
    )
    attach_user_to_session(chat_session, details)

    # Context may hold PII: log keys only.
    logger.info(
        "External session %s created: flow=%s reference_from=%s user=%s context_keys=%s",
        chat_session.session,
        flow.flow_route,
        chat_session.reference_from,
        details.userId,
        sorted(data["context"].keys()),
    )

    return Response(
        ExternalChatSessionResponseSerializer(chat_session).data, status=201
    )


def _get_story_pdf_url(story):
    """
    Return the public URL of the story PDF, or None.

    The story PDF is not created by the backend: the Mitra frontend builds it
    when the user presses "Download" and uploads it as a StoryMedia row with
    media_type "application/pdf". If there is more than one, the newest
    (latest created_at) wins.

    Works on the prefetched `story_media`, so no extra query is made.
    """
    pdfs = [
        media
        for media in story.story_media.all()
        if media.media_type == MediaTypeChoices.PDF
    ]
    latest_pdf = max(pdfs, key=lambda media: media.created_at, default=None)
    if latest_pdf is None:
        return None
    # get_public_url() returns "" when the row has no file; treat that as no PDF.
    return latest_pdf.get_public_url() or None


@api_view(["GET"])
def external_chat_session_progress(request, session):
    """
    GET /api/external/chat-session/<session>/

    Returns the status of a chat session owned by the token's user (created by
    an external app or by Mitra itself), and its story (with media) once Mitra
    has generated it.

    Responses:
      200  session progress (story is null until generated)
      401  token missing / invalid / expired  (returned by RouteGuardMiddleware)
      403  the session belongs to another user
      404  session not found
    """
    user_details = request.user_details

    chat_session = ChatSession.objects.filter(session=session).first()

    # Any session is allowed, whatever its reference_from (decision D1 changed:
    # Mitra's own sessions are not filtered out). Access is limited only by the
    # ownership check below.
    if chat_session is None:
        return _error(404, "ERR_NOT_FOUND", "Session not found")

    # Ownership: only the user in the token may read the session.
    # Direct comparison on purpose. Do NOT use session_owned_by_other_user()
    # here: it returns False when the session has no user_id, which would let
    # any logged-in user read an unowned session. Here a session without an
    # owner is refused (None != "<user id>"). Both sides are strings.
    if chat_session.user_id != user_details.userId:
        return _error(403, "ERR_FORBIDDEN", "Session belongs to another user")

    # Story.session is unique, so there is at most one story per session.
    # Prefetch its media once; the PDF lookup and the serializer reuse it.
    story = (
        Story.objects.filter(session=chat_session.session)
        .prefetch_related("story_media")
        .first()
    )

    story_pdf_url = _get_story_pdf_url(story) if story else None

    # The PDF counts as generated only for a final story: stage COMPLETED and a
    # PDF URL present. A PDF left over while the story is PENDING (e.g. being
    # regenerated) may be outdated, so it is not exposed at the root level.
    # It is still listed in story.media.
    is_story_pdf_generated = bool(
        story and story.stage == StoryStatusChoices.COMPLETED and story_pdf_url
    )
    if not is_story_pdf_generated:
        story_pdf_url = None

    serializer = ExternalChatSessionProgressSerializer(
        chat_session,
        context={
            "story": story,
            "story_pdf_url": story_pdf_url,
            "is_story_pdf_generated": is_story_pdf_generated,
        },
    )
    return Response(serializer.data, status=200)
