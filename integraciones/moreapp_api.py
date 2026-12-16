"""Cliente HTTP mínimo para la API v1.0 de MoreApp."""

from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Dict, List, Optional
from urllib import error, parse, request

from django.conf import settings
from django.http import JsonResponse


class MoreAppApiConfigError(Exception):
    """Configuración faltante o inválida para conectar con MoreApp."""


class MoreAppApiError(Exception):
    """Error al ejecutar una llamada HTTP contra MoreApp."""


def _setting_str(name: str, default: str = "") -> str:
    return str(getattr(settings, name, default) or "").strip()


def _setting_int(name: str, default: int) -> int:
    value = getattr(settings, name, default)
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _build_base_url() -> str:
    raw = _setting_str("MOREAPP_API_BASE_URL", "https://api.moreapp.com/api/v1.0")
    return raw.rstrip("/")


def _redact_secrets(text: str) -> str:
    redacted = text or ""
    try:
        api_key = _setting_str("MOREAPP_API_KEY")
        webhook_secret = _setting_str("MOREAPP_WEBHOOK_SECRET")
    except Exception:
        api_key = ""
        webhook_secret = ""
    if api_key:
        redacted = redacted.replace(api_key, "***")
    if webhook_secret:
        redacted = redacted.replace(webhook_secret, "***")
    return redacted


def _ensure_config() -> Dict[str, str]:
    enabled = bool(getattr(settings, "MOREAPP_API_ENABLED", False))
    if not enabled:
        raise MoreAppApiConfigError(
            "MOREAPP_API_ENABLED=false. Activa la integración en variables de entorno."
        )

    api_key = _setting_str("MOREAPP_API_KEY")
    customer_id = _setting_str("MOREAPP_CUSTOMER_ID")
    if not api_key:
        raise MoreAppApiConfigError("Falta MOREAPP_API_KEY en el entorno.")
    if not customer_id:
        raise MoreAppApiConfigError("Falta MOREAPP_CUSTOMER_ID en el entorno.")

    return {"api_key": api_key, "customer_id": customer_id}


def _v2_base_url() -> str:
    base = _build_base_url()
    if "/api/v1.0" in base:
        return base.replace("/api/v1.0", "/api/v2")
    if "/api/v1" in base:
        return base.replace("/api/v1", "/api/v2")
    return "https://api.moreapp.com/api/v2"


def _request_raw(
    method: str,
    path: str,
    *,
    query: Optional[Dict[str, Any]] = None,
    payload: Optional[Dict[str, Any]] = None,
    accept: str = "application/json, */*",
    base_url: Optional[str] = None,
) -> tuple:
    cfg = _ensure_config()
    url = f"{(base_url or _build_base_url()).rstrip('/')}/{path.lstrip('/')}"
    if query:
        encoded = parse.urlencode({k: v for k, v in query.items() if v is not None})
        if encoded:
            url = f"{url}?{encoded}"

    body: Optional[bytes] = None
    headers = {
        "Accept": accept,
        "X-Api-Key": cfg["api_key"],
    }
    if payload is not None:
        body = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"

    timeout = _setting_int("MOREAPP_API_TIMEOUT_SECONDS", 20)
    from integraciones.moreapp_resilience import con_reintentos, max_reintentos

    def _una_vez():
        req = request.Request(url=url, method=method.upper(), headers=headers, data=body)
        try:
            with request.urlopen(req, timeout=timeout) as response:
                raw_bytes = response.read()
                content_type = response.headers.get("Content-Type", "application/octet-stream")
                filename = ""
                disposition = response.headers.get("Content-Disposition") or ""
                if "filename=" in disposition:
                    filename = disposition.split("filename=")[-1].strip().strip('"')
                return raw_bytes, content_type, filename
        except error.HTTPError as exc:
            response_body = ""
            try:
                response_body = exc.read().decode("utf-8", errors="replace")
            except Exception:
                response_body = ""
            api_exc = MoreAppApiError(
                _redact_secrets(
                    f"HTTP {exc.code} en MoreApp ({method.upper()} {path}): {response_body or exc.reason}"
                )
            )
            api_exc.http_code = getattr(exc, "code", None)  # type: ignore[attr-defined]
            raise api_exc from exc
        except error.URLError as exc:
            raise MoreAppApiError(
                _redact_secrets(f"No se pudo conectar a MoreApp: {exc.reason}")
            ) from exc

    def _reintentar(exc: BaseException) -> bool:
        if isinstance(exc, MoreAppApiError):
            code = getattr(exc, "http_code", None)
            if code is None:
                return True  # red / timeout
            return int(code) in (408, 425, 429, 500, 502, 503, 504)
        return False

    return con_reintentos(
        _una_vez,
        intentos=max_reintentos(),
        etiqueta="MoreApp %s %s" % (method.upper(), path),
        reintentar_si=_reintentar,
    )


