# coding: utf-8
"""Disparo urgente de sync desde la web (no bloquea Passenger).

Flujo sólido:
1. Persistir en_cola en MySQL (o reutilizar si ya hay en_cola/corriendo del canal).
2. Aviso rápido ≤1.5s al receptor (X-Internal-Token); si falla, el pedido queda.
3. El receptor reclama en_cola → corriendo con lock y ejecuta una sola vez.
4. corriendo antiguos se recuperan a en_cola (reintentables).

Respaldo obligatorio: aunque el aviso ≤1.5s falle o el receptor se esté
reiniciando, los ciclos periódicos API (~25s) y FTPS externo también revisan
MoreAppSyncControl (reclamar_pedido_urgente) y ejecutan lo que esté en_cola.
Estados: en_cola (espera/reintento) → corriendo → ok|error (reposo terminal).
No existe «idle»: el reposo es ok (éxito) o error (fallo).
"""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from datetime import timedelta
from typing import Any, Dict, Optional, Tuple
from urllib.parse import urlencode

from django.conf import settings
from django.db import transaction
from django.utils import timezone

logger = logging.getLogger(__name__)

CANAL_API = 'api'
CANAL_FTPS = 'ftps'


def _timeout_corto() -> float:
    try:
        valor = float(getattr(settings, 'MOREAPP_DISPARO_TIMEOUT_SECONDS', 1.5) or 1.5)
    except (TypeError, ValueError):
        valor = 1.5
    return max(0.5, min(valor, 2.5))


def _stale_seconds() -> int:
    try:
        valor = int(getattr(settings, 'MOREAPP_SYNC_STALE_SECONDS', 900) or 900)
    except (TypeError, ValueError):
        valor = 900
    return max(120, valor)


def poll_config_ui() -> Dict[str, int]:
    """Intervalo y tope del poll «Sincronizando…» en la web."""
    try:
        intervalo = int(getattr(settings, 'MOREAPP_SYNC_POLL_INTERVAL_MS', 2500) or 2500)
    except (TypeError, ValueError):
        intervalo = 2500
    try:
        max_seg = int(getattr(settings, 'MOREAPP_SYNC_POLL_MAX_SECONDS', 90) or 90)
    except (TypeError, ValueError):
        max_seg = 90
    intervalo = max(1500, min(intervalo, 5000))
    max_seg = max(30, min(max_seg, 180))
    return {
        'interval_ms': intervalo,
        'max_seconds': max_seg,
        'max_ticks': max(1, int((max_seg * 1000) / intervalo)),
    }


def _url_receptor(canal: str, *, force: bool = False) -> str:
    base = str(getattr(settings, 'MOREAPP_RECEPTOR_INTERNAL_URL', '') or '').rstrip('/')
    if not base:
        host = str(getattr(settings, 'MOREAPP_RECEPTOR_HTTP_HOST', '127.0.0.1') or '127.0.0.1')
        port = int(getattr(settings, 'MOREAPP_RECEPTOR_HTTP_PORT', 8765) or 8765)
        base = 'http://%s:%s' % (host, port)
    path = '/api/internal/moreapp/sync-api/' if canal == CANAL_API else '/api/internal/moreapp/sync-ftps/'
    query = urlencode({'force': '1'} if force and canal == CANAL_API else {})
    return '%s%s%s' % (base, path, ('?' + query) if query else '')


def _ctrl_get_or_create():
    from integraciones.models import MoreAppSyncControl

    ctrl, _ = MoreAppSyncControl.objects.get_or_create(
        clave=MoreAppSyncControl.CLAVE_DEFAULT,
        defaults={
            'estado': MoreAppSyncControl.ESTADO_OK,
            'detalle': {},
        },
    )
    return ctrl


def _canal_activo(ctrl) -> str:
    detalle = ctrl.detalle if isinstance(getattr(ctrl, 'detalle', None), dict) else {}
    canal = str(detalle.get('pedido_canal') or detalle.get('canal_activo') or '').strip().lower()
    return canal if canal in (CANAL_API, CANAL_FTPS) else ''


