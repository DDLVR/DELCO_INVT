# coding: utf-8
"""Autenticación de endpoints internos (X-Internal-Token)."""

from __future__ import annotations

import hmac
import logging
from functools import wraps
from typing import Callable

from django.conf import settings
from django.http import JsonResponse

logger = logging.getLogger(__name__)


def token_interno_configurado() -> str:
    return str(getattr(settings, 'INTERNAL_API_TOKEN', '') or '').strip()


def autorizar_token_interno(request) -> bool:
    """Valida header X-Internal-Token (también acepta Authorization: Bearer)."""
    esperado = token_interno_configurado()
    if not esperado:
        logger.error('INTERNAL_API_TOKEN no configurado; endpoint interno rechazado')
        return False

    provided = (
        request.headers.get('X-Internal-Token')
        or request.META.get('HTTP_X_INTERNAL_TOKEN')
        or ''
    ).strip()
    if not provided:
        auth = (request.headers.get('Authorization') or request.META.get('HTTP_AUTHORIZATION') or '').strip()
        if auth.lower().startswith('bearer '):
            provided = auth[7:].strip()

    if not provided:
        return False
    try:
        return hmac.compare_digest(provided, esperado)
    except (TypeError, ValueError):
        return False


def require_internal_token(view_func: Callable):
    """Decorator: exige X-Internal-Token; responde JSON 401/503."""

    @wraps(view_func)
    def _wrapped(request, *args, **kwargs):
        if not token_interno_configurado():
            return JsonResponse(
                {'success': False, 'error': 'INTERNAL_API_TOKEN no configurado'},
                status=503,
            )
        if not autorizar_token_interno(request):
            return JsonResponse(
                {'success': False, 'error': 'Token interno inválido'},
                status=401,
            )
        return view_func(request, *args, **kwargs)

    return _wrapped