def _request_json(
    method: str,
    path: str,
    *,
    query: Optional[Dict[str, Any]] = None,
    payload: Optional[Dict[str, Any]] = None,
    base_url: Optional[str] = None,
) -> Any:
    raw_bytes, _content_type, _filename = _request_raw(
        method, path, query=query, payload=payload, base_url=base_url
    )
    if not raw_bytes:
        return {}
    text = raw_bytes.decode("utf-8", errors="replace")
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {"raw": text}


def get_customer_id() -> str:
    return _ensure_config()["customer_id"]


def list_forms(*, page: int = 0, query_text: str = "") -> Any:
    query: Dict[str, Any] = {"page": page}
    if query_text:
        query["query"] = query_text
    return _request_json(
        "GET",
        f"forms/customer/{get_customer_id()}/forms",
        query=query,
    )


def _forms_from_payload(raw: Any) -> List[Any]:
    if isinstance(raw, list):
        return raw
    if isinstance(raw, dict):
        for key in ("elements", "content", "items"):
            value = raw.get(key)
            if isinstance(value, list):
                return value
        if raw.get("id"):
            return [raw]
    return []


def _list_all_forms(*, max_pages: int = 20, query_text: str = "") -> List[Any]:
    collected: List[Any] = []
    seen = set()
    pages = max(1, int(max_pages or 1))
    for page in range(pages):
        items = _forms_from_payload(list_forms(page=page, query_text=query_text))
        if not items:
            break
        added = 0
        for item in items:
            if not isinstance(item, dict):
                continue
            form_id = str(item.get("id") or "")
            if form_id and form_id in seen:
                continue
            if form_id:
                seen.add(form_id)
            collected.append(item)
            added += 1
        if added == 0:
            break
    return collected


def list_all_forms(*, max_pages: int = 20, query_text: str = "") -> List[Any]:
    if (query_text or "").strip():
        return _list_all_forms(max_pages=max_pages, query_text=query_text)
    from web.perf_cache import TTL_MEDIO, cache_get_or_set

    forms = cache_get_or_set(
        "moreapp:all_forms",
        lambda: _list_all_forms(max_pages=max_pages, query_text=""),
        TTL_MEDIO,
    )
    return list(forms) if isinstance(forms, list) else forms


def get_form(form_id: str) -> Any:
    from web.perf_cache import TTL_MEDIO, cache_get_or_set

    raw = cache_get_or_set(
        "moreapp:form:%s" % form_id,
        lambda: _request_json(
            "GET",
            f"forms/customer/{get_customer_id()}/forms/{form_id}",
        ),
        TTL_MEDIO,
    )
    return dict(raw) if isinstance(raw, dict) else raw


def list_form_versions(form_id: str, *, page: int = 0, size: int = 10, branding_id: str = "") -> Any:
    query: Dict[str, Any] = {"page": page, "size": size}
    if branding_id:
        query["brandingId"] = branding_id
    return _request_json(
        "GET",
        f"forms/customer/{get_customer_id()}/forms/{form_id}/versions",
        query=query,
    )


def get_form_version(form_id: str, form_version_id: str, *, branding_id: str = "") -> Any:
    from web.perf_cache import TTL_MEDIO, cache_get_or_set

    query: Dict[str, Any] = {}
    if branding_id:
        query["brandingId"] = branding_id
    clave = "moreapp:formver:%s:%s:%s" % (form_id, form_version_id, branding_id or "")
    raw = cache_get_or_set(
        clave,
        lambda: _request_json(
            "GET",
            f"forms/customer/{get_customer_id()}/forms/{form_id}/versions/{form_version_id}",
            query=query,
        ),
        TTL_MEDIO,
    )
    return dict(raw) if isinstance(raw, dict) else raw


def list_datasources() -> Any:
    from web.perf_cache import TTL_MEDIO, cache_get_or_set

    raw = cache_get_or_set(
        "moreapp:datasources",
        lambda: _request_json("GET", f"customers/{get_customer_id()}/datasources"),
        TTL_MEDIO,
    )
    if isinstance(raw, list):
        return list(raw)
    if isinstance(raw, dict):
        return dict(raw)
    return raw


def get_datasource(datasource_id: str) -> Any:
    return _request_json(
        "GET",
        f"customers/{get_customer_id()}/datasources/{datasource_id}",
    )


def get_datasource_entries(datasource_id: str) -> Any:
    return _request_json(
        "POST",
        f"customers/{get_customer_id()}/datasources/{datasource_id}/entries",
        payload={},
    )


