from rest_framework import serializers
from chatbot.models import ChatSession
from chatbot.models.company_models import Voice


class VoiceSerializer(serializers.ModelSerializer):
    class Meta:
        model = Voice
        fields = '__all__'


class ChatSessionSerializer(serializers.ModelSerializer):
    """Read-only: used only by the GET-only /api/chatsession/ routes (open to guests)."""

    class Meta:
        model = ChatSession
        fields = '__all__'
