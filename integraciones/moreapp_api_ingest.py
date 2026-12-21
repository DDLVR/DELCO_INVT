# coding: utf-8
"""Persiste submissions de la API MoreApp usando el extractor existente (reader)."""

from __future__ import annotations

import logging
import time
from typing import Any, Dict, Iterable, List, Optional, Tuple

from django.conf import settings
from django.core.cache import cache

logger = logging.getLogger(__name__)

_CACHE_INGEST = "moreapp:api_ingest"
_LOCK_INGEST = "moreapp:api_ingest_lock"
_PAGE_SIZE = 50
_DIAS_LLEGADA_INVENTARIO = 7


def _items(raw: Any) -> List[Dict[str, Any]]:
    if isinstance(raw, list):
        return [item for item in raw if isinstance(item, dict)]
    if isinstance(raw, dict):
        for key in ("elements", "content", "items", "submissions"):
            value = raw.get(key)
            if isinstance(value, list):
                return [item for item in value if isinstance(item, dict)]
        data = raw.get("data")
        if isinstance(data, list):
            return [item for item in data if isinstance(item, dict)]
    return []


def _fecha_item(item: Dict[str, Any]) -> float:
    info = item.get("info") if isinstance(item.get("info"), dict) else {}
    try:
        return float(info.get("date") or 0)
    except (TypeError, ValueError):
        return 0.0


def asegurar_payload_api(item: Dict[str, Any], form_name: str = "") -> Dict[str, Any]:
    """Completa id/info/meta/data para procesar_payload_moreapp."""
    payload = dict(item)
    if not payload.get("id"):
        payload["id"] = str(item.get("_id") or item.get("submissionId") or "").strip()
    info = payload.get("info") if isinstance(payload.get("info"), dict) else {}
    info = dict(info)
    if form_name and not str(info.get("formName") or "").strip():
        info["formName"] = form_name
    payload["info"] = info
    if not isinstance(payload.get("meta"), dict):
        payload["meta"] = {}
    if not isinstance(payload.get("data"), dict):
        payload["data"] = {}
    return payload


def ingest_submission_items(
    items: Iterable[Dict[str, Any]],
    form_name: str = "",
    aplicar_operativo: bool = False,
    max_nuevos: int = 50,
    mover_inventario: bool = True,
) -> Dict[str, int]:
    """Crea IntegracionMoreApp para submissions nuevas. Idempotente por id."""
    stats = {"nuevos": 0, "omitidos": 0, "errores": 0}
    lote = [item for item in items if isinstance(item, dict)]
    if not lote:
        return stats

    from ordenes_trabajo.models import IntegracionMoreApp
    from integraciones.reader import procesar_payload_moreapp

    ids = []
    for item in lote:
        sid = str(item.get("id") or item.get("_id") or "").strip()
        if sid:
            ids.append(sid)
    existentes = set()
    if ids:
        existentes = set(
            IntegracionMoreApp.objects.filter(moreapp_submission_id__in=ids).values_list(
                "moreapp_submission_id",
                flat=True,
            )
        )

    from integraciones.reader import _resolver_formulario

    seleccion = []
    cupo_nuevos = 0
    for item in lote:
        sid = str(item.get("id") or item.get("_id") or "").strip()
        if not sid:
            stats["omitidos"] += 1
            continue
        ya_existe = sid in existentes
        if ya_existe and not aplicar_operativo:
            stats["omitidos"] += 1
            continue
        if not ya_existe:
            if cupo_nuevos >= max_nuevos:
                stats["omitidos"] += 1
                continue
            cupo_nuevos += 1
        seleccion.append((item, sid, ya_existe))

    # Inventario: cronológico (la visita más reciente define el estado).
    # Solo validación: más nuevos primero (la cola operativa no debe empezar por el histórico).
    seleccion.sort(
        key=lambda par: _fecha_item(par[0]),
        reverse=not bool(mover_inventario),
    )
    # Un informe histórico que se registra tarde (lista, exportación) no debe reescribir el stock actual.
    limite_llegada = (time.time() - _DIAS_LLEGADA_INVENTARIO * 86400) * 1000
    for item, sid, ya_existe in seleccion:
        payload = asegurar_payload_api(item, form_name)
        mueve_inventario = mover_inventario and (
            aplicar_operativo or (
                not ya_existe
                and _fecha_item(item) >= limite_llegada
                and _resolver_formulario(payload["info"].get("formName") or "") == "MANTENIMIENTO_TELEMETRIA_V3"
            )
        )
        try:
            resultado = procesar_payload_moreapp(
                payload,
                ruta_context="api",
                aplicar_operativo=mueve_inventario,
                # Ciclo API / Traer ahora: evidencias a MEDIA_ROOT.
                materializar_media=not ya_existe,
            )
        except Exception:
            logger.exception("Ingesta MoreApp API falló id=%s", sid)
            stats["errores"] += 1
            continue
        estado = resultado.get("resultado")
        if estado == "nuevo":
            stats["nuevos"] += 1
            existentes.add(sid)
        elif estado == "error":
            stats["errores"] += 1
        else:
            stats["omitidos"] += 1

    if stats["nuevos"]:
        try:
            cache.delete_many(["operacional:codigos_moreapp", "operacional:cliente_ids"])
        except Exception:
            pass
    return stats


