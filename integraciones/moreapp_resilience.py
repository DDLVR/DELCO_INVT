# coding: utf-8
"""Utilidades de resiliencia: reintentos acotados, escritura atómica y storage."""

from __future__ import annotations

import logging
import os
import time
from typing import Any, Callable, Dict, Optional, Tuple, TypeVar

from django.conf import settings

logger = logging.getLogger(__name__)

T = TypeVar('T')


def max_reintentos() -> int:
    try:
        valor = int(getattr(settings, 'MOREAPP_API_RETRIES', 2) or 2)
    except (TypeError, ValueError):
        valor = 2
    return max(0, min(valor, 4))


def con_reintentos(
    operacion: Callable[[], T],
    *,
    intentos: Optional[int] = None,
    etiqueta: str = 'operacion',
    reintentar_si: Optional[Callable[[BaseException], bool]] = None,
) -> T:
    """Ejecuta operacion con reintentos acotados ante fallos transitorios."""
    tope = max_reintentos() if intentos is None else max(0, min(int(intentos), 4))
    ultimo: Optional[BaseException] = None
    for intento in range(tope + 1):
        try:
            return operacion()
        except BaseException as exc:  # noqa: BLE001 — aislar ítem, no tumbar el lote
            ultimo = exc
            if reintentar_si is not None and not reintentar_si(exc):
                raise
            if intento >= tope:
                break
            espera = min(2.0, 0.35 * (2 ** intento))
            logger.warning(
                '%s fallo (intento %s/%s): %s; reintento en %.2fs',
                etiqueta,
                intento + 1,
                tope + 1,
                exc,
                espera,
            )
            time.sleep(espera)
    assert ultimo is not None
    raise ultimo


def escribir_atomico(destino: str, contenido: bytes) -> None:
    """Escribe a .partial y renombra; borra parcial si falla (no deja archivo incompleto)."""
    destino = os.path.abspath(destino)
    carpeta = os.path.dirname(destino)
    os.makedirs(carpeta, exist_ok=True)
    parcial = destino + '.partial'
    try:
        with open(parcial, 'wb') as fh:
            fh.write(contenido or b'')
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(parcial, destino)
    except Exception:
        try:
            if os.path.isfile(parcial):
                os.remove(parcial)
        except OSError:
            pass
        raise


def copiar_atomico(origen: str, destino: str) -> None:
    """Copia archivo local vía temporal; limpia parcial ante error."""
    import shutil

    destino = os.path.abspath(destino)
    carpeta = os.path.dirname(destino)
    os.makedirs(carpeta, exist_ok=True)
    parcial = destino + '.partial'
    try:
        shutil.copy2(origen, parcial)
        os.replace(parcial, destino)
    except Exception:
        try:
            if os.path.isfile(parcial):
                os.remove(parcial)
        except OSError:
            pass
        raise


def _probe_escritura(ruta: str) -> Tuple[bool, str]:
    try:
        os.makedirs(ruta, exist_ok=True)
        if not os.path.isdir(ruta):
            return False, 'no es directorio'
        probe = os.path.join(ruta, '.delco_write_probe')
        with open(probe, 'wb') as fh:
            fh.write(b'ok')
        os.remove(probe)
        return True, 'ok'
    except OSError as exc:
        return False, str(exc)


def verificar_storage_compartido() -> Dict[str, Any]:
    """Comprueba que MEDIA y Evidencias existen y son escribibles (Passenger = Receptor)."""
    media = str(getattr(settings, 'MEDIA_ROOT', '') or '')
    evidencias = str(getattr(settings, 'EVIDENCIAS_ROOT', '') or '')
    registros = str(getattr(settings, 'MOREAPP_REGISTROS_DIR', '') or '')

    out: Dict[str, Any] = {
        'ok': True,
        'media_root': media,
        'evidencias_root': evidencias,
        'registros_dir': registros,
        'media_writable': False,
        'evidencias_writable': False,
        'registros_readable': False,
        'errores': [],
    }

    if not media:
        out['ok'] = False
        out['errores'].append('MEDIA_ROOT vacío')
    else:
        ok, msg = _probe_escritura(media)
        out['media_writable'] = ok
        if not ok:
            out['ok'] = False
            out['errores'].append('MEDIA_ROOT no escribible: %s' % msg)

    if evidencias:
        ok, msg = _probe_escritura(evidencias)
        out['evidencias_writable'] = ok
        if not ok:
            out['ok'] = False
            out['errores'].append('EVIDENCIAS_ROOT no escribible: %s' % msg)
    else:
        out['errores'].append('EVIDENCIAS_ROOT vacío')

    if registros and os.path.isdir(registros):
        out['registros_readable'] = os.access(registros, os.R_OK)
        if not out['registros_readable']:
            out['ok'] = False
            out['errores'].append('MOREAPP_REGISTROS_DIR no legible')
    elif registros:
        out['registros_readable'] = False
        # No marca ok=False: la carpeta puede crearse después vía FTPS.
        out['errores'].append('MOREAPP_REGISTROS_DIR aún no existe')

    return out
