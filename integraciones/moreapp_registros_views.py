"""Pantallas HTML de Fase 2: ver registros (submissions) de cada formulario MoreApp."""

from __future__ import annotations

import json
from datetime import datetime, time
from io import BytesIO
from os.path import splitext
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple
from unicodedata import combining, normalize
from urllib.parse import urlencode
from zipfile import ZIP_DEFLATED, ZipFile

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.http import HttpResponse, HttpResponseRedirect, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.text import get_valid_filename
from django.views.decorators.http import require_GET, require_http_methods

from web.decorators import admin_or_formulario_asignado, admin_or_tiene_formulario_asignado
from .moreapp_asignaciones import volver_listado_name

from .moreapp_api import (
    MoreAppApiConfigError,
    MoreAppApiError,
    download_registration_file,
    get_form,
    get_form_version,
    get_latest_submission,
    get_submission,
    list_submissions,
)
from .moreapp_catalogo_views import _extract_version_fields, _fold_text, _form_row, _pretty
from .moreapp_fechas import format_moreapp_when, iso_day_moreapp
from .moreapp_api import assert_safe_id
from .moreapp_respuestas import (
    archivos_no_imagen,
    campo_tiene_valor,
    contar_archivos,
    contar_fotos,
    enriquecer_archivos,
    iter_archivos,
    respuestas_desde_data,
    sniff_archivo,
)

_PAGE_SIZE = 20
_FILTRO_PAGE_SIZE = 50
_FILTRO_MAX_PAGES = 20
_EXPORT_PAGE_SIZE = 500
_EXPORT_MAX_PAGES = 100
_SKIP_WIDGETS = {"header", "image"}
_CLIENTE_KEYS = {
    "numcliente",
    "numerocliente",
    "nrocliente",
    "ncliente",
    "codigocliente",
    "cliente",
}
_TECNICO_KEYS = {
    "tecnicoresponsable",
    "tecnicodelco",
    "tecnico",
}

ESTADO_EFECTIVO = "EJECUTADO"
ZIP_PAGE_SIZE = 50
ZIP_MAX_PAGES = 20
ZIP_MAX_FILES = 400
ZIP_MAX_SELECTED = 80
_FetchFile = Callable[[str], Optional[Dict[str, Any]]]


def _fold(value: Any) -> str:
    raw = normalize("NFKD", str(value or ""))
    return "".join(ch for ch in raw if not combining(ch)).casefold().strip()


def es_formulario_lectura(nombre: str) -> bool:
    blob = _fold(nombre)
    return blob == "lectura" or blob.startswith("lectura ")


def _texto_estado(value: Any) -> str:
    if value is None or value == "":
        return ""
    if isinstance(value, dict):
        for key in ("name", "label", "value", "text"):
            text = str(value.get(key) or "").strip()
            if text:
                return text
        return str(value.get("id") or "").strip()
    return str(value).strip()


def estado_es_efectivo(item: Dict[str, Any]) -> bool:
    data = item.get("data") if isinstance(item.get("data"), dict) else {}
    return _fold(_texto_estado(data.get("estado"))) == _fold(ESTADO_EFECTIVO)


def _cliente_item(item: Dict[str, Any]) -> str:
    data = item.get("data") if isinstance(item.get("data"), dict) else {}
    for key in ("cliente", "numCliente", "numeroCliente", "num_cliente"):
        value = data.get(key)
        if value not in (None, ""):
            if isinstance(value, dict):
                value = value.get("CLIENTE") or value.get("cliente") or value.get("value") or ""
            text = str(value).strip()
            if text:
                return text
    nested = data.get("clienteParaMantenimiento")
    if isinstance(nested, dict):
        for key in ("CLIENTE", "cliente"):
            text = str(nested.get(key) or "").strip()
            if text:
                return text
    return "scliente"


def _fecha_item(item: Dict[str, Any]) -> str:
    info = item.get("info") if isinstance(item.get("info"), dict) else {}
    meta = item.get("meta") if isinstance(item.get("meta"), dict) else {}
    return iso_day_moreapp(info.get("date") or info.get("created") or meta.get("created") or item.get("created")) or "sin-fecha"


def candidatos_txt(item: Dict[str, Any]) -> List[Dict[str, str]]:
    data = item.get("data") if isinstance(item.get("data"), dict) else {}
    out: List[Dict[str, str]] = []
    vistos = set()
    for label, archivo in iter_archivos(respuestas_desde_data(data, incluir_vacios=False)):
        if archivo.get("is_image"):
            continue
        file_id = str(archivo.get("id") or "").strip()
        if not file_id or file_id in vistos:
            continue
        vistos.add(file_id)
        out.append(
            {
                "id": file_id,
                "label": str(label or "archivo"),
                "name": str(archivo.get("name") or file_id),
                "kind": str(archivo.get("kind") or ""),
            }
        )
    return out


def _entrada_zip(fecha: str, cliente: str, label: str, filename: str, file_id: str) -> str:
    base = get_valid_filename(filename or file_id) or "archivo.txt"
    stem, ext = splitext(base)
    if not ext:
        ext = ".txt"
    pieza = get_valid_filename("%s_%s_%s" % (cliente or "scliente", label or "txt", stem))[:80]
    return "%s/%s%s" % (fecha or "sin-fecha", pieza or file_id[:12], ext)