def _refrescar_cache(ctrl) -> None:
    from web.moreapp_ops import CACHE_LAST_SYNC, _payload_desde_control
    from django.core.cache import cache

    cache.set(CACHE_LAST_SYNC, _payload_desde_control(ctrl), timeout=60 * 60 * 24 * 14)


def recuperar_corriendo_trabados(*, stale_seconds: Optional[int] = None) -> Optional[Dict[str, Any]]:
    """Si corriendo lleva demasiado sin avance → vuelve a en_cola (reintentable).

    ``stale_seconds`` más bajo (p. ej. al forzar Traer ahora) evita quedar
    atrapado en corriendo tras un ciclo que no cerró a ok/error.
    """
    from integraciones.models import MoreAppSyncControl

    tope = _stale_seconds() if stale_seconds is None else max(15, int(stale_seconds))
    limite = timezone.now() - timedelta(seconds=tope)
    with transaction.atomic():
        ctrl = (
            MoreAppSyncControl.objects.select_for_update()
            .filter(clave=MoreAppSyncControl.CLAVE_DEFAULT)
            .first()
        )
        if ctrl is None:
            return None
        if ctrl.estado != MoreAppSyncControl.ESTADO_CORRIENDO:
            return None
        marca = ctrl.actualizado_en or ctrl.fecha_sync
        if marca is None or marca > limite:
            return None
        detalle = dict(ctrl.detalle) if isinstance(ctrl.detalle, dict) else {}
        canal = _canal_activo(ctrl) or CANAL_API
        detalle.update({
            'pedido_canal': canal,
            'canal_activo': canal,
            'reintento_por_corte': True,
            'corte_en': timezone.now().isoformat(),
            'corte_desde': marca.isoformat() if hasattr(marca, 'isoformat') else str(marca),
        })
        ctrl.estado = MoreAppSyncControl.ESTADO_EN_COLA
        ctrl.ultimo_error = (
            'Sync interrumpida (proceso reiniciado o sin avance). Reencolada para reintento.'
        )[:4000]
        ctrl.detalle = detalle
        ctrl.fecha_sync = timezone.now()
        ctrl.save(update_fields=['estado', 'ultimo_error', 'detalle', 'fecha_sync', 'actualizado_en'])
        _refrescar_cache(ctrl)
        logger.warning('MoreApp sync: corriendo trabado → en_cola (canal=%s)', canal)
        return {'canal': canal, 'recuperado': True}


