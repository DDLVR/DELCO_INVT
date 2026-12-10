"""Ciclo de vida de tareas MoreApp: eventos, alertas, completado y métricas."""

from __future__ import annotations

from datetime import timedelta
from typing import Any, Dict, List, Optional

from django.db.models import Avg, Case, Count, DurationField, ExpressionWrapper, F, IntegerField, Q, When
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from .models import MoreAppTareaAlerta, MoreAppTareaEnviada, MoreAppTareaEvento

VENTANA_MATCH_DIAS = 14
ENTITY_TAREA = "MoreAppTarea"


def snapshot_tarea(tarea) -> Dict[str, Any]:
    dest = tarea.destinatarios if isinstance(getattr(tarea, "destinatarios", None), list) else []
    grupos = tarea.grupos if isinstance(getattr(tarea, "grupos", None), list) else []
    return {
        "id": tarea.pk,
        "formulario": (tarea.form_name or tarea.form_id or "")[:255],
        "titulo": (tarea.titulo or "")[:200],
        "mensaje": (tarea.mensaje or "")[:500],
        "cuenta": (tarea.cuenta or "")[:80],
        "estado": tarea.estado or "",
        "error": (tarea.error or "")[:300],
        "destinatarios": dest[:20],
        "grupos": grupos[:20],
        "observaciones": (tarea.observaciones or "")[:500],
        "tipo_trabajo": tarea.tipo_trabajo or "",
        "task_id": (tarea.task_id or "")[:80],
    }


def registrar_auditoria_tarea(tarea, accion: str, actor_id: Optional[int] = None, extra: Optional[dict] = None) -> None:
    """Un solo registro de auditoría por tarea. Se actualiza, no se duplica en cada clic."""
    if tarea is None or not getattr(tarea, "pk", None):
        return
    from web.services.audit import upsert_activity_audit

    if actor_id is None:
        actor_id = getattr(tarea, "creado_por_id", None)
    upsert_activity_audit(
        actor_id=actor_id,
        entity=ENTITY_TAREA,
        entity_id=str(tarea.pk),
        accion=accion,
        snapshot=snapshot_tarea(tarea),
        extra=extra or {},
    )


_COMPLETED_STATUSES = {
    "completed",
    "complete",
    "done",
    "closed",
    "finished",
    "submitted",
    "resolved",
}


def cuenta_desde_precarga(data: Any) -> str:
    from .moreapp_tareas_lote import cuenta_de_fila

    if not isinstance(data, dict):
        return ""
    found = cuenta_de_fila(data)
    if found:
        return found[:80]
    for value in data.values():
        if isinstance(value, dict):
            nested = cuenta_de_fila(value)
            if nested:
                return nested[:80]
    return ""


def _norm(value: Any) -> str:
    from .moreapp_fuentes import fold_header

    return fold_header(str(value or ""))


def registrar_evento(
    tarea: MoreAppTareaEnviada,
    tipo: str,
    *,
    origen: str = MoreAppTareaEvento.ORIGEN_INTRANET,
    detalle: Optional[Dict[str, Any]] = None,
) -> MoreAppTareaEvento:
    return MoreAppTareaEvento.objects.create(
        tarea=tarea,
        tipo=tipo,
        origen=origen,
        detalle=detalle if isinstance(detalle, dict) else {},
    )


def _alerta_unica(
    tarea: MoreAppTareaEnviada,
    tipo: str,
    *,
    usuario=None,
    broadcast: bool = False,
) -> MoreAppTareaAlerta:
    qs = MoreAppTareaAlerta.objects.filter(tarea=tarea, tipo=tipo, broadcast=broadcast)
    if usuario is not None:
        qs = qs.filter(usuario=usuario)
    else:
        qs = qs.filter(usuario__isnull=True)
    existente = qs.first()
    if existente:
        return existente
    return MoreAppTareaAlerta.objects.create(
        tarea=tarea,
        tipo=tipo,
        usuario=usuario,
        broadcast=broadcast,
    )


ROLES_INBOX = ("ADMIN", "ADMINISTRATIVO")


