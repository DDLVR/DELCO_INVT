"""Dashboard KPI helpers for PDF points 7 and 13 — alarmas para analistas."""

from __future__ import annotations

from typing import Any, Dict, List

from django.db.models import Count, Q
from django.urls import reverse

from clientes.models import Cliente


def _clientes_activos_qs():
    return Cliente.objects.filter(activo=True).exclude(numero_cliente__in=['', '0'])


def _ids_clientes_ip_duplicada():
    ips_duplicadas = (
        _clientes_activos_qs()
        .exclude(Q(ip__isnull=True) | Q(ip=''))
        .values('ip')
        .annotate(total=Count('id'))
        .filter(total__gt=1)
        .values_list('ip', flat=True)
    )
    return list(
        _clientes_activos_qs().filter(ip__in=list(ips_duplicadas)).values_list('id', flat=True)
    )


def _ids_clientes_medidor_duplicado():
    series_duplicadas = (
        _clientes_activos_qs()
        .exclude(Q(meter_serial_n_1__isnull=True) | Q(meter_serial_n_1=''))
        .values('meter_serial_n_1')
        .annotate(total=Count('id'))
        .filter(total__gt=1)
        .values_list('meter_serial_n_1', flat=True)
    )
    return list(
        _clientes_activos_qs()
        .filter(meter_serial_n_1__in=list(series_duplicadas))
        .values_list('id', flat=True)
    )


def _ids_clientes_posibles_duplicados():
    """Más de 2 visitas OT en 6 meses → posibles duplicados."""
    try:
        from ordenes_trabajo.models import OrdenTrabajo
        from ordenes_trabajo.services import six_month_window_start
    except Exception:
        return []

    conteo = {}
    for cliente_id, visitas in (
        OrdenTrabajo.objects.filter(
            eliminado=False,
            fecha_creacion__date__gte=six_month_window_start(),
        )
        .exclude(estado='CANCELADA')
        .exclude(cliente_id__isnull=True)
        .values('cliente_id')
        .annotate(visitas=Count('id'))
        .values_list('cliente_id', 'visitas')
    ):
        if cliente_id:
            conteo[cliente_id] = conteo.get(cliente_id, 0) + int(visitas or 0)

    try:
        from ordenes_trabajo.models import IntegracionMoreApp

        por_codigo = {}
        for datos in (
            IntegracionMoreApp.objects.filter(
                eliminado=False,
                fecha_recepcion__date__gte=six_month_window_start(),
            )
            .exclude(estado_sincronizacion__in=('ERROR_JSON', 'ERROR_LECTURA', 'ERROR'))
            .values_list('datos_procesados', flat=True)
        ):
            if not isinstance(datos, dict):
                continue
            codigo = str(datos.get('cliente_codigo') or '').strip()
            if codigo:
                por_codigo[codigo] = por_codigo.get(codigo, 0) + 1
        if por_codigo:
            from clientes.models import Cliente

            for cliente_id, numero in Cliente.objects.filter(
                activo=True,
                numero_cliente__in=list(por_codigo.keys()),
            ).values_list('id', 'numero_cliente'):
                conteo[cliente_id] = conteo.get(cliente_id, 0) + por_codigo.get(numero, 0)
    except Exception:
        pass

    return [cliente_id for cliente_id, visitas in conteo.items() if visitas > 2]


