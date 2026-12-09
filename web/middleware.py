import time

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import logout
from django.http import JsonResponse
from django.shortcuts import redirect


class AbsoluteSessionTimeoutMiddleware:
    """Cierra sesion al cumplir tiempo maximo absoluto desde login."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.user.is_authenticated:
            ttl = int(getattr(settings, 'ABSOLUTE_SESSION_TIMEOUT_SECONDS', 28800))
            now_ts = int(time.time())
            login_ts = request.session.get('auth_login_ts')

            if not login_ts:
                # Sesiones antiguas sin marca quedan acotadas desde este acceso.
                request.session['auth_login_ts'] = now_ts
            else:
                try:
                    elapsed = now_ts - int(login_ts)
                except (TypeError, ValueError):
                    elapsed = ttl + 1

                if elapsed >= ttl:
                    logout(request)
                    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                        return JsonResponse(
                            {
                                'success': False,
                                'message': 'Tu sesión expiró por seguridad (8 horas). Inicia sesión nuevamente.',
                            },
                            status=401,
                        )
                    messages.warning(request, 'Tu sesión expiró por seguridad (8 horas). Inicia sesión nuevamente.')
                    return redirect('login')

        return self.get_response(request)


class AreaPorRolMiddleware:
    """Roles de un área (Prevención) solo entran a su área, aunque una vista pida solo sesión iniciada."""

    AREAS = {'PREVENCIONISTA': 'prevencion'}
    COMUNES = {'home', 'login', 'logout', 'dashboard', 'profile', 'update_profile', 'soporte_ticket_rapido'}

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        user = getattr(request, 'user', None)
        if user is None or not user.is_authenticated:
            return None
        area = self.AREAS.get(getattr(user, 'rol', ''))
        if not area:
            return None
        match = request.resolver_match
        if match is None or match.app_name == area or match.url_name in self.COMUNES:
            return None
        if request.path.startswith('/' + (settings.STATIC_URL or 'static/').lstrip('/')):
            return None
        aviso = 'Tu rol solo tiene acceso al área de Prevención'
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
            return JsonResponse({'success': False, 'message': aviso}, status=403)
        messages.error(request, aviso)
        return redirect('prevencion:panel')