def emitir_alertas(tarea: MoreAppTareaEnviada, tipo: str) -> None:
    """Guarda la alerta en el perfil de quien asignó la tarea (creado_por)."""
    if tarea.creado_por_id:
        _alerta_unica(tarea, tipo, usuario=tarea.creado_por, broadcast=False)
    _invalidar_caches()


def _invalidar_caches() -> None:
    try:
        from web.moreapp_avisos import invalidar_caches_aviso_moreapp

        invalidar_caches_aviso_moreapp()
    except Exception:
        pass


def registrar_ciclo_envio(tarea: MoreAppTareaEnviada) -> None:
    """Eventos y alertas al persistir un envío (éxito o error)."""
    if not tarea.cuenta:
        tarea.cuenta = cuenta_desde_precarga(tarea.datos_precarga)
    if tarea.error:
        tarea.estado = MoreAppTareaEnviada.ESTADO_ERROR
        tarea.save(update_fields=["cuenta", "estado"])
        registrar_evento(
            tarea,
            MoreAppTareaEvento.TIPO_ERROR_ENVIO,
            detalle={"error": (tarea.error or "")[:180]},
        )
        registrar_auditoria_tarea(tarea, "ERROR_ENVIO")
        return
    ahora = timezone.now()
    tarea.estado = MoreAppTareaEnviada.ESTADO_ASIGNADA
    tarea.fecha_asignacion = tarea.fecha_asignacion or ahora
    tarea.save(update_fields=["cuenta", "estado", "fecha_asignacion"])
    registrar_evento(tarea, MoreAppTareaEvento.TIPO_CREADA)
    registrar_evento(tarea, MoreAppTareaEvento.TIPO_ASIGNADA)
    emitir_alertas(tarea, MoreAppTareaAlerta.TIPO_CREACION)
    registrar_auditoria_tarea(tarea, "CREADA")


def completar_tarea(
    tarea: MoreAppTareaEnviada,
    *,
    origen: str,
    integracion=None,
    detalle: Optional[Dict[str, Any]] = None,
    cuando=None,
) -> bool:
    if tarea.estado == MoreAppTareaEnviada.ESTADO_COMPLETADA:
        return False
    if tarea.estado == MoreAppTareaEnviada.ESTADO_ERROR:
        return False
    ahora = cuando or timezone.now()
    if timezone.is_naive(ahora):
        ahora = timezone.make_aware(ahora, timezone.get_current_timezone())
    tarea.estado = MoreAppTareaEnviada.ESTADO_COMPLETADA
    tarea.fecha_completado = ahora
    tarea.ultima_sync = timezone.now()
    update = ["estado", "fecha_completado", "ultima_sync"]
    if integracion is not None:
        tarea.integracion = integracion
        update.append("integracion")
    tarea.save(update_fields=update)
    registrar_evento(
        tarea,
        MoreAppTareaEvento.TIPO_COMPLETADA,
        origen=origen,
        detalle=detalle or {},
    )
    emitir_alertas(tarea, MoreAppTareaAlerta.TIPO_COMPLETADO)
    registrar_auditoria_tarea(tarea, "COMPLETADA")
    return True


def _form_id_informe(registro) -> str:
    data = registro.datos_recibidos if isinstance(getattr(registro, "datos_recibidos", None), dict) else {}
    info = data.get("info") if isinstance(data.get("info"), dict) else {}
    return str(
        info.get("formId")
        or info.get("form_id")
        or data.get("formId")
        or ""
    ).strip()


def _form_name_informe(registro) -> str:
    procesados = registro.datos_procesados if isinstance(getattr(registro, "datos_procesados", None), dict) else {}
    data = registro.datos_recibidos if isinstance(getattr(registro, "datos_recibidos", None), dict) else {}
    info = data.get("info") if isinstance(data.get("info"), dict) else {}
    return str(
        getattr(registro, "nombre_formulario", "")
        or procesados.get("form_name")
        or info.get("formName")
        or ""
    ).strip()


def _cuenta_informe(registro) -> str:
    procesados = registro.datos_procesados if isinstance(getattr(registro, "datos_procesados", None), dict) else {}
    data = registro.datos_recibidos if isinstance(getattr(registro, "datos_recibidos", None), dict) else {}
    campos = data.get("data") if isinstance(data.get("data"), dict) else {}
    candidatos = [
        procesados.get("cliente_codigo"),
        procesados.get("cliente"),
        cuenta_desde_precarga(procesados),
        cuenta_desde_precarga(campos),
    ]
    for item in candidatos:
        value = str(item or "").strip()
        if value:
            return value[:80]
    return ""


