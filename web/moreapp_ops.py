"""Estado operativo MoreApp para UI y cron (Puntos PDF 6 y 8).

Persiste el resumen de sync en BD (MoreAppSyncControl) y refleja en cache
para lecturas rápidas en el mismo worker.
"""

from __future__ import annotations

import os
from typing import Any, Dict, Optional

from django.conf import settings
from django.core.cache import cache
from django.utils import timezone
from django.utils.dateparse import parse_datetime

CACHE_LAST_SYNC = 'moreapp:last_sync_status'

_ORIGEN_AMIGABLE = {
    'manual_web': 'desde esta pantalla',
    'manual': 'manual',
    'cron': 'automática del servidor',
    'auto': 'automática al navegar',
    'comando': 'desde el servidor',
    'api_ingest': 'vía API MoreApp',
    'webhook': 'vía webhook',
}


def _payload_desde_control(ctrl) -> Dict[str, Any]:
    detalle = ctrl.detalle if isinstance(getattr(ctrl, 'detalle', None), dict) else {}
    ts = ''
    if getattr(ctrl, 'fecha_sync', None):
        ts = ctrl.fecha_sync.isoformat()
    return {
        'origen': str(getattr(ctrl, 'origen', '') or detalle.get('origen') or ''),
        'ts': ts or str(detalle.get('ts') or ''),
        'estado': str(getattr(ctrl, 'estado', '') or ''),
        'ultimo_error': str(getattr(ctrl, 'ultimo_error', '') or ''),
        'base_dir': str(detalle.get('base_dir') or ''),
        'nuevos': int(detalle.get('nuevos') or 0),
        'duplicados': int(detalle.get('duplicados') or 0),
        'alertas': int(detalle.get('alertas') or 0),
        'errores': int(detalle.get('errores') or 0),
        'omitidos': int(detalle.get('omitidos') or 0),
        'carpetas_revisadas': int(detalle.get('carpetas_revisadas') or 0),
        'incompleto': bool(detalle.get('incompleto')),
        'motivo_corte': str(detalle.get('motivo_corte') or ''),
        'modo': str(detalle.get('modo') or ''),
    }


def _leer_ultimo_sync() -> Dict[str, Any]:
    """Preferir BD; si no hay fila, caer al cache (compatibilidad)."""
    try:
        from integraciones.models import MoreAppSyncControl

        ctrl = MoreAppSyncControl.objects.filter(clave=MoreAppSyncControl.CLAVE_DEFAULT).first()
        if ctrl is not None:
            return _payload_desde_control(ctrl)
    except Exception:
        pass
    cached = cache.get(CACHE_LAST_SYNC)
    return cached if isinstance(cached, dict) else {}


def marcar_sync_estado(
    estado: str,
    *,
    origen: str = '',
    error: str = '',
) -> None:
    """Marca en_cola / corriendo / error sin cerrar un ciclo completo de stats."""
    from integraciones.models import MoreAppSyncControl

    estado = (estado or '').strip().lower()
    permitidos = {
        MoreAppSyncControl.ESTADO_EN_COLA,
        MoreAppSyncControl.ESTADO_CORRIENDO,
        MoreAppSyncControl.ESTADO_OK,
        MoreAppSyncControl.ESTADO_ERROR,
    }
    if estado not in permitidos:
        return

    ahora = timezone.now()
    try:
        ctrl, _created = MoreAppSyncControl.objects.get_or_create(
            clave=MoreAppSyncControl.CLAVE_DEFAULT,
            defaults={
                'estado': estado,
                'origen': origen or '',
                'fecha_sync': ahora,
                'ultimo_error': (error or '')[:4000],
                'detalle': {},
            },
        )
        if not _created:
            ctrl.estado = estado
            if origen:
                ctrl.origen = origen
            ctrl.fecha_sync = ahora
            if error or estado == MoreAppSyncControl.ESTADO_ERROR:
                ctrl.ultimo_error = (error or '')[:4000]
            elif estado != MoreAppSyncControl.ESTADO_ERROR:
                ctrl.ultimo_error = ''
            ctrl.save(
                update_fields=[
                    'estado',
                    'origen',
                    'fecha_sync',
                    'ultimo_error',
                    'actualizado_en',
                ]
            )
        cache.set(CACHE_LAST_SYNC, _payload_desde_control(ctrl), timeout=60 * 60 * 24 * 14)
    except Exception:
        # No tumbar sync por fallo de control; cache como respaldo suave.
        cached = cache.get(CACHE_LAST_SYNC)
        prev = dict(cached) if isinstance(cached, dict) else {}
        prev.update({
            'estado': estado,
            'origen': origen or prev.get('origen') or '',
            'ts': ahora.isoformat(),
            'ultimo_error': (error or '')[:4000] if error or estado == 'error' else '',
        })
        cache.set(CACHE_LAST_SYNC, prev, timeout=60 * 60 * 24 * 14)