def get_datasource_entry(datasource_id: str, entry_id: str) -> Any:
    safe_entry = parse.quote(str(entry_id or "").strip(), safe="")
    if not safe_entry:
        raise MoreAppApiConfigError("entryId inválido.")
    return _request_json(
        "GET",
        f"customers/{get_customer_id()}/datasources/{datasource_id}/entries/{safe_entry}",
    )


_MAX_DATASOURCE_ROWS = 250


def list_datasource_entry_rows(
    datasource_id: str,
    *,
    limit: int = _MAX_DATASOURCE_ROWS,
) -> Dict[str, Any]:
    """Lee filas de MoreApp. Se reutilizan un rato para no repetir una consulta por fila."""
    from web.perf_cache import TTL_MEDIO, cache_get_or_set

    cap = max(0, min(int(limit or 0), _MAX_DATASOURCE_ROWS))
    clave = "moreapp:dsrows:%s:%s" % (datasource_id, cap)
    packed = cache_get_or_set(
        clave,
        lambda: _list_datasource_entry_rows(datasource_id, limit=limit),
        TTL_MEDIO,
    )
    if isinstance(packed, dict):
        copia = dict(packed)
        copia["rows"] = list(packed.get("rows") or [])
        return copia
    return packed


def _list_datasource_entry_rows(
    datasource_id: str,
    *,
    limit: int = _MAX_DATASOURCE_ROWS,
) -> Dict[str, Any]:
    """Lee filas vivas de MoreApp. POST /entries solo trae el conteo; el contenido va por GET /entries/{id}."""
    meta = get_datasource_entries(datasource_id)
    columns: List[Any] = []
    total = 0
    if isinstance(meta, dict):
        columns = meta.get("dataKeyList") or []
        try:
            total = int(meta.get("numberOfEntries") or 0)
        except (TypeError, ValueError):
            total = 0
    cap = max(0, min(int(limit or 0), _MAX_DATASOURCE_ROWS))
    to_fetch = min(total, cap) if total > 0 else 0

    def _row_at(index: int) -> Optional[Dict[str, Any]]:
        try:
            payload = get_datasource_entry(datasource_id, str(index))
        except (MoreAppApiError, MoreAppApiConfigError):
            return None
        if isinstance(payload, dict) and isinstance(payload.get("data"), dict):
            return payload["data"]
        return None

    rows: List[Dict[str, Any]] = []
    if to_fetch:
        workers = 8 if to_fetch > 8 else 1
        ordered: List[Optional[Dict[str, Any]]] = [None] * to_fetch
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {pool.submit(_row_at, index): index - 1 for index in range(1, to_fetch + 1)}
            for future in as_completed(futures):
                ordered[futures[future]] = future.result()
        rows = [item for item in ordered if isinstance(item, dict)]

    return {
        "total": total,
        "columns": columns if isinstance(columns, list) else [],
        "rows": rows,
        "fetched": len(rows),
        "truncated": bool(total > len(rows)),
        "limit": cap,
    }


def list_submissions(form_id: str, page: int = 0, payload: Optional[Dict[str, Any]] = None) -> Any:
    body = payload if isinstance(payload, dict) else {}
    return _request_json(
        "POST",
        f"customers/{get_customer_id()}/forms/{form_id}/submissions/filter/{int(page)}",
        payload=body,
    )


def get_latest_submission(form_id: str) -> Any:
    return list_submissions(
        form_id,
        page=0,
        payload={
            "pageSize": 1,
            "sort": [{"key": "info.date", "direction": -1}],
        },
    )


def get_submission(submission_id: str) -> Any:
    return _request_json(
        "GET",
        f"customers/{get_customer_id()}/submissions/{submission_id}",
    )


def download_registration_file(file_id: str) -> Dict[str, Any]:
    raw_bytes, content_type, filename = _request_raw(
        "GET",
        f"customers/{get_customer_id()}/registrationFile/{file_id}/download",
        accept="*/*",
    )
    return {
        "content": raw_bytes,
        "content_type": content_type or "application/octet-stream",
        "filename": filename or file_id,
    }


def list_users() -> Any:
    from web.perf_cache import TTL_MEDIO, cache_get_or_set

    raw = cache_get_or_set(
        "moreapp:users",
        lambda: _request_json("GET", f"customers/{get_customer_id()}/users"),
        TTL_MEDIO,
    )
    if isinstance(raw, list):
        return list(raw)
    if isinstance(raw, dict):
        return dict(raw)
    return raw


def _users_from_payload(raw: Any) -> List[Any]:
    if isinstance(raw, list):
        return raw
    if isinstance(raw, dict):
        for key in ("elements", "content", "items", "users"):
            value = raw.get(key)
            if isinstance(value, list):
                return value
        if raw.get("id") and (raw.get("emailAddress") or raw.get("groups") is not None):
            return [raw]
    return []