def _misma_form(tarea: MoreAppTareaEnviada, registro) -> bool:
    form_id = _form_id_informe(registro)
    if form_id and form_id == (tarea.form_id or ""):
        return True
    nombre = _norm(_form_name_informe(registro))
    if nombre and nombre == _norm(tarea.form_name):
        return True
    return False


def intentar_completar_por_informe(registro) -> Optional[MoreAppTareaEnviada]:
    """Empareja un IntegracionMoreApp nuevo con una tarea ASIGNADA. Idempotente."""
    if registro is None:
        return None
    ya = MoreAppTareaEnviada.objects.filter(integracion_id=registro.pk).first()
    if ya:
        return None
    cuenta = _cuenta_informe(registro)
    candidatas = list(
        MoreAppTareaEnviada.objects.filter(estado=MoreAppTareaEnviada.ESTADO_ASIGNADA).order_by(
            "fecha_creacion"
        )
    )
    mismas = [item for item in candidatas if _misma_form(item, registro)]
    if not mismas:
        return None
    elegida = None
    if cuenta:
        wanted = _norm(cuenta)
        por_cuenta = [item for item in mismas if _norm(item.cuenta) == wanted]
        if len(por_cuenta) == 1:
            elegida = por_cuenta[0]
        elif len(por_cuenta) > 1:
            limite = timezone.now() - timedelta(days=VENTANA_MATCH_DIAS)
            recientes = [
                item for item in por_cuenta
                if item.fecha_creacion and item.fecha_creacion >= limite
            ]
            if not recientes:
                return None
            elegida = max(recientes, key=lambda item: item.fecha_creacion)
    if elegida is None:
        limite = timezone.now() - timedelta(days=VENTANA_MATCH_DIAS)
        recientes = [
            item
            for item in mismas
            if item.fecha_creacion and item.fecha_creacion >= limite
        ]
        if cuenta:
            return None
        if len(recientes) == 1:
            elegida = recientes[0]
        else:
            return None
    if not elegida:
        return None
    ok = completar_tarea(
        elegida,
        origen=MoreAppTareaEvento.ORIGEN_INFORME,
        integracion=registro,
        detalle={"submission_id": str(getattr(registro, "moreapp_submission_id", "") or "")[:80]},
        cuando=getattr(registro, "fecha_recepcion", None),
    )
    return elegida if ok else None


def _items_tareas(raw: Any) -> List[Dict[str, Any]]:
    if isinstance(raw, list):
        return [item for item in raw if isinstance(item, dict)]
    if not isinstance(raw, dict):
        return []
    for key in ("elements", "data", "tasks", "content", "items"):
        value = raw.get(key)
        if isinstance(value, list):
            return [item for item in value if isinstance(item, dict)]
        if isinstance(value, dict):
            nested = value.get("content") or value.get("items")
            if isinstance(nested, list):
                return [item for item in nested if isinstance(item, dict)]
    return []


def _task_id_item(item: Dict[str, Any]) -> str:
    data = item.get("data") if isinstance(item.get("data"), dict) else {}
    return str(
        item.get("id")
        or item.get("taskId")
        or item.get("task_id")
        or data.get("id")
        or ""
    ).strip()


def _task_status_item(item: Dict[str, Any]) -> str:
    raw = item.get("status") or item.get("state") or item.get("taskStatus") or ""
    if isinstance(raw, dict):
        raw = raw.get("name") or raw.get("value") or raw.get("status") or ""
    return str(raw or "").strip().lower()


def _task_completed_at(item: Dict[str, Any]):
    for key in ("completedAt", "completed_at", "dateCompleted", "finishedAt", "completedDate"):
        raw = item.get(key)
        if not raw:
            continue
        if hasattr(raw, "tzinfo"):
            return raw
        parsed = parse_datetime(str(raw))
        if parsed:
            return parsed
        try:
            millis = int(raw)
            if millis > 10**12:
                millis = millis / 1000.0
            from datetime import datetime, timezone as dt_tz

            return datetime.fromtimestamp(millis, tz=dt_tz.utc)
        except (TypeError, ValueError, OSError):
            continue
    return None