def ingest_asignados_si_corresponde(*, aplicar_operativo: bool = False) -> Optional[Dict[str, int]]:
    """Una página reciente por formulario asignado. Cacheada para no repetir el REST."""
    if not bool(getattr(settings, "MOREAPP_API_ENABLED", False)):
        return None
    from web.perf_cache import TTL_MEDIO, cache_get_or_set

    if cache.get(_LOCK_INGEST):
        return None

    def _run():
        cache.set(_LOCK_INGEST, 1, 45)
        try:
            return _ingest_asignados(aplicar_operativo=aplicar_operativo)
        finally:
            cache.delete(_LOCK_INGEST)

    return cache_get_or_set(_CACHE_INGEST, _run, TTL_MEDIO)


def _ingest_asignados(*, aplicar_operativo: bool) -> Dict[str, int]:
    from integraciones.models import MoreAppFormularioAsignado
    from integraciones.moreapp_api import MoreAppApiConfigError, MoreAppApiError, list_submissions

    total = {"nuevos": 0, "omitidos": 0, "errores": 0}
    asignados = list(MoreAppFormularioAsignado.objects.values("form_id", "form_name").distinct())
    for row in asignados:
        form_id = str(row.get("form_id") or "").strip()
        nombre = str(row.get("form_name") or form_id).strip()
        if not form_id:
            continue
        try:
            raw = list_submissions(
                form_id,
                0,
                {"pageSize": _PAGE_SIZE, "sort": [{"key": "info.date", "direction": -1}]},
            )
        except (MoreAppApiConfigError, MoreAppApiError) as exc:
            logger.warning("Ingesta MoreApp API: no se listó %s (%s)", form_id, exc)
            continue
        stats = ingest_submission_items(
            _items(raw),
            form_name=nombre,
            aplicar_operativo=aplicar_operativo,
        )
        for key in total:
            total[key] += stats.get(key, 0)
    return total


_CACHE_RECIENTES = "moreapp:validacion_recientes"
_LOCK_RECIENTES = "moreapp:validacion_recientes_lock"
_HECHOS_RECIENTES = "moreapp:validacion_recientes_hechos"
_DIAS_RECIENTES = 7
_PAGINAS_RECIENTES = 6
_PRESUPUESTO_RECIENTES = 20.0
# «Traer ahora» (force): hay ~80 formularios; telemetría Delco suele ir al final
# del catálogo y con 20s + fotos nunca se alcanzaba.
_PRESUPUESTO_FORCE_RECIENTES = 120.0


def intervalo_ingest_validacion() -> int:
    """Segundos entre tiradas de informes recientes (respaldo API; no confundir con tareas=20s)."""
    try:
        segundos = int(getattr(settings, "MOREAPP_VALIDACION_INGEST_SECONDS", 25) or 25)
    except (TypeError, ValueError):
        segundos = 25
    if segundos < 15:
        segundos = 15
    return segundos


