import re
from urllib.parse import urlparse

from django.conf import settings
from rest_framework import serializers

from chatbot.models import ChatSession, REFERENCE_FROM_MITRA, StoryLanguageChoices

# reference_from names the external app that created the session (e.g. "saathi").
# Kept short and simple so report values stay clean.
REFERENCE_FROM_PATTERN = re.compile(r"^[a-z0-9_-]{1,50}$")


class ExternalChatSessionCreateSerializer(serializers.Serializer):
    """
    Validates the body of POST /api/external/chat-session/.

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
        parsed = urlparse(value)
        if parsed.scheme not in allowed_schemes or not parsed.netloc:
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
