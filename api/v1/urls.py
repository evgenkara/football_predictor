from django.urls import include, path

from .views import ApiRootView, HealthView


app_name = 'v1'

urlpatterns = [
    path('', ApiRootView.as_view(), name='root'),
    path('health/', HealthView.as_view(), name='health'),
    path('', include('api.v1.football.urls')),
]
