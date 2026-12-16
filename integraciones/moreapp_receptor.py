# coding: utf-8
"""Proceso continuo del receptor MoreApp (fuera de Passenger).

Comparte settings Django → misma MySQL prod y MEDIA_ROOT / Evidencias.
"""

from __future__ import annotations

import logging
import signal
import threading
import time
from typing import Optional
from wsgiref.simple_server import WSGIRequestHandler, make_server

from django.conf import settings
from django.core.handlers.wsgi import WSGIHandler

logger = logging.getLogger(__name__)


class _QuietWSGIRequestHandler(WSGIRequestHandler):
    def log_message(self, format, *args):  # noqa: A003
        logger.info('receptor-http ' + (format % args))


def _intervalo_api() -> int:
    from integraciones.moreapp_api_ingest import intervalo_ingest_validacion

    return intervalo_ingest_validacion()


def _intervalo_ftps() -> int:
    try:
        segundos = int(getattr(settings, 'MOREAPP_RECEPTOR_FTPS_SECONDS', 0) or 0)
    except (TypeError, ValueError):
        segundos = 0
    if segundos <= 0:
        try:
            segundos = int(getattr(settings, 'MOREAPP_AUTO_SYNC_INTERVAL_SECONDS', 300) or 300)
        except (TypeError, ValueError):
            segundos = 300
    return max(60, segundos)


def _ciclo_api_una_vez(*, force: bool = False) -> None:
    from integraciones.moreapp_canales import sincronizar_informes_api

    try:
        stats = sincronizar_informes_api(force=force, pasadas=1) or {}
        logger.info(
            'Receptor API: nuevos=%s omitidos=%s errores=%s',
            stats.get('nuevos'),
            stats.get('omitidos'),
            stats.get('errores'),
        )
    except Exception:
        logger.exception('Receptor API: fallo de ciclo')


def _ciclo_ftps_una_vez() -> None:
    from integraciones.moreapp_canales import sincronizar_ftps_carpetas

    try:
        stats = sincronizar_ftps_carpetas(
            origen='receptor',
            max_segundos=getattr(settings, 'MOREAPP_WEB_SYNC_MAX_SEGUNDOS', 60),
            max_archivos=getattr(settings, 'MOREAPP_WEB_SYNC_MAX_ARCHIVOS', 80),
        ) or {}
        logger.info(
            'Receptor FTPS: nuevos=%s duplicados=%s errores=%s incompleto=%s',
            stats.get('nuevos'),
            stats.get('duplicados'),
            stats.get('errores'),
            stats.get('incompleto'),
        )
    except Exception:
        logger.exception('Receptor FTPS: fallo de ciclo')


def _servidor_http(host: str, port: int):
    """WSGI mínimo: webhook + endpoints internos (config.urls_receptor)."""
    # Forzar URLconf del receptor sin tocar el proceso Passenger.
    settings.ROOT_URLCONF = 'config.urls_receptor'
    application = WSGIHandler()
    httpd = make_server(host, port, application, handler_class=_QuietWSGIRequestHandler)
    logger.info('Receptor HTTP en http://%s:%s (webhook + /api/internal/moreapp/)', host, port)
    return httpd


def correr_receptor(
    *,
    with_http: bool = False,
    http_host: Optional[str] = None,
    http_port: Optional[int] = None,
    once: bool = False,
) -> None:
    """Bucle principal: API ~25s + FTPS periódico (+ HTTP opcional)."""
    stop = threading.Event()

    def _stop_handler(signum, _frame):
        logger.info('Receptor: señal %s, deteniendo…', signum)
        stop.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _stop_handler)
        except (ValueError, OSError):
            pass

    host = (http_host or getattr(settings, 'MOREAPP_RECEPTOR_HTTP_HOST', '127.0.0.1') or '127.0.0.1').strip()
    try:
        port = int(http_port or getattr(settings, 'MOREAPP_RECEPTOR_HTTP_PORT', 8765) or 8765)
    except (TypeError, ValueError):
        port = 8765

    httpd = None
    http_thread = None
    if with_http:
        httpd = _servidor_http(host, port)

        def _serve():
            try:
                httpd.serve_forever(poll_interval=0.5)
            except Exception:
                logger.exception('Receptor HTTP terminó con error')

        http_thread = threading.Thread(target=_serve, name='moreapp-receptor-http', daemon=True)
        http_thread.start()

    intervalo_api = _intervalo_api()
    intervalo_ftps = _intervalo_ftps()
    logger.info(
        'Receptor MoreApp activo (api=%ss ftps=%ss http=%s) media=%s',
        intervalo_api,
        intervalo_ftps,
        'on' if with_http else 'off',
        getattr(settings, 'MEDIA_ROOT', ''),
    )

    from integraciones.moreapp_disparo import (
        CANAL_FTPS,
        ejecutar_canal_reclamado,
        promover_siguiente_pendiente,
        reclamar_pedido_urgente,
        recuperar_corriendo_trabados,
    )

    # Recuperar jobs cortados + primera pasada
    try:
        recuperar_corriendo_trabados()
    except Exception:
        logger.exception('Receptor: fallo al recuperar corriendo trabados')
    _ciclo_api_una_vez(force=False)
    _ciclo_ftps_una_vez()
    if once:
        if httpd is not None:
            httpd.shutdown()
        return

    proximo_api = time.monotonic() + intervalo_api
    proximo_ftps = time.monotonic() + intervalo_ftps
    proximo_stale = time.monotonic() + 60

    while not stop.is_set():
        # Regla: Ciclo API ~25s y Ciclo FTPS siempre leen MoreAppSyncControl.
        # El aviso ≤1.5s es aceleración; en_cola es el respaldo si el aviso falla
        # o el receptor estaba reiniciándose.
        try:
            if time.monotonic() >= proximo_stale:
                recuperar_corriendo_trabados()
                proximo_stale = time.monotonic() + 60
            pedido = reclamar_pedido_urgente()
            if pedido and not pedido.get('ya_corriendo'):
                ejecutar_canal_reclamado(pedido)
                if pedido.get('canal') == CANAL_FTPS:
                    proximo_ftps = time.monotonic() + _intervalo_ftps()
                else:
                    proximo_api = time.monotonic() + _intervalo_api()
            elif not pedido:
                promover_siguiente_pendiente()
        except Exception:
            logger.exception('Receptor: no se pudo procesar pedido urgente')

        # Ciclos periódicos solo si no hay pedido activo (en_cola/corriendo).
        ocupado = False
        try:
            from integraciones.models import MoreAppSyncControl

            ocupado = MoreAppSyncControl.objects.filter(
                clave=MoreAppSyncControl.CLAVE_DEFAULT,
                estado__in=MoreAppSyncControl.ESTADOS_ACTIVOS,
            ).exists()
        except Exception:
            ocupado = False

        ahora = time.monotonic()
        if not ocupado and ahora >= proximo_api:
            # Antes del ciclo API se volvió a consultar en_cola (arriba).
            _ciclo_api_una_vez(force=False)
            proximo_api = time.monotonic() + _intervalo_api()
        if not ocupado and ahora >= proximo_ftps:
            # FTPS externo / registros: mismo respaldo de en_cola.
            _ciclo_ftps_una_vez()
            proximo_ftps = time.monotonic() + _intervalo_ftps()
        stop.wait(1.0)

    if httpd is not None:
        try:
            httpd.shutdown()
        except Exception:
            pass
    if http_thread is not None:
        http_thread.join(timeout=5)
    logger.info('Receptor MoreApp detenido')
