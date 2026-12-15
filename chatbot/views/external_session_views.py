import logging
import os
import uuid

from rest_framework.decorators import api_view
from rest_framework.response import Response

from chatbot.models import ChatSession, ChatStatus, Company, Flow, StoryLanguageChoices
from chatbot.serializer.external_session_serializer import (
    ExternalChatSessionCreateSerializer,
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
        if token_language in StoryLanguageChoices.values and token_language in (flow.languages or []):
            return token_language, None
        logger.warning(
            "Token language %s not supported by flow %s; falling back to %s",
            token_language, flow.flow_route, DEFAULT_LANGUAGE,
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
        return _error(400, "ERR_VALIDATION", _first_validation_message(serializer.errors))
    data = serializer.validated_data

    flow = (
        Flow.objects.select_related("bot")
        .filter(flow_route=data["flow_route"], active=True)
        .first()
    )
    if flow is None:
        return _error(404, "ERR_FLOW_NOT_FOUND", f"Flow '{data['flow_route']}' not found or inactive")

    language, error_message = _resolve_language(data.get("language"), request.user_claims, flow)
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
        chat_session.session, flow.flow_route, chat_session.reference_from,
        details.userId, sorted(data["context"].keys()),
    )

    return Response(ExternalChatSessionResponseSerializer(chat_session).data, status=201)
