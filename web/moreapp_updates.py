# coding: utf-8
"""Polling incremental MoreApp: solo MySQL, sin disparar sync.

Usado por Validación / dashboard / badges para refrescar la UI en segundo plano.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone as dt_timezone
from typing import Any, Dict, Optional

from django.db.models import Count, Q
from django.utils import timezone
from django.utils.dateparse import parse_datetime


ESTADOS_ABIERTOS = ('PENDIENTE', 'CON_ADVERTENCIA')
LIMITE_DEFAULT = 40


def parse_since(raw: Any) -> Optional[timezone.datetime]:
    """Acepta ISO-8601 o epoch (s / ms)."""
    if raw in (None, ''):
        return None
    texto = str(raw).strip()
    if not texto:
        return None
    if texto.isdigit() or (texto.replace('.', '', 1).isdigit() and texto.count('.') <= 1):
        try:
            stamp = float(texto)
        except (TypeError, ValueError):
            return None
        if stamp > 10_000_000_000:
            stamp = stamp / 1000.0
        try:
            dt = datetime.fromtimestamp(stamp, tz=dt_timezone.utc)
        except (OSError, OverflowError, ValueError):
            return None
        return timezone.localtime(dt)
    dt = parse_datetime(texto)
    if dt is None:
        return None
    if timezone.is_naive(dt):
        dt = timezone.make_aware(dt, timezone.get_current_timezone())
    return dt


def _parse_after_id(raw: Any) -> int:
    try:
        return max(0, int(raw or 0))
    except (TypeError, ValueError):
        return 0


def _serializar_fila(reg) -> Dict[str, Any]:
    from web.validacion_informes import fecha_envio_moreapp
    from integraciones.reader import cliente_visible_desde_informe
    from web.informe_revision import texto_para_lista

    datos = reg.datos_procesados if isinstance(reg.datos_procesados, dict) else {}
    envio = fecha_envio_moreapp(reg)
    codigo, nombre = cliente_visible_desde_informe(reg)
    cliente = nombre or codigo
    tecnico = str(datos.get('tecnico_responsable') or '')
    if not tecnico:
        info = (reg.datos_recibidos or {}).get('info') if isinstance(reg.datos_recibidos, dict) else {}
        if isinstance(info, dict):
            tecnico = str(info.get('userName') or info.get('email') or '')
    labels = dict(getattr(reg, 'ESTADO_REVISION_CHOICES', ()) or ())
    estado = reg.estado_revision or 'PENDIENTE'
    return {
        'id': reg.pk,
        'formulario': reg.nombre_formulario or 'Informe',
        'correlativo': reg.numero_correlativo,
        'cliente': cliente,
        'cliente_codigo': codigo,
        'tecnico': tecnico or '—',
        'estado_revision': estado,
        'estado_revision_label': labels.get(estado) or estado,
        'fecha_envio': envio.isoformat() if envio else '',
        'fecha_envio_texto': (
            timezone.localtime(envio).strftime('%d/%m/%Y %H:%M') if envio else ''
        ),
        'fecha_recepcion': (
            reg.fecha_recepcion.isoformat() if reg.fecha_recepcion else ''
        ),
        'alerta_preview': texto_para_lista(reg),
        'detalle_url': '/reportes/moreapp/%s/' % reg.pk,
    }


def _ultimo_registro_rapido() -> Optional[Dict[str, Any]]:
    """Último envío MoreApp sin tocar filesystem ni SyncControl."""
    from ordenes_trabajo.models import IntegracionMoreApp
    from web.validacion_informes import fecha_envio_moreapp

    candidatos = list(
        IntegracionMoreApp.objects.filter(eliminado=False)
        .order_by('-fecha_recepcion')
        .only(
            'id',
            'fecha_recepcion',
            'nombre_formulario',
            'numero_correlativo',
            'datos_recibidos',
        )[:50]
    )
    reg = None
    envio = None
    for cand in candidatos:
        cand_envio = fecha_envio_moreapp(cand)
        if cand_envio is None:
            if reg is None:
                reg = cand
            continue
        if envio is None or cand_envio > envio:
            reg = cand
            envio = cand_envio
    if reg is None:
        return None
    llegada = reg.fecha_recepcion
    envio_local = timezone.localtime(envio) if envio is not None else None
    llegada_local = timezone.localtime(llegada) if llegada is not None else None
    return {
        'id': reg.pk,
        'fecha': llegada.isoformat() if llegada else '',
        'fecha_texto': llegada_local.strftime('%d/%m/%Y %H:%M') if llegada_local else '',
        'fecha_envio': envio.isoformat() if envio is not None else '',
        'fecha_envio_texto': (
            envio_local.strftime('%d/%m/%Y %H:%M') if envio_local else ''
        ),
        'formulario': reg.nombre_formulario or '',
        'correlativo': reg.numero_correlativo,
    }


def _ids_historicos_en_cache() -> list:
    """Abiertos que llegaron ya antiguos. Se recalcula solo cuando cambia la cola."""
    from django.core.cache import cache
    from django.db.models import Max
    from ordenes_trabajo.models import IntegracionMoreApp
    from web.validacion_informes import ids_historicos_tardios

    abiertos = IntegracionMoreApp.objects.filter(
        eliminado=False, estado_revision__in=ESTADOS_ABIERTOS,
    )
    marca = abiertos.aggregate(total=Count('id'), ultimo=Max('id'), llegada=Max('fecha_recepcion'))
    llegada = int(marca['llegada'].timestamp()) if marca['llegada'] else 0
    clave = 'moreapp_historicos:%s:%s:%s' % (marca['total'], marca['ultimo'] or 0, llegada)
    ids = cache.get(clave)
    if ids is None:
        ids = ids_historicos_tardios(abiertos)
        cache.set(clave, ids, 600)
    return ids


def _contadores_livianos(usuario) -> Dict[str, int]:
    from ordenes_trabajo.models import IntegracionMoreApp
    from web.validacion_asignacion import filtrar_informes_por_validacion

    umbral_7d = timezone.now() - timedelta(days=7)
    qs = IntegracionMoreApp.objects.filter(
        eliminado=False,
        estado_revision__in=ESTADOS_ABIERTOS,
    )
    qs = filtrar_informes_por_validacion(qs, usuario)
    # Igual que al cargar la página: los históricos van en su propia cola.
    historicos = _ids_historicos_en_cache()
    if historicos:
        qs = qs.exclude(pk__in=historicos)
    agg = qs.aggregate(
        PENDIENTE=Count('id', filter=Q(estado_revision='PENDIENTE')),
        CON_ADVERTENCIA=Count('id', filter=Q(estado_revision='CON_ADVERTENCIA')),
        envejecidos=Count(
            'id',
            filter=Q(fecha_recepcion__lt=umbral_7d),
        ),
        llegaron_hoy=Count(
            'id',
            filter=Q(fecha_recepcion__gte=timezone.now() - timedelta(hours=24)),
        ),
    )
    pendientes = int(agg.get('PENDIENTE') or 0)
    advertencias = int(agg.get('CON_ADVERTENCIA') or 0)
    return {
        'PENDIENTE': pendientes,
        'CON_ADVERTENCIA': advertencias,
        'por_validar': pendientes + advertencias,
        'envejecidos': int(agg.get('envejecidos') or 0),
        'llegaron_hoy': int(agg.get('llegaron_hoy') or 0),
    }


def snapshot_cambios(
    usuario,
    *,
    since_raw: Any = None,
    after_id_raw: Any = None,
    limit: int = LIMITE_DEFAULT,
) -> Dict[str, Any]:
    """Cambios desde ``since`` / ``after_id`` + contadores livianos."""
    from ordenes_trabajo.models import IntegracionMoreApp
    from web.validacion_asignacion import filtrar_informes_por_validacion

    ahora = timezone.now()
    since = parse_since(since_raw) or (ahora - timedelta(seconds=30))
    after_id = _parse_after_id(after_id_raw)
    tope = max(1, min(int(limit or LIMITE_DEFAULT), 80))

    base = IntegracionMoreApp.objects.filter(eliminado=False)
    base = filtrar_informes_por_validacion(base, usuario)

    nuevos_filtros = Q(fecha_recepcion__gt=since)
    if after_id > 0:
        # Cursor secundario: no reenviar ids ya vistos en la misma ventana.
        nuevos_filtros &= Q(pk__gt=after_id)
    nuevos_regs = list(
        base.filter(estado_revision__in=ESTADOS_ABIERTOS)
        .filter(nuevos_filtros)
        .order_by('-fecha_recepcion', '-id')
        .only(
            'id',
            'nombre_formulario',
            'numero_correlativo',
            'estado_revision',
            'descripcion_alerta',
            'fecha_recepcion',
            'datos_recibidos',
            'datos_procesados',
        )[:tope]
    )
    ids_nuevos = {r.pk for r in nuevos_regs}
    cambios_regs = [
        r
        for r in base.filter(
            Q(fecha_revision__gt=since) | Q(fecha_procesamiento__gt=since)
        )
        .order_by('-fecha_revision', '-id')
        .only(
            'id',
            'nombre_formulario',
            'numero_correlativo',
            'estado_revision',
            'descripcion_alerta',
            'fecha_recepcion',
            'fecha_revision',
            'datos_recibidos',
            'datos_procesados',
        )[:tope]
        if r.pk not in ids_nuevos
    ]

    tareas = {'tareas_alertas': 0, 'tareas_abiertas': 0}
    try:
        from integraciones.models import MoreAppTareaEnviada
        from integraciones.moreapp_tareas_ciclo import conteos_alertas_tareas

        tareas.update(conteos_alertas_tareas(usuario))
        tareas['tareas_abiertas'] = MoreAppTareaEnviada.objects.exclude(
            estado=MoreAppTareaEnviada.ESTADO_COMPLETADA
        ).count()
    except Exception:
        pass

    return {
        'ok': True,
        'server_time': ahora.isoformat(),
        'since': since.isoformat(),
        'next_since': ahora.isoformat(),
        'after_id': after_id,
        'nuevos': [_serializar_fila(r) for r in nuevos_regs],
        'cambios': [_serializar_fila(r) for r in cambios_regs],
        'contadores': _contadores_livianos(usuario),
        'ultimo_registro': _ultimo_registro_rapido(),
        'tareas_alertas': int(tareas.get('tareas_alertas') or 0),
        'tareas_abiertas': int(tareas.get('tareas_abiertas') or 0),
    }