_group_names_cache: Optional[Dict[str, str]] = None


def _groups_from_payload(raw: Any) -> List[Any]:
    if isinstance(raw, list):
        return raw
    if isinstance(raw, dict):
        for key in ("elements", "content", "items", "groups"):
            value = raw.get(key)
            if isinstance(value, list):
                return value
        if raw.get("id") and (raw.get("name") or raw.get("label")):
            return [raw]
    return []


def group_names_by_id() -> Dict[str, str]:
    """Nombres oficiales MoreApp (API v2 GET customers/{id}/groups)."""
    global _group_names_cache
    if _group_names_cache is not None:
        return _group_names_cache
    _group_names_cache = {}
    if _setting_str("MOREAPP_API_KEY") in ("", "test-key"):
        return _group_names_cache
    try:
        raw = _request_json(
            "GET",
            f"customers/{get_customer_id()}/groups",
            base_url=_v2_base_url(),
        )
        for item in _groups_from_payload(raw):
            if not isinstance(item, dict):
                continue
            group_id = str(item.get("id") or item.get("groupId") or "").strip()
            name = str(item.get("name") or item.get("label") or "").strip()
            if group_id and name and name != group_id:
                _group_names_cache[group_id] = name
    except (MoreAppApiConfigError, MoreAppApiError):
        return _group_names_cache
    return _group_names_cache


def list_groups() -> Any:
    """Grupos desde usuarios; si la API de grupos responde, usa esos nombres."""
    official = group_names_by_id()
    found: Dict[str, Dict[str, str]] = {}
    for item in _users_from_payload(list_users()):
        if not isinstance(item, dict):
            continue
        groups = item.get("groups")
        if not isinstance(groups, list):
            continue
        for group in groups:
            if isinstance(group, dict):
                group_id = str(group.get("id") or group.get("groupId") or "").strip()
                name = str(group.get("name") or group.get("label") or group_id)
            else:
                group_id = str(group or "").strip()
                name = group_id
            if official.get(group_id):
                name = official[group_id]
            if group_id and group_id not in found:
                found[group_id] = {"id": group_id, "name": name}
    return list(found.values())


def create_task(form_id: str, payload: Dict[str, Any]) -> Any:
    return _request_json(
        "POST",
        f"customers/{get_customer_id()}/{form_id}/tasks",
        payload=payload,
    )


def list_form_tasks(form_id: str, *, page: int = 0) -> Any:
    return _request_json(
        "POST",
        f"customers/{get_customer_id()}/{form_id}/tasks/filter/{int(page or 0)}",
        payload={"pageSize": 20},
    )


def get_user(user_id: str) -> Any:
    return _request_json("GET", f"customers/{get_customer_id()}/users/{user_id}")


def list_exportable_fields(form_id: str) -> Any:
    return _request_json(
        "GET",
        f"customers/{get_customer_id()}/forms/{form_id}/submissions/export/fields",
    )


def test_connection() -> Dict[str, Any]:
    forms = list_forms(page=0)
    if isinstance(forms, list):
        total = len(forms)
    elif isinstance(forms, dict) and isinstance(forms.get("elements"), list):
        total = len(forms["elements"])
    else:
        total = 0
    return {
        "ok": True,
        "base_url": _build_base_url(),
        "customer_id": _setting_str("MOREAPP_CUSTOMER_ID"),
        "forms_detected_in_first_call": total,
    }


_SAFE_ID = re.compile(r"^[A-Za-z0-9._-]{1,80}$")


def assert_safe_id(value: str, nombre: str = "id") -> str:
    """Identificador que se puede mandar en una ruta de MoreApp."""
    raw = (value or "").strip()
    if not _SAFE_ID.match(raw):
        raise MoreAppApiConfigError("%s inválido." % nombre)
    return raw


def json_ok(data, *, modulo: str, operacion: str) -> JsonResponse:
    """Respuesta JSON de los endpoints internos de la API."""
    customer_id = ""
    try:
        customer_id = get_customer_id()
    except Exception:
        customer_id = ""
    return JsonResponse(
        {
            "success": True,
            "module": modulo,
            "operation": operacion,
            "customerId": customer_id,
            "data": data,
        },
        status=200,
    )


def json_error(exc: Exception, *, modulo: str, operacion: str) -> JsonResponse:
    status = 500
    if isinstance(exc, MoreAppApiConfigError):
        status = 400
    elif isinstance(exc, MoreAppApiError):
        status = 502
    return JsonResponse(
        {
            "success": False,
            "module": modulo,
            "operation": operacion,
            "error": str(exc),
        },
        status=status,
    )