def armar_zip_txt(
    items: Iterable[Dict[str, Any]],
    fetch_file: _FetchFile,
    *,
    meta: Optional[Dict[str, Any]] = None,
    max_files: int = ZIP_MAX_FILES,
) -> Tuple[bytes, int, int, bool]:
    buffer = BytesIO()
    usados: Dict[str, int] = {}
    vistos_id = set()
    archivos = 0
    registros = 0
    truncado = False
    with ZipFile(buffer, "w", ZIP_DEFLATED) as zf:
        for item in items:
            if not estado_es_efectivo(item):
                continue
            registros += 1
            fecha = _fecha_item(item)
            cliente = _cliente_item(item)
            for candidato in candidatos_txt(item):
                if archivos >= max_files:
                    truncado = True
                    break
                file_id = candidato["id"]
                if file_id in vistos_id:
                    continue
                descargado = fetch_file(file_id)
                if not descargado:
                    continue
                raw = descargado.get("content") or b""
                kind, _ctype, nombre = sniff_archivo(
                    raw,
                    descargado.get("filename") or candidato.get("name") or file_id,
                    descargado.get("content_type") or "",
                    candidato.get("label") or "",
                )
                if kind != "text":
                    continue
                vistos_id.add(file_id)
                entrada = _entrada_zip(fecha, cliente, candidato.get("label") or "", nombre, file_id)
                if entrada in usados:
                    usados[entrada] += 1
                    stem, ext = splitext(entrada)
                    entrada = "%s_%s%s" % (stem, usados[entrada], ext)
                else:
                    usados[entrada] = 1
                zf.writestr(entrada, raw)
                archivos += 1
            if truncado:
                break
        lineas = [
            "Formulario Lectura — TXT efectivos",
            "Filtro: estado = %s" % ESTADO_EFECTIVO,
        ]
        if meta:
            for key in ("desde", "hasta", "registros_api", "truncado_paginas"):
                if meta.get(key) not in (None, ""):
                    lineas.append("%s: %s" % (key, meta.get(key)))
        lineas.append("Registros efectivos con TXT: %s" % registros)
        lineas.append("Archivos incluidos: %s" % archivos)
        if truncado:
            lineas.append("AVISO: se alcanzó el máximo de archivos; acota el rango de fechas.")
        zf.writestr("README.txt", "\n".join(lineas) + "\n")
    return buffer.getvalue(), archivos, registros, truncado


def _page_int(raw: Any) -> int:
    try:
        value = int(raw or 0)
    except (TypeError, ValueError):
        return 0
    return max(0, value)


def _submission_items(raw: Any) -> List[Any]:
    if isinstance(raw, list):
        return raw
    if isinstance(raw, dict):
        for key in ("elements", "content", "items", "submissions"):
            value = raw.get(key)
            if isinstance(value, list):
                return value
        data = raw.get("data")
        if isinstance(data, list):
            return data
    return []


def _label_map(campos: List[Dict[str, Any]]) -> Dict[str, str]:
    mapping: Dict[str, str] = {}
    for campo in campos:
        data_name = str(campo.get("data_name") or "").strip()
        if not data_name or campo.get("widget") in _SKIP_WIDGETS:
            continue
        mapping[data_name] = str(campo.get("label") or data_name)
    return mapping


def _norm_key(value: Any) -> str:
    return _fold_text(value).replace(" ", "").replace("_", "").replace("-", "")


def _is_cliente_key(name: str) -> bool:
    return _norm_key(name) in _CLIENTE_KEYS


def _is_tecnico_key(name: str) -> bool:
    key = _norm_key(name)
    if key in _TECNICO_KEYS:
        return True
    return "tecnico" in key and "responsable" in key


def _preview_keys(campos: List[Dict[str, Any]]) -> List[str]:
    keys: List[str] = []
    for campo in campos:
        data_name = str(campo.get("data_name") or "").strip()
        widget = str(campo.get("widget") or "")
        if not data_name or widget in _SKIP_WIDGETS or widget in {"photo", "signature", "file", "drawing"}:
            continue
        if _is_cliente_key(data_name) or _is_tecnico_key(data_name) or "cliente" in _norm_key(data_name):
            continue
        if data_name not in keys:
            keys.append(data_name)
        if len(keys) >= 4:
            break
    return keys


def _gridfs_file(value: Any) -> Dict[str, str]:
    text = str(value or "")
    prefix = "gridfs://registrationFiles/"
    if not text.startswith(prefix):
        return {}
    file_id = text[len(prefix) :].strip()
    if not file_id:
        return {}
    return {
        "id": file_id,
        "name": file_id,
        "content_type": "",
        "is_image": "",
    }


def _is_file_item(item: Any) -> bool:
    if isinstance(item, str) and item.startswith("gridfs://registrationFiles/"):
        return True
    if not isinstance(item, dict):
        return False
    file_id = item.get("id") or item.get("fileId") or item.get("uniqueId")
    if not file_id:
        return False
    return bool(
        item.get("contentType")
        or item.get("filename")
        or item.get("fileName")
        or item.get("url")
        or str(item.get("id") or "").startswith("gridfs://")
    )


def _file_row(item: Any) -> Dict[str, str]:
    if isinstance(item, str):
        grid = _gridfs_file(item)
        if grid:
            return grid
    if not isinstance(item, dict):
        return {}
    raw_id = str(item.get("id") or item.get("fileId") or item.get("uniqueId") or "")
    grid = _gridfs_file(raw_id)
    if grid:
        return grid
    content_type = str(item.get("contentType") or "")
    return {
        "id": raw_id,
        "name": str(item.get("filename") or item.get("fileName") or item.get("name") or raw_id),
        "content_type": content_type,
        "is_image": "1" if content_type.startswith("image/") else "",
    }


def _datasource_text(item: Dict[str, Any]) -> str:
    for key in ("NOMBRES", "nombres", "nombre", "name", "label", "value", "emailAddress"):
        value = item.get(key)
        if value not in (None, ""):
            return str(value)
    parts = []
    for key, value in item.items():
        if key in {"id", "uid"} or value in (None, ""):
            continue
        if isinstance(value, (dict, list)):
            continue
        parts.append("%s: %s" % (key, value))
        if len(parts) >= 3:
            break
    return " · ".join(parts) if parts else str(item.get("id") or "")