def _nombre_formulario(form: Dict[str, Any]) -> str:
    meta = form.get("meta") if isinstance(form.get("meta"), dict) else {}
    return str(meta.get("name") or form.get("name") or form.get("id") or "").strip()


def _prioridad_ingest_form(form: Dict[str, Any]) -> Tuple[int, str]:
    """Orden de barrido: primero lo que más llega a Validación (telemetría Delco)."""
    nombre = _nombre_formulario(form).lower()
    if "informe de telemetr" in nombre and "delco" in nombre:
        grupo = 0
    elif "telemetr" in nombre:
        grupo = 1
    elif "verific" in nombre and "medidor" in nombre:
        grupo = 2
    else:
        grupo = 5
    return (grupo, nombre)


def _submissions_recientes(form_id: str, desde_ms: float) -> List[Dict[str, Any]]:
    from integraciones.moreapp_api import list_submissions

    recientes: List[Dict[str, Any]] = []
    for pagina in range(_PAGINAS_RECIENTES):
        raw = list_submissions(
            form_id,
            pagina,
            {"pageSize": _PAGE_SIZE, "sort": [{"key": "info.date", "direction": -1}]},
        )
        items = _items(raw)
        if not items:
            break
        corto = False
        for item in items:
            if _fecha_item(item) >= desde_ms:
                recientes.append(item)
            else:
                corto = True
                break
        if corto or len(items) < _PAGE_SIZE:
            break
        total = raw.get("totalSize") if isinstance(raw, dict) else None
        try:
            if total is not None and (pagina + 1) * _PAGE_SIZE >= int(total):
                break
        except (TypeError, ValueError):
            pass
    return recientes


def ingest_formularios_recientes_si_corresponde(
    *,
    presupuesto_segundos: Optional[float] = None,
) -> Optional[Dict[str, int]]:
    """Trae a validación los informes recientes de todos los formularios que están llegando.

    La cola no depende solo de los formularios asignados: revisa cada formulario activo
    y registra los envíos de los últimos días que todavía no están en el sistema.
    """
    if not bool(getattr(settings, "MOREAPP_API_ENABLED", False)):
        return None
    from web.perf_cache import _en_tests

    if _en_tests() and not bool(getattr(settings, "MOREAPP_VALIDACION_INGEST_EN_TESTS", False)):
        return None
    if cache.get(_CACHE_RECIENTES):
        return None
    tope = float(
        _PRESUPUESTO_RECIENTES
        if presupuesto_segundos is None
        else max(5.0, float(presupuesto_segundos))
    )
    # Lock >= presupuesto para no solapar otra tirada a mitad de force.
    if not cache.add(_LOCK_RECIENTES, 1, max(45, int(tope) + 30)):
        return None
    try:
        return _ingest_formularios_recientes(presupuesto_segundos=tope)
    except Exception:
        logger.exception("No se pudieron traer los informes recientes para validar")
        return None
    finally:
        cache.delete(_LOCK_RECIENTES)


def solicitar_formularios_recientes_si_corresponde() -> Optional[Dict[str, int]]:
    """Compatibilidad: en tests corre sync; en web preferir ``traer_informes_recientes``.

    Evitar llamarlo junto al poll `/sync/`: compiten por el mismo lock y en Passenger
    el hilo background suele morir al cerrar el request.
    """
    from web.perf_cache import _en_tests

    if _en_tests():
        return ingest_formularios_recientes_si_corresponde()
    return None


def invalidar_cache_ingest_recientes() -> None:
    cache.delete(_CACHE_RECIENTES)
    cache.delete(_LOCK_RECIENTES)
    cache.delete(_HECHOS_RECIENTES)


