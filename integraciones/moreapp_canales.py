# coding: utf-8
"""Canales de entrada MoreApp: webhook (rápido), API (~25s / Traer ahora) y FTPS.

Cada función es el único punto de entrada que deben usar las vistas y el cron.
La lógica pesada ya vive en reader / api_ingest / media; aquí solo se orquesta.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, Optional

from django.conf import settings
from django.http import JsonResponse

logger = logging.getLogger(__name__)


def procesar_webhook_moreapp(request) -> JsonResponse:
    """POST /api/moreapp-webhook/: auth + persistir PENDIENTE/CON_ADVERTENCIA + 200 rápido.

    No llama a la API REST ni aplica inventario/ficha. Si el evento solo trae el id,
    responde aceptado y deja que el ciclo API (~25s) complete el informe.
    """
    from integraciones import moreapp_webhook as wh
    from integraciones.reader import procesar_payload_moreapp

    ok_auth, status_auth, msg_auth = wh.evaluar_autorizacion_webhook(request)
    if not ok_auth:
        return JsonResponse({'success': False, 'error': msg_auth}, status=status_auth)

    try:
        data = json.loads(request.body or b'{}')
    except (TypeError, ValueError, json.JSONDecodeError):
        return JsonResponse({'success': False, 'error': 'Formato JSON inválido'}, status=400)

    if not isinstance(data, dict):
        return JsonResponse({'success': False, 'error': 'Payload no es un objeto JSON'}, status=400)

    submission = wh.extraer_submission_del_evento(data)
    if submission is None:
        evento = str(data.get('type') or data.get('event') or '').strip()
        if evento and not evento.startswith('submission.'):
            return JsonResponse(
                {'success': True, 'ignored': True, 'message': 'Evento ignorado: %s' % evento},
                status=200,
            )
        sid = wh._id_submission(data)
        if not sid:
            return JsonResponse(
                {'success': False, 'error': 'Payload sin submission usable'},
                status=422,
            )
        # Respuesta rápida: sin fetch a la API (evita timeout de MoreApp).
        return JsonResponse(
            {
                'success': True,
                'deferred': True,
                'submission_id': sid,
                'message': (
                    'Evento aceptado sin payload completo; '
                    'el ciclo API completará el informe'
                ),
            },
            status=200,
        )

    sid = str(submission.get('id') or '').strip()
    logger.info('Webhook MoreApp rápido submission_id=%s', sid)

    # Solo persistir cola de validación; sin operativo ni descarga remota.
    res = procesar_payload_moreapp(
        submission,
        ruta_context='webhook',
        aplicar_operativo=False,
        materializar_media=False,
    )
    ok = res.get('resultado') in ('nuevo', 'duplicado', 'eliminado')
    return JsonResponse(
        {
            'success': ok,
            'resultado': res.get('resultado'),
            'submission_id': res.get('submission_id') or sid,
            'alerta': bool(res.get('alerta')),
            'message': res.get('mensaje', ''),
            'origen': 'webhook_rapido',
        },
        status=200 if ok else 400,
    )


def sincronizar_informes_api(*, force: bool = False, pasadas: int = 1) -> Dict[str, Any]:
    """Consulta API MoreApp, persiste informes nuevos y materializa evidencias en Media.

    Usar desde el ciclo ~25s y desde el botón «Traer ahora».
    """
    from integraciones.moreapp_api_ingest import traer_informes_recientes

    stats = traer_informes_recientes(force=force, pasadas=pasadas) or {}
    # La materialización de fotos gridfs→MEDIA ocurre dentro de procesar_payload
    # cuando materializar_media=True (ingest_submission_items).
    try:
        from web.moreapp_ops import registrar_resultado_sync

        nuevos = int(stats.get('nuevos') or 0)
        errores = int(stats.get('errores') or 0)
        # #region agent log
        try:
            import json as _json, time as _time
            with open(r'c:\Users\DelcoChile TI\Desktop\APPS PROG\DELCO_INVT\.cursor\debug-7618a8.log', 'a', encoding='utf-8') as _f:
                _f.write(_json.dumps({'sessionId': '7618a8', 'hypothesisId': 'H3', 'location': 'moreapp_canales.sincronizar_informes_api', 'message': 'api sync terminal', 'data': {'nuevos': nuevos, 'errores': errores, 'omitidos': int(stats.get('omitidos') or 0), 'force': bool(force), 'formularios': int(stats.get('formularios') or 0)}, 'timestamp': int(_time.time() * 1000), 'runId': 'verify-recepcion'}) + '\n')
        except Exception:
            pass
        # #endregion
        # Siempre cerrar ciclo → ok|error (si no, queda corriendo y el poll no termina).
        registrar_resultado_sync(
            {
                'nuevos': nuevos,
                'duplicados': int(stats.get('omitidos') or 0),
                'alertas': 0,
                'errores': errores,
                'omitidos': int(stats.get('omitidos') or 0),
                'carpetas_revisadas': int(stats.get('formularios') or 0),
                'modo': 'api',
            },
            origen='api_ingest',
        )
    except Exception:
        logger.exception('No se pudo registrar estado sync API MoreApp')
    return stats


def sincronizar_ftps_carpetas(
    *,
    origen: str = 'manual_web',
    base_dir: Optional[str] = None,
    dry_run: bool = False,
    reprocesar_duplicados: Optional[bool] = None,
    max_archivos: Optional[int] = None,
    max_segundos: Optional[float] = None,
    registrar_ops: bool = True,
) -> Dict[str, Any]:
    """Lee carpetas del FTPS externo / registros (no es la API REST de MoreApp).

    Origen de red distinto al webhook/API: fallos de FTPS no implican caída de
    api.moreapp.com. Misma lógica para autosync, botón Sync y management.
    """
    from integraciones.reader import leer_carpetas
    from web.moreapp_ops import marcar_sync_estado, registrar_resultado_sync

    if registrar_ops and not dry_run:
        marcar_sync_estado('corriendo', origen=origen)

    try:
        if max_segundos is None:
            max_segundos = getattr(settings, 'MOREAPP_WEB_SYNC_MAX_SEGUNDOS', 35)
        if max_archivos is None:
            max_archivos = getattr(settings, 'MOREAPP_WEB_SYNC_MAX_ARCHIVOS', 60)
        if reprocesar_duplicados is None:
            skip_dup = getattr(settings, 'MOREAPP_WEB_SKIP_DUPLICATE_REPROCESS', True)
            reprocesar_duplicados = not skip_dup

        stats = leer_carpetas(
            base_dir=base_dir,
            dry_run=dry_run,
            reprocesar_duplicados=reprocesar_duplicados,
            max_archivos=max_archivos,
            max_segundos=max_segundos,
        )
    except Exception as exc:
        if registrar_ops and not dry_run:
            marcar_sync_estado('error', origen=origen, error=str(exc)[:4000])
        raise

    if registrar_ops and not dry_run and isinstance(stats, dict):
        registrar_resultado_sync(stats, origen=origen)
    return stats if isinstance(stats, dict) else {}
