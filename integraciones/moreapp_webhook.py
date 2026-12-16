# coding: utf-8
"""Auth y normalización del webhook oficial MoreApp (MoreApp-Signature)."""

from __future__ import annotations

import hashlib
import hmac
import logging
import time
from typing import Any, Dict, Optional, Tuple

from django.conf import settings

logger = logging.getLogger(__name__)

_CAMPOS_SUBMISSION = frozenset({"id", "info", "meta", "data"})
_TOLERANCIA_FIRMA_SEG = 300  # 5 minutos


def _secreto_webhook() -> str:
    return str(getattr(settings, "MOREAPP_WEBHOOK_SECRET", "") or "").strip()


def _parse_moreapp_signature(header: str) -> Tuple[str, str]:
    """Devuelve (timestamp, v1) desde 't=..., v1=...'."""
    ts = ""
    v1 = ""
    for parte in (header or "").split(","):
        parte = parte.strip()
        if "=" not in parte:
            continue
        clave, valor = parte.split("=", 1)
        clave = clave.strip().lower()
        valor = valor.strip()
        if clave == "t":
            ts = valor
        elif clave == "v1":
            v1 = valor
    return ts, v1


def verificar_firma_moreapp(raw_body: bytes, signature_header: str, secret: str) -> bool:
    """Valida MoreApp-Signature según docs: HMAC-SHA256 de '{t}.{body}'."""
    if not secret or not signature_header or raw_body is None:
        return False
    ts, v1 = _parse_moreapp_signature(signature_header)
    if not ts or not v1:
        return False
    try:
        emitido = int(ts)
    except (TypeError, ValueError):
        return False
    if abs(int(time.time()) - emitido) > _TOLERANCIA_FIRMA_SEG:
        return False
    try:
        cuerpo = raw_body.decode("utf-8")
    except UnicodeDecodeError:
        return False
    esperado = hmac.new(
        secret.encode("utf-8"),
        f"{ts}.{cuerpo}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(esperado, v1)


def evaluar_autorizacion_webhook(request) -> Tuple[bool, int, str]:
    """Evalúa auth del webhook.

    Returns:
        (ok, http_status, mensaje). Si falla: 403 sin config, 401 credenciales inválidas.
    """
    secret = _secreto_webhook()
    if not secret:
        logger.error("MOREAPP_WEBHOOK_SECRET no configurado; webhook rechazado")
        return False, 403, "Webhook no configurado"

    sig = (
        request.headers.get("MoreApp-Signature")
        or request.META.get("HTTP_MOREAPP_SIGNATURE")
        or ""
    ).strip()
    if sig and verificar_firma_moreapp(request.body or b"", sig, secret):
        return True, 200, ""

    provided = (request.headers.get("X-MoreApp-Secret", "") or "").strip()
    auth_header = (request.headers.get("Authorization", "") or "").strip()
    if not provided and auth_header.lower().startswith("bearer "):
        provided = auth_header[7:].strip()
    if provided and hmac.compare_digest(provided, secret):
        return True, 200, ""
    return False, 401, "Webhook no autorizado"


def autorizar_webhook_moreapp(request) -> bool:
    """Acepta firma oficial MoreApp-Signature o el secreto legacy (header/Bearer)."""
    ok, _status, _msg = evaluar_autorizacion_webhook(request)
    return ok


def es_payload_submission(data: Any) -> bool:
    return isinstance(data, dict) and _CAMPOS_SUBMISSION.issubset(set(data.keys()))


def _id_submission(data: Dict[str, Any]) -> str:
    for clave in (
        "id",
        "registrationId",
        "submissionId",
        "submission_id",
        "_id",
    ):
        valor = str(data.get(clave) or "").strip()
        if valor:
            return valor
    info = data.get("info") if isinstance(data.get("info"), dict) else {}
    for clave in ("id", "submissionId"):
        valor = str(info.get(clave) or "").strip()
        if valor:
            return valor
    return ""


def extraer_submission_del_evento(data: Any) -> Optional[Dict[str, Any]]:
    """Saca el registration completo del envelope del webhook, si viene."""
    if not isinstance(data, dict):
        return None
    if es_payload_submission(data):
        return data
    for clave in ("data", "submission", "payload", "element", "registration"):
        inner = data.get(clave)
        if es_payload_submission(inner):
            return inner
        if isinstance(inner, dict):
            nested = inner.get("submission") or inner.get("data")
            if es_payload_submission(nested):
                return nested
    return None


def resolver_payload_submission(data: Any) -> Tuple[Optional[Dict[str, Any]], str]:
    """
    Devuelve (payload_completo, motivo).

    Si el evento solo trae el id, pide el submission a la API REST.
    """
    if not isinstance(data, dict):
        return None, "Payload no es un objeto JSON"

    submission = extraer_submission_del_evento(data)
    if submission:
        return submission, "ok"

    evento = str(data.get("type") or data.get("event") or "").strip()
    if evento and not evento.startswith("submission."):
        return None, f"Evento ignorado: {evento}"

    sid = _id_submission(data)
    if not sid:
        return None, "Sin id de submission en el webhook"

    if not bool(getattr(settings, "MOREAPP_API_ENABLED", False)):
        return None, "Webhook sin payload completo y MOREAPP_API_ENABLED=false"

    try:
        from integraciones.moreapp_api import MoreAppApiConfigError, MoreAppApiError, get_submission
        from integraciones.moreapp_api_ingest import asegurar_payload_api

        raw = get_submission(sid)
        if not isinstance(raw, dict):
            return None, f"API no devolvió submission {sid}"
        payload = asegurar_payload_api(raw)
        if not es_payload_submission(payload):
            return None, f"Submission {sid} incompleta desde API"
        return payload, "ok_api"
    except (MoreAppApiConfigError, MoreAppApiError) as exc:
        logger.warning("Webhook MoreApp: no se pudo obtener submission %s (%s)", sid, exc)
        return None, f"Error API al obtener submission: {exc}"
    except Exception as exc:
        logger.exception("Webhook MoreApp: fallo inesperado al obtener %s", sid)
        return None, f"Error al obtener submission: {exc}"
