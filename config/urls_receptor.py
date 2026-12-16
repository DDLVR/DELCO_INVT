"""URLconf mínimo del proceso receptor (webhook + sync internos)."""

from django.urls import path

from integraciones.moreapp_receptor_views import (
    internal_moreapp_health,
    internal_moreapp_sync_api,
    internal_moreapp_sync_ftps,
)
from web.views import movimientos_importar_moreapp_webhook

urlpatterns = [
    path('api/moreapp-webhook/', movimientos_importar_moreapp_webhook, name='receptor_webhook_moreapp'),
    path('api/internal/moreapp/health/', internal_moreapp_health, name='internal_moreapp_health'),
    path('api/internal/moreapp/sync-api/', internal_moreapp_sync_api, name='internal_moreapp_sync_api'),
    path('api/internal/moreapp/sync-ftps/', internal_moreapp_sync_ftps, name='internal_moreapp_sync_ftps'),
]