def _registrar_o_reutilizar_pedido(
    canal: str,
    *,
    origen: str,
    force: bool,
) -> Tuple[str, Dict[str, Any]]:
    """Persiste en_cola o reutiliza pedido activo del mismo canal.

    Returns:
        (accion, info) donde accion es 'nuevo' | 'reutilizado'.
    """
    from integraciones.models import MoreAppSyncControl

    with transaction.atomic():
        ctrl = (
            MoreAppSyncControl.objects.select_for_update()
            .filter(clave=MoreAppSyncControl.CLAVE_DEFAULT)
            .first()
        )
        if ctrl is None:
            ctrl = MoreAppSyncControl.objects.create(
                clave=MoreAppSyncControl.CLAVE_DEFAULT,
                estado=MoreAppSyncControl.ESTADO_EN_COLA,
                origen=origen,
                fecha_sync=timezone.now(),
                detalle={
                    'pedido_canal': canal,
                    'pedido_force': bool(force),
                    'pedido_origen': origen,
                    'canal_activo': canal,
                },
            )
            _refrescar_cache(ctrl)
            return 'nuevo', {'estado': ctrl.estado, 'canal': canal}

        activo = ctrl.estado in (
            MoreAppSyncControl.ESTADO_EN_COLA,
            MoreAppSyncControl.ESTADO_CORRIENDO,
        )
        canal_actual = _canal_activo(ctrl)
        if activo and canal_actual == canal:
            # Mismo canal ya en curso: no relanzar descarga.
            detalle = dict(ctrl.detalle) if isinstance(ctrl.detalle, dict) else {}
            if force and not detalle.get('pedido_force'):
                detalle['pedido_force'] = True
                ctrl.detalle = detalle
                ctrl.save(update_fields=['detalle', 'actualizado_en'])
                _refrescar_cache(ctrl)
            return 'reutilizado', {
                'estado': ctrl.estado,
                'canal': canal,
                'force': bool(detalle.get('pedido_force')),
            }

        if activo and canal_actual and canal_actual != canal:
            # Otro canal ocupado: encolar el pedido pendiente sin abortar el actual.
            detalle = dict(ctrl.detalle) if isinstance(ctrl.detalle, dict) else {}
            pendientes = detalle.get('cola_pendiente')
            if not isinstance(pendientes, list):
                pendientes = []
            ya = any(
                isinstance(p, dict) and str(p.get('canal') or '') == canal
                for p in pendientes
            )
            if not ya:
                pendientes.append({
                    'canal': canal,
                    'force': bool(force),
                    'origen': origen,
                })
                detalle['cola_pendiente'] = pendientes
                ctrl.detalle = detalle
                ctrl.save(update_fields=['detalle', 'actualizado_en'])
                _refrescar_cache(ctrl)
            return 'reutilizado', {
                'estado': ctrl.estado,
                'canal': canal_actual,
                'en_espera': canal,
                'motivo': 'otro_canal_ocupado',
            }

        detalle = dict(ctrl.detalle) if isinstance(ctrl.detalle, dict) else {}
        detalle.update({
            'pedido_canal': canal,
            'pedido_force': bool(force),
            'pedido_origen': origen,
            'canal_activo': canal,
            'reintento_por_corte': False,
        })
        ctrl.estado = MoreAppSyncControl.ESTADO_EN_COLA
        ctrl.origen = origen or ctrl.origen
        ctrl.fecha_sync = timezone.now()
        ctrl.ultimo_error = ''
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
        _refrescar_cache(ctrl)
        return 'nuevo', {'estado': ctrl.estado, 'canal': canal}