def _ids_clientes_ejecutado_no_actualizado():
    try:
        from ordenes_trabajo.models import OrdenTrabajo, IntegracionMoreApp
    except Exception:
        return list(
            _clientes_activos_qs()
            .filter(Q(estado_stb='PENDIENTE') | Q(estado_sci4='PENDIENTE'))
            .values_list('id', flat=True)
        )

    estados_ejecutados = {
        'REALIZADA',
        'VALIDADA',
        'FINALIZADA',
        'REALIZADA_PENDIENTE_COMPROBACION',
    }
    ids_ot = set(
        OrdenTrabajo.objects.filter(eliminado=False, estado__in=estados_ejecutados)
        .exclude(cliente_id__isnull=True)
        .values_list('cliente_id', flat=True)
    )
    codigos_moreapp = set()
    for reg in (
        IntegracionMoreApp.objects.filter(eliminado=False)
        .exclude(estado_sincronizacion__in=('ERROR_JSON', 'ERROR_LECTURA', 'ERROR'))
        .only('datos_procesados')
        .iterator(chunk_size=500)
    ):
        datos = reg.datos_procesados if isinstance(reg.datos_procesados, dict) else {}
        estado = str(datos.get('estado') or '').casefold()
        if 'ejecut' not in estado and estado not in {'ok', 'realizada', 'finalizada'}:
            continue
        codigo = str(datos.get('cliente_codigo') or '').strip()
        if codigo:
            codigos_moreapp.add(codigo)

    ids_moreapp = set(
        _clientes_activos_qs().filter(numero_cliente__in=list(codigos_moreapp)).values_list('id', flat=True)
    ) if codigos_moreapp else set()

    ids = ids_ot | ids_moreapp
    if not ids:
        return []
    return list(
        _clientes_activos_qs()
        .filter(id__in=ids)
        .filter(Q(estado_stb='PENDIENTE') | Q(estado_sci4='PENDIENTE'))
        .values_list('id', flat=True)
    )


ALARMAS_CLIENTES_LABELS = {
    'ip_duplicada': 'IP repetida',
    'medidor_duplicado': 'Medidor repetido',
    'posibles_duplicados': 'Posibles duplicados',
    'reincidentes': 'Más de dos visitas (6 meses)',
    'ejecutado_no_actualizado': 'Ejecutado, no actualizado en sistema',
    'pendiente_stb': 'Pendiente de actualización STB',
    'pendiente_sci4': 'Pendiente de actualización SCi4',
    'sin_comunicacion': 'Sin comunicación',
    'sin_medidor': 'Sin medidor',
    'sim_sin_datos': 'SIM sin datos',
    'modem_sin_respuesta': 'Módem sin respuesta',
    'medidor_terreno_distinto': 'Medidor terreno distinto al sistema',
    'disciplina_mercado': 'Derivación Disciplina de Mercado',
    'cerrado_reiterado': 'Cerrado / deshabitado / no permite',
}


def aplicar_filtro_alarma_clientes(qs, alarma: str):
    """Aplica filtro de alarma de analistas sobre un queryset de clientes."""
    key = (alarma or '').strip().lower()
    if not key:
        return qs
    if key == 'ip_duplicada':
        return qs.filter(id__in=_ids_clientes_ip_duplicada())
    if key == 'medidor_duplicado':
        return qs.filter(id__in=_ids_clientes_medidor_duplicado())
    if key in ('posibles_duplicados', 'reincidentes'):
        return qs.filter(id__in=_ids_clientes_posibles_duplicados())
    if key == 'ejecutado_no_actualizado':
        return qs.filter(id__in=_ids_clientes_ejecutado_no_actualizado())
    if key == 'pendiente_stb':
        return qs.filter(estado_stb='PENDIENTE')
    if key == 'pendiente_sci4':
        return qs.filter(estado_sci4='PENDIENTE')
    if key == 'sin_comunicacion':
        return qs.filter(estado_telemetria__in=('SIN_COMUNICACION', 'NO_COMUNICA'))
    if key == 'sin_medidor':
        return qs.filter(
            Q(estado_telemetria='SIN_MEDIDOR')
            | Q(meter_serial_n_1__isnull=True)
            | Q(meter_serial_n_1='')
        )
    if key == 'sim_sin_datos':
        return qs.filter(sim_estado='SIN_DATOS')
    if key == 'modem_sin_respuesta':
        return qs.filter(id__in=_ids_clientes_modem_sin_respuesta())
    if key == 'medidor_terreno_distinto':
        return qs.filter(id__in=_ids_clientes_medidor_terreno_distinto())
    if key == 'disciplina_mercado':
        return qs.filter(
            Q(derivado_disciplina_mercado=True)
            | Q(note__icontains='disciplina')
            | Q(trabajo__icontains='disciplina')
        )
    if key == 'cerrado_reiterado':
        q = Q(estado_restriccion__in=('CERRADO', 'DESHABITADO', 'NO_PERMITE'))
        for kw in ('cerrado', 'deshabitado', 'no permite', 'no permite acceso'):
            q |= Q(trabajo__icontains=kw) | Q(note__icontains=kw)
        return qs.filter(q)
    return qs


