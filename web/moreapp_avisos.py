"""
Avisos operativos MoreApp para ADMIN / ADMINISTRATIVO.

Cuenta pendientes/advertencias y detecta informes nuevos desde la última
revisión del usuario (session), para mostrar banner y badge en el menú.
"""
from __future__ import annotations

from datetime import timedelta
from typing import Any, Dict, Optional

from django.utils import timezone
from django.utils.dateparse import parse_datetime

from web.perf_cache import TTL_CORTO, cache_get_or_set

SESSION_KEY_VISTO = 'moreapp_aviso_visto_ts'
ROLES_AVISO = ('ADMIN', 'ADMINISTRATIVO')
ESTADOS_POR_REVISAR = ('PENDIENTE', 'CON_ADVERTENCIA')


def _qs_por_revisar():
    from ordenes_trabajo.models import IntegracionMoreApp

    return IntegracionMoreApp.objects.filter(
        eliminado=False,
        estado_revision__in=ESTADOS_POR_REVISAR,
    )


def invalidar_caches_aviso_moreapp() -> None:
    """Invalida contadores cacheados del banner/badge/dashboard MoreApp."""
    from web.perf_cache import cache_invalidate

    claves = [
        'moreapp:aviso_conteos',
        'moreapp:list_kpis',
        'moreapp:adv_breakdown',
        'moreapp:tareas_kpis',
    ]
    try:
        from django.contrib.auth import get_user_model

        Usuario = get_user_model()
        for pk in Usuario.objects.filter(rol__in=ROLES_AVISO).values_list('pk', flat=True):
            claves.append('moreapp:aviso_conteos:%s' % pk)
    except Exception:
        pass
    cache_invalidate(*claves)


def marcar_aviso_moreapp_visto(request) -> None:
    """Marca el momento en que el usuario revisó la cola MoreApp."""
    if not getattr(request, 'user', None) or not request.user.is_authenticated:
        return
    if getattr(request.user, 'rol', None) not in ROLES_AVISO:
        return
    session = getattr(request, 'session', None)
    if session is None:
        return
    session[SESSION_KEY_VISTO] = timezone.now().isoformat()
    session.modified = True


def _timestamp_visto(request) -> Optional[timezone.datetime]:
    session = getattr(request, 'session', None)
    if session is None:
        return None
    raw = session.get(SESSION_KEY_VISTO)
    if not raw:
        return None
    dt = parse_datetime(str(raw))
    if dt is None:
        return None
    if timezone.is_naive(dt):
        dt = timezone.make_aware(dt, timezone.get_current_timezone())
    return dt


def reclasificar_informes_si_corresponde() -> int:
    """Reubica informes viejos con alerta, como máximo una vez por minuto.

    Devuelve cuántos cambió en esta pasada. Si ya corrió hace poco, devuelve 0
    sin volver a escribir.
    """
    from django.core.cache import cache
    from integraciones.reader import reclasificar_pendientes_con_alerta
    from web.perf_cache import _en_tests

    if not _en_tests() and cache.get('moreapp:reclasificar_hecho'):
        return 0
    actualizados = int(reclasificar_pendientes_con_alerta())
    if not _en_tests():
        cache.set('moreapp:reclasificar_hecho', 1, TTL_CORTO)
    return actualizados


def _conteos_globales_aviso(usuario=None) -> Dict[str, int]:
    """COUNTs de la cola; cacheados para no pegarle a la DB en cada request."""

    def _calc(usuario_calc=None):
        reclasificados = reclasificar_informes_si_corresponde()
        if reclasificados:
            from web.perf_cache import cache_invalidate
            cache_invalidate('moreapp:list_kpis', 'moreapp:adv_breakdown', 'moreapp:tareas_kpis')
        from web.validacion_informes import resumen_cola_operativa

        qs = _qs_por_revisar()
        if usuario_calc is not None:
            from web.validacion_asignacion import filtrar_informes_por_validacion

            qs = filtrar_informes_por_validacion(qs, usuario_calc)
        resumen = resumen_cola_operativa(qs)
        pendientes = int(resumen.get('PENDIENTE') or 0)
        advertencias = int(resumen.get('CON_ADVERTENCIA') or 0)
        return {
            'pendientes': pendientes,
            'advertencias': advertencias,
            'por_revisar': pendientes + advertencias,
            'llegaron_hoy': int(resumen.get('llegaron_hoy') or 0),
            'historicos_ids': list(resumen.get('historicos_ids') or []),
        }

    if usuario is not None:
        from web.validacion_asignacion import configuracion_validacion_activa

        if configuracion_validacion_activa():
            return cache_get_or_set(
                'moreapp:aviso_conteos:%s' % usuario.pk,
                lambda: _calc(usuario),
                TTL_CORTO,
            )
    return cache_get_or_set('moreapp:aviso_conteos', _calc, TTL_CORTO)