def registrar_resultado_sync(stats: Optional[Dict[str, Any]], origen: str = 'manual') -> None:
    """Guarda un resumen de la última sincronización (manual o cron) en BD + cache."""
    if not isinstance(stats, dict):
        return
    errores = int(stats.get('errores') or 0)
    estado = 'error' if errores > 0 else 'ok'
    mensaje_error = ''
    if errores > 0:
        detalle_err = stats.get('detalle') if isinstance(stats.get('detalle'), list) else []
        for item in detalle_err:
            if isinstance(item, dict) and str(item.get('resultado', '')).lower() == 'error':
                mensaje_error = str(item.get('mensaje') or '')[:4000]
                break
        if not mensaje_error:
            mensaje_error = 'Sync con %d error(es)' % errores

    payload = {
        'origen': origen,
        'ts': timezone.now().isoformat(),
        'estado': estado,
        'ultimo_error': mensaje_error,
        'base_dir': stats.get('base_dir') or '',
        'nuevos': int(stats.get('nuevos') or 0),
        'duplicados': int(stats.get('duplicados') or 0),
        'alertas': int(stats.get('alertas') or 0),
        'errores': errores,
        'omitidos': int(stats.get('omitidos') or 0),
        'carpetas_revisadas': int(stats.get('carpetas_revisadas') or 0),
        'incompleto': bool(stats.get('incompleto')),
        'motivo_corte': str(stats.get('motivo_corte') or ''),
        'modo': str(stats.get('modo') or ''),
    }
    cache.set(CACHE_LAST_SYNC, payload, timeout=60 * 60 * 24 * 14)

    try:
        from integraciones.models import MoreAppSyncControl

        ahora = timezone.now()
        detalle = {
            'base_dir': payload['base_dir'],
            'nuevos': payload['nuevos'],
            'duplicados': payload['duplicados'],
            'alertas': payload['alertas'],
            'errores': payload['errores'],
            'omitidos': payload['omitidos'],
            'carpetas_revisadas': payload['carpetas_revisadas'],
            'incompleto': payload['incompleto'],
            'motivo_corte': payload['motivo_corte'],
            'modo': payload['modo'],
            'ts': payload['ts'],
            'origen': origen,
        }
        ctrl, _created = MoreAppSyncControl.objects.get_or_create(
            clave=MoreAppSyncControl.CLAVE_DEFAULT,
            defaults={
                'estado': estado,
                'origen': origen,
                'fecha_sync': ahora,
                'ultimo_error': mensaje_error,
                'detalle': detalle,
            },
        )
        if not _created:
            # Conservar cola_pendiente / canal para no perder pedidos de otro canal.
            prev = ctrl.detalle if isinstance(ctrl.detalle, dict) else {}
            for clave in (
                'cola_pendiente',
                'pedido_canal',
                'canal_activo',
                'pedido_force',
                'pedido_origen',
            ):
                if clave in prev and clave not in detalle:
                    detalle[clave] = prev[clave]
            # #region agent log
            try:
                import json as _json, time as _time
                with open(r'c:\Users\DelcoChile TI\Desktop\APPS PROG\DELCO_INVT\.cursor\debug-7618a8.log', 'a', encoding='utf-8') as _f:
                    _f.write(_json.dumps({'sessionId': '7618a8', 'hypothesisId': 'H3', 'location': 'moreapp_ops.registrar_resultado_sync', 'message': 'preserve pending queue keys', 'data': {'kept_cola': isinstance(detalle.get('cola_pendiente'), list), 'cola_len': len(detalle.get('cola_pendiente') or []) if isinstance(detalle.get('cola_pendiente'), list) else 0, 'estado': estado}, 'timestamp': int(_time.time() * 1000), 'runId': 'post-fix'}) + '\n')
            except Exception:
                pass
            # #endregion
            ctrl.estado = estado
            ctrl.origen = origen
            ctrl.fecha_sync = ahora
            ctrl.ultimo_error = mensaje_error
            ctrl.detalle = detalle
            ctrl.save(
                update_fields=[
                    'estado',
                    'origen',
                    'fecha_sync',
                    'ultimo_error',
                    'detalle',
                    'actualizado_en',
                ]
            )
    except Exception:
        pass

    from web.moreapp_avisos import invalidar_caches_aviso_moreapp

    invalidar_caches_aviso_moreapp()
    for key in (
        'operacional:codigos_moreapp',
        'operacional:cliente_ids',
    ):
        cache.delete(key)


def _formato_fecha_local(iso_ts: str) -> str:
    if not iso_ts:
        return ''
    dt = parse_datetime(str(iso_ts))
    if dt is None:
        return str(iso_ts)
    if timezone.is_naive(dt):
        dt = timezone.make_aware(dt, timezone.get_current_timezone())
    else:
        dt = timezone.localtime(dt)
    return dt.strftime('%d/%m/%Y %H:%M')


