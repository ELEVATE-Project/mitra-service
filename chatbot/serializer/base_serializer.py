from rest_framework import serializers
from chatbot.models import ChatSession
from chatbot.models.profile_models import Profile
from chatbot.models.company_models import Voice


class VoiceSerializer(serializers.ModelSerializer):
    class Meta:
        model = Voice
        fields = '__all__'


class ChatSessionSerializer(serializers.ModelSerializer):
    phone = serializers.CharField(write_only=True)
    company_slug = serializers.CharField(write_only=True)

    class Meta:
        model = ChatSession
        fields = '__all__'
        # reference_from is returned in responses but can't be set or changed
        # through this API (/api/chatsession/ is open to guests). Only server
        # code sets it, once, when the session is created; otherwise it is "mitra".
        read_only_fields = ('reference_from',)

    def create(self, validated_data):
        phone = validated_data.pop('phone', None)
        company_slug = validated_data.pop('company_slug', None)
        if phone and company_slug:
            try:
                profile = Profile.objects.get(phone=phone, company__slug=company_slug)
            except Profile.DoesNotExist:
                raise serializers.ValidationError("Profile does not exist.")
            validated_data['profile'] = profile
        return super().create(validated_data)