def _ids_clientes_modem_sin_respuesta():
    q = Q()
    for kw in (
        'módem sin respuesta',
        'modem sin respuesta',
        'módem no responde',
        'modem no responde',
        'modem sin resp',
    ):
        q |= Q(note__icontains=kw) | Q(trabajo__icontains=kw) | Q(modem__icontains=kw)
    q |= (
        Q(estado_telemetria__in=('SIN_COMUNICACION', 'NO_COMUNICA'))
        & ~Q(modem__isnull=True)
        & ~Q(modem='')
    )
    return list(_clientes_activos_qs().filter(q).values_list('id', flat=True))


def _ids_clientes_medidor_terreno_distinto():
    try:
        from ordenes_trabajo.models import IntegracionMoreApp, OrdenTrabajo
    except Exception:
        return []

    qs = IntegracionMoreApp.objects.filter(
        eliminado=False,
        estado_revision__in=('PENDIENTE', 'CON_ADVERTENCIA'),
    ).filter(
        Q(descripcion_alerta__icontains='distinto')
        | Q(descripcion_alerta__icontains='terreno distinto')
    )

    codigos = set()
    orden_ids = set()
    for reg in qs.only('datos_procesados', 'orden_id', 'descripcion_alerta').iterator(chunk_size=300):
        desc = str(reg.descripcion_alerta or '').lower()
        datos = reg.datos_procesados if isinstance(reg.datos_procesados, dict) else {}
        pendientes = []
        resultado = datos.get('resultado_operativo') if isinstance(datos, dict) else {}
        if isinstance(resultado, dict):
            pendientes = resultado.get('pendientes_revision') or []
        texto_pend = ' '.join(
            str(p.get('motivo', '') if isinstance(p, dict) else p) for p in pendientes
        ).lower()
        if 'distinto' not in desc and 'distinto' not in texto_pend:
            continue
        codigo = str(datos.get('cliente_codigo') or '').strip()
        if codigo:
            codigos.add(codigo)
        if getattr(reg, 'orden_id', None):
            orden_ids.add(reg.orden_id)

    ids = set()
    if codigos:
        ids.update(
            _clientes_activos_qs().filter(numero_cliente__in=list(codigos)).values_list('id', flat=True)
        )
    if orden_ids:
        ids.update(
            OrdenTrabajo.objects.filter(id__in=orden_ids)
            .exclude(cliente_id__isnull=True)
            .values_list('cliente_id', flat=True)
        )
    return list(ids)


def count_clientes_con_ip_duplicada() -> int:
    """Count active clients sharing an IP with at least one other active client."""
    return len(_ids_clientes_ip_duplicada())


def count_clientes_con_medidor_duplicado() -> int:
    """Count active clients sharing a meter serial with at least one other active client."""
    return len(_ids_clientes_medidor_duplicado())


def count_clientes_sin_actualizacion_stb() -> int:
    return _clientes_activos_qs().filter(estado_stb='PENDIENTE').count()


def count_clientes_sin_actualizacion_sci4() -> int:
    return _clientes_activos_qs().filter(estado_sci4='PENDIENTE').count()


def count_clientes_ot_sin_responder() -> int:
    """Cantidad de OT abiertas / pendientes de respuesta."""
    try:
        from ordenes_trabajo.models import OrdenTrabajo
        from reportes.services import ESTADOS_PENDIENTES_OT
    except Exception:
        return 0

    return OrdenTrabajo.objects.filter(
        eliminado=False,
        estado__in=ESTADOS_PENDIENTES_OT,
    ).count()


def count_clientes_reincidentes() -> int:
    """Más de dos visitas (OT) en los últimos 6 meses (posibles duplicados)."""
    return len(_ids_clientes_posibles_duplicados())