def _tarea_api_completada(item: Dict[str, Any]) -> bool:
    status = _task_status_item(item)
    if status in _COMPLETED_STATUSES:
        return True
    if item.get("completed") is True or item.get("isCompleted") is True:
        return True
    if _task_completed_at(item) is not None and status in ("", "completed"):
        return True
    return False


def consultar_estado_tarea_api(tarea: MoreAppTareaEnviada, max_pages: int = 8) -> Dict[str, Any]:
    """Busca la tarea en MoreApp y dice si el destinatario ya la terminó."""
    from .moreapp_api import MoreAppApiConfigError, MoreAppApiError, list_form_tasks

    result: Dict[str, Any] = {
        "found": False,
        "status": "",
        "completada": False,
        "error": "",
        "item": None,
    }
    if not (tarea.form_id or "").strip() or not (tarea.task_id or "").strip():
        result["error"] = "Esta tarea no tiene un ID de MoreApp para consultar."
        return result
    wanted = str(tarea.task_id).strip()
    page = 0
    try:
        while page < max_pages:
            raw = list_form_tasks(tarea.form_id, page=page)
            items = _items_tareas(raw)
            if not items:
                break
            for item in items:
                if _task_id_item(item) == wanted:
                    result["found"] = True
                    result["status"] = _task_status_item(item)
                    result["completada"] = _tarea_api_completada(item)
                    result["item"] = item
                    return result
            if len(items) < 20:
                break
            page += 1
    except (MoreAppApiConfigError, MoreAppApiError) as exc:
        from .moreapp_api import _redact_secrets

        result["error"] = _redact_secrets(str(exc))[:240]
    return result


def revisar_tarea_desde_api(tarea: MoreAppTareaEnviada) -> Dict[str, Any]:
    """Consulta MoreApp y, si está COMPLETED, marca la tarea local."""
    result = consultar_estado_tarea_api(tarea)
    MoreAppTareaEnviada.objects.filter(pk=tarea.pk).update(ultima_sync=timezone.now())
    if result.get("completada") and result.get("found"):
        completar_tarea(
            tarea,
            origen=MoreAppTareaEvento.ORIGEN_API,
            detalle={"task_id": tarea.task_id, "status": result.get("status") or ""},
            cuando=_task_completed_at(result.get("item") or {}),
        )
        tarea.refresh_from_db()
    return result


_CACHE_TAREAS_AUTO_SYNC = "moreapp:tareas_auto_sync_ts"


def intervalo_auto_sync_tareas() -> int:
    from django.conf import settings

    intervalo = int(getattr(settings, "MOREAPP_TAREAS_AUTO_SYNC_SECONDS", 20) or 20)
    if intervalo < 20:
        intervalo = 20
    return intervalo


def sincronizar_tareas_si_corresponde(*, force: bool = False) -> Optional[Dict[str, int]]:
    """Consulta MoreApp y cierra tareas terminadas, con un intervalo para no repetir en cada clic."""
    from django.conf import settings
    from django.core.cache import cache

    if not force and not getattr(settings, "MOREAPP_API_ENABLED", False):
        return None
    intervalo = intervalo_auto_sync_tareas()
    if not force:
        ahora = timezone.now().timestamp()
        ultimo = cache.get(_CACHE_TAREAS_AUTO_SYNC)
        if ultimo and (ahora - float(ultimo)) < intervalo:
            return None
        cache.set(_CACHE_TAREAS_AUTO_SYNC, ahora, timeout=max(intervalo * 2, 120))
    try:
        return sincronizar_tareas_desde_api()
    except Exception:
        return None