def _format_value(value: Any) -> Dict[str, Any]:
    if value in (None, ""):
        return {"text": "", "files": []}
    if isinstance(value, list):
        files: List[Dict[str, str]] = []
        texts: List[str] = []
        for item in value:
            if _is_file_item(item):
                files.append(_file_row(item))
            elif isinstance(item, dict):
                texts.append(_datasource_text(item) or json.dumps(item, ensure_ascii=False))
            elif item not in (None, ""):
                texts.append(str(item))
        return {"text": ", ".join(texts), "files": files}
    if isinstance(value, dict):
        if _is_file_item(value):
            return {"text": "", "files": [_file_row(value)]}
        lat = value.get("lat") if value.get("lat") is not None else value.get("latitude")
        lng = value.get("lng") if value.get("lng") is not None else value.get("longitude")
        if lat is not None and lng is not None:
            return {"text": "%s, %s" % (lat, lng), "files": []}
        return {"text": _datasource_text(value), "files": []}
    if isinstance(value, bool):
        return {"text": "Sí" if value else "No", "files": []}
    grid = _gridfs_file(value)
    if grid:
        return {"text": "", "files": [grid]}
    return {"text": str(value), "files": []}


def _format_when(value: Any) -> str:
    return format_moreapp_when(value)


def _iso_day(value: Any) -> str:
    return iso_day_moreapp(value)


