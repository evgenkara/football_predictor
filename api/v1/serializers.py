from rest_framework import serializers


class ApiRootSerializer(serializers.Serializer):
    name = serializers.CharField(read_only=True)
    version = serializers.CharField(read_only=True)
    status = serializers.CharField(read_only=True)


class HealthSerializer(serializers.Serializer):
    status = serializers.CharField(read_only=True)
    service = serializers.CharField(read_only=True)
    api_version = serializers.CharField(read_only=True)