def sincronizar_tareas_desde_api(max_pages: int = 8) -> Dict[str, int]:
    """Consulta MoreApp por formulario abierto.

    Mismo comportamiento de siempre; solo corta si se pasa un tope opcional de segundos
    (MOREAPP_TAREAS_SYNC_BUDGET_SECONDS) para no tumbar Passenger.
    """
    import time

    from django.conf import settings

    from .moreapp_api import MoreAppApiConfigError, MoreAppApiError, list_form_tasks

    stats = {"revisadas": 0, "completadas": 0, "errores": 0}
    abiertas = MoreAppTareaEnviada.objects.filter(
        estado=MoreAppTareaEnviada.ESTADO_ASIGNADA
    ).exclude(task_id="")
    form_ids = list(abiertas.values_list("form_id", flat=True).distinct())
    por_task: Dict[str, List[MoreAppTareaEnviada]] = {}
    for tarea in abiertas:
        por_task.setdefault(tarea.task_id, []).append(tarea)

    max_pages = max(1, int(max_pages or 1))
    # Tope blando: cortar antes del timeout del proxy (Internal Error en producción).
    presupuesto = float(getattr(settings, "MOREAPP_TAREAS_SYNC_BUDGET_SECONDS", 20) or 20)
    inicio = time.monotonic()
    for form_id in form_ids:
        if presupuesto > 0 and (time.monotonic() - inicio) >= presupuesto:
            break
        page = 0
        while page < max_pages:
            if presupuesto > 0 and (time.monotonic() - inicio) >= presupuesto:
                break
            try:
                raw = list_form_tasks(form_id, page=page)
            except (MoreAppApiConfigError, MoreAppApiError):
                stats["errores"] += 1
                break
            items = _items_tareas(raw)
            if not items:
                break
            for item in items:
                task_id = _task_id_item(item)
                if not task_id:
                    continue
                stats["revisadas"] += 1
                if not _tarea_api_completada(item):
                    continue
                for tarea in por_task.get(task_id, []):
                    if completar_tarea(
                        tarea,
                        origen=MoreAppTareaEvento.ORIGEN_API,
                        detalle={"task_id": task_id, "status": _task_status_item(item)},
                        cuando=_task_completed_at(item),
                    ):
                        stats["completadas"] += 1
            if len(items) < 20:
                break
            page += 1
        MoreAppTareaEnviada.objects.filter(
            form_id=form_id,
            estado=MoreAppTareaEnviada.ESTADO_ASIGNADA,
        ).update(ultima_sync=timezone.now())
    return stats


def _filtro_inbox(user) -> Q:
    filtro = Q(usuario=user)
    if getattr(user, "rol", None) in ROLES_INBOX:
        filtro = filtro | Q(broadcast=True)
    return filtro


def qs_alertas_inbox(user):
    if user is None or not getattr(user, "is_authenticated", False):
        return MoreAppTareaAlerta.objects.none()
    return (
        MoreAppTareaAlerta.objects.filter(_filtro_inbox(user))
        .select_related("tarea")
        .annotate(
            _pendiente=Case(
                When(leida_en__isnull=True, then=0),
                default=1,
                output_field=IntegerField(),
            )
        )
        .order_by("_pendiente", "broadcast", "-fecha_creacion", "-id")
    )


def serializar_alerta(alerta: MoreAppTareaAlerta) -> Dict[str, Any]:
    from django.urls import reverse

    tarea = getattr(alerta, "tarea", None)
    completada = alerta.tipo == MoreAppTareaAlerta.TIPO_COMPLETADO
    titulo = "Tarea completada" if completada else "Tarea asignada"
    partes: List[str] = []
    url = ""
    tarea_id = None
    if tarea is not None:
        tarea_id = tarea.pk
        if tarea.form_name:
            partes.append(tarea.form_name)
        if tarea.mensaje:
            partes.append(tarea.mensaje)
        if tarea.cuenta:
            partes.append("Cuenta %s" % tarea.cuenta)
        try:
            url = reverse("moreapp_tarea_detalle", args=[tarea.pk])
        except Exception:
            url = ""
    fecha = alerta.fecha_creacion
    fecha_local = timezone.localtime(fecha) if fecha else None
    return {
        "id": alerta.pk,
        "tipo": alerta.tipo,
        "titulo": titulo,
        "texto": " · ".join(partes) if partes else titulo,
        "url": url,
        "tarea_id": tarea_id,
        "leida": alerta.leida_en is not None,
        "fecha": fecha_local.strftime("%d/%m/%Y %H:%M") if fecha_local else "",
        "fecha_iso": fecha.isoformat() if fecha else "",
    }