def count_clientes_medidor_terreno_distinto() -> int:
    """
    Clientes distintos con informe MoreApp abierto donde el medidor de terreno
    no coincide con el del sistema.
    """
    try:
        from ordenes_trabajo.models import IntegracionMoreApp, OrdenTrabajo
    except Exception:
        return 0

    qs = IntegracionMoreApp.objects.filter(
        eliminado=False,
        estado_revision__in=('PENDIENTE', 'CON_ADVERTENCIA'),
    ).filter(
        Q(descripcion_alerta__icontains='distinto')
        | Q(descripcion_alerta__icontains='terreno distinto')
    )

    codigos = set()
    orden_ids = set()
    for reg in qs.only('datos_procesados', 'orden_id', 'descripcion_alerta').iterator(chunk_size=300):
        desc = str(reg.descripcion_alerta or '').lower()
        datos = reg.datos_procesados if isinstance(reg.datos_procesados, dict) else {}
        pendientes = []
        resultado = datos.get('resultado_operativo') if isinstance(datos, dict) else {}
        if isinstance(resultado, dict):
            pendientes = resultado.get('pendientes_revision') or []
        texto_pend = ' '.join(
            str(p.get('motivo', '') if isinstance(p, dict) else p) for p in pendientes
        ).lower()
        if 'distinto' not in desc and 'distinto' not in texto_pend:
            continue
        codigo = str(datos.get('cliente_codigo') or '').strip()
        if codigo:
            codigos.add(codigo)
        if getattr(reg, 'orden_id', None):
            orden_ids.add(reg.orden_id)

    ids = set()
    if codigos:
        ids.update(
            _clientes_activos_qs().filter(numero_cliente__in=list(codigos)).values_list('id', flat=True)
        )
    if orden_ids:
        ids.update(
            OrdenTrabajo.objects.filter(id__in=orden_ids)
            .exclude(cliente_id__isnull=True)
            .values_list('cliente_id', flat=True)
        )
    return len(ids)


def count_clientes_sin_comunicacion() -> int:
    return _clientes_activos_qs().filter(
        estado_telemetria__in=('SIN_COMUNICACION', 'NO_COMUNICA')
    ).count()


def count_clientes_sin_medidor() -> int:
    return _clientes_activos_qs().filter(
        Q(estado_telemetria='SIN_MEDIDOR')
        | Q(meter_serial_n_1__isnull=True)
        | Q(meter_serial_n_1='')
    ).count()


def count_clientes_sim_sin_datos() -> int:
    return _clientes_activos_qs().filter(sim_estado='SIN_DATOS').count()


def count_clientes_modem_sin_respuesta() -> int:
    q = Q()
    for kw in (
        'módem sin respuesta',
        'modem sin respuesta',
        'módem no responde',
        'modem no responde',
        'modem sin resp',
    ):
        q |= Q(note__icontains=kw) | Q(trabajo__icontains=kw) | Q(modem__icontains=kw)
    # Proxy: telemetría sin comunicación y con módem informado
    q |= (
        Q(estado_telemetria__in=('SIN_COMUNICACION', 'NO_COMUNICA'))
        & ~Q(modem__isnull=True)
        & ~Q(modem='')
    )
    return _clientes_activos_qs().filter(q).count()


def count_clientes_disciplina_mercado() -> int:
    return _clientes_activos_qs().filter(
        Q(derivado_disciplina_mercado=True)
        | Q(note__icontains='disciplina')
        | Q(trabajo__icontains='disciplina')
        | Q(note__icontains='disciplina de mercado')
    ).count()


def count_clientes_cerrado_reiterado() -> int:
    """Clientes con antecedentes de cerrado / no permite / deshabitado."""
    q = Q(
        estado_restriccion__in=('CERRADO', 'DESHABITADO', 'NO_PERMITE')
    )
    for kw in ('cerrado', 'deshabitado', 'no permite', 'no permite acceso'):
        q |= Q(trabajo__icontains=kw) | Q(note__icontains=kw)
    return _clientes_activos_qs().filter(q).count()


def count_clientes_ejecutado_no_actualizado() -> int:
    """
    Trabajo ejecutado en terreno (OT realizada/validada o MoreApp) pero STB/SCi4 pendiente.
    """
    return len(_ids_clientes_ejecutado_no_actualizado())


def _url_listado_clientes(alarma: str) -> str:
    try:
        return f"{reverse('clientes_list')}?alarma={alarma}"
    except Exception:
        return '/clientes/'


def _url_listado_ordenes(alarma: str) -> str:
    try:
        return f"{reverse('ordenes_list')}?alarma={alarma}"
    except Exception:
        return '/ordenes/'