def reclamar_pedido_urgente(canal_esperado: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """Pasa en_cola → corriendo de forma atómica. None si no hay trabajo o ya corre."""
    from integraciones.models import MoreAppSyncControl

    recuperar_corriendo_trabados()

    with transaction.atomic():
        ctrl = (
            MoreAppSyncControl.objects.select_for_update()
            .filter(clave=MoreAppSyncControl.CLAVE_DEFAULT)
            .first()
        )
        if ctrl is None:
            return None

        if ctrl.estado == MoreAppSyncControl.ESTADO_CORRIENDO:
            canal = _canal_activo(ctrl)
            if canal_esperado and canal == canal_esperado:
                return {
                    'canal': canal,
                    'force': bool((ctrl.detalle or {}).get('pedido_force')),
                    'origen': ctrl.origen or 'manual_web',
                    'ya_corriendo': True,
                }
            return None

        if ctrl.estado != MoreAppSyncControl.ESTADO_EN_COLA:
            return None

        detalle = dict(ctrl.detalle) if isinstance(ctrl.detalle, dict) else {}
        canal = str(detalle.get('pedido_canal') or '').strip().lower()
        if canal not in (CANAL_API, CANAL_FTPS):
            canal = CANAL_API
        if canal_esperado and canal != canal_esperado:
            return None

        force = bool(detalle.get('pedido_force'))
        origen = str(detalle.get('pedido_origen') or ctrl.origen or 'manual_web')
        detalle['canal_activo'] = canal
        detalle['inicio_corrida'] = timezone.now().isoformat()
        ctrl.estado = MoreAppSyncControl.ESTADO_CORRIENDO
        ctrl.origen = origen
        ctrl.fecha_sync = timezone.now()
        ctrl.detalle = detalle
        ctrl.save(update_fields=['estado', 'origen', 'fecha_sync', 'detalle', 'actualizado_en'])
        _refrescar_cache(ctrl)
        return {'canal': canal, 'force': force, 'origen': origen, 'ya_corriendo': False}


def consumir_pedido_urgente() -> Optional[Dict[str, Any]]:
    """Compatibilidad: reclama el siguiente pedido en_cola."""
    return reclamar_pedido_urgente()


def promover_siguiente_pendiente() -> Optional[Dict[str, Any]]:
    """Tras terminar un canal, promueve cola_pendiente → en_cola si hay."""
    from integraciones.models import MoreAppSyncControl

    with transaction.atomic():
        ctrl = (
            MoreAppSyncControl.objects.select_for_update()
            .filter(clave=MoreAppSyncControl.CLAVE_DEFAULT)
            .first()
        )
        if ctrl is None:
            return None
        if ctrl.estado in (
            MoreAppSyncControl.ESTADO_EN_COLA,
            MoreAppSyncControl.ESTADO_CORRIENDO,
        ):
            return None
        detalle = dict(ctrl.detalle) if isinstance(ctrl.detalle, dict) else {}
        pendientes = detalle.get('cola_pendiente')
        if not isinstance(pendientes, list) or not pendientes:
            return None
        siguiente = pendientes.pop(0)
        if not isinstance(siguiente, dict):
            detalle['cola_pendiente'] = pendientes
            ctrl.detalle = detalle
            ctrl.save(update_fields=['detalle', 'actualizado_en'])
            return None
        canal = str(siguiente.get('canal') or '').strip().lower()
        if canal not in (CANAL_API, CANAL_FTPS):
            detalle['cola_pendiente'] = pendientes
            ctrl.detalle = detalle
            ctrl.save(update_fields=['detalle', 'actualizado_en'])
            return None
        detalle.update({
            'cola_pendiente': pendientes,
            'pedido_canal': canal,
            'pedido_force': bool(siguiente.get('force')),
            'pedido_origen': str(siguiente.get('origen') or 'manual_web'),
            'canal_activo': canal,
        })
        ctrl.estado = MoreAppSyncControl.ESTADO_EN_COLA
        ctrl.origen = str(siguiente.get('origen') or ctrl.origen or 'manual_web')
        ctrl.fecha_sync = timezone.now()
        ctrl.ultimo_error = ''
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
        _refrescar_cache(ctrl)
        return {'canal': canal, 'force': bool(siguiente.get('force')), 'origen': ctrl.origen}


def _intentar_http_receptor(canal: str, *, force: bool, timeout: float) -> Dict[str, Any]:
    token = str(getattr(settings, 'INTERNAL_API_TOKEN', '') or '').strip()
    if not token:
        return {'reached': False, 'reason': 'sin_token'}
    url = _url_receptor(canal, force=force)
    req = urllib.request.Request(
        url,
        data=b'{}',
        method='POST',
        headers={
            'Content-Type': 'application/json',
            'X-Internal-Token': token,
            'Accept': 'application/json',
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode('utf-8', errors='replace')
            try:
                body = json.loads(raw) if raw else {}
            except ValueError:
                body = {}
            return {'reached': True, 'status': getattr(resp, 'status', 200), 'body': body}
    except urllib.error.HTTPError as exc:
        return {'reached': True, 'status': exc.code, 'reason': str(exc)}
    except Exception as exc:
        logger.info('Receptor HTTP no alcanzó a responder a tiempo (%s): %s', url, exc)
        return {'reached': False, 'reason': str(exc)}


def _ejecutar_local(canal: str, *, force: bool, origen: str) -> None:
    from integraciones.moreapp_canales import sincronizar_ftps_carpetas, sincronizar_informes_api

    # #region agent log
    try:
        import json as _json, time as _time
        with open(r'c:\Users\DelcoChile TI\Desktop\APPS PROG\DELCO_INVT\.cursor\debug-7618a8.log', 'a', encoding='utf-8') as _f:
            _f.write(_json.dumps({'sessionId': '7618a8', 'hypothesisId': 'H6', 'location': 'moreapp_disparo._ejecutar_local', 'message': 'local sync start', 'data': {'canal': canal, 'force': force, 'origen': origen}, 'timestamp': int(_time.time() * 1000), 'runId': 'post-fix'}) + '\n')
    except Exception:
        pass
    # #endregion
    pedido = reclamar_pedido_urgente(canal)
    if pedido is None:
        # #region agent log
        try:
            import json as _json, time as _time
            with open(r'c:\Users\DelcoChile TI\Desktop\APPS PROG\DELCO_INVT\.cursor\debug-7618a8.log', 'a', encoding='utf-8') as _f:
                _f.write(_json.dumps({'sessionId': '7618a8', 'hypothesisId': 'H6', 'location': 'moreapp_disparo._ejecutar_local', 'message': 'local sync skip none', 'data': {'canal': canal}, 'timestamp': int(_time.time() * 1000), 'runId': 'post-fix'}) + '\n')
        except Exception:
            pass
        # #endregion
        return
    if pedido.get('ya_corriendo'):
        # #region agent log
        try:
            import json as _json, time as _time
            with open(r'c:\Users\DelcoChile TI\Desktop\APPS PROG\DELCO_INVT\.cursor\debug-7618a8.log', 'a', encoding='utf-8') as _f:
                _f.write(_json.dumps({'sessionId': '7618a8', 'hypothesisId': 'H6', 'location': 'moreapp_disparo._ejecutar_local', 'message': 'local sync skip ya_corriendo', 'data': {'canal': canal}, 'timestamp': int(_time.time() * 1000), 'runId': 'post-fix'}) + '\n')
        except Exception:
            pass
        # #endregion
        return
    try:
        if canal == CANAL_FTPS:
            sincronizar_ftps_carpetas(origen=origen)
        else:
            sincronizar_informes_api(force=force, pasadas=2 if force else 1)
        # #region agent log
        try:
            import json as _json, time as _time
            with open(r'c:\Users\DelcoChile TI\Desktop\APPS PROG\DELCO_INVT\.cursor\debug-7618a8.log', 'a', encoding='utf-8') as _f:
                _f.write(_json.dumps({'sessionId': '7618a8', 'hypothesisId': 'H6', 'location': 'moreapp_disparo._ejecutar_local', 'message': 'local sync finished ok', 'data': {'canal': canal}, 'timestamp': int(_time.time() * 1000), 'runId': 'post-fix'}) + '\n')
        except Exception:
            pass
        # #endregion
    except Exception as exc:
        logger.exception('Sync local en background falló (%s)', canal)
        from web.moreapp_ops import marcar_sync_estado

        marcar_sync_estado('error', origen=origen, error=str(exc)[:4000])
        # #region agent log
        try:
            import json as _json, time as _time
            with open(r'c:\Users\DelcoChile TI\Desktop\APPS PROG\DELCO_INVT\.cursor\debug-7618a8.log', 'a', encoding='utf-8') as _f:
                _f.write(_json.dumps({'sessionId': '7618a8', 'hypothesisId': 'H6', 'location': 'moreapp_disparo._ejecutar_local', 'message': 'local sync finished error', 'data': {'canal': canal, 'err': str(exc)[:200]}, 'timestamp': int(_time.time() * 1000), 'runId': 'post-fix'}) + '\n')
        except Exception:
            pass
        # #endregion
    finally:
        promover_siguiente_pendiente()


def disparar_sync_urgente(
    canal: str,
    *,
    origen: str = 'manual_web',
    force: bool = False,
    timeout: Optional[float] = None,
) -> Dict[str, Any]:
    """Punto único para botones Sincronizar / Traer ahora."""
    canal = (canal or CANAL_API).strip().lower()
    if canal not in (CANAL_API, CANAL_FTPS):
        canal = CANAL_API
    espera = _timeout_corto() if timeout is None else float(timeout)

    # Con force, liberar corriendo trabado antes (90s) para no reutilizar un ciclo muerto.
    recuperar_corriendo_trabados(stale_seconds=90 if force else None)
    accion, info = _registrar_o_reutilizar_pedido(canal, origen=origen, force=force)
    poll = poll_config_ui()

    # #region agent log
    try:
        import json as _json, time as _time
        with open(r'c:\Users\DelcoChile TI\Desktop\APPS PROG\DELCO_INVT\.cursor\debug-7618a8.log', 'a', encoding='utf-8') as _f:
            _f.write(_json.dumps({'sessionId': '7618a8', 'hypothesisId': 'H4', 'location': 'moreapp_disparo.disparar_sync_urgente', 'message': 'after register/reuse', 'data': {'accion': accion, 'force': bool(force), 'estado': info.get('estado'), 'receptor': bool(getattr(settings, 'MOREAPP_RECEPTOR_ENABLED', False)), 'canal': canal}, 'timestamp': int(_time.time() * 1000), 'runId': 'post-fix'}) + '\n')
    except Exception:
        pass
    # #endregion

    # Solo omitir re-disparo si YA está corriendo. Si está en_cola (reutilizado
    # o liberado por stale), hay que avisar al receptor / ejecutar local.
    if accion == 'reutilizado' and info.get('estado') == 'corriendo':
        return {
            'accepted': True,
            'sincronizando': True,
            'reutilizado': True,
            'via': 'ya_activo',
            'canal': canal,
            'estado': info.get('estado'),
            'poll': poll,
            'message': 'Ya hay una sincronización en curso para este canal.',
        }

    # Pedido en_cola; el aviso rápido es best-effort.
    http = _intentar_http_receptor(canal, force=force, timeout=espera)
    if http.get('reached'):
        return {
            'accepted': True,
            'sincronizando': True,
            'reutilizado': False,
            'via': 'receptor_http',
            'canal': canal,
            'http_status': http.get('status'),
            'poll': poll,
        }

    if bool(getattr(settings, 'MOREAPP_RECEPTOR_ENABLED', False)):
        return {
            'accepted': True,
            'sincronizando': True,
            'reutilizado': False,
            'via': 'receptor_cola',
            'canal': canal,
            'poll': poll,
            'message': 'Pedido en cola; el receptor lo tomará en el próximo ciclo.',
        }

    try:
        from web.perf_cache import en_segundo_plano

        en_segundo_plano(lambda: _ejecutar_local(canal, force=force, origen=origen))
    except Exception:
        logger.exception('No se pudo encolar sync local')
        return {
            'accepted': False,
            'sincronizando': False,
            'via': 'error',
            'canal': canal,
            'poll': poll,
        }

    return {
        'accepted': True,
        'sincronizando': True,
        'reutilizado': False,
        'via': 'local_bg',
        'canal': canal,
        'poll': poll,
    }


def drenar_en_cola_local_si_aplica() -> bool:
    """Si no hay receptor continuo, destrabar y ejecutar sync (dev / sin cron).

    - Recupera ``corriendo`` zombie (>90s) → ``en_cola`` (reload / API colgada).
    - Ejecuta en background; el reclamo atómico evita doble corrida.
    - Sin lock de cache (un add trabado dejaba la UI en Sincronizando… eterno).
    """
    if bool(getattr(settings, 'MOREAPP_RECEPTOR_ENABLED', False)):
        return False

    # H6: solo recuperar corriendo zombie (reload / hilo muerto).
    # No usar 90s aquí: Traer ahora con fotos suele superar 90s y el poll
    # cortaba una corrida viva → «no llegan» / estado raro.
    recuperado = recuperar_corriendo_trabados(stale_seconds=_stale_seconds())
    # #region agent log
    try:
        import json as _json, time as _time
        from integraciones.models import MoreAppSyncControl as _Ctrl

        _c = _Ctrl.objects.filter(clave=_Ctrl.CLAVE_DEFAULT).first()
        with open(r'c:\Users\DelcoChile TI\Desktop\APPS PROG\DELCO_INVT\.cursor\debug-7618a8.log', 'a', encoding='utf-8') as _f:
            _f.write(_json.dumps({'sessionId': '7618a8', 'hypothesisId': 'H6', 'location': 'moreapp_disparo.drenar_en_cola_local_si_aplica', 'message': 'drain probe', 'data': {'recuperado': bool(recuperado), 'estado': getattr(_c, 'estado', None)}, 'timestamp': int(_time.time() * 1000), 'runId': 'post-fix'}) + '\n')
    except Exception:
        pass
    # #endregion

    from integraciones.models import MoreAppSyncControl

    ctrl = MoreAppSyncControl.objects.filter(clave=MoreAppSyncControl.CLAVE_DEFAULT).first()
    if ctrl is None or ctrl.estado != MoreAppSyncControl.ESTADO_EN_COLA:
        return False
    canal = _canal_activo(ctrl) or CANAL_API
    force = bool((ctrl.detalle or {}).get('pedido_force'))
    origen = str((ctrl.detalle or {}).get('pedido_origen') or ctrl.origen or 'poll_local')
    # #region agent log
    try:
        import json as _json, time as _time
        with open(r'c:\Users\DelcoChile TI\Desktop\APPS PROG\DELCO_INVT\.cursor\debug-7618a8.log', 'a', encoding='utf-8') as _f:
            _f.write(_json.dumps({'sessionId': '7618a8', 'hypothesisId': 'H5', 'location': 'moreapp_disparo.drenar_en_cola_local_si_aplica', 'message': 'draining en_cola locally bg', 'data': {'canal': canal, 'force': force, 'origen': origen}, 'timestamp': int(_time.time() * 1000), 'runId': 'post-fix'}) + '\n')
    except Exception:
        pass
    # #endregion
    try:
        from web.perf_cache import en_segundo_plano

        en_segundo_plano(lambda: _ejecutar_local(canal, force=force, origen=origen))
        return True
    except Exception:
        logger.exception('No se pudo drenar en_cola local')
        return False


def ejecutar_canal_reclamado(pedido: Dict[str, Any]) -> Dict[str, Any]:
    """Ejecuta sync para un pedido ya reclamado (corriendo)."""
    from integraciones.moreapp_canales import sincronizar_ftps_carpetas, sincronizar_informes_api
    from integraciones.models import MoreAppSyncControl

    canal = str(pedido.get('canal') or CANAL_API)
    force = bool(pedido.get('force'))
    origen = str(pedido.get('origen') or 'receptor')
    if pedido.get('ya_corriendo'):
        return {'skipped': True, 'canal': canal, 'motivo': 'ya_corriendo'}
    try:
        if canal == CANAL_FTPS:
            stats = sincronizar_ftps_carpetas(origen=origen) or {}
        else:
            stats = sincronizar_informes_api(force=force, pasadas=2 if force else 1) or {}
        # #region agent log
        try:
            ctrl = MoreAppSyncControl.objects.filter(clave=MoreAppSyncControl.CLAVE_DEFAULT).first()
            import json as _json, time as _time
            with open(r'c:\Users\DelcoChile TI\Desktop\APPS PROG\DELCO_INVT\.cursor\debug-7618a8.log', 'a', encoding='utf-8') as _f:
                _f.write(_json.dumps({'sessionId': '7618a8', 'hypothesisId': 'H1', 'location': 'moreapp_disparo.ejecutar_canal_reclamado', 'message': 'estado after sync before promover', 'data': {'canal': canal, 'estado': getattr(ctrl, 'estado', None), 'nuevos': int((stats or {}).get('nuevos') or 0), 'errores': int((stats or {}).get('errores') or 0)}, 'timestamp': int(_time.time() * 1000)}) + '\n')
        except Exception:
            pass
        # #endregion
        return {'ok': True, 'canal': canal, 'stats': stats}
    except Exception as exc:
        logger.exception('Ejecución canal %s falló', canal)
        from web.moreapp_ops import marcar_sync_estado

        marcar_sync_estado('error', origen=origen, error=str(exc)[:4000])
        return {'ok': False, 'canal': canal, 'error': str(exc)}
    finally:
        promover_siguiente_pendiente()