def listar_alertas_inbox(user, limit: int = 40) -> Dict[str, Any]:
    tope = max(1, min(int(limit or 40), 80))
    qs = qs_alertas_inbox(user)
    vistos = set()
    items: List[Dict[str, Any]] = []
    for alerta in qs:
        clave = (alerta.tarea_id, alerta.tipo)
        if clave in vistos:
            continue
        vistos.add(clave)
        items.append(serializar_alerta(alerta))
        if len(items) >= tope:
            break
    payload = conteos_alertas_tareas(user)
    payload["items"] = items
    payload["total"] = qs.values("tarea_id", "tipo").distinct().count()
    return payload


def marcar_alerta_leida(user, pk: int) -> bool:
    if not pk or user is None or not getattr(user, "is_authenticated", False):
        return False
    n = (
        MoreAppTareaAlerta.objects.filter(_filtro_inbox(user), pk=pk, leida_en__isnull=True)
        .update(leida_en=timezone.now())
    )
    if n:
        _invalidar_caches()
    return n > 0


def marcar_alertas_leidas(user) -> int:
    if user is None or not getattr(user, "is_authenticated", False):
        return 0
    n = (
        MoreAppTareaAlerta.objects.filter(_filtro_inbox(user), leida_en__isnull=True)
        .update(leida_en=timezone.now())
    )
    if n:
        _invalidar_caches()
    return n


def conteos_alertas_tareas(user) -> Dict[str, int]:
    vacio = {
        "tareas_alertas": 0,
        "tareas_creacion": 0,
        "tareas_completado": 0,
    }
    if user is None or not getattr(user, "is_authenticated", False):
        return vacio
    visible = MoreAppTareaAlerta.objects.filter(leida_en__isnull=True).filter(_filtro_inbox(user))
    creacion = visible.filter(tipo=MoreAppTareaAlerta.TIPO_CREACION).values("tarea_id").distinct().count()
    completado = visible.filter(tipo=MoreAppTareaAlerta.TIPO_COMPLETADO).values("tarea_id").distinct().count()
    return {
        "tareas_alertas": creacion + completado,
        "tareas_creacion": creacion,
        "tareas_completado": completado,
    }


def kpis_tareas() -> Dict[str, Any]:
    ahora = timezone.now()
    hoy = timezone.localdate()
    d7 = ahora - timedelta(days=7)
    d30 = ahora - timedelta(days=30)
    qs = MoreAppTareaEnviada.objects.all()
    abiertas = qs.filter(estado=MoreAppTareaEnviada.ESTADO_ASIGNADA)
    completadas = qs.filter(estado=MoreAppTareaEnviada.ESTADO_COMPLETADA)
    duracion = completadas.filter(
        fecha_completado__isnull=False, fecha_creacion__gte=d30
    ).annotate(
        dur=ExpressionWrapper(
            F("fecha_completado") - F("fecha_creacion"),
            output_field=DurationField(),
        )
    ).aggregate(media=Avg("dur"))
    media = duracion.get("media")
    media_horas = None
    if media is not None:
        media_horas = round(media.total_seconds() / 3600.0, 1)
    por_formulario = list(
        qs.filter(fecha_creacion__gte=d30)
        .values("form_name")
        .annotate(c=Count("id"))
        .order_by("-c")[:8]
    )
    return {
        "hoy_creadas": qs.filter(fecha_creacion__date=hoy).count(),
        "hoy_completadas": completadas.filter(fecha_completado__date=hoy).count(),
        "d7_creadas": qs.filter(fecha_creacion__gte=d7).count(),
        "d7_completadas": completadas.filter(fecha_completado__gte=d7).count(),
        "d30_creadas": qs.filter(fecha_creacion__gte=d30).count(),
        "d30_completadas": completadas.filter(fecha_completado__gte=d30).count(),
        "abiertas": abiertas.count(),
        "errores": qs.filter(estado=MoreAppTareaEnviada.ESTADO_ERROR).count(),
        "vencidas": abiertas.filter(fecha_limite__lt=ahora).count(),
        "media_horas": media_horas,
        "por_formulario": por_formulario,
    }