def build_panel_alarmas_analistas() -> List[Dict[str, Any]]:
    """
    Panel de alarmas para analistas (PDF §7).
    Cada ítem lleva al listado filtrado (no a descarga Excel).
    """
    from django.conf import settings

    items = [
        {
            'key': 'ip_duplicada',
            'label': 'IP repetida',
            'count': count_clientes_con_ip_duplicada(),
            'severity': 'danger',
            'url': _url_listado_clientes('ip_duplicada'),
        },
        {
            'key': 'medidor_duplicado',
            'label': 'Medidor repetido',
            'count': count_clientes_con_medidor_duplicado(),
            'severity': 'danger',
            'url': _url_listado_clientes('medidor_duplicado'),
        },
        {
            'key': 'pendiente_stb',
            'label': 'Pendiente STB',
            'count': count_clientes_sin_actualizacion_stb(),
            'severity': 'warning',
            'url': _url_listado_clientes('pendiente_stb'),
        },
        {
            'key': 'pendiente_sci4',
            'label': 'Pendiente SCi4',
            'count': count_clientes_sin_actualizacion_sci4(),
            'severity': 'warning',
            'url': _url_listado_clientes('pendiente_sci4'),
        },
    ]
    if getattr(settings, 'ORDENES_TRABAJO_HABILITADAS', False):
        items.append(
            {
                'key': 'ot_sin_responder',
                'label': 'OT sin responder',
                'count': count_clientes_ot_sin_responder(),
                'severity': 'warning',
                'url': _url_listado_ordenes('ot_sin_responder'),
            }
        )
    items.extend(
        [
            {
                'key': 'posibles_duplicados',
                'label': 'Más de 2 visitas (6 m)',
                'count': count_clientes_reincidentes(),
                'severity': 'warning',
                'url': _url_listado_clientes('posibles_duplicados'),
            },
            {
                'key': 'medidor_terreno_distinto',
                'label': 'Medidor terreno ≠ sistema',
                'count': count_clientes_medidor_terreno_distinto(),
                'severity': 'danger',
                'url': _url_listado_clientes('medidor_terreno_distinto'),
            },
            {
                'key': 'sin_comunicacion',
                'label': 'Sin comunicación',
                'count': count_clientes_sin_comunicacion(),
                'severity': 'warning',
                'url': _url_listado_clientes('sin_comunicacion'),
            },
            {
                'key': 'sin_medidor',
                'label': 'Sin medidor',
                'count': count_clientes_sin_medidor(),
                'severity': 'warning',
                'url': _url_listado_clientes('sin_medidor'),
            },
            {
                'key': 'sim_sin_datos',
                'label': 'SIM sin datos',
                'count': count_clientes_sim_sin_datos(),
                'severity': 'warning',
                'url': _url_listado_clientes('sim_sin_datos'),
            },
            {
                'key': 'modem_sin_respuesta',
                'label': 'Módem sin respuesta',
                'count': count_clientes_modem_sin_respuesta(),
                'severity': 'warning',
                'url': _url_listado_clientes('modem_sin_respuesta'),
            },
            {
                'key': 'disciplina_mercado',
                'label': 'Disciplina de Mercado',
                'count': count_clientes_disciplina_mercado(),
                'severity': 'danger',
                'url': _url_listado_clientes('disciplina_mercado'),
            },
            {
                'key': 'cerrado_reiterado',
                'label': 'Cerrado reiterado',
                'count': count_clientes_cerrado_reiterado(),
                'severity': 'secondary',
                'url': _url_listado_clientes('cerrado_reiterado'),
            },
            {
                'key': 'ejecutado_no_actualizado',
                'label': 'Ejecutado, no actualizado',
                'count': count_clientes_ejecutado_no_actualizado(),
                'severity': 'danger',
                'url': _url_listado_clientes('ejecutado_no_actualizado'),
            },
        ]
    )
    return items


