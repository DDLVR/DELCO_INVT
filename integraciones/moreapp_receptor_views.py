# coding: utf-8
"""Endpoints internos del receptor MoreApp (protegidos con X-Internal-Token)."""

from __future__ import annotations

import logging

from django.conf import settings
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_http_methods

from integraciones.internal_auth import require_internal_token
from integraciones.moreapp_disparo import (
    CANAL_API,
    CANAL_FTPS,
    ejecutar_canal_reclamado,
    reclamar_pedido_urgente,
)

logger = logging.getLogger(__name__)


@csrf_exempt
@require_GET
@require_internal_token
def internal_moreapp_health(request):
    """Salud del canal receptor (misma MySQL / Media / Evidencias que la web)."""
    from integraciones.moreapp_resilience import verificar_storage_compartido
    from web.moreapp_ops import construir_ops_status_moreapp

    ops = construir_ops_status_moreapp()
    storage = verificar_storage_compartido()
    return JsonResponse(
        {
            'ok': bool(storage.get('ok')),
            'receptor_enabled': bool(getattr(settings, 'MOREAPP_RECEPTOR_ENABLED', False)),
            'api_enabled': bool(getattr(settings, 'MOREAPP_API_ENABLED', False)),
            'sync_estado': ops.get('sync_estado') or '',
            'ultimo_sync_fecha_texto': ops.get('ultimo_sync_fecha_texto') or '',
            'media_root': str(getattr(settings, 'MEDIA_ROOT', '') or ''),
            'evidencias_root': str(getattr(settings, 'EVIDENCIAS_ROOT', '') or ''),
            'storage': storage,
        }
    )


def _responder_canal(canal: str, *, force: bool = False):
    """Reclama en_cola→corriendo y ejecuta una sola vez (evita descargas duplicadas)."""
    pedido = reclamar_pedido_urgente(canal)
    if pedido is None:
        return JsonResponse(
            {
                'success': True,
                'canal': canal,
                'skipped': True,
                'motivo': 'sin_pedido_o_otro_canal',
            }
        )
    if pedido.get('ya_corriendo'):
        return JsonResponse(
            {
                'success': True,
                'canal': canal,
                'sincronizando': True,
                'ya_corriendo': True,
            }
        )
    # Asegurar flags del pedido reclamado
    pedido['force'] = bool(force or pedido.get('force'))
    resultado = ejecutar_canal_reclamado(pedido)
    stats = resultado.get('stats') if isinstance(resultado.get('stats'), dict) else {}
    return JsonResponse(
        {
            'success': bool(resultado.get('ok', True)),
            'canal': canal,
            'nuevos': int(stats.get('nuevos') or 0),
            'omitidos': int(stats.get('omitidos') or stats.get('duplicados') or 0),
            'errores': int(stats.get('errores') or 0),
            'duplicados': int(stats.get('duplicados') or 0),
            'incompleto': bool(stats.get('incompleto')),
            'force': bool(pedido.get('force')),
        },
        status=200 if resultado.get('ok', True) else 500,
    )


@csrf_exempt
@require_http_methods(['POST'])
@require_internal_token
def internal_moreapp_sync_api(request):
    """Dispara consulta API MoreApp (claim atómico; no duplica si ya corre)."""
    force = str(request.GET.get('force') or request.POST.get('force') or '').strip().lower() in (
        '1',
        'true',
        'yes',
        'on',
    )
    try:
        return _responder_canal(CANAL_API, force=force)
    except Exception:
        logger.exception('internal sync-api falló')
        return JsonResponse({'success': False, 'error': 'Error al sincronizar API'}, status=500)


@csrf_exempt
@require_http_methods(['POST'])
@require_internal_token
def internal_moreapp_sync_ftps(request):
    """Dispara lectura FTPS (claim atómico; no duplica si ya corre)."""
    try:
        return _responder_canal(CANAL_FTPS, force=False)
    except Exception:
        logger.exception('internal sync-ftps falló')
        return JsonResponse({'success': False, 'error': 'Error al sincronizar FTPS'}, status=500)