def construir_aviso_moreapp(request) -> Dict[str, Any]:
    """
    Construye el dict de aviso para templates.

    Campos:
      activo, pendientes, advertencias, por_revisar, nuevos,
      llegaron_hoy, recientes (lista corta)
    """
    vacio = {
        'activo': False,
        'pendientes': 0,
        'advertencias': 0,
        'por_revisar': 0,
        'nuevos': 0,
        'llegaron_hoy': 0,
        'recientes': [],
        'tareas_alertas': 0,
        'tareas_creacion': 0,
        'tareas_completado': 0,
        'tareas_abiertas': 0,
    }

    user = getattr(request, 'user', None)
    if not user or not user.is_authenticated:
        return vacio

    try:
        from integraciones.models import MoreAppTareaEnviada
        from integraciones.moreapp_tareas_ciclo import conteos_alertas_tareas

        vacio.update(conteos_alertas_tareas(user))
        vacio['tareas_abiertas'] = MoreAppTareaEnviada.objects.exclude(
            estado=MoreAppTareaEnviada.ESTADO_COMPLETADA
        ).count()
    except Exception:
        pass

    if getattr(user, 'rol', None) not in ROLES_AVISO:
        vacio['activo'] = bool(vacio.get('tareas_alertas'))
        return vacio

    try:
        conteos = _conteos_globales_aviso(user)
    except Exception:
        return vacio

    por_revisar = int(conteos.get('por_revisar') or 0)
    llegaron_hoy = int(conteos.get('llegaron_hoy') or 0)

    visto = _timestamp_visto(request)
    qs = _qs_por_revisar()
    from web.validacion_asignacion import filtrar_informes_por_validacion

    qs = filtrar_informes_por_validacion(qs, user)
    historicos_ids = list(conteos.get('historicos_ids') or [])
    if historicos_ids:
        qs = qs.exclude(pk__in=historicos_ids)
    if visto:
        nuevos = qs.filter(fecha_recepcion__gt=visto).count()
    else:
        nuevos = llegaron_hoy

    # Solo traer recientes si hay cola (evita query extra en sesión limpia)
    recientes = []
    if por_revisar > 0:
        from ordenes_trabajo.models import IntegracionMoreApp
        from web.services.audit_labels import label_valor

        revision_labels = dict(IntegracionMoreApp.ESTADO_REVISION_CHOICES)
        for item in qs.only(
            'id', 'numero_correlativo', 'nombre_formulario', 'estado_revision',
            'fecha_recepcion', 'orden_id',
        ).order_by('-fecha_recepcion')[:5]:
            codigo_rev = item.estado_revision or ''
            recientes.append({
                'id': item.id,
                'numero_correlativo': item.numero_correlativo,
                'nombre_formulario': item.nombre_formulario or '',
                'estado_revision': codigo_rev,
                'estado_revision_label': revision_labels.get(codigo_rev) or label_valor(codigo_rev),
                'fecha_recepcion': item.fecha_recepcion.isoformat() if item.fecha_recepcion else '',
                'orden_id': item.orden_id,
            })

    return {
        'activo': por_revisar > 0 or int(vacio.get('tareas_alertas') or 0) > 0,
        'pendientes': int(conteos.get('pendientes') or 0),
        'advertencias': int(conteos.get('advertencias') or 0),
        'por_revisar': por_revisar,
        'nuevos': nuevos,
        'llegaron_hoy': llegaron_hoy,
        'recientes': recientes,
        'tareas_alertas': int(vacio.get('tareas_alertas') or 0),
        'tareas_creacion': int(vacio.get('tareas_creacion') or 0),
        'tareas_completado': int(vacio.get('tareas_completado') or 0),
        'tareas_abiertas': int(vacio.get('tareas_abiertas') or 0),
    }