def construir_ops_status_moreapp() -> Dict[str, Any]:
    """Snapshot amigable para el panel del listado MoreApp."""
    base = str(getattr(settings, 'MOREAPP_REGISTROS_DIR', '') or '')
    dir_existe = bool(base) and os.path.isdir(base)
    dir_legible = False
    if dir_existe:
        try:
            os.listdir(base)
            dir_legible = True
        except OSError:
            dir_legible = False

    if dir_existe and dir_legible:
        estado_carpeta = 'ok'
        estado_carpeta_texto = 'Listo para recibir informes de terreno'
    elif dir_existe:
        estado_carpeta = 'sin_lectura'
        estado_carpeta_texto = 'No se pueden leer los informes (avisar a soporte)'
    else:
        estado_carpeta = 'faltante'
        estado_carpeta_texto = 'Falta la carpeta de informes (avisar a soporte)'

    ultimo = _leer_ultimo_sync()
    origen_raw = str(ultimo.get('origen') or '')
    origen_texto = _ORIGEN_AMIGABLE.get(origen_raw, 'del sistema')
    ts_texto = _formato_fecha_local(str(ultimo.get('ts') or ''))

    ultimo_registro = None
    try:
        from ordenes_trabajo.models import IntegracionMoreApp
        from web.validacion_informes import fecha_envio_moreapp

        # Entre los más recién llegados, mostrar el de envío más reciente
        # (no el último en llegar al sistema: un histórico puede llegar tarde).
        candidatos = list(
            IntegracionMoreApp.objects.filter(eliminado=False)
            .order_by('-fecha_recepcion')
            .only(
                'id',
                'fecha_recepcion',
                'nombre_formulario',
                'numero_correlativo',
                'datos_recibidos',
            )[:50]
        )
        reg = None
        envio = None
        for cand in candidatos:
            cand_envio = fecha_envio_moreapp(cand)
            if cand_envio is None:
                if reg is None:
                    reg = cand
                continue
            if envio is None or cand_envio > envio:
                reg = cand
                envio = cand_envio
        if reg is not None:
            llegada = reg.fecha_recepcion
            envio_local = timezone.localtime(envio) if envio is not None else None
            llegada_local = timezone.localtime(llegada) if llegada is not None else None
            ultimo_registro = {
                'id': reg.pk,
                'fecha': (llegada.isoformat() if llegada else ''),
                'fecha_texto': (
                    llegada_local.strftime('%d/%m/%Y %H:%M') if llegada_local else ''
                ),
                'fecha_envio': envio.isoformat() if envio is not None else '',
                'fecha_envio_texto': (
                    envio_local.strftime('%d/%m/%Y %H:%M') if envio_local else ''
                ),
                'formulario': reg.nombre_formulario or '',
                'correlativo': reg.numero_correlativo,
            }
    except Exception:
        ultimo_registro = None

    sync_estado = str(ultimo.get('estado') or '')
    from integraciones.models import MoreAppSyncControl

    sync_fase = MoreAppSyncControl.clasificar_estado(sync_estado)
    # Textos para operador / poll: no confundir reposo (ok|error) con «idle».
    _fase_texto = {
        'espera': 'En espera / reintento (en_cola)',
        'curso': 'Sincronizando (corriendo)',
        'exito': 'Última sync OK (reposo)',
        'fallo': 'Última sync con error (reposo)',
        'desconocido': 'Estado de sync desconocido',
    }

    return {
        'base_dir': base,
        'dir_existe': dir_existe,
        'dir_legible': dir_legible,
        'estado_carpeta': estado_carpeta,
        'estado_carpeta_texto': estado_carpeta_texto,
        'auto_sync_enabled': bool(getattr(settings, 'MOREAPP_AUTO_SYNC_ENABLED', False)),
        'max_segundos': int(getattr(settings, 'MOREAPP_WEB_SYNC_MAX_SEGUNDOS', 30) or 30),
        'max_archivos': int(getattr(settings, 'MOREAPP_WEB_SYNC_MAX_ARCHIVOS', 40) or 40),
        # Mantener en 0: no reiniciar la página completa; sync vía API/AJAX.
        'auto_refresh_seconds': int(getattr(settings, 'MOREAPP_AUTO_REFRESH_SECONDS', 0) or 0),
        'ultimo_sync': ultimo,
        'ultimo_sync_origen_texto': origen_texto,
        'ultimo_sync_fecha_texto': ts_texto,
        'sync_estado': sync_estado,
        'sync_fase': sync_fase,
        'sync_fase_texto': _fase_texto.get(sync_fase, _fase_texto['desconocido']),
        'sync_activo': MoreAppSyncControl.es_activo(sync_estado),
        'sync_final': MoreAppSyncControl.es_terminal(sync_estado),
        'sync_ok': sync_estado == MoreAppSyncControl.ESTADO_OK,
        'sync_error': sync_estado == MoreAppSyncControl.ESTADO_ERROR,
        'sync_ultimo_error': str(ultimo.get('ultimo_error') or ''),
        'ultimo_registro': ultimo_registro,
    }