def _chile_millis(fecha: str, *, end: bool) -> Optional[int]:
    try:
        day = datetime.strptime(fecha, "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None
    clock = time(23, 59, 59, 999000) if end else time(0, 0, 0)
    aware = timezone.make_aware(datetime.combine(day, clock), timezone.get_current_timezone())
    return int(aware.timestamp() * 1000)


def _clean_person_text(value: Any) -> str:
    text = str(value or "").strip()
    return text.rstrip(" ;,|").strip()


def _nested_text(value: Any) -> str:
    if value in (None, ""):
        return ""
    if isinstance(value, list) and value:
        return _nested_text(value[0])
    if isinstance(value, dict):
        return _clean_person_text(_datasource_text(value))
    return _clean_person_text(value)


def _value_by_keys(data: Dict[str, Any], matcher) -> str:
    for key, value in data.items():
        if not matcher(str(key)):
            continue
        text = _nested_text(value)
        if text:
            return text
    return ""


def _cliente_numero(data: Dict[str, Any]) -> str:
    text = _value_by_keys(data, _is_cliente_key)
    if text:
        return text
    for nested in data.values():
        if not isinstance(nested, dict):
            continue
        for key in ("CLIENTE", "cliente", "numCliente", "NUMCLIENTE"):
            value = nested.get(key)
            if value not in (None, ""):
                return str(value).strip()
    return ""


def _tecnico_desde_data(data: Dict[str, Any]) -> str:
    from integraciones.reader import nombre_tecnico_responsable_payload

    hallado = nombre_tecnico_responsable_payload(data)
    if hallado:
        return hallado
    return _value_by_keys(data, _is_tecnico_key)


def _usuarios_por_email(emails: List[str]) -> Dict[str, str]:
    cleaned = []
    for email in emails:
        text = str(email or "").strip().lower()
        if "@" in text:
            cleaned.append(text)
    if not cleaned:
        return {}
    Usuario = get_user_model()
    mapping: Dict[str, str] = {}
    for user in Usuario.objects.filter(email__in=list(set(cleaned))):
        email = str(user.email or "").strip().lower()
        nombre = (
            getattr(user, "nombre_interno", "")
            or ("%s %s" % (getattr(user, "nombre", "") or "", getattr(user, "apellido", "") or "")).strip()
        )
        if email and nombre:
            mapping[email] = str(nombre)
    return mapping


def _tecnico_responsable(item: Dict[str, Any], data: Dict[str, Any], usuarios: Optional[Dict[str, str]] = None) -> str:
    from_data = _tecnico_desde_data(data)
    if from_data:
        return from_data
    info = item.get("info") if isinstance(item.get("info"), dict) else {}
    user_name = str(info.get("userName") or "").strip()
    email = str(info.get("email") or info.get("userId") or "").strip()
    usuarios = usuarios or {}
    for candidate in (email, user_name):
        mapped = usuarios.get(candidate.lower()) if candidate else ""
        if mapped:
            return mapped
    if user_name and "@" not in user_name:
        return user_name
    return user_name or email


def _submissions_query(
    tecnico: str,
    num_cliente: str,
    fecha_desde: str,
    fecha_hasta: str,
    estado: str = "",
) -> List[Dict[str, Any]]:
    filters: List[Dict[str, Any]] = []
    date_value: Dict[str, int] = {}
    if fecha_desde:
        start = _chile_millis(fecha_desde, end=False)
        if start is not None:
            date_value["start"] = start
    if fecha_hasta:
        end = _chile_millis(fecha_hasta, end=True)
        if end is not None:
            date_value["end"] = end
    if date_value:
        filters.append({"path": "info.date", "type": "date", "value": date_value})
    cliente = (num_cliente or "").strip()
    if cliente:
        if cliente.isdigit():
            filters.append({"path": "data.numCliente", "type": "number", "value": int(cliente)})
        else:
            filters.append({"path": "data.numCliente", "type": "string", "value": cliente})
    if (estado or "").strip():
        filters.append({"path": "data.estado", "type": "string", "value": estado.strip()})
    return filters


def _item_matches_filtros(
    item: Dict[str, Any],
    tecnico: str,
    num_cliente: str,
    usuarios: Optional[Dict[str, str]] = None,
    busqueda: str = "",
) -> bool:
    data = item.get("data") if isinstance(item.get("data"), dict) else {}
    info = item.get("info") if isinstance(item.get("info"), dict) else {}
    if num_cliente:
        hay_cliente = _fold_text(_cliente_numero(data))
        if _fold_text(num_cliente) not in hay_cliente:
            return False
    if tecnico:
        needle = _fold_text(tecnico)
        tecnico_nombre = _fold_text(_tecnico_responsable(item, data, usuarios))
        extras = _fold_text(
            " ".join(
                str(part)
                for part in (info.get("userName"), info.get("userId"), info.get("email"))
                if part not in (None, "")
            )
        )
        if needle not in tecnico_nombre and needle not in extras:
            return False
    if busqueda and not _item_coincide_busqueda(item, busqueda, usuarios):
        return False
    return True


def _item_coincide_busqueda(item: Dict[str, Any], busqueda: str, usuarios: Optional[Dict[str, str]] = None) -> bool:
    """Texto libre: técnico, cliente, estado, fecha o cualquier dato escrito en el registro."""
    needle = _fold_text(busqueda)
    if not needle:
        return True
    data = item.get("data") if isinstance(item.get("data"), dict) else {}
    info = item.get("info") if isinstance(item.get("info"), dict) else {}
    created, tecnico, status, cliente = _info_meta(item, usuarios)
    partes = [str(item.get("id") or ""), created, tecnico, status, cliente]
    partes.extend(str(info.get(clave) or "") for clave in ("userName", "userId", "email", "status"))
    for value in data.values():
        partes.append(_format_value(value).get("text") or "")
    return needle in _fold_text(" ".join(partes))


def _filtros_qs(
    tecnico: str,
    num_cliente: str,
    fecha_desde: str,
    fecha_hasta: str,
    page: Optional[int] = None,
    origen: str = "",
    busqueda: str = "",
) -> str:
    params: Dict[str, Any] = {}
    if busqueda:
        params["q"] = busqueda
    if tecnico:
        params["tecnico"] = tecnico
    if num_cliente:
        params["num_cliente"] = num_cliente
    if fecha_desde:
        params["fecha_desde"] = fecha_desde
    if fecha_hasta:
        params["fecha_hasta"] = fecha_hasta
    if origen:
        params["origen"] = origen
    if page is not None:
        params["page"] = page
    return urlencode(params)


def _info_meta(item: Dict[str, Any], usuarios: Optional[Dict[str, str]] = None) -> Tuple[str, str, str, str]:
    info = item.get("info") if isinstance(item.get("info"), dict) else {}
    meta = item.get("meta") if isinstance(item.get("meta"), dict) else {}
    data = item.get("data") if isinstance(item.get("data"), dict) else {}
    raw_date = info.get("date") or info.get("created") or meta.get("created") or meta.get("lastUpdated") or ""
    created = _format_when(raw_date)
    tecnico = _tecnico_responsable(item, data, usuarios)
    status = str(info.get("status") or meta.get("status") or item.get("status") or "")
    cliente = _cliente_numero(data)
    return created, tecnico, status, cliente


def _submission_row(
    item: Dict[str, Any],
    label_map: Dict[str, str],
    preview_keys: List[str],
    usuarios: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    data = item.get("data") if isinstance(item.get("data"), dict) else {}
    created, tecnico, status, cliente = _info_meta(item, usuarios)
    preview = []
    for key in preview_keys:
        formatted = _format_value(data.get(key))
        preview.append(
            {
                "key": key,
                "label": label_map.get(key, key),
                "text": formatted.get("text") or "",
            }
        )
    inicial = (tecnico or cliente or "?").strip()[:1].upper() or "?"
    return {
        "id": str(item.get("id") or ""),
        "created": created,
        "user": tecnico,
        "tecnico": tecnico,
        "cliente": cliente,
        "status": status,
        "preview": preview,
        "efectivo": estado_es_efectivo(item),
        "inicial": inicial,
    }


def _detail_fields(item: Dict[str, Any], label_map: Dict[str, str]) -> List[Dict[str, Any]]:
    data = item.get("data") if isinstance(item.get("data"), dict) else {}
    rows: List[Dict[str, Any]] = []
    seen = set()
    for key, label in label_map.items():
        formatted = _format_value(data.get(key))
        rows.append(
            {
                "key": key,
                "label": label,
                "text": formatted.get("text") or "",
                "files": formatted.get("files") or [],
            }
        )
        seen.add(key)
    for key, value in data.items():
        if key in seen:
            continue
        formatted = _format_value(value)
        rows.append(
            {
                "key": str(key),
                "label": str(key),
                "text": formatted.get("text") or "",
                "files": formatted.get("files") or [],
            }
        )
    return rows


def _catalogo_qs_from_fechas(fecha_desde: str, fecha_hasta: str) -> str:
    params: Dict[str, str] = {}
    if fecha_desde:
        params["fecha_desde"] = fecha_desde
    if fecha_hasta:
        params["fecha_hasta"] = fecha_hasta
    return urlencode(params)


def _filas_registros(registros: List[Dict[str, Any]], preview_labels: List[str]):
    headers = ["Fecha", "Técnico responsable", "N° cliente"] + list(preview_labels) + ["Estado", "ID"]
    rows = []
    for registro in registros:
        row = [
            registro.get("created") or "",
            registro.get("tecnico") or "",
            registro.get("cliente") or "",
        ]
        preview = registro.get("preview") or []
        texts = [str(item.get("text") or "") for item in preview]
        while len(texts) < len(preview_labels):
            texts.append("")
        row.extend(texts[: len(preview_labels)])
        row.append(registro.get("status") or "")
        row.append(registro.get("id") or "")
        rows.append(row)
    return headers, rows


def _excel_registros_response(formulario: Dict[str, Any], registros: List[Dict[str, Any]], preview_labels: List[str]):
    from reportes.exports import build_excel_response

    headers, rows = _filas_registros(registros, preview_labels)
    title = "MoreApp · %s" % (formulario.get("name") or "Registros")
    return build_excel_response(
        "moreapp_registros.xlsx",
        headers,
        rows,
        title=title,
        sheet_title="Registros",
    )


def _pdf_registros_response(formulario: Dict[str, Any], registros: List[Dict[str, Any]], preview_labels: List[str]):
    from reportes.exports import build_pdf_response

    headers, rows = _filas_registros(registros, preview_labels)
    title = "MoreApp · %s" % (formulario.get("name") or "Registros")
    return build_pdf_response("moreapp_registros.pdf", headers, rows, title=title)


def _cargar_submissions(
    form_id: str,
    *,
    page: int,
    page_size: int,
    tecnico: str,
    num_cliente: str,
    fecha_desde: str,
    fecha_hasta: str,
    estado: str = "",
) -> Tuple[List[Dict[str, Any]], Any]:
    payload: Dict[str, Any] = {
        "pageSize": page_size,
        "sort": [{"key": "info.date", "direction": -1}],
    }
    filters = _submissions_query(tecnico, num_cliente, fecha_desde, fecha_hasta, estado=estado)
    if filters:
        payload["query"] = filters
    try:
        raw = list_submissions(form_id, page=page, payload=payload)
    except MoreAppApiError:
        if not (tecnico or num_cliente):
            raise
        payload.pop("query", None)
        date_only = _submissions_query("", "", fecha_desde, fecha_hasta)
        if date_only:
            payload["query"] = date_only
        raw = list_submissions(form_id, page=page, payload=payload)
    items = [item for item in _submission_items(raw) if isinstance(item, dict)]
    if not items and (tecnico or num_cliente) and payload.get("query"):
        payload.pop("query", None)
        date_only = _submissions_query("", "", fecha_desde, fecha_hasta)
        if date_only:
            payload["query"] = date_only
        raw = list_submissions(form_id, page=page, payload=payload)
        items = [item for item in _submission_items(raw) if isinstance(item, dict)]
    return items, raw


def _recolectar_exportacion(
    form_id: str,
    *,
    tecnico: str,
    num_cliente: str,
    fecha_desde: str,
    fecha_hasta: str,
) -> Tuple[List[Dict[str, Any]], bool]:
    """Todas las páginas del formulario. True si el tope de seguridad cortó la descarga."""

    def _una(page_idx: int) -> Tuple[List[Dict[str, Any]], Any]:
        return _cargar_submissions(
            form_id,
            page=page_idx,
            page_size=_EXPORT_PAGE_SIZE,
            tecnico=tecnico,
            num_cliente=num_cliente,
            fecha_desde=fecha_desde,
            fecha_hasta=fecha_hasta,
        )

    items, raw = _una(0)
    collected = list(items)
    total = raw.get("totalSize") if isinstance(raw, dict) else None
    try:
        total_n = int(total) if total is not None else None
    except (TypeError, ValueError):
        total_n = None
    if not items:
        return collected, False
    if total_n is None or total_n < len(items):
        page_idx = 1
        while page_idx < _EXPORT_MAX_PAGES and len(items) >= _EXPORT_PAGE_SIZE:
            items, _raw = _una(page_idx)
            collected.extend(items)
            page_idx += 1
            if not items:
                break
        return collected, page_idx >= _EXPORT_MAX_PAGES and len(items) >= _EXPORT_PAGE_SIZE

    paginas = max(1, (total_n + _EXPORT_PAGE_SIZE - 1) // _EXPORT_PAGE_SIZE)
    cortado = paginas > _EXPORT_MAX_PAGES
    paginas = min(paginas, _EXPORT_MAX_PAGES)
    if paginas == 1:
        return collected, cortado

    from concurrent.futures import ThreadPoolExecutor, as_completed

    por_pagina: Dict[int, List[Dict[str, Any]]] = {}
    workers = min(4, paginas - 1)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futuros = {pool.submit(_una, idx): idx for idx in range(1, paginas)}
        for futuro in as_completed(futuros):
            idx = futuros[futuro]
            page_items, _raw = futuro.result()
            por_pagina[idx] = page_items
    for idx in range(1, paginas):
        collected.extend(por_pagina.get(idx) or [])
    return collected, cortado


def _campos_desde_formulario(formulario: Dict[str, Any]) -> List[Dict[str, Any]]:
    published = formulario.get("publishedVersion") if isinstance(formulario.get("publishedVersion"), dict) else {}
    latest = formulario.get("latestVersion") if isinstance(formulario.get("latestVersion"), dict) else {}
    version_id = published.get("formVersion") or latest.get("id") or ""
    form_id = str(formulario.get("id") or "")
    if not version_id or not form_id:
        return []
    try:
        version_id = assert_safe_id(str(version_id), "formVersionId")
        version = get_form_version(form_id, version_id) or {}
    except (MoreAppApiConfigError, MoreAppApiError):
        return []
    if not isinstance(version, dict):
        return []
    return _extract_version_fields(version)


@admin_or_formulario_asignado
def registros_form_view(request, form_id: str):
    try:
        form_id = assert_safe_id(form_id, "formId")
    except MoreAppApiConfigError as exc:
        messages.error(request, str(exc))
        return redirect(volver_listado_name(request.user, origen=(request.GET.get("origen") or "").strip()))

    tecnico = (request.GET.get("tecnico") or request.GET.get("query") or "").strip()
    num_cliente = (request.GET.get("num_cliente") or "").strip()
    busqueda = (request.GET.get("q") or "").strip()
    fecha_desde = (request.GET.get("fecha_desde") or "").strip()
    fecha_hasta = (request.GET.get("fecha_hasta") or "").strip()
    origen = (request.GET.get("origen") or "").strip()
    page = _page_int(request.GET.get("page"))
    formato_export = (request.GET.get("export") or "").strip().lower()
    exportar = formato_export in ("xlsx", "excel", "1", "pdf")
    ajax = (request.GET.get("ajax") or "").strip() == "1"
    if not ajax and not exportar:
        page = 0
    filtrar_local = bool(tecnico or num_cliente or busqueda)
    filtros_detalle = _filtros_qs(
        tecnico, num_cliente, fecha_desde, fecha_hasta, origen=origen, busqueda=busqueda
    )
    context = {
        "form_id": form_id,
        "formulario": {},
        "registros": [],
        "error": "",
        "tecnico": tecnico,
        "num_cliente": num_cliente,
        "q": busqueda,
        "fecha_desde": fecha_desde,
        "fecha_hasta": fecha_hasta,
        "origen": origen,
        "page": page,
        "has_next": False,
        "preview_labels": [],
        "filtros_qs": filtros_detalle,
        "filtros_detalle": filtros_detalle,
        "catalogo_qs": _catalogo_qs_from_fechas(fecha_desde, fecha_hasta),
        "tiene_filtros": bool(tecnico or num_cliente or busqueda or fecha_desde or fecha_hasta),
        "es_lectura": False,
    }
    try:
        formulario = get_form(form_id)
        formulario_row = _form_row(formulario if isinstance(formulario, dict) else {})
        campos = _campos_desde_formulario(formulario if isinstance(formulario, dict) else {})
        labels = _label_map(campos)
        preview_keys = _preview_keys(campos)
        preview_labels = [labels.get(key, key) for key in preview_keys]
        if exportar:
            collected, has_next = _recolectar_exportacion(
                form_id,
                tecnico=tecnico,
                num_cliente=num_cliente,
                fecha_desde=fecha_desde,
                fecha_hasta=fecha_hasta,
            )
        else:
            page_size = _FILTRO_PAGE_SIZE if filtrar_local else _PAGE_SIZE
            pages = range(_FILTRO_MAX_PAGES) if filtrar_local else [page]
            collected = []
            has_next = False
            for page_idx in pages:
                items, raw = _cargar_submissions(
                    form_id,
                    page=page_idx,
                    page_size=page_size,
                    tecnico=tecnico,
                    num_cliente=num_cliente,
                    fecha_desde=fecha_desde,
                    fecha_hasta=fecha_hasta,
                )
                collected.extend(items)
                total = raw.get("totalSize") if isinstance(raw, dict) else None
                if total is None or filtrar_local:
                    page_has_next = len(items) >= page_size
                else:
                    page_has_next = (page_idx * page_size + len(items)) < int(total)
                if not filtrar_local:
                    has_next = page_has_next
                    break
                if not items or not page_has_next:
                    has_next = False
                    break
            else:
                has_next = False
            # #region agent log
            try:
                if filtrar_local:
                    import json as _dbg_json, time as _dbg_time
                    open(r'c:\Users\DelcoChile TI\Desktop\APPS PROG\DELCO_INVT\.cursor\debug-7618a8.log', 'a', encoding='utf-8').write(_dbg_json.dumps({'sessionId': '7618a8', 'hypothesisId': 'E', 'location': 'moreapp_registros_views.py:registros_form_view', 'message': 'busqueda local de registros', 'data': {'paginas_tope': _FILTRO_MAX_PAGES, 'tamano': page_size, 'leidos': len(collected), 'has_next': has_next, 'total': total, 'con_busqueda': bool(busqueda)}, 'timestamp': int(_dbg_time.time() * 1000)}) + '\n')
            except Exception:
                pass
            # #endregion
        emails = []
        for item in collected:
            info = item.get("info") if isinstance(item.get("info"), dict) else {}
            emails.extend([info.get("userId") or "", info.get("email") or "", info.get("userName") or ""])
        usuarios = _usuarios_por_email(emails)
        if filtrar_local:
            collected = [
                item
                for item in collected
                if _item_matches_filtros(item, tecnico, num_cliente, usuarios, busqueda)
            ]
        registros = [_submission_row(item, labels, preview_keys, usuarios) for item in collected]
        if not ajax:
            try:
                from integraciones.moreapp_api_ingest import ingest_submission_items

                ingest_submission_items(
                    collected,
                    form_name=str(formulario_row.get("name") or ""),
                    aplicar_operativo=False,
                )
            except Exception:
                pass
        if exportar and has_next:
            request.session["reportes_aviso_export"] = (
                "El archivo trae %s registros. "
                "MoreApp tiene más y esta descarga llegó al tope de seguridad."
            ) % len(registros)
        if formato_export == "pdf":
            from reportes.exports import PdfExportUnavailable

            try:
                return _pdf_registros_response(formulario_row, registros, preview_labels)
            except PdfExportUnavailable as exc:
                aviso = (
                    "%s Se descargó el reporte en Excel. "
                    "Instala reportlab en el servidor para exportar PDF."
                ) % exc
                request.session["reportes_aviso_export"] = aviso
                messages.warning(request, aviso)
                return _excel_registros_response(formulario_row, registros, preview_labels)
        if exportar:
            return _excel_registros_response(formulario_row, registros, preview_labels)
        es_lectura = es_formulario_lectura(str(formulario_row.get("name") or ""))
        if ajax:
            return JsonResponse(
                {
                    "ok": True,
                    "page": page,
                    "has_next": has_next,
                    "es_lectura": es_lectura,
                    "registros": registros,
                }
            )
        context.update(
            {
                "formulario": formulario_row,
                "registros": registros,
                "has_next": has_next,
                "preview_labels": preview_labels,
                "es_lectura": es_lectura,
            }
        )
    except (MoreAppApiConfigError, MoreAppApiError) as exc:
        if ajax:
            return JsonResponse({"ok": False, "error": str(exc), "registros": [], "has_next": False}, status=502)
        context["error"] = str(exc)
        messages.error(request, str(exc))
    return render(request, "integraciones/moreapp_registros.html", context)


def _paginar_submissions_lectura(
    form_id: str,
    fecha_desde: str,
    fecha_hasta: str,
) -> Tuple[List[Dict[str, Any]], bool]:
    collected: List[Dict[str, Any]] = []
    truncado = False
    usar_estado = True
    for page_idx in range(ZIP_MAX_PAGES):
        try:
            items, raw = _cargar_submissions(
                form_id,
                page=page_idx,
                page_size=ZIP_PAGE_SIZE,
                tecnico="",
                num_cliente="",
                fecha_desde=fecha_desde,
                fecha_hasta=fecha_hasta,
                estado=ESTADO_EFECTIVO if usar_estado else "",
            )
        except MoreAppApiError:
            if usar_estado and page_idx == 0:
                usar_estado = False
                items, raw = _cargar_submissions(
                    form_id,
                    page=page_idx,
                    page_size=ZIP_PAGE_SIZE,
                    tecnico="",
                    num_cliente="",
                    fecha_desde=fecha_desde,
                    fecha_hasta=fecha_hasta,
                    estado="",
                )
            else:
                raise
        collected.extend(items)
        total = raw.get("totalSize") if isinstance(raw, dict) else None
        if total is not None:
            has_next = (page_idx * ZIP_PAGE_SIZE + len(items)) < int(total)
        else:
            has_next = len(items) >= ZIP_PAGE_SIZE
        if not items or not has_next:
            return collected, truncado
        if page_idx == ZIP_MAX_PAGES - 1:
            truncado = True
    return collected, truncado


@require_http_methods(["GET", "POST"])
@admin_or_formulario_asignado
def registros_txt_zip_view(request, form_id: str):
    try:
        form_id = assert_safe_id(form_id, "formId")
    except MoreAppApiConfigError as exc:
        messages.error(request, str(exc))
        return redirect(volver_listado_name(request.user, origen=(request.GET.get("origen") or "").strip()))

    params = request.POST if request.method == "POST" else request.GET
    fecha_desde = (params.get("fecha_desde") or "").strip()
    fecha_hasta = (params.get("fecha_hasta") or "").strip()
    origen = (params.get("origen") or "").strip()
    listado_qs = _filtros_qs("", "", fecha_desde, fecha_hasta, origen=origen)
    listado_url = "moreapp_api_form_registros"

    def _volver():
        href = reverse(listado_url, args=[form_id])
        if listado_qs:
            href += "?" + listado_qs
        return HttpResponseRedirect(href)

    ids: List[str] = []
    for raw in params.getlist("registro_id"):
        try:
            ids.append(assert_safe_id(str(raw).strip(), "submissionId"))
        except MoreAppApiConfigError:
            continue
        if len(ids) >= ZIP_MAX_SELECTED:
            break

    try:
        formulario = get_form(form_id)
        formulario_row = _form_row(formulario if isinstance(formulario, dict) else {})
    except (MoreAppApiConfigError, MoreAppApiError) as exc:
        messages.error(request, str(exc))
        return _volver()

    if not es_formulario_lectura(str(formulario_row.get("name") or "")):
        messages.warning(request, "La descarga ZIP de TXT aplica solo al formulario Lectura.")
        return _volver()
    if not ids and (not fecha_desde or not fecha_hasta):
        messages.warning(
            request,
            "Selecciona registros o indica fecha desde y hasta para descargar los TXT efectivos.",
        )
        return _volver()
    if request.method == "POST" and not ids:
        messages.warning(request, "Selecciona al menos un registro EJECUTADO para descargar.")
        return _volver()

    truncado_paginas = False
    try:
        if ids:
            items = []
            for submission_id in ids:
                try:
                    item = get_submission(submission_id)
                except MoreAppApiError:
                    continue
                if isinstance(item, dict):
                    items.append(item)
        else:
            items, truncado_paginas = _paginar_submissions_lectura(form_id, fecha_desde, fecha_hasta)
    except (MoreAppApiConfigError, MoreAppApiError) as exc:
        messages.error(request, str(exc))
        return _volver()

    def _fetch(file_id: str):
        try:
            return download_registration_file(assert_safe_id(file_id, "fileId"))
        except (MoreAppApiConfigError, MoreAppApiError):
            return None

    zip_bytes, archivos, _registros, truncado_archivos = armar_zip_txt(
        items,
        _fetch,
        meta={
            "desde": fecha_desde,
            "hasta": fecha_hasta,
            "registros_api": len(items),
            "truncado_paginas": "sí" if truncado_paginas else "no",
        },
    )
    if archivos < 1:
        messages.info(
            request,
            "No hay TXT de registros EJECUTADO en la selección. Revisa el estado o las fechas.",
        )
        return _volver()
    if truncado_paginas or truncado_archivos:
        messages.warning(
            request,
            "Se alcanzó el tope de la descarga. Acota el rango de fechas o la selección.",
        )
    if fecha_desde and fecha_hasta:
        nombre_zip = "lectura_txt_%s_%s.zip" % (fecha_desde.replace("-", ""), fecha_hasta.replace("-", ""))
    else:
        nombre_zip = "lectura_txt_seleccion.zip"
    nombre = get_valid_filename(nombre_zip)
    response = HttpResponse(zip_bytes, content_type="application/zip")
    response["Content-Disposition"] = 'attachment; filename="%s"' % nombre.replace('"', "")
    return response


@require_GET
@admin_or_formulario_asignado
def ultimo_registro_view(request, form_id: str):
    try:
        form_id = assert_safe_id(form_id, "formId")
        raw = get_latest_submission(form_id)
        items = [item for item in _submission_items(raw) if isinstance(item, dict)]
        if not items:
            return JsonResponse({"ok": True, "date": "", "day": "", "empty": True})
        created, _tecnico, _status, _cliente = _info_meta(items[0])
        info = items[0].get("info") if isinstance(items[0].get("info"), dict) else {}
        meta = items[0].get("meta") if isinstance(items[0].get("meta"), dict) else {}
        raw_date = info.get("date") or info.get("created") or meta.get("created") or meta.get("lastUpdated") or ""
        return JsonResponse(
            {
                "ok": True,
                "date": created,
                "day": _iso_day(raw_date),
                "empty": not bool(created),
            }
        )
    except MoreAppApiConfigError as exc:
        return JsonResponse({"ok": False, "date": "", "empty": True, "error": str(exc)}, status=400)
    except MoreAppApiError as exc:
        return JsonResponse({"ok": False, "date": "", "empty": True, "error": str(exc)}, status=502)


@admin_or_formulario_asignado
def registro_detail_view(request, form_id: str, submission_id: str):
    try:
        form_id = assert_safe_id(form_id, "formId")
        submission_id = assert_safe_id(submission_id, "submissionId")
    except MoreAppApiConfigError as exc:
        messages.error(request, str(exc))
        return redirect(volver_listado_name(request.user, origen=(request.GET.get("origen") or "").strip()))

    tecnico = (request.GET.get("tecnico") or request.GET.get("query") or "").strip()
    num_cliente = (request.GET.get("num_cliente") or "").strip()
    busqueda = (request.GET.get("q") or "").strip()
    fecha_desde = (request.GET.get("fecha_desde") or "").strip()
    fecha_hasta = (request.GET.get("fecha_hasta") or "").strip()
    origen = (request.GET.get("origen") or "").strip()
    page = _page_int(request.GET.get("page"))
    context = {
        "form_id": form_id,
        "submission_id": submission_id,
        "formulario": {},
        "registro": {},
        "campos": [],
        "campos_con_valor": [],
        "fotos_count": 0,
        "archivos_count": 0,
        "adjuntos": [],
        "error": "",
        "raw_json": "",
        "origen": origen,
        "filtros_qs": _filtros_qs(
            tecnico, num_cliente, fecha_desde, fecha_hasta, page if page else None, origen=origen, busqueda=busqueda
        ),
        "catalogo_qs": _catalogo_qs_from_fechas(fecha_desde, fecha_hasta),
    }
    try:
        formulario = get_form(form_id)
        formulario_row = _form_row(formulario if isinstance(formulario, dict) else {})
        campos_tpl = _campos_desde_formulario(formulario if isinstance(formulario, dict) else {})
        labels = _label_map(campos_tpl)
        item = get_submission(submission_id)
        if not isinstance(item, dict):
            item = {"value": item}
        info = item.get("info") if isinstance(item.get("info"), dict) else {}
        usuarios = _usuarios_por_email([info.get("userId") or "", info.get("email") or "", info.get("userName") or ""])
        created, tecnico, status, cliente = _info_meta(item, usuarios)
        data = item.get("data") if isinstance(item.get("data"), dict) else {}
        campos = respuestas_desde_data(data, labels=labels, incluir_vacios=True)

        def _fetch(file_id: str):
            try:
                return download_registration_file(assert_safe_id(file_id, "fileId"))
            except (MoreAppApiConfigError, MoreAppApiError):
                return None

        enriquecer_archivos(campos, _fetch)
        campos_con_valor = [c for c in campos if campo_tiene_valor(c)]
        fotos_count = contar_fotos(campos)
        archivos_count = contar_archivos(campos)
        adjuntos = archivos_no_imagen(campos)
        try:
            from integraciones.moreapp_api_ingest import ingest_submission_items

            ingest_submission_items(
                [item],
                form_name=str(formulario_row.get("name") or ""),
                aplicar_operativo=False,
            )
        except Exception:
            pass
        context.update(
            {
                "formulario": formulario_row,
                "registro": {
                    "id": str(item.get("id") or submission_id),
                    "created": created,
                    "user": tecnico,
                    "tecnico": tecnico,
                    "cliente": cliente,
                    "status": status,
                },
                "campos": campos,
                "campos_con_valor": campos_con_valor,
                "fotos_count": fotos_count,
                "archivos_count": archivos_count,
                "adjuntos": adjuntos,
                "raw_json": _pretty(
                    {
                        "id": item.get("id"),
                        "info": item.get("info"),
                        "meta": item.get("meta"),
                        "data": item.get("data"),
                    }
                ),
            }
        )
    except (MoreAppApiConfigError, MoreAppApiError) as exc:
        context["error"] = str(exc)
        messages.error(request, str(exc))
    return render(request, "integraciones/moreapp_registro.html", context)


@require_GET
@admin_or_tiene_formulario_asignado
def registro_archivo_view(request, file_id: str):
    from .moreapp_respuestas import sniff_archivo

    try:
        file_id = assert_safe_id(file_id, "fileId")
        archivo = download_registration_file(file_id)
    except MoreAppApiConfigError as exc:
        messages.error(request, str(exc))
        return redirect(volver_listado_name(request.user))
    except MoreAppApiError as exc:
        messages.error(request, str(exc))
        return redirect(volver_listado_name(request.user))

    raw = archivo.get("content") or b""
    kind, content_type, filename = sniff_archivo(
        raw,
        archivo.get("filename") or file_id,
        archivo.get("content_type") or "",
    )
    filename = filename.replace('"', "")
    response = HttpResponse(raw, content_type=content_type)
    force_download = str(request.GET.get("download") or "") in {"1", "true", "si", "sí"}
    if force_download:
        disposition = "attachment"
    elif kind in {"image", "text", "pdf"}:
        disposition = "inline"
    else:
        disposition = "attachment"
    response["Content-Disposition"] = '%s; filename="%s"' % (disposition, filename)
    return response


@require_GET
@admin_or_formulario_asignado
def registro_pdf_view(request, form_id: str, submission_id: str):
    from .moreapp_registro_pdf import generar_pdf_registro, nombre_archivo_pdf_registro

    try:
        form_id = assert_safe_id(form_id, "formId")
        submission_id = assert_safe_id(submission_id, "submissionId")
    except MoreAppApiConfigError as exc:
        messages.error(request, str(exc))
        return redirect(volver_listado_name(request.user, origen=(request.GET.get("origen") or "").strip()))

    try:
        formulario = get_form(form_id)
        formulario_row = _form_row(formulario if isinstance(formulario, dict) else {})
        campos_tpl = _campos_desde_formulario(formulario if isinstance(formulario, dict) else {})
        labels = _label_map(campos_tpl)
        item = get_submission(submission_id)
        if not isinstance(item, dict):
            item = {"value": item}
        info = item.get("info") if isinstance(item.get("info"), dict) else {}
        usuarios = _usuarios_por_email([info.get("userId") or "", info.get("email") or "", info.get("userName") or ""])
        created, tecnico, status, cliente = _info_meta(item, usuarios)
        data = item.get("data") if isinstance(item.get("data"), dict) else {}
        campos = respuestas_desde_data(data, labels=labels, incluir_vacios=True)

        def _fetch(file_id: str):
            try:
                return download_registration_file(assert_safe_id(file_id, "fileId"))
            except (MoreAppApiConfigError, MoreAppApiError, ValueError):
                return None

        pdf_bytes = generar_pdf_registro(
            form_name=str(formulario_row.get("name") or "Registro MoreApp"),
            registro={
                "id": str(item.get("id") or submission_id),
                "created": created,
                "tecnico": tecnico,
                "cliente": cliente,
                "status": status,
            },
            campos=campos,
            fetch_file=_fetch,
        )
        nombre = nombre_archivo_pdf_registro(str(formulario_row.get("name") or ""), submission_id)
        response = HttpResponse(pdf_bytes, content_type="application/pdf")
        response["Content-Disposition"] = 'inline; filename="%s"' % nombre.replace('"', "")
        return response
    except (MoreAppApiConfigError, MoreAppApiError) as exc:
        messages.error(request, str(exc))
        return redirect("moreapp_api_registro", form_id=form_id, submission_id=submission_id)
