
"""
Serializers for the external-app integration APIs (e.g. Saathi -> Mitra).

These are deliberately separate from the internal serializers (StorySerializer,
ChatSessionSerializer): an external app must only ever see the fields listed
here. Fields are always named explicitly, never '__all__', so a new model
field is not exposed to external apps by accident.

Response contract: integration guide section 6 and
.claude/work/saathi-integration/plan/T04-session-progress-api.md.
"""
import re
from urllib.parse import urlparse

from django.conf import settings
from rest_framework import serializers

from chatbot.models import (
    REFERENCE_FROM_MITRA,
    ChatSession,
    ChatStatus,
    Story,
    StoryLanguageChoices,
    StoryMedia,
)

# reference_from names the external app that created the session (e.g. "saathi").
# Kept short and simple so report values stay clean.
REFERENCE_FROM_PATTERN = re.compile(r"^[a-z0-9_-]{1,50}$")


class ExternalChatSessionCreateSerializer(serializers.Serializer):
    """
    Validates the body of POST /api/external/create-chat-session/.

    Field-level checks only. The flow lookup and the language check against
    flow.languages need the database, so the view does them.
    """

    flow_route = serializers.CharField(allow_blank=False, trim_whitespace=True)
    context = serializers.JSONField()
    return_url = serializers.CharField(allow_blank=False, trim_whitespace=True)
    reference_from = serializers.CharField(allow_blank=False, trim_whitespace=True)
    language = serializers.CharField(required=False, allow_blank=False, trim_whitespace=True)

    def validate_context(self, value):
        if not isinstance(value, dict):
            raise serializers.ValidationError("context must be a JSON object")
        return value

    def validate_return_url(self, value):
        # https only in production. http is allowed only when DEBUG is on (local/dev).
        allowed_schemes = {"https", "http"} if settings.DEBUG else {"https"}
        try:
            parsed = urlparse(value)
        except ValueError:
            # e.g. "https://[" (malformed IPv6 host) raises instead of parsing.
            parsed = None
        if parsed is None or parsed.scheme not in allowed_schemes or not parsed.netloc:
            raise serializers.ValidationError(
                f"return_url must be an absolute URL with scheme {' or '.join(sorted(allowed_schemes))}"
            )
        return value

    def validate_reference_from(self, value):
        # Stored lowercased by LowercaseCharField; normalise first so the
        # checks below see the value that will be saved.
        value = value.strip().lower()
        if not REFERENCE_FROM_PATTERN.match(value):
            raise serializers.ValidationError(
                "reference_from must be 1-50 characters of a-z, 0-9, '_' or '-'"
            )
        if value == REFERENCE_FROM_MITRA:
            raise serializers.ValidationError(
                f"reference_from cannot be '{REFERENCE_FROM_MITRA}'"
            )
        return value

    def validate_language(self, value):
        if value not in StoryLanguageChoices.values:
            raise serializers.ValidationError(f"Unsupported language '{value}'")
        return value


class ExternalChatSessionResponseSerializer(serializers.ModelSerializer):
    class Meta:
        model = ChatSession
        fields = ("session", "created_at", "updated_at")




class ExternalStoryMediaSerializer(serializers.ModelSerializer):
    """One file attached to a story (an image, or the story PDF)."""

    # Public, directly downloadable URL (storage base URL + file path, or the
    # stored file_url). The raw `file` field is not exposed.
    url = serializers.SerializerMethodField()

    class Meta:
        model = StoryMedia
        fields = ("id", "name", "media_type", "url", "include_in_story", "created_at")

    def get_url(self, media):
        return media.get_public_url()


class ExternalStorySerializer(serializers.ModelSerializer):
    """
    The story generated from the chat.

    Internal fields (validation_logs, other_params, author, ...) are left out on
    purpose. `media` lists every file of the story, including the story PDF
    (media_type "application/pdf"), which has include_in_story=False.
    """

    media = serializers.SerializerMethodField()

    class Meta:
        model = Story
        fields = (
            "id", "title", "content", "blurb", "summary", "language", "stage",
            "created_at", "updated_at", "media",
        )

    def get_media(self, story):
        # Uses the prefetched `story_media` (see the view), so sorting here
        # does not trigger another query.
        media = sorted(story.story_media.all(), key=lambda item: item.created_at)
        return ExternalStoryMediaSerializer(media, many=True).data


class ExternalChatSessionProgressSerializer(serializers.ModelSerializer):
    """
    Progress of a chat session created by an external app, plus its story.

    Values that are not plain session columns are worked out by the view and
    passed in through the serializer context:
      - "story":                  Story instance or None
      - "story_pdf_url":          str or None
      - "is_story_pdf_generated": bool
    """

    is_completed = serializers.SerializerMethodField()
    is_story_pdf_generated = serializers.SerializerMethodField()
    story_pdf_url = serializers.SerializerMethodField()
    # External sessions store the flow route in session_type (set by the
    # create-session API), so it is returned under its public name.
    flow_route = serializers.CharField(source="session_type", allow_null=True)
    story = serializers.SerializerMethodField()

    class Meta:
        model = ChatSession
        fields = (
            "session", "session_status", "is_completed",
            "is_story_pdf_generated", "story_pdf_url",
            "flow_route", "language", "created_at", "updated_at", "story",
        )

    def get_is_completed(self, chat_session):
        return chat_session.session_status == ChatStatus.COMPLETED

    def get_is_story_pdf_generated(self, chat_session):
        return bool(self.context.get("is_story_pdf_generated"))

    def get_story_pdf_url(self, chat_session):
        return self.context.get("story_pdf_url")

    def get_story(self, chat_session):
        story = self.context.get("story")
        if story is None:
            # No story yet: the chat is still running or story generation
            # has not finished. The external app keeps polling.
            return None
        return ExternalStorySerializer(story).data
