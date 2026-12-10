"""Crear y listar tareas MoreApp (aviso en la app, aparecen en Tareas)."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from io import BytesIO
from typing import Any, Dict, List, Optional, Tuple

from django.contrib import messages
from django.db.models import Q
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from clientes.models import Cliente
from web.decorators import admin_or_administrativo
from web.services.listado import (
    consulta_sin_pagina,
    conteo_por_campo,
    es_ajax,
    fecha_legible,
    leer_textos_get,
    paginar_consulta,
    parse_fecha_iso,
    pastilla_filtro,
    quitar_de_consulta,
    top_por_campo,
)

from .models import MoreAppFormularioAsignado, MoreAppTareaEnviada
from .moreapp_api import (
    MoreAppApiConfigError,
    MoreAppApiError,
    create_task,
    get_form,
    group_names_by_id,
    list_all_forms,
    list_datasource_entry_rows,
    list_users,
)
from .moreapp_catalogo_views import _as_list, _extract_version_fields, _form_row, _user_row
from .moreapp_cuentas import (
    anotar_destinatarios_visibles,
    aplicar_vinculos_a_usuarios,
    emails_que_coinciden_tecnico,
    etiquetas_destinatarios,
)
from .moreapp_api import assert_safe_id
from .moreapp_permisos import (
    anotar_permisos_grupos,
    anotar_permisos_usuarios,
)
from .moreapp_fuentes import fold_header
from .moreapp_registros_views import _campos_desde_formulario
from .moreapp_tareas_lote import (
    MAX_CANTIDAD,
    MAX_FILAS_LISTADO,
    MAX_LOTE,
    destino_listado,
    fila_cliente_en_copia_local,
    fila_cliente_en_fuente,
    parse_filas_listado,
    mensaje_tarea_listado,
    parse_lote_archivo,
    plantilla_xlsx,
    resolver_destinatario,
    resolver_formulario,
    split_destinatarios,
    unicos,
)

_SKIP_PREFILL = {
    "pin",
    "signature",
    "drawing",
    "file",
    "lookup",
    "search",
    "catalogue",
    "catalog",
    "header",
    "image",
    "subform",
    "photo",
    "location",
}


def _dt_from_local(raw: str):
    text = (raw or "").strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M"):
        try:
            naive = datetime.strptime(text, fmt)
            return timezone.make_aware(naive, timezone.get_current_timezone())
        except ValueError:
            continue
    return None


def _millis(aware) -> Optional[int]:
    if aware is None:
        return None
    return int(aware.timestamp() * 1000)


def _campos_precargables(campos: List[Dict[str, Any]]) -> List[Dict[str, str]]:
    rows = []
    seen = set()
    for campo in campos:
        widget = str(campo.get("widget") or "")
        key = str(campo.get("data_name") or "").strip()
        if not key or key in seen or widget in _SKIP_PREFILL:
            continue
        seen.add(key)
        rows.append(
            {
                "key": key,
                "label": str(campo.get("label") or key),
                "widget": widget,
            }
        )
    return rows


def _tiene_version_publicada(row: Dict[str, Any]) -> bool:
    version = str(row.get("published_version") or "").strip()
    if version:
        return True
    published = row.get("publishedVersion")
    if isinstance(published, dict):
        return bool(str(published.get("formVersion") or "").strip())
    return bool(str(published or "").strip())


def _ids_formularios_asignados(usuario) -> Optional[set]:
    """None = todos (ADMIN). El resto solo ve los formularios que tiene asignados."""
    if usuario is None or getattr(usuario, "rol", "") == "ADMIN":
        return None
    return set(
        MoreAppFormularioAsignado.objects.filter(usuario=usuario).values_list("form_id", flat=True)
    )


def _usuario_puede_ver_formulario(usuario, form_id: str) -> bool:
    permitidos = _ids_formularios_asignados(usuario)
    if permitidos is None:
        return True
    return str(form_id or "").strip() in permitidos


def _formularios_publicados() -> List[Dict[str, Any]]:
    rows = []
    for item in list_all_forms():
        if not isinstance(item, dict):
            continue
        row = _form_row(item)
        if str(row.get("status") or "").upper() == "TRASH":
            continue
        if not _tiene_version_publicada(row):
            continue
        rows.append(row)
    rows.sort(key=lambda row: (row.get("name") or "").casefold())
    return rows


def _formularios_visibles(rows: List[Dict[str, Any]], usuario) -> List[Dict[str, Any]]:
    permitidos = _ids_formularios_asignados(usuario)
    if permitidos is None:
        return rows
    return [row for row in rows if str(row.get("id") or "") in permitidos]


def _formularios_activos(usuario=None) -> List[Dict[str, Any]]:
    return _formularios_visibles(_formularios_publicados(), usuario)


def _group_ids_de_usuario(item: Dict[str, Any]) -> List[str]:
    raw_groups = item.get("groups") if isinstance(item.get("groups"), list) else []
    ids = []
    seen = set()
    for group in raw_groups:
        if isinstance(group, dict):
            gid = str(group.get("id") or group.get("groupId") or "").strip()
        else:
            gid = str(group or "").strip()
        if gid and gid not in seen:
            seen.add(gid)
            ids.append(gid)
    return ids


def _parece_id_moreapp(valor: str) -> bool:
    text = (valor or "").strip().lower()
    if not text:
        return False
    return all(ch in "0123456789abcdef" for ch in text) and len(text) >= 6


def _nombre_corto_usuario(item: Dict[str, Any]) -> str:
    settings_user = item.get("settings") if isinstance(item.get("settings"), dict) else {}
    full = " ".join(
        part
        for part in (
            str(settings_user.get("firstName") or "").strip(),
            str(settings_user.get("lastName") or "").strip(),
        )
        if part
    )
    for candidate in (
        settings_user.get("displayName"),
        settings_user.get("name"),
        full,
        item.get("username"),
    ):
        text = str(candidate or "").strip()
        if text:
            return text
    return ""


def _grupo_etiqueta(nombre: str, group_id: str, miembros: int, ejemplos: List[str]) -> str:
    n = miembros
    sufijo = "%s persona%s" % (n, "" if n == 1 else "s")
    if nombre and nombre != group_id and not _parece_id_moreapp(nombre):
        return "%s · %s" % (nombre, sufijo)
    extra = ", ".join(ejemplos[:3])
    if extra:
        return "%s · %s" % (sufijo, extra)
    return "Grupo · %s" % sufijo


def _detalle_grupo(miembros: int, ejemplos: List[str]) -> str:
    n = miembros
    sufijo = "%s persona%s" % (n, "" if n == 1 else "s")
    extra = ", ".join(ejemplos[:3])
    if extra:
        return "%s · %s" % (sufijo, extra)
    return sufijo


def _nombres_grupos_guardados(group_ids: List[Any]) -> List[str]:
    ids: List[str] = []
    for item in group_ids or []:
        if isinstance(item, dict):
            gid = str(item.get("id") or "").strip()
        else:
            gid = str(item or "").strip()
        if gid:
            ids.append(gid)
    official = group_names_by_id()
    labels = []
    for gid in ids:
        name = str(official.get(gid) or "").strip()
        if name and name != gid and not _parece_id_moreapp(name):
            labels.append(name)
    return labels


def _grupos_desde_usuarios(raw_users: Any) -> List[Dict[str, Any]]:
    grupos: Dict[str, Dict[str, str]] = {}
    counts: Dict[str, int] = {}
    ejemplos: Dict[str, List[str]] = {}
    official = group_names_by_id()
    for item in _items_de_lista(raw_users, ("users",)):
        if not isinstance(item, dict):
            continue
        visible = _nombre_corto_usuario(item)
        for gid in _group_ids_de_usuario(item):
            counts[gid] = counts.get(gid, 0) + 1
            if visible:
                names = ejemplos.setdefault(gid, [])
                if visible not in names and len(names) < 3:
                    names.append(visible)
            if gid in grupos:
                continue
            raw_groups = item.get("groups") if isinstance(item.get("groups"), list) else []
            nombre = str(official.get(gid) or "")
            if not nombre:
                for group in raw_groups:
                    if isinstance(group, dict) and str(group.get("id") or group.get("groupId") or "") == gid:
                        nombre = str(group.get("name") or group.get("label") or "")
                        break
            grupos[gid] = {"id": gid, "nombre": nombre}
    rows = []
    for gid, row in grupos.items():
        n = counts.get(gid, 0)
        sample = ejemplos.get(gid) or []
        api_name = str(row.get("nombre") or "").strip()
        if api_name == gid or _parece_id_moreapp(api_name):
            api_name = ""
        rows.append(
            {
                "id": gid,
                "nombre": _grupo_etiqueta(api_name, gid, n, sample),
                "detalle": _detalle_grupo(n, sample) if api_name else "",
            }
        )
    rows.sort(key=lambda item: (0 if item.get("detalle") else 1, (item.get("nombre") or "").lower()))
    return rows


def _emails_de_grupos(usuarios: List[Dict[str, Any]], group_ids: List[str]) -> List[str]:
    wanted = {item for item in group_ids if item}
    emails: List[str] = []
    seen = set()
    for user in usuarios:
        ids = set(user.get("group_ids") or [])
        if not wanted.intersection(ids):
            continue
        email = str(user.get("email") or "").strip()
        if email and email not in seen:
            seen.add(email)
            emails.append(email)
    return emails


def _usuarios_moreapp() -> Tuple[List[Dict[str, Any]], List[Dict[str, str]]]:
    raw = list_users()
    raw_items = _items_de_lista(raw, ("users",))
    rows = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        row = _user_row(item)
        row["group_ids"] = _group_ids_de_usuario(item)
        if row.get("disabled") or not row.get("email"):
            continue
        rows.append(row)
    linked = aplicar_vinculos_a_usuarios(rows)
    anotar_permisos_usuarios(linked, raw_items)
    grupos = _grupos_desde_usuarios(raw)
    anotar_permisos_grupos(grupos, linked)
    return linked, grupos


def _items_de_lista(raw: Any, extra_keys: Tuple[str, ...] = ()) -> List[Any]:
    items = _as_list(raw)
    if items:
        return items
    if isinstance(raw, dict):
        for key in extra_keys:
            value = raw.get(key)
            if isinstance(value, list):
                return value
    return []


def _coord(raw: str):
    text = (raw or "").strip().replace(",", ".")
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _payload_tarea(
    *,
    recipients: List[str],
    message: str,
    data: Dict[str, Any],
    envio: str,
    programada,
    limite,
    ubicacion: str,
    lat: str,
    lng: str,
) -> Dict[str, Any]:
    payload: Dict[str, Any] = {
        "recipients": list(recipients),
        "message": message,
        "data": data if isinstance(data, dict) else {},
        "publishInfo": {"type": "IMMEDIATE"},
    }
    if envio == "SCHEDULED" and programada is not None:
        payload["publishInfo"] = {"type": "SCHEDULED", "value": _millis(programada)}
    if limite is not None:
        payload["dueDate"] = _millis(limite)
    lat_n = _coord(lat)
    lng_n = _coord(lng)
    if lat_n is not None and lng_n is not None:
        formatted = ubicacion or ("%s, %s" % (lat_n, lng_n))
        payload["location"] = {
            "formattedValue": formatted,
            "coordinates": {"latitude": lat_n, "longitude": lng_n},
        }
    return payload


def _mensaje_error_tarea(exc: Exception) -> str:
    from .moreapp_api import _redact_secrets

    text = _redact_secrets(str(exc))
    lower = text.lower()
    if "no user has the necessary permissions" in lower:
        return (
            "MoreApp no creó la tarea: nadie de los destinatarios tiene acceso a ese formulario. "
            "Asígnaselo primero en MoreApp (usuarios o grupo) y vuelve a enviar."
        )
    if "published version" in lower:
        return (
            "MoreApp no creó la tarea: ese formulario no tiene una versión publicada. "
            "Publícalo en MoreApp y vuelve a enviar."
        )
    return text


def _error_visible_tarea(raw: str) -> str:
    text = (raw or "").strip()
    if not text:
        return ""
    return _mensaje_error_tarea(MoreAppApiError(text))


def _es_widget(campo: Dict[str, Any], *nombres: str) -> bool:
    widget = str(campo.get("widget") or "").lower()
    compact = "".join(ch for ch in widget if ch.isalnum())
    for nombre in nombres:
        needle = "".join(ch for ch in nombre.lower() if ch.isalnum())
        if widget == nombre.lower() or compact == needle or compact.endswith(needle) or compact.endswith(needle + "widget"):
            return True
    return False


def _campos_formulario(form_id: str, cache: Dict[str, List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
    if form_id in cache:
        return cache[form_id]
    campos: List[Dict[str, Any]] = []
    try:
        formulario = get_form(form_id)
        if isinstance(formulario, dict):
            campos = _campos_desde_formulario(formulario)
            if not campos:
                campos = _extract_version_fields(formulario)
    except (MoreAppApiConfigError, MoreAppApiError):
        campos = []
    cache[form_id] = campos
    return campos


def _precarga_search_cliente(
    campos: List[Dict[str, Any]],
    numero_cliente: str,
    cache: Dict[str, List[Dict[str, Any]]],
) -> Dict[str, Any]:
    numero = (numero_cliente or "").strip()
    if not numero:
        return {}
    search_fields = [item for item in campos if _es_widget(item, "search")]
    if not search_fields:
        return {}
    preferred = []
    for item in search_fields:
        haystack = "%s %s" % (item.get("data_name") or "", item.get("label") or "")
        lower = haystack.lower()
        if "cliente" in lower or "cuenta" in lower:
            preferred.append(item)
    data: Dict[str, Any] = {}
    for campo in preferred or search_fields:
        key = str(campo.get("data_name") or "").strip()
        ds_id = str(campo.get("datasource_id") or "").strip()
        if not key or not ds_id:
            continue
        fila = fila_cliente_en_copia_local(ds_id, numero)
        if fila:
            data[key] = fila
            break
        if ds_id not in cache:
            try:
                payload = list_datasource_entry_rows(ds_id)
                filas = payload.get("rows") if isinstance(payload, dict) else []
                cache[ds_id] = [row for row in filas if isinstance(row, dict)]
            except (MoreAppApiConfigError, MoreAppApiError):
                cache[ds_id] = []
        fila = fila_cliente_en_fuente(cache[ds_id], numero)
        if fila:
            data[key] = fila
            break
    return data


_CAMPOS_NUMERO_CLIENTE = {
    "cliente",
    "numerocliente",
    "numerodecliente",
    "nrocliente",
    "nrodecliente",
    "ndecliente",
    "cuenta",
    "numerocuenta",
    "numerodecuenta",
    "nrocuenta",
}


def _precarga_cliente(
    campos: List[Dict[str, Any]],
    numero_cliente: str,
    cache: Dict[str, List[Dict[str, Any]]],
) -> Dict[str, Any]:
    """Número de cliente en los campos de texto que lo piden, más la fila de la búsqueda de cliente."""
    numero = (numero_cliente or "").strip()
    if not numero:
        return {}
    data: Dict[str, Any] = {}
    for campo in campos:
        key = str(campo.get("data_name") or "").strip()
        if not key or str(campo.get("widget") or "") not in ("text", "barcode"):
            continue
        nombres = {fold_header(key), fold_header(campo.get("label") or "")}
        if nombres & _CAMPOS_NUMERO_CLIENTE:
            data[key] = numero
    data.update(_precarga_search_cliente(campos, numero, cache))
    return data


def _busqueda_precargada(data: Dict[str, Any]) -> bool:
    return any(isinstance(value, dict) for value in data.values())


def _destinatarios_finales(
    emails: List[str],
    group_ids: List[str],
    usuarios: List[Dict[str, Any]],
) -> Tuple[List[str], List[str], str]:
    emails_sel = unicos(emails)
    groups_sel = unicos(group_ids)
    all_recipients = unicos(emails_sel + _emails_de_grupos(usuarios, groups_sel))
    if not all_recipients:
        if groups_sel:
            return [], groups_sel, "El grupo elegido no tiene usuarios MoreApp activos con correo."
        return [], groups_sel, "Asigna la tarea a un usuario o grupo de MoreApp."
    return all_recipients, groups_sel, ""


def _enviar_tarea_registrada(
    *,
    form_id: str,
    form_name: str,
    recipients_sel: List[str],
    groups_sel: List[str],
    all_recipients: List[str],
    mensaje: str,
    data: Dict[str, Any],
    envio: str = "IMMEDIATE",
    programada=None,
    limite=None,
    ubicacion: str = "",
    lat: str = "",
    lng: str = "",
    user=None,
    cuenta: str = "",
    titulo: str = "",
    tipo_trabajo: str = "",
    cliente=None,
    proyecto_carga: str = "",
    observaciones: str = "",
) -> Tuple[MoreAppTareaEnviada, str]:
    payload = _payload_tarea(
        recipients=all_recipients,
        message=mensaje,
        data=data,
        envio=envio,
        programada=programada,
        limite=limite,
        ubicacion=ubicacion,
        lat=lat,
        lng=lng,
    )
    tarea = MoreAppTareaEnviada(
        form_id=form_id,
        form_name=form_name,
        mensaje=mensaje,
        destinatarios=recipients_sel,
        grupos=groups_sel,
        envio=envio,
        programada_para=programada,
        fecha_limite=limite,
        ubicacion=(ubicacion or "")[:255],
        latitud=(lat or "")[:40],
        longitud=(lng or "")[:40],
        datos_precarga=data,
        creado_por=user,
        cuenta=(cuenta or "")[:80],
        titulo=(titulo or mensaje or "")[:200],
        tipo_trabajo=tipo_trabajo if tipo_trabajo in {
            code for code, _label in MoreAppTareaEnviada.TIPO_TRABAJO_CHOICES
        } else "",
        proyecto_carga_administrativa=(proyecto_carga or "")[:255],
        observaciones=observaciones or "",
        cliente=cliente,
    )
    from .moreapp_tareas_ciclo import cuenta_desde_precarga, registrar_ciclo_envio

    if cliente is not None:
        if not tarea.cuenta:
            tarea.cuenta = (cliente.numero_cliente or "")[:80]
        if not tarea.ubicacion:
            tarea.ubicacion = " ".join(
                part for part in (cliente.direccion, getattr(cliente, "comuna", "") or "") if part
            ).strip()[:255]
    if not tarea.cuenta:
        tarea.cuenta = cuenta_desde_precarga(data)
    live = None
    live_pub = False
    try:
        live = get_form(form_id) if form_id else {}
        if isinstance(live, dict):
            live_pub = _tiene_version_publicada(live) or _tiene_version_publicada(_form_row(live))
    except (MoreAppApiConfigError, MoreAppApiError):
        live = None
    if isinstance(live, dict) and not live_pub:
        translated = _mensaje_error_tarea(
            MoreAppApiError("Could not find published version for this form")
        )
        tarea.error = translated
        tarea.save()
        registrar_ciclo_envio(tarea)
        return tarea, translated
    try:
        created = create_task(form_id, payload)
        task_id = ""
        if isinstance(created, dict):
            task_id = str(created.get("id") or created.get("taskId") or "")
            if not task_id and isinstance(created.get("data"), dict):
                task_id = str(created["data"].get("id") or "")
        tarea.task_id = task_id[:80]
        tarea.save()
        registrar_ciclo_envio(tarea)
        return tarea, ""
    except (MoreAppApiConfigError, MoreAppApiError) as exc:
        translated = _mensaje_error_tarea(exc)
        tarea.error = translated
        tarea.save()
        registrar_ciclo_envio(tarea)
        return tarea, translated


def _contexto_destinatarios(request, *, para_asignar=False):
    context = {
        "formularios": [],
        "usuarios": [],
        "grupos": [],
        "error": "",
        "form_id": (request.POST.get("form_id") or request.GET.get("form_id") or "").strip(),
        "mensaje": (request.POST.get("mensaje") or "").strip(),
        "fecha_limite": (request.POST.get("fecha_limite") or "").strip(),
        "usuarios_sel": [item.strip() for item in request.POST.getlist("usuarios") if item.strip()],
        "grupos_sel": [item.strip() for item in request.POST.getlist("grupos") if item.strip()],
        "resultados": [],
        "max_lote": MAX_LOTE,
    }
    try:
        publicados = _formularios_publicados()
        usuario = getattr(request, "user", None)
        context["formularios"] = publicados if para_asignar else _formularios_visibles(publicados, usuario)
        usuarios, grupos = _usuarios_moreapp()
        context["usuarios"] = usuarios
        context["grupos"] = grupos
    except (MoreAppApiConfigError, MoreAppApiError) as exc:
        context["error"] = _mensaje_error_tarea(exc)
        messages.error(request, _mensaje_error_tarea(exc))
    return context


def _clientes_para_lote() -> List[Cliente]:
    return list(
        Cliente.objects.filter(activo=True)
        .exclude(numero_cliente__in=["", "0"])
        .order_by("numero_cliente")
        .only("id", "numero_cliente", "direccion", "comuna")[:400]
    )


def _cliente_por_id(raw) -> Optional[Cliente]:
    try:
        pk = int(raw or 0)
    except (TypeError, ValueError):
        return None
    if pk <= 0:
        return None
    return Cliente.objects.filter(pk=pk).first()


def _sugerencias_proyecto() -> List[str]:
    if "proyecto_carga_administrativa" not in _nombres_campos_tarea():
        return []
    return list(
        MoreAppTareaEnviada.objects.exclude(proyecto_carga_administrativa="")
        .values_list("proyecto_carga_administrativa", flat=True)
        .distinct()
        .order_by("proyecto_carga_administrativa")[:40]
    )


def _fecha_corta(valor) -> str:
    if not valor:
        return ""
    try:
        local = timezone.localtime(valor)
    except (ValueError, TypeError, OverflowError):
        local = valor
    return local.strftime("%d/%m/%Y %H:%M")


def _payload_estado_tarea(tarea: MoreAppTareaEnviada, *, detalle: bool = False) -> Dict[str, Any]:
    from .moreapp_tareas_pdf import campos_rellenados_tarea, tarea_permite_pdf

    puede_pdf = tarea_permite_pdf(tarea)
    registro = getattr(tarea, "integracion", None)
    submission_id = ""
    if registro is not None:
        submission_id = str(registro.moreapp_submission_id or "").strip()
        if len(submission_id) < 8:
            submission_id = ""
    payload: Dict[str, Any] = {
        "id": tarea.pk,
        "estado": tarea.estado,
        "estado_label": tarea.get_estado_display(),
        "puede_pdf": puede_pdf,
        "tiene_informe": bool(tarea.integracion_id),
        "pdf_url": reverse("moreapp_tarea_pdf", args=[tarea.pk]) if puede_pdf else "",
        "fecha_completado": _fecha_corta(tarea.fecha_completado),
        "ultima_sync": _fecha_corta(tarea.ultima_sync),
    }
    if detalle:
        from .moreapp_respuestas import respuestas_desde_registro

        payload["campos_rellenados"] = campos_rellenados_tarea(tarea)
        payload["respuestas"] = respuestas_desde_registro(registro) if registro is not None else []
        payload["informe_url"] = (
            reverse("reportes_moreapp_detalle", args=[registro.pk]) if registro is not None else ""
        )
        payload["contenido_url"] = (
            reverse("moreapp_api_registro", args=[tarea.form_id, submission_id])
            if submission_id and tarea.form_id
            else ""
        )
    return payload


def _colas_conteo_tareas() -> Dict[str, int]:
    from django.db.models import Count, Q

    ahora = timezone.now()
    totales = MoreAppTareaEnviada.objects.aggregate(
        pendientes=Count("id", filter=Q(estado=MoreAppTareaEnviada.ESTADO_PENDIENTE)),
        en_campo=Count("id", filter=Q(estado=MoreAppTareaEnviada.ESTADO_ASIGNADA)),
        completadas=Count("id", filter=Q(estado=MoreAppTareaEnviada.ESTADO_COMPLETADA)),
        errores=Count("id", filter=Q(estado=MoreAppTareaEnviada.ESTADO_ERROR)),
        vencidas=Count(
            "id",
            filter=Q(
                estado=MoreAppTareaEnviada.ESTADO_ASIGNADA,
                fecha_limite__lt=ahora,
            ),
        ),
    )
    return {
        "pendientes": int(totales.get("pendientes") or 0),
        "en_campo": int(totales.get("en_campo") or 0),
        "completadas": int(totales.get("completadas") or 0),
        "errores": int(totales.get("errores") or 0),
        "vencidas": int(totales.get("vencidas") or 0),
    }


def _nombres_campos_tarea() -> set:
    return {f.name for f in MoreAppTareaEnviada._meta.get_fields()}


def _relaciones_fk_tarea(*nombres: str) -> List[str]:
    existentes = {
        f.name
        for f in MoreAppTareaEnviada._meta.get_fields()
        if getattr(f, "is_relation", False)
        and not getattr(f, "many_to_many", False)
        and not getattr(f, "one_to_many", False)
    }
    return [nombre for nombre in nombres if nombre in existentes]


def _qs_tareas_con_relaciones():
    related = _relaciones_fk_tarea("creado_por", "integracion", "cliente")
    qs = MoreAppTareaEnviada.objects.select_related(*related) if related else MoreAppTareaEnviada.objects.all()
    if "eventos" in _nombres_campos_tarea():
        qs = qs.prefetch_related("eventos")
    return qs


_CLAVES_FILTRO_TAREA = (
    "estado",
    "formulario",
    "tipo_trabajo",
    "cuenta",
    "proyecto_carga",
    "destinatario",
    "buscar",
    "fecha_desde",
    "fecha_hasta",
    "periodo",
    "cola",
)


def _filtros_get(request) -> Dict[str, str]:
    """Un solo lugar lee los parámetros del listado, la exportación y el sondeo."""
    return leer_textos_get(request, _CLAVES_FILTRO_TAREA, ("periodo", "cola"))


def _resumen_tareas_qs(qs) -> Dict[str, Any]:
    """Totales del queryset ya filtrado, para la pantalla y el sondeo.
    Caso futuro: otro resumen por estado; adapta choices, informe y fecha límite.
    """
    por_estado = conteo_por_campo(qs)
    return {
        "total": qs.count(),
        "abiertas": por_estado.get(MoreAppTareaEnviada.ESTADO_ASIGNADA, 0),
        "completadas": por_estado.get(MoreAppTareaEnviada.ESTADO_COMPLETADA, 0),
        "errores": por_estado.get(MoreAppTareaEnviada.ESTADO_ERROR, 0),
        "con_informe": qs.filter(integracion__isnull=False).count(),
        "vencidas": qs.filter(
            estado=MoreAppTareaEnviada.ESTADO_ASIGNADA,
            fecha_limite__lt=timezone.now(),
        ).count(),
        "por_formulario": top_por_campo(qs, "form_name", limite=8, alias="n", omitir_vacio=True),
    }


def _queryset_tareas_filtrado(request, *, aplicar_filtros: bool = True, solo_abiertas: bool = False):
    qs = _qs_tareas_con_relaciones()
    if not aplicar_filtros:
        if solo_abiertas:
            qs = qs.exclude(estado=MoreAppTareaEnviada.ESTADO_COMPLETADA)
        return qs

    filtros = _filtros_get(request)
    estado_filtro = filtros["estado"]
    form_filtro = filtros["formulario"]
    cuenta_filtro = filtros["cuenta"]
    buscar = filtros["buscar"]
    fecha_desde = filtros["fecha_desde"]
    fecha_hasta = filtros["fecha_hasta"]
    periodo = filtros["periodo"]
    cola_filtro = filtros["cola"]
    if solo_abiertas and cola_filtro == "completadas":
        cola_filtro = ""
    tipo_filtro = filtros["tipo_trabajo"]
    proyecto_filtro = filtros["proyecto_carga"]
    destinatario_filtro = filtros["destinatario"]

    if cola_filtro == "pendientes":
        qs = qs.filter(estado=MoreAppTareaEnviada.ESTADO_PENDIENTE)
    elif cola_filtro == "en_campo":
        qs = qs.filter(estado=MoreAppTareaEnviada.ESTADO_ASIGNADA)
    elif cola_filtro == "completadas":
        qs = qs.filter(estado=MoreAppTareaEnviada.ESTADO_COMPLETADA)
    elif cola_filtro == "errores":
        qs = qs.filter(estado=MoreAppTareaEnviada.ESTADO_ERROR)
    elif cola_filtro == "vencidas":
        qs = qs.filter(
            estado=MoreAppTareaEnviada.ESTADO_ASIGNADA,
            fecha_limite__lt=timezone.now(),
        )
    if estado_filtro:
        qs = qs.filter(estado=estado_filtro)
    if form_filtro:
        qs = qs.filter(Q(form_name=form_filtro) | Q(form_id=form_filtro))
    campos = _nombres_campos_tarea()
    if cuenta_filtro:
        q_cuenta = Q(cuenta__icontains=cuenta_filtro)
        if "cliente" in campos:
            q_cuenta |= Q(cliente__numero_cliente__icontains=cuenta_filtro)
        qs = qs.filter(q_cuenta)
    if tipo_filtro and "tipo_trabajo" in campos:
        qs = qs.filter(tipo_trabajo=tipo_filtro)
    if proyecto_filtro and "proyecto_carga_administrativa" in campos:
        qs = qs.filter(proyecto_carga_administrativa__icontains=proyecto_filtro)
    if destinatario_filtro:
        q_dest = Q(destinatarios__icontains=destinatario_filtro)
        for email in emails_que_coinciden_tecnico(destinatario_filtro):
            q_dest |= Q(destinatarios__icontains=email)
        qs = qs.filter(q_dest)
    if buscar:
        q_buscar = (
            Q(mensaje__icontains=buscar)
            | Q(form_name__icontains=buscar)
            | Q(cuenta__icontains=buscar)
            | Q(task_id__icontains=buscar)
        )
        for extra in ("titulo", "proyecto_carga_administrativa", "observaciones"):
            if extra in campos:
                q_buscar |= Q(**{"%s__icontains" % extra: buscar})
        qs = qs.filter(q_buscar)
    ahora = timezone.now()
    if periodo == "7":
        qs = qs.filter(fecha_creacion__gte=ahora - timedelta(days=7))
    elif periodo == "30":
        qs = qs.filter(fecha_creacion__gte=ahora - timedelta(days=30))
    else:
        if fecha_desde:
            d0 = parse_fecha_iso(fecha_desde)
            if d0:
                qs = qs.filter(fecha_creacion__date__gte=d0)
        if fecha_hasta:
            d1 = parse_fecha_iso(fecha_hasta)
            if d1:
                qs = qs.filter(fecha_creacion__date__lte=d1)
    if solo_abiertas:
        qs = qs.exclude(estado=MoreAppTareaEnviada.ESTADO_COMPLETADA)
    return qs


def _exportar_tareas_excel(tareas: List[MoreAppTareaEnviada]):
    import openpyxl
    from openpyxl.styles import Font

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Tareas MoreApp"
    headers = [
        "ID",
        "Titulo",
        "Mensaje",
        "Formulario",
        "Tipo",
        "Estado",
        "CUENTA",
        "Cliente",
        "Direccion",
        "Comuna",
        "Proyecto",
        "Destinatarios",
        "Ubicacion",
        "Fecha creacion",
        "Fecha asignacion",
        "Fecha limite",
        "Fecha completado",
        "Creada por",
        "Observaciones",
    ]
    ws.append(headers)
    for cell in ws[1]:
        cell.font = Font(bold=True)
    tipos = dict(MoreAppTareaEnviada.TIPO_TRABAJO_CHOICES)
    for tarea in tareas:
        cliente = tarea.cliente
        ws.append(
            [
                tarea.pk,
                tarea.titulo or "",
                tarea.mensaje or "",
                tarea.form_name or tarea.form_id,
                tipos.get(tarea.tipo_trabajo, tarea.tipo_trabajo or ""),
                tarea.get_estado_display(),
                tarea.cuenta or (cliente.numero_cliente if cliente else ""),
                (getattr(cliente, "customer_name", None) or "") if cliente else "",
                (cliente.direccion if cliente else "") or "",
                (cliente.comuna if cliente else "") or "",
                tarea.proyecto_carga_administrativa or "",
                ", ".join(etiquetas_destinatarios(tarea.destinatarios or [])),
                tarea.ubicacion or "",
                tarea.fecha_creacion.strftime("%d/%m/%Y %H:%M") if tarea.fecha_creacion else "",
                tarea.fecha_asignacion.strftime("%d/%m/%Y %H:%M") if tarea.fecha_asignacion else "",
                tarea.fecha_limite.strftime("%d/%m/%Y %H:%M") if tarea.fecha_limite else "",
                tarea.fecha_completado.strftime("%d/%m/%Y %H:%M") if tarea.fecha_completado else "",
                getattr(tarea.creado_por, "nombre_interno", "") or "",
                tarea.observaciones or "",
            ]
        )
    return wb


_COLAS_TAREA = {
    "pendientes": "Sin asignar",
    "en_campo": "En campo",
    "completadas": "Completadas",
    "vencidas": "Vencidas",
    "errores": "Con error",
}


def _filtros_activos_tareas(params, filtros: Dict[str, str]) -> List[Dict[str, str]]:
    """Pastillas de los filtros aplicados, con el enlace para quitar solo ese."""
    estados = dict(MoreAppTareaEnviada.ESTADO_CHOICES)
    tipos = dict(getattr(MoreAppTareaEnviada, "TIPO_TRABAJO_CHOICES", ()))
    activos = []

    def agregar(claves, titulo, valor):
        pastilla = pastilla_filtro(params, claves, titulo, valor)
        if pastilla:
            activos.append(pastilla)

    agregar(("estado",), "Estado", estados.get(filtros["estado"], filtros["estado"]))
    agregar(("formulario",), "Formulario", filtros["formulario"])
    agregar(("tipo_trabajo",), "Tipo", tipos.get(filtros["tipo_trabajo"], filtros["tipo_trabajo"]))
    agregar(("cuenta",), "CUENTA", filtros["cuenta"])
    agregar(("proyecto_carga",), "Proyecto", filtros["proyecto_carga"])
    agregar(("destinatario",), "Destinatario", filtros["destinatario"])
    agregar(("buscar",), "Buscar", filtros["buscar"])
    if filtros["cola"] in _COLAS_TAREA:
        agregar(("cola",), "Cola", _COLAS_TAREA[filtros["cola"]])
    desde, hasta = filtros["fecha_desde"], filtros["fecha_hasta"]
    if desde or hasta:
        agregar(
            ("fecha_desde", "fecha_hasta"),
            "Fecha",
            "%s → %s" % (
                fecha_legible(desde) if desde else "…",
                fecha_legible(hasta) if hasta else "…",
            ),
        )
    if filtros["periodo"] in ("7", "30"):
        agregar(("periodo",), "Periodo", "Últimos %s días" % filtros["periodo"])
    return activos


def _render_tareas_list(request, extra: Optional[Dict[str, Any]] = None, *, lote_modal: str = ""):
    context = dict(extra or {})
    for clave, vacio in (
        ("formularios", []),
        ("usuarios", []),
        ("grupos", []),
        ("error", ""),
        ("form_id", ""),
        ("mensaje", ""),
        ("fecha_limite", ""),
        ("usuarios_sel", []),
        ("grupos_sel", []),
        ("clientes", []),
        ("clientes_sel", []),
        ("numeros_extra", ""),
        ("archivo_nombre", ""),
        ("resultados", []),
    ):
        context.setdefault(clave, vacio)
    context.setdefault("max_lote", MAX_LOTE)
    context.setdefault("max_cantidad", MAX_CANTIDAD)
    context.setdefault("max_filas_listado", MAX_FILAS_LISTADO)
    context["lote_modal"] = lote_modal or context.get("lote_modal") or (request.GET.get("lote") or "").strip()
    from .moreapp_tareas_ciclo import (
        conteos_alertas_tareas,
        intervalo_auto_sync_tareas,
    )

    # No sincronizar MoreApp aquí: bloquea el HTML (timeout/500 en producción).
    # El sondeo AJAX (/estado/) actualiza estados en segundo plano.

    context["tareas_aviso"] = conteos_alertas_tareas(getattr(request, "user", None))
    filtros = _filtros_get(request)
    qs = _queryset_tareas_filtrado(request)
    resumen = _resumen_tareas_qs(qs)

    page_obj, per_page = paginar_consulta(request, qs)
    tareas = list(page_obj.object_list)
    for tarea in tareas:
        tarea.grupos_nombres = _nombres_grupos_guardados(tarea.grupos)
        tarea.tiene_contenido = bool(tarea.integracion_id) or tarea.estado == MoreAppTareaEnviada.ESTADO_COMPLETADA
        tarea.puede_pdf = tarea.estado == MoreAppTareaEnviada.ESTADO_COMPLETADA
    anotar_destinatarios_visibles(tareas)

    query_params = consulta_sin_pagina(request.GET)
    context.update({
        "tareas": tareas,
        "page_obj": page_obj,
        "query_string": query_params.urlencode(),
        "tareas_auto_refresh_seconds": intervalo_auto_sync_tareas(),
        "filtros_activos": _filtros_activos_tareas(query_params, filtros),
        "query_sin_filtros": quitar_de_consulta(query_params, *_CLAVES_FILTRO_TAREA),
        "cola_filtro": filtros["cola"],
        "colas_conteo": _colas_conteo_tareas(),
        "tipos_trabajo": getattr(MoreAppTareaEnviada, "TIPO_TRABAJO_CHOICES", ()),
        "formularios_filtro": list(
            MoreAppTareaEnviada.objects.exclude(form_name="")
            .values_list("form_name", flat=True)
            .distinct()
            .order_by("form_name")
        ),
        "estados_filtro": MoreAppTareaEnviada.ESTADO_CHOICES,
        "resumen": resumen,
    })
    return render(request, "integraciones/moreapp_tareas.html", context)


def _payload_lote_csv(
    *,
    message: str,
    success: bool,
    enviadas: int = 0,
    fallidas: int = 0,
    resultados: Optional[List[Dict[str, Any]]] = None,
    error: str = "",
    archivo_nombre: str = "",
    truncado: bool = False,
) -> Dict[str, Any]:
    return {
        "success": success,
        "ok": success,
        "message": message,
        "exitosas": enviadas,
        "fallidas": fallidas,
        "resultados": resultados or [],
        "error": error,
        "archivo_nombre": archivo_nombre,
        "truncado": truncado,
    }


def _respuesta_lote_csv(
    request,
    *,
    message: str,
    success: bool,
    enviadas: int = 0,
    fallidas: int = 0,
    resultados: Optional[List[Dict[str, Any]]] = None,
    error: str = "",
    archivo_nombre: str = "",
    truncado: bool = False,
    status: int = 200,
    context: Optional[Dict[str, Any]] = None,
):
    payload = _payload_lote_csv(
        message=message,
        success=success,
        enviadas=enviadas,
        fallidas=fallidas,
        resultados=resultados,
        error=error,
        archivo_nombre=archivo_nombre,
        truncado=truncado,
    )
    if es_ajax(request):
        return JsonResponse(payload, status=status)
    if success and not fallidas:
        messages.success(request, message)
        return redirect("moreapp_tareas_list")
    if enviadas:
        messages.warning(request, message)
    else:
        messages.error(request, message)
    ctx = dict(context or {})
    ctx["resultados"] = resultados or []
    ctx["archivo_nombre"] = archivo_nombre
    return _render_tareas_list(request, ctx, lote_modal="csv")


def _payload_lote_clientes(context: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "ok": not bool(context.get("error")),
        "error": context.get("error") or "",
        "max_lote": context.get("max_lote") or MAX_LOTE,
        "max_cantidad": MAX_CANTIDAD,
        "max_filas_listado": MAX_FILAS_LISTADO,
        "formularios": [
            {"id": item.get("id") or "", "name": item.get("name") or item.get("id") or ""}
            for item in context.get("formularios") or []
        ],
        "usuarios": [
            {
                "email": item.get("email") or "",
                "nombre": item.get("nombre") or item.get("email") or "",
                "tecnico_nombre": item.get("tecnico_nombre") or "",
                "enlazado": bool(item.get("enlazado")),
                "form_ids": list(item.get("form_ids") or []),
                "conoce_permisos": bool(item.get("conoce_permisos")),
            }
            for item in context.get("usuarios") or []
        ],
        "grupos": [
            {
                "id": item.get("id") or "",
                "nombre": item.get("nombre") or "",
                "detalle": item.get("detalle") or "",
                "form_ids": list(item.get("form_ids") or []),
            }
            for item in context.get("grupos") or []
        ],
        "conoce_permisos": any(
            item.get("conoce_permisos") for item in context.get("usuarios") or []
        ),
        "clientes": [
            {
                "id": cliente.pk,
                "numero_cliente": cliente.numero_cliente,
                "direccion": cliente.direccion,
                "comuna": cliente.comuna,
            }
            for cliente in context.get("clientes") or []
        ],
        "tipos_trabajo": [
            {"id": code, "name": label}
            for code, label in getattr(MoreAppTareaEnviada, "TIPO_TRABAJO_CHOICES", ())
        ],
        "sugerencias_proyecto": list(context.get("sugerencias_proyecto") or _sugerencias_proyecto()),
    }


@admin_or_administrativo
def tareas_list_view(request):
    return _render_tareas_list(request)


def _etiqueta_estado_moreapp(status: str) -> str:
    raw = (status or "").strip().lower()
    return {
        "in_progress": "en curso",
        "completed": "completada",
        "revoked": "revocada",
        "declined": "rechazada",
    }.get(raw) or (status or "en curso")


@require_POST
@admin_or_administrativo
def tareas_sincronizar_view(request):
    from .moreapp_tareas_ciclo import sincronizar_tareas_desde_api

    try:
        stats = sincronizar_tareas_desde_api()
    except (MoreAppApiConfigError, MoreAppApiError) as exc:
        messages.error(request, _mensaje_error_tarea(exc))
        return redirect("moreapp_tareas_list")
    if stats.get("completadas"):
        messages.success(
            request,
            "MoreApp reportó %s tarea%s terminada%s. Ya aparecen como completadas."
            % (
                stats["completadas"],
                "" if stats["completadas"] == 1 else "s",
                "" if stats["completadas"] == 1 else "s",
            ),
        )
    else:
        messages.info(
            request,
            "Ninguna tarea asignada aparece como terminada en MoreApp. Siguen en curso.",
        )
    if stats.get("errores"):
        messages.warning(
            request,
            "No se pudo consultar %s formulario%s en MoreApp."
            % (stats["errores"], "" if stats["errores"] == 1 else "s"),
        )
    return redirect("moreapp_tareas_list")


def _aviso_sync_listado(stats: Dict[str, Any]) -> Dict[str, str]:
    completadas = int(stats.get("completadas") or 0)
    errores = int(stats.get("errores") or 0)
    if completadas:
        return {
            "tipo": "success",
            "mensaje": "MoreApp reportó %s tarea%s terminada%s. Ya aparecen como completadas."
            % (
                completadas,
                "" if completadas == 1 else "s",
                "" if completadas == 1 else "s",
            ),
        }
    if errores:
        return {
            "tipo": "warning",
            "mensaje": "No se pudo consultar %s formulario%s en MoreApp."
            % (errores, "" if errores == 1 else "s"),
        }
    return {
        "tipo": "info",
        "mensaje": "Ninguna tarea asignada aparece como terminada en MoreApp. Siguen en curso.",
    }


def _aviso_sync_detalle(tarea: MoreAppTareaEnviada, result: Optional[Dict[str, Any]]) -> Dict[str, str]:
    result = result or {}
    if result.get("error"):
        return {"tipo": "danger", "mensaje": str(result["error"])}
    if tarea.estado == MoreAppTareaEnviada.ESTADO_COMPLETADA:
        return {
            "tipo": "success",
            "mensaje": "El destinatario ya terminó esta tarea en MoreApp. Quedó marcada como completada.",
        }
    if result.get("found"):
        return {
            "tipo": "info",
            "mensaje": "Sigue asignada en MoreApp (%s). Aún no la terminan."
            % _etiqueta_estado_moreapp(result.get("status") or ""),
        }
    return {
        "tipo": "warning",
        "mensaje": "MoreApp no devolvió esta tarea. Puede seguir pendiente o el aviso no llegó a crearse.",
    }


def _cuerpo_json(request) -> Dict[str, Any]:
    if request.content_type and "json" in (request.content_type or ""):
        try:
            raw = json.loads(request.body.decode("utf-8") or "{}")
        except (TypeError, ValueError, UnicodeDecodeError):
            return {}
        return raw if isinstance(raw, dict) else {}
    return {key: request.POST.get(key) for key in request.POST}


def _inbox_con_validacion(request, payload):
    """Añade el aviso de informes que todavía faltan por validar."""
    por = 0
    try:
        from web.moreapp_avisos import _conteos_globales_aviso

        if getattr(request.user, "rol", None) in ("ADMIN", "ADMINISTRATIVO"):
            por = int(_conteos_globales_aviso(request.user).get("por_revisar") or 0)
    except Exception:
        por = 0
    payload["por_validar"] = por
    payload["avisos_total"] = int(payload.get("tareas_alertas") or 0) + por
    if por:
        items = list(payload.get("items") or [])
        items.insert(
            0,
            {
                "id": "validacion",
                "tipo": "VALIDACION",
                "titulo": "Informes por validar",
                "texto": "Faltan %s informe(s) por validar." % por,
                "fecha": "",
                "url": "/operacional/validacion-moreapp/",
                "leida": False,
            },
        )
        payload["items"] = items
    return payload


@require_GET
@admin_or_administrativo
def notificaciones_list_view(request):
    """Bandeja persistente de alertas del perfil (campana)."""
    from .moreapp_tareas_ciclo import listar_alertas_inbox

    payload = listar_alertas_inbox(request.user)
    payload["ok"] = True
    return JsonResponse(_inbox_con_validacion(request, payload))


@require_POST
@admin_or_administrativo
def notificaciones_leer_view(request):
    """Marca una alerta o todas como leídas, sin borrar el historial."""
    from .moreapp_tareas_ciclo import (
        listar_alertas_inbox,
        marcar_alerta_leida,
        marcar_alertas_leidas,
    )

    body = _cuerpo_json(request)
    todas = str(body.get("todas") or "").strip().lower() in ("1", "true", "yes")
    pk_raw = body.get("id")
    if todas:
        marcar_alertas_leidas(request.user)
    elif pk_raw not in (None, ""):
        try:
            marcar_alerta_leida(request.user, int(pk_raw))
        except (TypeError, ValueError):
            return JsonResponse({"ok": False, "error": "Identificador inválido."}, status=400)
    else:
        return JsonResponse({"ok": False, "error": "Indica la notificación o todas."}, status=400)
    payload = listar_alertas_inbox(request.user)
    payload["ok"] = True
    return JsonResponse(_inbox_con_validacion(request, payload))


@require_GET
@admin_or_administrativo
def tareas_estado_view(request):
    """Sincroniza MoreApp y devuelve solo el estado de las tareas visibles."""
    from django.core.cache import cache

    from .moreapp_tareas_ciclo import (
        _CACHE_TAREAS_AUTO_SYNC,
        intervalo_auto_sync_tareas,
        revisar_tarea_desde_api,
        sincronizar_tareas_desde_api,
        sincronizar_tareas_si_corresponde,
    )

    pk_raw = (request.GET.get("pk") or "").strip()
    ids_raw = (request.GET.get("ids") or "").strip()
    force = (request.GET.get("force") or "").strip().lower() in ("1", "true", "yes")
    try:
        if pk_raw:
            if force:
                try:
                    sincronizar_tareas_desde_api()
                except (MoreAppApiConfigError, MoreAppApiError) as exc:
                    return JsonResponse(
                        {"ok": False, "aviso": {"tipo": "danger", "mensaje": _mensaje_error_tarea(exc)}},
                        status=400,
                    )
            else:
                sincronizar_tareas_si_corresponde()
            tarea = get_object_or_404(
                MoreAppTareaEnviada.objects.select_related("integracion"),
                pk=int(pk_raw),
            )
            result: Dict[str, Any] = {}
            if tarea.estado == MoreAppTareaEnviada.ESTADO_ASIGNADA and (tarea.task_id or "").strip():
                try:
                    result = revisar_tarea_desde_api(tarea) or {}
                    tarea.refresh_from_db()
                except (MoreAppApiConfigError, MoreAppApiError) as exc:
                    result = {"error": _mensaje_error_tarea(exc)}
            payload = {
                "ok": True,
                "tarea": _payload_estado_tarea(tarea, detalle=True),
            }
            if force:
                payload["aviso"] = _aviso_sync_detalle(tarea, result)
            return JsonResponse(payload)
        ids = []
        for raw in ids_raw.split(","):
            raw = raw.strip()
            if raw.isdigit():
                ids.append(int(raw))
            if len(ids) >= 100:
                break
        if force:
            try:
                stats = sincronizar_tareas_desde_api() or {}
            except (MoreAppApiConfigError, MoreAppApiError) as exc:
                return JsonResponse(
                    {"ok": False, "aviso": {"tipo": "danger", "mensaje": _mensaje_error_tarea(exc)}},
                    status=400,
                )
            cache.set(
                _CACHE_TAREAS_AUTO_SYNC,
                timezone.now().timestamp(),
                timeout=max(intervalo_auto_sync_tareas() * 2, 120),
            )
        else:
            stats = sincronizar_tareas_si_corresponde() or {}
        qs = MoreAppTareaEnviada.objects.select_related("integracion")
        if ids:
            qs = qs.filter(pk__in=ids)
        else:
            qs = qs.none()
        filtrado = _queryset_tareas_filtrado(request)
        resumen = _resumen_tareas_qs(filtrado)
        payload = {
            "ok": True,
            "stats": {
                "completadas": int(stats.get("completadas") or 0),
                "revisadas": int(stats.get("revisadas") or 0),
            },
            "kpis": {"vencidas": resumen["vencidas"]},
            "colas": _colas_conteo_tareas(),
            "resumen": resumen,
            "tareas": [_payload_estado_tarea(tarea) for tarea in qs],
        }
        if force:
            payload["aviso"] = _aviso_sync_listado(stats)
        return JsonResponse(payload)
    except (TypeError, ValueError):
        return JsonResponse({"ok": False, "error": "Identificador inválido."}, status=400)


@require_POST
@admin_or_administrativo
def tarea_revisar_view(request, pk: int):
    from .moreapp_tareas_ciclo import revisar_tarea_desde_api

    tarea = get_object_or_404(MoreAppTareaEnviada, pk=pk)
    if tarea.estado == MoreAppTareaEnviada.ESTADO_COMPLETADA:
        messages.info(request, "Esta tarea ya está marcada como completada.")
        return redirect("moreapp_tarea_detalle", pk=tarea.pk)
    result = revisar_tarea_desde_api(tarea)
    if result.get("error"):
        messages.error(request, result["error"])
    elif result.get("completada"):
        messages.success(
            request,
            "El destinatario ya terminó esta tarea en MoreApp. Quedó marcada como completada.",
        )
    elif result.get("found"):
        messages.info(
            request,
            "Sigue asignada en MoreApp (%s). Aún no la terminan."
            % _etiqueta_estado_moreapp(result.get("status") or ""),
        )
    else:
        messages.warning(
            request,
            "MoreApp no devolvió esta tarea. Puede seguir pendiente o el aviso no llegó a crearse.",
        )
    return redirect("moreapp_tarea_detalle", pk=tarea.pk)


@require_GET
@admin_or_administrativo
def tarea_detalle_view(request, pk: int):
    from .moreapp_respuestas import contar_fotos, respuestas_desde_registro
    from .moreapp_tareas_pdf import campos_rellenados_tarea, tarea_permite_pdf

    tarea = get_object_or_404(_qs_tareas_con_relaciones(), pk=pk)
    from .moreapp_tareas_ciclo import intervalo_auto_sync_tareas

    refresh_seconds = intervalo_auto_sync_tareas()
    # No consultar MoreApp al abrir el detalle: el sondeo AJAX actualiza el estado.
    tarea.grupos_nombres = _nombres_grupos_guardados(tarea.grupos)
    anotar_destinatarios_visibles([tarea])
    registro = tarea.integracion
    error_visible = _error_visible_tarea(tarea.error)
    submission_id = ""
    if registro is not None:
        submission_id = str(registro.moreapp_submission_id or "").strip()
        if len(submission_id) < 8:
            submission_id = ""
    respuestas = respuestas_desde_registro(registro) if registro is not None else []
    if not respuestas:
        respuestas = [
            {"key": item["label"], "label": item["label"], "text": item["text"], "files": [], "children": [], "rows": [], "wide": False}
            for item in campos_rellenados_tarea(tarea)
        ]
    return render(
        request,
        "integraciones/moreapp_tarea_detalle.html",
        {
            "tarea": tarea,
            "error_visible": error_visible,
            "campos_rellenados": campos_rellenados_tarea(tarea),
            "respuestas": respuestas,
            "fotos_count": contar_fotos(respuestas),
            "puede_pdf": tarea_permite_pdf(tarea),
            "registro": registro,
            "submission_id": submission_id,
            "tareas_auto_refresh_seconds": refresh_seconds,
        },
    )


@require_GET
@admin_or_administrativo
def tarea_pdf_view(request, pk: int):
    from .moreapp_tareas_pdf import InformeMoreAppNoDisponible, pdf_bytes_tarea, tarea_permite_pdf

    tarea = get_object_or_404(
        MoreAppTareaEnviada.objects.select_related("integracion"),
        pk=pk,
    )
    if not tarea_permite_pdf(tarea):
        messages.warning(request, "El PDF está disponible cuando la tarea ya está completada.")
        return redirect("moreapp_tarea_detalle", pk=tarea.pk)
    try:
        pdf_bytes, nombre = pdf_bytes_tarea(tarea)
    except InformeMoreAppNoDisponible as exc:
        messages.warning(request, str(exc))
        return redirect("moreapp_tarea_detalle", pk=tarea.pk)
    response = HttpResponse(pdf_bytes, content_type="application/pdf")
    response["Content-Disposition"] = 'inline; filename="%s"' % nombre.replace('"', "")
    return response


@admin_or_administrativo
def tareas_exportar_view(request):
    tiene_filtros = any((request.GET.get(k) or "").strip() for k in _CLAVES_FILTRO_TAREA)
    forzar_filtrar = request.GET.get("filtrar") == "1"
    exportar_todas = request.GET.get("todas") == "1"
    usar_filtros = (not exportar_todas) and (forzar_filtrar or tiene_filtros)
    qs = _queryset_tareas_filtrado(request, aplicar_filtros=usar_filtros)
    wb = _exportar_tareas_excel(list(qs))
    stream = BytesIO()
    wb.save(stream)
    stream.seek(0)
    from web.services.export_filenames import nombre_exportacion_con_fecha

    filename = nombre_exportacion_con_fecha("tareas_moreapp.xlsx")
    response = HttpResponse(
        stream.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = 'attachment; filename="%s"' % filename
    response["Cache-Control"] = "no-store"
    return response


@require_POST
@admin_or_administrativo
def tarea_observaciones_view(request, pk: int):
    tarea = get_object_or_404(MoreAppTareaEnviada, pk=pk)
    tarea.observaciones = (request.POST.get("observaciones") or "").strip()
    tarea.save(update_fields=["observaciones"])
    from .moreapp_tareas_ciclo import registrar_auditoria_tarea

    registrar_auditoria_tarea(
        tarea,
        "MODIFICADA",
        actor_id=getattr(request.user, "id", None),
        extra={"campo": "observaciones"},
    )
    messages.success(request, "Observaciones guardadas.")
    return redirect("moreapp_tarea_detalle", pk=tarea.pk)


def _respuesta_eliminar(request, *, message: str, ids: List[int], success: bool = True, status: int = 200):
    if es_ajax(request):
        return JsonResponse(
            {"success": success, "ok": success, "message": message, "ids": ids},
            status=status,
        )
    if success:
        messages.success(request, message)
    else:
        messages.warning(request, message)
    return redirect("moreapp_tareas_list")


@require_POST
@admin_or_administrativo
def tarea_eliminar_view(request, pk: int):
    tarea = get_object_or_404(MoreAppTareaEnviada, pk=pk)
    numero = tarea.pk
    from .moreapp_tareas_ciclo import registrar_auditoria_tarea

    registrar_auditoria_tarea(
        tarea,
        "ELIMINADA",
        actor_id=getattr(request.user, "id", None),
    )
    tarea.delete()
    return _respuesta_eliminar(
        request,
        message="Se eliminó la tarea #%s de la intranet. Si ya estaba en MoreApp, revócala allí." % numero,
        ids=[numero],
    )


@require_POST
@admin_or_administrativo
def tareas_eliminar_masivo_view(request):
    ids: List[int] = []
    for raw in request.POST.getlist("ids"):
        try:
            pk = int(raw)
        except (TypeError, ValueError):
            continue
        if pk > 0:
            ids.append(pk)
    ids = list(dict.fromkeys(ids))
    if not ids:
        return _respuesta_eliminar(
            request,
            message="Selecciona al menos una tarea para eliminar.",
            ids=[],
            success=False,
            status=400,
        )
    existentes = list(MoreAppTareaEnviada.objects.filter(pk__in=ids))
    if not existentes:
        return _respuesta_eliminar(
            request,
            message="No se encontraron las tareas seleccionadas.",
            ids=[],
            success=False,
            status=404,
        )
    from .moreapp_tareas_ciclo import registrar_auditoria_tarea

    ids_ok = []
    actor_id = getattr(request.user, "id", None)
    for tarea in existentes:
        registrar_auditoria_tarea(tarea, "ELIMINADA", actor_id=actor_id)
        ids_ok.append(tarea.pk)
        tarea.delete()
    return _respuesta_eliminar(
        request,
        message=(
            "Se eliminaron %s tarea(s) de la intranet. Si ya estaban en MoreApp, revócalas allí."
            % len(ids_ok)
        ),
        ids=ids_ok,
    )


@require_GET
@admin_or_administrativo
def tarea_campos_view(request, form_id: str):
    try:
        form_id = assert_safe_id(form_id, "formId")
        if not _usuario_puede_ver_formulario(request.user, form_id):
            return JsonResponse(
                {"ok": False, "error": "No tienes este formulario asignado.", "campos": []},
                status=403,
            )
        formulario = get_form(form_id)
        campos = _campos_desde_formulario(formulario if isinstance(formulario, dict) else {})
        if not campos and isinstance(formulario, dict):
            campos = _extract_version_fields(formulario)
        return JsonResponse({"ok": True, "campos": _campos_precargables(campos)})
    except (MoreAppApiConfigError, MoreAppApiError) as exc:
        return JsonResponse({"ok": False, "error": _mensaje_error_tarea(exc), "campos": []}, status=400)


@require_http_methods(["GET", "POST"])
@admin_or_administrativo
def tarea_crear_view(request):
    context = {
        "formularios": [],
        "usuarios": [],
        "grupos": [],
        "error": "",
        "form_id": (request.POST.get("form_id") or request.GET.get("form_id") or "").strip(),
        "mensaje": (request.POST.get("mensaje") or "").strip(),
        "envio": (request.POST.get("envio") or "IMMEDIATE").strip() or "IMMEDIATE",
        "programada_para": (request.POST.get("programada_para") or "").strip(),
        "fecha_limite": (request.POST.get("fecha_limite") or "").strip(),
        "ubicacion": (request.POST.get("ubicacion") or "").strip(),
        "latitud": (request.POST.get("latitud") or "").strip(),
        "longitud": (request.POST.get("longitud") or "").strip(),
        "usuarios_sel": [item.strip() for item in request.POST.getlist("usuarios") if item.strip()],
        "grupos_sel": [item.strip() for item in request.POST.getlist("grupos") if item.strip()],
        "titulo": (request.POST.get("titulo") or "").strip(),
        "tipo_trabajo": (request.POST.get("tipo_trabajo") or "").strip(),
        "cliente_id": (request.POST.get("cliente") or "").strip(),
        "cliente_label": (request.POST.get("cliente_label") or "").strip(),
        "proyecto_carga_administrativa": (
            request.POST.get("proyecto_carga_administrativa") or ""
        ).strip(),
        "observaciones": (request.POST.get("observaciones") or "").strip(),
        "tipos_trabajo": MoreAppTareaEnviada.TIPO_TRABAJO_CHOICES,
        "clientes": _clientes_para_lote(),
        "sugerencias_proyecto": _sugerencias_proyecto(),
    }
    try:
        context["formularios"] = _formularios_activos(request.user)
        usuarios, grupos = _usuarios_moreapp()
        context["usuarios"] = usuarios
        context["grupos"] = grupos
    except (MoreAppApiConfigError, MoreAppApiError) as exc:
        msg = _mensaje_error_tarea(exc)
        context["error"] = msg
        if request.method == "POST" and es_ajax(request):
            return JsonResponse(
                {"success": False, "ok": False, "message": msg, "error": msg},
                status=400,
            )
        messages.error(request, msg)
        return render(request, "integraciones/moreapp_tarea_crear.html", context)

    if request.method != "POST":
        return render(request, "integraciones/moreapp_tarea_crear.html", context)

    def _fail_crear(msg: str, status: int = 400):
        context["error"] = msg
        if es_ajax(request):
            return JsonResponse(
                {"success": False, "ok": False, "message": msg, "error": msg},
                status=status,
            )
        messages.error(request, msg)
        return render(request, "integraciones/moreapp_tarea_crear.html", context)

    form_id = context["form_id"]
    mensaje = context["mensaje"][:500]
    envio = "SCHEDULED" if context["envio"] == "SCHEDULED" else "IMMEDIATE"
    recipients = [item.strip() for item in request.POST.getlist("usuarios") if item.strip()]
    groups = [item.strip() for item in request.POST.getlist("grupos") if item.strip()]
    programada = _dt_from_local(context["programada_para"]) if envio == "SCHEDULED" else None
    limite = _dt_from_local(context["fecha_limite"])
    nombres = {row["id"]: row["name"] for row in context["formularios"]}
    permitidos = set()
    campos: List[Dict[str, Any]] = []
    try:
        form_id = assert_safe_id(form_id, "formId")
        formulario = get_form(form_id)
        campos = _campos_desde_formulario(formulario if isinstance(formulario, dict) else {})
        permitidos = {item["key"] for item in _campos_precargables(campos)}
        if not nombres.get(form_id) and isinstance(formulario, dict):
            nombres[form_id] = _form_row(formulario).get("name") or form_id
    except (MoreAppApiConfigError, MoreAppApiError):
        permitidos = set()

    data = {}
    for key, value in request.POST.items():
        if not key.startswith("prefill__"):
            continue
        field = key[len("prefill__") :]
        text = (value or "").strip()
        if field in permitidos and text:
            data[field] = text

    elegido = next((item for item in context["formularios"] if str(item.get("id") or "") == form_id), None)
    if not form_id:
        return _fail_crear("Elige el formulario que hay que llenar.")
    if not _usuario_puede_ver_formulario(request.user, form_id):
        return _fail_crear("No tienes este formulario asignado.")
    if not elegido or not _tiene_version_publicada(elegido):
        return _fail_crear(
            "Ese formulario no tiene una versión publicada en MoreApp. Elige uno publicado o publícalo primero."
        )
    if not recipients and not groups:
        return _fail_crear("Asigna la tarea a uno o varios usuarios, o a un grupo.")
    all_recipients, _grupos, dest_error = _destinatarios_finales(
        recipients, groups, context["usuarios"]
    )
    if dest_error:
        return _fail_crear(dest_error)
    titulo = (context.get("titulo") or "").strip()
    if not mensaje and titulo:
        mensaje = titulo[:500]
        context["mensaje"] = mensaje
    if not mensaje:
        return _fail_crear("Escribe un título o un mensaje corto para quien reciba la tarea.")
    if envio == "SCHEDULED" and programada is None:
        return _fail_crear("Indica la fecha y hora programadas de envío.")

    cliente = _cliente_por_id(context.get("cliente_id"))
    if cliente is not None:
        for key, value in _precarga_cliente(campos, cliente.numero_cliente, {}).items():
            data.setdefault(key, value)
    tarea, error = _enviar_tarea_registrada(
        form_id=form_id,
        form_name=nombres.get(form_id) or form_id,
        recipients_sel=recipients,
        groups_sel=groups,
        all_recipients=all_recipients,
        mensaje=mensaje,
        data=data,
        envio=envio,
        programada=programada,
        limite=limite,
        ubicacion=context["ubicacion"][:255],
        lat=context["latitud"],
        lng=context["longitud"],
        user=request.user,
        titulo=titulo,
        tipo_trabajo=context.get("tipo_trabajo") or "",
        cliente=cliente,
        proyecto_carga=context.get("proyecto_carga_administrativa") or "",
        observaciones=context.get("observaciones") or "",
    )
    if error:
        return _fail_crear(error)
    ok_msg = (
        "Tarea creada. MoreApp avisa dentro de la app (no por correo) y aparece en Tareas del celular o tablet."
    )
    if es_ajax(request):
        return JsonResponse(
            {
                "success": True,
                "ok": True,
                "message": ok_msg,
                "id": tarea.pk,
                "redirect": reverse("moreapp_tareas_list"),
            }
        )
    messages.success(request, ok_msg)
    return redirect("moreapp_tareas_list")


@require_GET
@admin_or_administrativo
def tarea_lote_plantilla_view(request):
    response = HttpResponse(
        plantilla_xlsx(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Content-Disposition"] = 'attachment; filename="tareas_moreapp.xlsx"'
    return response


@require_http_methods(["GET", "POST"])
@admin_or_administrativo
def tarea_lote_csv_view(request):
    if request.method != "POST":
        return redirect(reverse("moreapp_tareas_list") + "?lote=csv")
    context = _contexto_destinatarios(request, para_asignar=True)
    context["archivo_nombre"] = ""
    if context["error"]:
        return _respuesta_lote_csv(
            request,
            message=context["error"],
            success=False,
            error=context["error"],
            status=400,
            context=context,
        )

    archivo = request.FILES.get("archivo")
    if not archivo:
        return _respuesta_lote_csv(
            request,
            message="Sube un archivo CSV o Excel con las columnas del lote.",
            success=False,
            status=400,
            context=context,
        )

    context["archivo_nombre"] = str(getattr(archivo, "name", "") or "")
    try:
        filas, total_filas = parse_lote_archivo(context["archivo_nombre"], archivo.read())
    except ValueError as exc:
        return _respuesta_lote_csv(
            request,
            message=str(exc),
            success=False,
            archivo_nombre=context["archivo_nombre"],
            status=400,
            context=context,
        )

    if not filas:
        return _respuesta_lote_csv(
            request,
            message="El archivo no tiene filas para enviar.",
            success=False,
            archivo_nombre=context["archivo_nombre"],
            status=400,
            context=context,
        )
    truncado = total_filas > MAX_LOTE

    resultados = []
    enviadas = 0
    campos_cache: Dict[str, List[Dict[str, Any]]] = {}
    ds_cache: Dict[str, List[Dict[str, Any]]] = {}
    for idx, fila in enumerate(filas, start=2):
        resultado = {
            "fila": idx,
            "formulario": fila.get("formulario") or "",
            "destinatario": fila.get("destinatario") or "",
            "cliente": fila.get("cliente") or "",
            "ok": False,
            "precarga": False,
            "error": "",
        }
        form = resolver_formulario(fila.get("formulario") or "", context["formularios"])
        if not form:
            resultado["error"] = "Formulario no encontrado o sin publicar."
            resultados.append(resultado)
            continue
        form_id = str(form.get("id") or "").strip()
        tokens = split_destinatarios(fila.get("destinatario") or "")
        emails: List[str] = []
        group_ids: List[str] = []
        token_error = ""
        for token in tokens:
            found_emails, found_groups, token_error = resolver_destinatario(
                token, context["usuarios"], context["grupos"]
            )
            if token_error:
                break
            emails.extend(found_emails)
            group_ids.extend(found_groups)
        if token_error:
            resultado["error"] = token_error
            resultados.append(resultado)
            continue
        all_recipients, groups_sel, dest_error = _destinatarios_finales(
            emails, group_ids, context["usuarios"]
        )
        if dest_error:
            resultado["error"] = dest_error
            resultados.append(resultado)
            continue
        mensaje = (fila.get("mensaje") or "").strip()[:500]
        if not mensaje:
            mensaje = "Tarea asignada desde la intranet"
        numero = (fila.get("cliente") or "").strip()
        data: Dict[str, Any] = {}
        cliente_obj = None
        ubicacion = ""
        if numero:
            data = _precarga_cliente(_campos_formulario(form_id, campos_cache), numero, ds_cache)
            cliente_obj = Cliente.objects.filter(numero_cliente=numero).first()
            if cliente_obj is not None:
                ubicacion = " ".join(
                    part for part in (cliente_obj.direccion, cliente_obj.comuna) if part
                ).strip()
        _tarea, error = _enviar_tarea_registrada(
            form_id=form_id,
            form_name=str(form.get("name") or form_id),
            recipients_sel=unicos(emails),
            groups_sel=groups_sel,
            all_recipients=all_recipients,
            mensaje=mensaje,
            data=data,
            limite=None,
            ubicacion=ubicacion[:255],
            lat="",
            lng="",
            user=request.user,
            cuenta=numero,
            cliente=cliente_obj,
        )
        resultado["ok"] = not error
        resultado["precarga"] = _busqueda_precargada(data)
        resultado["error"] = error
        if resultado["ok"]:
            enviadas += 1
        resultados.append(resultado)

    context["resultados"] = resultados
    fallidas = len(resultados) - enviadas
    if enviadas and not fallidas:
        mensaje = "Se enviaron %s tareas a MoreApp." % enviadas
        if truncado:
            mensaje += " El archivo tenía %s filas; solo se procesaron las primeras %s." % (
                total_filas,
                MAX_LOTE,
            )
        return _respuesta_lote_csv(
            request,
            message=mensaje,
            success=True,
            enviadas=enviadas,
            fallidas=0,
            resultados=resultados,
            archivo_nombre=context["archivo_nombre"],
            truncado=truncado,
            context=context,
        )
    if enviadas:
        mensaje = "Se enviaron %s tareas. %s filas quedaron con error." % (enviadas, fallidas)
    else:
        mensaje = "No se pudo enviar ninguna tarea. Revisa el detalle del lote."
    if truncado:
        mensaje += " El archivo tenía %s filas; solo se procesaron las primeras %s." % (
            total_filas,
            MAX_LOTE,
        )
    return _respuesta_lote_csv(
        request,
        message=mensaje,
        success=False,
        enviadas=enviadas,
        fallidas=fallidas,
        resultados=resultados,
        archivo_nombre=context["archivo_nombre"],
        truncado=truncado,
        context=context,
    )


def _clientes_lote(request) -> Tuple[List[Cliente], int]:
    ids = []
    for raw in request.POST.getlist("clientes"):
        try:
            ids.append(int(raw))
        except (TypeError, ValueError):
            continue
    numeros = [
        line.strip()
        for line in (request.POST.get("numeros_extra") or "").splitlines()
        if line.strip()
    ]
    if not ids and not numeros:
        return [], 0
    qs = Cliente.objects.filter(activo=True).exclude(numero_cliente__in=["", "0"])
    if ids and numeros:
        qs = qs.filter(Q(pk__in=ids) | Q(numero_cliente__in=numeros))
    elif ids:
        qs = qs.filter(pk__in=ids)
    else:
        qs = qs.filter(numero_cliente__in=numeros)
    vistos = set()
    out: List[Cliente] = []
    for cliente in qs.order_by("numero_cliente"):
        key = (cliente.numero_cliente or "").strip()
        if key in vistos:
            continue
        vistos.add(key)
        out.append(cliente)
    total = len(out)
    return out[:MAX_LOTE], total


@require_http_methods(["GET", "POST"])
@admin_or_administrativo
def tarea_lote_clientes_view(request):
    if request.method != "POST":
        if (request.GET.get("json") or "").strip() == "1":
            context = _contexto_destinatarios(request)
            context["clientes"] = _clientes_para_lote()
            context["max_lote"] = MAX_LOTE
            status = 200 if not context.get("error") else 400
            return JsonResponse(_payload_lote_clientes(context), status=status)
        return redirect(reverse("moreapp_tareas_list") + "?lote=clientes")
    context = _contexto_destinatarios(request)
    context["numeros_extra"] = (request.POST.get("numeros_extra") or "").strip()
    context["clientes"] = _clientes_para_lote()
    context["clientes_sel"] = [item.strip() for item in request.POST.getlist("clientes") if item.strip()]
    if context["error"]:
        return _render_tareas_list(request, context, lote_modal="clientes")

    form_id = context["form_id"]
    mensaje = context["mensaje"][:500]
    elegido = next((item for item in context["formularios"] if str(item.get("id") or "") == form_id), None)
    clientes, total_clientes = _clientes_lote(request)
    if total_clientes > MAX_LOTE:
        messages.warning(
            request,
            "Hay %s clientes en la selección. Solo se enviarán los primeros %s."
            % (total_clientes, MAX_LOTE),
        )
    all_recipients, groups_sel, dest_error = _destinatarios_finales(
        context["usuarios_sel"], context["grupos_sel"], context["usuarios"]
    )
    if not form_id:
        messages.error(request, "Elige un formulario publicado.")
        return _render_tareas_list(request, context, lote_modal="clientes")
    if not _usuario_puede_ver_formulario(request.user, form_id):
        messages.error(request, "No tienes este formulario asignado.")
        return _render_tareas_list(request, context, lote_modal="clientes")
    if not elegido:
        messages.error(request, "Elige un formulario publicado.")
        return _render_tareas_list(request, context, lote_modal="clientes")
    if dest_error:
        messages.error(request, dest_error)
        return _render_tareas_list(request, context, lote_modal="clientes")
    if not mensaje:
        messages.error(request, "Escribe un mensaje corto para quien reciba las tareas.")
        return _render_tareas_list(request, context, lote_modal="clientes")
    if not clientes:
        messages.error(request, "Elige uno o más clientes, o escribe sus números de cuenta.")
        return _render_tareas_list(request, context, lote_modal="clientes")

    try:
        form_id = assert_safe_id(form_id, "formId")
    except MoreAppApiConfigError as exc:
        messages.error(request, _mensaje_error_tarea(exc))
        return _render_tareas_list(request, context, lote_modal="clientes")

    limite = _dt_from_local(context["fecha_limite"])
    campos = _campos_formulario(form_id, {})
    ds_cache: Dict[str, List[Dict[str, Any]]] = {}
    resultados = []
    enviadas = 0
    form_name = str(elegido.get("name") or form_id)
    for cliente in clientes:
        numero = (cliente.numero_cliente or "").strip()
        data = _precarga_cliente(campos, numero, ds_cache)
        ubicacion = " ".join(
            part for part in (cliente.direccion, cliente.comuna) if part
        ).strip()
        mensaje_item = ("%s · %s" % (mensaje, numero))[:500] if numero else mensaje
        _tarea, error = _enviar_tarea_registrada(
            form_id=form_id,
            form_name=form_name,
            recipients_sel=context["usuarios_sel"],
            groups_sel=groups_sel,
            all_recipients=all_recipients,
            mensaje=mensaje_item,
            data=data,
            limite=limite,
            ubicacion=ubicacion,
            user=request.user,
            cuenta=numero,
            cliente=cliente,
        )
        ok = not error
        if ok:
            enviadas += 1
        resultados.append(
            {
                "fila": numero or str(cliente.pk),
                "formulario": form_name,
                "destinatario": ", ".join(all_recipients),
                "cliente": numero,
                "ok": ok,
                "precarga": _busqueda_precargada(data),
                "error": error,
            }
        )

    context["resultados"] = resultados
    fallidas = len(resultados) - enviadas
    if enviadas and not fallidas:
        messages.success(request, "Se enviaron %s tareas, una por cliente." % enviadas)
        return redirect("moreapp_tareas_list")
    if enviadas:
        messages.warning(
            request,
            "Se enviaron %s tareas. %s clientes quedaron con error." % (enviadas, fallidas),
        )
    else:
        messages.error(request, "No se pudo enviar ninguna tarea. Revisa el detalle del lote.")
    return _render_tareas_list(request, context, lote_modal="clientes")


@require_http_methods(["GET", "POST"])
@admin_or_administrativo
def tarea_lote_listado_view(request):
    if request.method != "POST":
        if (request.GET.get("json") or "").strip() == "1":
            context = _contexto_destinatarios(request)
            context["clientes"] = []
            context["max_lote"] = MAX_LOTE
            status = 200 if not context.get("error") else 400
            payload = _payload_lote_clientes(context)
            payload.pop("clientes", None)
            return JsonResponse(payload, status=status)
        return redirect(reverse("moreapp_tareas_list") + "?lote=listado")

    context = _contexto_destinatarios(request)
    if context["error"]:
        return _render_tareas_list(request, context, lote_modal="listado")

    filas, parse_error = parse_filas_listado(request.POST)
    if parse_error:
        messages.error(request, parse_error)
        return _render_tareas_list(request, context, lote_modal="listado")

    mensaje = (context.get("mensaje") or "").strip()[:500] or "Tarea asignada desde la intranet"
    limite = _dt_from_local(context.get("fecha_limite") or "")
    resultados = []
    enviadas = 0
    for fila in filas:
        form = resolver_formulario(fila["form_id"], context["formularios"])
        if not form:
            resultados.append(
                {
                    "fila": fila["form_id"],
                    "formulario": fila["form_id"],
                    "destinatario": fila["destinatario"],
                    "cliente": str(fila["cantidad"]),
                    "ok": False,
                    "precarga": False,
                    "error": "Formulario no encontrado, sin publicar o no asignado a tu usuario.",
                }
            )
            continue
        form_id = str(form.get("id") or "").strip()
        try:
            form_id = assert_safe_id(form_id, "formId")
        except MoreAppApiConfigError as exc:
            resultados.append(
                {
                    "fila": form_id,
                    "formulario": str(form.get("name") or form_id),
                    "destinatario": fila["destinatario"],
                    "cliente": str(fila["cantidad"]),
                    "ok": False,
                    "precarga": False,
                    "error": _mensaje_error_tarea(exc),
                }
            )
            continue
        _, valor = destino_listado(fila["destinatario"])
        emails, group_ids, token_error = resolver_destinatario(
            valor, context["usuarios"], context["grupos"]
        )
        if token_error:
            resultados.append(
                {
                    "fila": form.get("name") or form_id,
                    "formulario": str(form.get("name") or form_id),
                    "destinatario": fila["destinatario"],
                    "cliente": str(fila["cantidad"]),
                    "ok": False,
                    "precarga": False,
                    "error": token_error,
                }
            )
            continue
        all_recipients, groups_sel, dest_error = _destinatarios_finales(
            emails, group_ids, context["usuarios"]
        )
        if dest_error:
            resultados.append(
                {
                    "fila": form.get("name") or form_id,
                    "formulario": str(form.get("name") or form_id),
                    "destinatario": fila["destinatario"],
                    "cliente": str(fila["cantidad"]),
                    "ok": False,
                    "precarga": False,
                    "error": dest_error,
                }
            )
            continue
        form_name = str(form.get("name") or form_id)
        etiqueta = ", ".join(all_recipients)
        cantidad = fila["cantidad"]
        notas = list(fila.get("notas") or [])
        for indice in range(1, cantidad + 1):
            extra = notas[indice - 1] if indice - 1 < len(notas) else ""
            mensaje_item = mensaje_tarea_listado(mensaje, extra, indice, cantidad)
            _tarea, error = _enviar_tarea_registrada(
                form_id=form_id,
                form_name=form_name,
                recipients_sel=unicos(emails),
                groups_sel=groups_sel,
                all_recipients=all_recipients,
                mensaje=mensaje_item,
                data={},
                limite=limite,
                user=request.user,
            )
            ok = not error
            if ok:
                enviadas += 1
            resultados.append(
                {
                    "fila": "%s/%s" % (indice, cantidad),
                    "formulario": form_name,
                    "destinatario": etiqueta,
                    "cliente": str(cantidad),
                    "ok": ok,
                    "precarga": False,
                    "error": error,
                }
            )

    context["resultados"] = resultados
    fallidas = len(resultados) - enviadas
    if enviadas and not fallidas:
        messages.success(request, "Se enviaron %s tareas desde el listado." % enviadas)
        return redirect("moreapp_tareas_list")
    if enviadas:
        messages.warning(
            request,
            "Se enviaron %s tareas. %s quedaron con error." % (enviadas, fallidas),
        )
    else:
        messages.error(request, "No se pudo enviar ninguna tarea. Revisa el listado.")
    return _render_tareas_list(request, context, lote_modal="listado")
