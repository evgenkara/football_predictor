from rest_framework.response import Response
from rest_framework.views import APIView

from .serializers import ApiRootSerializer, HealthSerializer


class ApiRootView(APIView):
    def get(self, request):
        data = {
            'name': 'Magicscore API',
            'version': 'v1',
            'status': 'ok',
        }
        return Response(ApiRootSerializer(data).data)


class HealthView(APIView):
    def get(self, request):
        data = {
            'status': 'ok',
            'service': 'magicscore-api',
            'api_version': 'v1',
        }
        return Response(HealthSerializer(data).data)