def build_kpis_operacionales_pdf() -> Dict[str, Any]:
    """Indicadores del panel principal (PDF §13)."""
    from django.conf import settings
    from django.utils import timezone

    clientes_qs = _clientes_activos_qs()
    kpis: Dict[str, Any] = {
        'total_clientes': clientes_qs.count(),
        'clientes_operativos': clientes_qs.filter(estado_telemetria='OPERATIVO').count(),
        'clientes_sin_comunicacion': count_clientes_sin_comunicacion(),
        'ip_duplicada': count_clientes_con_ip_duplicada(),
        'medidor_duplicado': count_clientes_con_medidor_duplicado(),
        'reincidentes': count_clientes_reincidentes(),
        'trabajos_hoy': 0,
        'ot_abiertas': 0,
        'ot_ejecutadas': 0,
        'ot_pendientes': 0,
        'ot_cerradas_sin_ejecutar': 0,
        'pendientes_por_tecnico': [],
        'pendientes_por_comuna': [],
        'principales_causas': [],
    }

    if not getattr(settings, 'ORDENES_TRABAJO_HABILITADAS', False):
        return kpis

    try:
        from ordenes_trabajo.models import OrdenTrabajo
        from reportes.services import ESTADOS_PENDIENTES_OT
    except Exception:
        return kpis

    hoy = timezone.localdate()
    abiertas = {
        'CREADA', 'ASIGNADA', 'EN_EJECUCION', 'REASIGNADA', 'MANTENIMIENTO',
        'PENDIENTE_ACCESO', 'PENDIENTE_SISTEMA', 'PENDIENTE_CLIENTE', 'PENDIENTE_MATERIAL',
        'PENDIENTE_VALIDACION', 'OBSERVADA', 'DERIVADA',
    }
    ejecutadas = {
        'REALIZADA', 'REALIZADA_PENDIENTE_COMPROBACION', 'EJECUTADA_OBSERVACIONES',
        'VALIDADA', 'FINALIZADA',
    }
    base = OrdenTrabajo.objects.filter(eliminado=False)
    kpis['ot_abiertas'] = base.filter(estado__in=abiertas).count()
    kpis['ot_ejecutadas'] = base.filter(estado__in=ejecutadas).count()
    kpis['ot_pendientes'] = base.filter(estado__in=ESTADOS_PENDIENTES_OT).count()
    kpis['ot_cerradas_sin_ejecutar'] = base.filter(
        estado__in=('CERRADA_SIN_EJECUTAR', 'CANCELADA', 'ANULADA')
    ).count()
    kpis['trabajos_hoy'] = base.filter(
        estado__in=ejecutadas,
        fecha_fin_ejecucion__date=hoy,
    ).count()

    kpis['pendientes_por_tecnico'] = list(
        base.filter(estado__in=ESTADOS_PENDIENTES_OT)
        .exclude(tecnico_responsable__isnull=True)
        .values('tecnico_responsable__nombre_interno')
        .annotate(total=Count('id'))
        .order_by('-total')[:8]
    )
    kpis['pendientes_por_comuna'] = list(
        base.filter(estado__in=ESTADOS_PENDIENTES_OT, cliente__isnull=False)
        .exclude(cliente__comuna__isnull=True)
        .exclude(cliente__comuna='')
        .values('cliente__comuna')
        .annotate(total=Count('id'))
        .order_by('-total')[:8]
    )
    try:
        from catalogos.models import CatalogoDiagnostico
        # Top causas: diagnósticos más usados en OT cerradas recientes si hay FK;
        # si no, catálogo activo como referencia de principales causas.
        if hasattr(OrdenTrabajo, 'diagnostico_id'):
            kpis['principales_causas'] = list(
                base.exclude(diagnostico__isnull=True)
                .values('diagnostico__origen')
                .annotate(total=Count('id'))
                .order_by('-total')[:8]
            )
        if not kpis['principales_causas']:
            kpis['principales_causas'] = list(
                CatalogoDiagnostico.objects.filter(activo=True)
                .order_by('orden', 'origen')
                .values('origen')[:8]
            )
            for row in kpis['principales_causas']:
                row['total'] = row.get('total', 0)
                if 'origen' in row and 'diagnostico__origen' not in row:
                    row['diagnostico__origen'] = row['origen']
    except Exception:
        pass
    return kpis


def build_kpis_tareas_moreapp() -> Dict[str, Any]:
    from web.perf_cache import TTL_CORTO, cache_get_or_set

    def _calc():
        from integraciones.moreapp_tareas_ciclo import kpis_tareas

        return kpis_tareas()

    return cache_get_or_set('moreapp:tareas_kpis', _calc, TTL_CORTO)