def traer_informes_recientes(*, force: bool = False, pasadas: int = 3) -> Dict[str, int]:
    """Tirada síncrona (segura en Passenger): una o más pasadas dentro del request."""
    total = {"nuevos": 0, "omitidos": 0, "errores": 0, "formularios": 0, "pasadas": 0}
    forzar = bool(force)
    if not bool(getattr(settings, "MOREAPP_API_ENABLED", False)):
        total["api_enabled"] = 0
        return total
    if forzar:
        invalidar_cache_ingest_recientes()
    presupuesto = _PRESUPUESTO_FORCE_RECIENTES if forzar else _PRESUPUESTO_RECIENTES
    tope = max(1, min(int(pasadas or 1), 8))
    for _ in range(tope):
        if cache.get(_CACHE_RECIENTES) and not forzar:
            break
        stats = ingest_formularios_recientes_si_corresponde(
            presupuesto_segundos=presupuesto,
        )
        # Tras la 1.ª pasada force, las siguientes siguen con el mismo tope
        # pero sin re-invalidar hechos (avanzan el catálogo).
        forzar = False
        total["pasadas"] += 1
        if not stats:
            if cache.get(_LOCK_RECIENTES) or cache.get(_CACHE_RECIENTES):
                break
            continue
        for key in ("nuevos", "omitidos", "errores", "formularios"):
            total[key] += int(stats.get(key) or 0)
        if cache.get(_CACHE_RECIENTES):
            break
    total["api_enabled"] = 1
    return total


def _ttl_quiet_recientes() -> int:
    """Tras un ciclo completo, no reescanear todo cada pocos segundos."""
    return max(intervalo_ingest_validacion() * 4, 120)


def _ingest_formularios_recientes(
    *,
    presupuesto_segundos: Optional[float] = None,
) -> Dict[str, int]:
    """Secuencial (sin ThreadPool): estable con autoreload y Passenger."""
    from integraciones.moreapp_api import MoreAppApiConfigError, MoreAppApiError, list_all_forms

    tope = float(
        _PRESUPUESTO_RECIENTES
        if presupuesto_segundos is None
        else max(5.0, float(presupuesto_segundos))
    )
    total = {"nuevos": 0, "omitidos": 0, "errores": 0, "formularios": 0}
    forms = [
        form for form in list_all_forms()
        if isinstance(form, dict) and str(form.get("id") or "").strip()
    ]
    hechos = set(cache.get(_HECHOS_RECIENTES) or [])
    ids_activos = {
        str(form.get("id") or "").strip()
        for form in forms
        if str(form.get("status") or "ACTIVE").upper() == "ACTIVE"
    }
    pendientes = [
        form for form in forms
        if str(form.get("id") or "").strip() not in hechos
        and str(form.get("status") or "ACTIVE").upper() == "ACTIVE"
    ]
    pendientes.sort(key=_prioridad_ingest_form)
    if not pendientes:
        quiet = _ttl_quiet_recientes()
        cache.set(_CACHE_RECIENTES, 1, quiet)
        if hechos:
            cache.set(_HECHOS_RECIENTES, list(hechos), quiet)
        return total

    desde_ms = (time.time() - _DIAS_RECIENTES * 86400) * 1000
    inicio = time.monotonic()
    consultados = []

    for form in pendientes:
        if time.monotonic() - inicio > tope and consultados:
            break
        form_id = str(form.get("id") or "").strip()
        try:
            items = _submissions_recientes(form_id, desde_ms)
            error = None
        except (MoreAppApiConfigError, MoreAppApiError) as exc:
            items, error = [], exc
        except Exception as exc:
            items, error = [], exc
        consultados.append(form_id)
        if error is not None:
            logger.warning("Validación MoreApp: no se listó %s (%s)", form_id, error)
            total["errores"] += 1
            continue
        if not items:
            continue
        total["formularios"] += 1
        stats = ingest_submission_items(
            items,
            form_name=_nombre_formulario(form),
            aplicar_operativo=False,
            max_nuevos=300,
            mover_inventario=False,
        )
        for key in ("nuevos", "omitidos", "errores"):
            total[key] += stats.get(key, 0)

    hechos.update(consultados)
    quiet = _ttl_quiet_recientes()
    if ids_activos and ids_activos.issubset(hechos):
        cache.set(_CACHE_RECIENTES, 1, quiet)
        cache.set(_HECHOS_RECIENTES, list(hechos), quiet)
    else:
        cache.set(_HECHOS_RECIENTES, list(hechos), quiet)

    if total["nuevos"]:
        try:
            from web.moreapp_avisos import invalidar_caches_aviso_moreapp

            invalidar_caches_aviso_moreapp()
        except Exception:
            pass
    return total
