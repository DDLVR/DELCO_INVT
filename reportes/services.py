"""Consultas analíticas para reportes operativos exportables a Excel y PDF."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple
from unicodedata import combining, normalize

from django.db.models import Count, Q
from django.utils import timezone

from web.services.listado import parse_fecha_iso

from clientes.models import Cliente
from ordenes_trabajo.models import IntegracionMoreApp, OrdenTrabajo
from usuarios.models import Usuario
from ordenes_trabajo.services import six_month_window_start
from reportes.operational_scope import (
    clientes_operativos_qs,
    filtrar_clientes_operativos,
    hay_actividad_operativa,
)

ReportResult = Tuple[List[str], List[List[Any]]]

ESTADOS_EJECUTADOS = {
    'REALIZADA',
    'REALIZADA_PENDIENTE_COMPROBACION',
    'VALIDADA',
    'FINALIZADA',
}
# Pendientes de gestión/campo (no incluyen ya ejecutadas en terreno)
ESTADOS_PENDIENTES_OT = OrdenTrabajo.ESTADOS_ABIERTOS | {
    'PENDIENTE_VALIDACION',
    'OBSERVADA',
    'EJECUTADA_OBSERVACIONES',
    'REALIZADA_PENDIENTE_COMPROBACION',
}


def ordenes_operativas_qs():
    """OT no eliminadas (base para reportes y KPIs)."""
    return OrdenTrabajo.objects.filter(eliminado=False)


def moreapp_operativos_qs():
    """Registros MoreApp no eliminados."""
    return IntegracionMoreApp.objects.filter(eliminado=False)


def _fold_txt(valor: Any) -> str:
    raw = normalize('NFKD', str(valor or ''))
    return ''.join(ch for ch in raw if not combining(ch)).casefold()


def _es_ejecutado_moreapp(estado: str) -> bool:
    texto = _fold_txt(estado)
    return 'ejecut' in texto or texto in {'ok', 'realizada', 'finalizada'}


def _es_incidencia_moreapp(estado: str) -> bool:
    return 'inciden' in _fold_txt(estado)


def _fecha_visita_moreapp(reg, datos: Dict[str, Any]):
    raw = str((datos or {}).get('fecha_trabajo') or (datos or {}).get('fecha_registro') or '').strip()
    if raw:
        parsed = None
        try:
            parsed = datetime.fromisoformat(raw.replace('Z', '+00:00'))
        except (TypeError, ValueError):
            parsed = None
        if parsed is not None:
            if timezone.is_naive(parsed):
                parsed = timezone.make_aware(parsed, timezone.get_current_timezone())
            return parsed
    return getattr(reg, 'fecha_procesamiento', None) or getattr(reg, 'fecha_recepcion', None)


def _iter_visitas_moreapp(filters: Optional[Dict[str, Any]] = None) -> Iterable[Dict[str, Any]]:
    """Visitas persistidas desde API/carpeta, con filtros de reporte aplicados en memoria."""
    filters = filters or {}
    tecnico_nombre = ''
    if filters.get('tecnico_id'):
        tech = Usuario.objects.filter(pk=filters['tecnico_id']).only('nombre_interno').first()
        tecnico_nombre = _fold_txt(getattr(tech, 'nombre_interno', '') if tech else '')
    for reg in moreapp_operativos_qs().exclude(
        estado_sincronizacion__in=('ERROR_JSON', 'ERROR_LECTURA', 'ERROR'),
    ).iterator(chunk_size=500):
        datos = reg.datos_procesados if isinstance(reg.datos_procesados, dict) else {}
        fecha = _fecha_visita_moreapp(reg, datos)
        if filters.get('fecha_desde') and fecha and fecha.date() < filters['fecha_desde']:
            continue
        if filters.get('fecha_hasta') and fecha and fecha.date() > filters['fecha_hasta']:
            continue
        if tecnico_nombre:
            if tecnico_nombre not in _fold_txt(datos.get('tecnico_responsable')):
                continue
        if filters.get('empresa') or filters.get('comuna'):
            codigo = str(datos.get('cliente_codigo') or '').strip()
            if not codigo:
                continue
            cliente_qs = Cliente.objects.filter(numero_cliente=codigo)
            if filters.get('empresa'):
                cliente_qs = cliente_qs.filter(empresa__iexact=filters['empresa'])
            if filters.get('comuna'):
                cliente_qs = cliente_qs.filter(comuna__iexact=filters['comuna'])
            if not cliente_qs.exists():
                continue
        yield {
            'registro': reg,
            'datos': datos,
            'fecha': fecha,
            'estado': str(datos.get('estado') or ''),
            'diagnostico': str(datos.get('diagnostico') or datos.get('trabajo') or datos.get('actividad') or ''),
            'cliente_codigo': str(datos.get('cliente_codigo') or '').strip(),
            'tecnico': str(datos.get('tecnico_responsable') or ''),
        }


def parse_report_filters(params) -> Dict[str, Any]:
    periodo = (params.get('periodo') or '').strip().lower()
    tecnico_id = (params.get('tecnico_id') or '').strip()
    empresa = (params.get('empresa') or '').strip()
    estado_ot = (params.get('estado_ot') or '').strip().upper()
    tipo_trabajo = (params.get('tipo_trabajo') or '').strip().upper()
    comuna = (params.get('comuna') or '').strip()

    fecha_desde, fecha_hasta = _fechas_desde_periodo(periodo)
    # Compatibilidad: si aún llegan fechas manuales, usarlas
    if not periodo:
        fecha_desde = parse_fecha_iso((params.get('fecha_desde') or '').strip()) or fecha_desde
        fecha_hasta = parse_fecha_iso((params.get('fecha_hasta') or '').strip()) or fecha_hasta

    return {
        'periodo': periodo or None,
        'fecha_desde': fecha_desde,
        'fecha_hasta': fecha_hasta,
        'tecnico_id': int(tecnico_id) if tecnico_id.isdigit() else None,
        'empresa': empresa,
        'estado_ot': estado_ot or None,
        'tipo_trabajo': tipo_trabajo or None,
        'comuna': comuna,
    }


def _fechas_desde_periodo(periodo: str):
    """Convierte presets operativos a rango de fechas (None = sin límite)."""
    if not periodo or periodo in {'todo', 'all'}:
        return None, None

    hoy = timezone.localdate()
    if periodo == 'hoy':
        return hoy, hoy
    if periodo in {'7', '7d', 'semana'}:
        return hoy - timedelta(days=6), hoy
    if periodo in {'30', '30d', 'mes_corrido'}:
        return hoy - timedelta(days=29), hoy
    if periodo in {'mes', 'este_mes'}:
        return hoy.replace(day=1), hoy
    return None, None


def _aware_start(day: date) -> datetime:
    return timezone.make_aware(datetime.combine(day, time.min))


def _aware_end(day: date) -> datetime:
    return timezone.make_aware(datetime.combine(day, time.max))


def _cliente_row(cliente: Cliente) -> List[Any]:
    return [
        cliente.numero_cliente,
        cliente.customer_name or '',
        cliente.direccion or '',
        cliente.comuna or '',
        cliente.sector or '',
        cliente.empresa or '',
        cliente.meter_serial_n_1 or '',
        cliente.ip or '',
        cliente.puerto or '',
        cliente.modem or '',
        cliente.estado_telemetria or '',
        cliente.get_estado_stb_display() if cliente.estado_stb else '',
        cliente.get_estado_sci4_display() if cliente.estado_sci4 else '',
        cliente.sim_operador or '',
        cliente.sim_iccid or '',
        cliente.sim_abonado or '',
        cliente.get_sim_estado_display() if cliente.sim_estado else '',
    ]


CLIENTE_HEADERS = [
    'Numero Cliente',
    'Nombre',
    'Direccion',
    'Comuna',
    'Sector',
    'Empresa',
    'Serie Medidor',
    'IP',
    'Puerto',
    'Modem',
    'Estado Telemetria',
    'Estado STB',
    'Estado SCi4',
    'Operador SIM',
    'ICCID',
    'Abonado',
    'Estado SIM',
]


def report_clientes_completos(filters: Dict[str, Any]) -> ReportResult:
    qs = _filter_clientes(clientes_operativos_qs(), filters).order_by('numero_cliente')
    rows = [_cliente_row(c) for c in qs]
    return CLIENTE_HEADERS, rows


def report_clientes_ejecutados(filters: Dict[str, Any]) -> ReportResult:
    ot_qs = ordenes_operativas_qs().filter(estado__in=ESTADOS_EJECUTADOS, cliente_id__isnull=False)
    ot_qs = _filter_ordenes(ot_qs, filters, fecha_field='fecha_creacion')
    cliente_ids = set(ot_qs.values_list('cliente_id', flat=True))
    codigos = [
        visita['cliente_codigo']
        for visita in _iter_visitas_moreapp(filters)
        if visita['cliente_codigo'] and _es_ejecutado_moreapp(visita['estado'])
    ]
    if codigos:
        cliente_ids.update(
            Cliente.objects.filter(activo=True, numero_cliente__in=codigos).values_list('pk', flat=True)
        )
    qs = _filter_clientes(Cliente.objects.filter(pk__in=cliente_ids, activo=True), filters).order_by('numero_cliente')
    rows = [_cliente_row(c) for c in qs]
    return CLIENTE_HEADERS, rows


def report_clientes_pendientes(filters: Dict[str, Any]) -> ReportResult:
    if not hay_actividad_operativa():
        return CLIENTE_HEADERS + ['Motivo Pendiente'], []

    pendientes_ot = set(
        ordenes_operativas_qs().filter(estado__in=ESTADOS_PENDIENTES_OT, cliente_id__isnull=False)
        .values_list('cliente_id', flat=True)
    )
    pendientes_moreapp = {
        codigo for codigo in moreapp_operativos_qs().filter(
            estado_revision__in={'PENDIENTE', 'CON_ADVERTENCIA'},
        ).values_list('datos_procesados__cliente_codigo', flat=True)
        if codigo
    }
    pendientes_tareas = set()
    try:
        from integraciones.models import MoreAppTareaEnviada

        pendientes_tareas = set(
            MoreAppTareaEnviada.objects.exclude(estado=MoreAppTareaEnviada.ESTADO_COMPLETADA)
            .exclude(cliente_id__isnull=True)
            .values_list('cliente_id', flat=True)
        )
    except Exception:
        pendientes_tareas = set()
    clientes = _filter_clientes(clientes_operativos_qs(), filters).order_by('numero_cliente')
    rows = []
    for cliente in clientes:
        motivos = []
        if cliente.id in pendientes_ot:
            motivos.append('OT pendiente')
        if cliente.numero_cliente in pendientes_moreapp:
            motivos.append('MoreApp pendiente')
        if cliente.id in pendientes_tareas:
            motivos.append('Tarea MoreApp abierta')
        if motivos:
            row = _cliente_row(cliente)
            row.append('; '.join(motivos))
            rows.append(row)
    headers = CLIENTE_HEADERS + ['Motivo Pendiente']
    return headers, rows


def report_ot_cerradas_sin_ejecutar(_filters: Dict[str, Any]) -> ReportResult:
    headers = [
        'ID OT', 'Cliente', 'Titulo', 'Estado', 'Tecnico', 'Fecha Creacion', 'Observaciones',
    ]
    qs = ordenes_operativas_qs().filter(estado='CANCELADA', fecha_inicio_ejecucion__isnull=True)
    qs = _filter_ordenes_fecha(qs, _filters)
    rows = [
        [
            ot.id,
            ot.cliente.numero_cliente if ot.cliente else '',
            ot.titulo,
            ot.get_estado_display(),
            ot.tecnico_responsable.nombre_interno if ot.tecnico_responsable else '',
            ot.fecha_creacion.strftime('%Y-%m-%d %H:%M') if ot.fecha_creacion else '',
            ot.observaciones_tecnicas or '',
        ]
        for ot in qs.select_related('cliente', 'tecnico_responsable').order_by('-fecha_creacion')
    ]
    return headers, rows


def _filter_ordenes(qs, filters: Dict[str, Any], fecha_field: str = 'fecha_creacion'):
    """Aplica filtros operativos de OT (fechas, técnico, empresa, estado, tipo, comuna)."""
    if filters.get('fecha_desde'):
        qs = qs.filter(**{f'{fecha_field}__gte': _aware_start(filters['fecha_desde'])})
    if filters.get('fecha_hasta'):
        qs = qs.filter(**{f'{fecha_field}__lte': _aware_end(filters['fecha_hasta'])})
    if filters.get('tecnico_id'):
        qs = qs.filter(tecnico_responsable_id=filters['tecnico_id'])
    if filters.get('empresa'):
        qs = qs.filter(cliente__empresa__iexact=filters['empresa'])
    if filters.get('estado_ot'):
        qs = qs.filter(estado=filters['estado_ot'])
    if filters.get('tipo_trabajo'):
        qs = qs.filter(tipo_trabajo=filters['tipo_trabajo'])
    if filters.get('comuna'):
        qs = qs.filter(cliente__comuna__iexact=filters['comuna'])
    return qs


def _filter_clientes(qs, filters: Dict[str, Any]):
    """Filtros de ficha para reportes de clientes operativos."""
    if filters.get('empresa'):
        qs = qs.filter(empresa__iexact=filters['empresa'])
    if filters.get('comuna'):
        qs = qs.filter(comuna__iexact=filters['comuna'])
    return qs


def _filter_ordenes_fecha(qs, filters: Dict[str, Any]):
    """Compatibilidad: mismo comportamiento de filtros OT sobre fecha_creacion."""
    return _filter_ordenes(qs, filters, fecha_field='fecha_creacion')


def report_trabajos_por_fecha(filters: Dict[str, Any]) -> ReportResult:
    headers = [
        'ID OT', 'Cliente', 'Empresa', 'Tecnico', 'Estado', 'Tipo Trabajo',
        'Fecha Inicio', 'Fecha Fin', 'Comuna',
    ]
    if filters.get('estado_ot'):
        qs = ordenes_operativas_qs()
    else:
        qs = ordenes_operativas_qs().filter(estado__in=ESTADOS_EJECUTADOS)
    # Período operativo siempre sobre fecha de creación (más útil con OT abiertas)
    qs = _filter_ordenes(qs, filters, fecha_field='fecha_creacion')
    rows = [
        [
            ot.id,
            ot.cliente.numero_cliente if ot.cliente else '',
            ot.cliente.empresa if ot.cliente else '',
            ot.tecnico_responsable.nombre_interno if ot.tecnico_responsable else '',
            ot.get_estado_display(),
            ot.get_tipo_trabajo_display(),
            ot.fecha_inicio_ejecucion.strftime('%Y-%m-%d %H:%M') if ot.fecha_inicio_ejecucion else '',
            ot.fecha_fin_ejecucion.strftime('%Y-%m-%d %H:%M') if ot.fecha_fin_ejecucion else '',
            ot.cliente.comuna if ot.cliente else '',
        ]
        for ot in qs.select_related('cliente', 'tecnico_responsable').order_by('-fecha_creacion')
    ]
    if not filters.get('estado_ot'):
        for visita in _iter_visitas_moreapp(filters):
            if not _es_ejecutado_moreapp(visita['estado']) and not _es_incidencia_moreapp(visita['estado']):
                continue
            fecha = visita['fecha']
            rows.append([
                'MA',
                visita['cliente_codigo'],
                '',
                visita['tecnico'],
                visita['estado'] or 'MoreApp',
                visita['diagnostico'],
                fecha.strftime('%Y-%m-%d %H:%M') if fecha else '',
                '',
                str(visita['datos'].get('cliente_comuna') or ''),
            ])
    return headers, rows


def report_trabajos_por_tecnico(filters: Dict[str, Any]) -> ReportResult:
    headers = ['Tecnico', 'Total Ejecutados', 'Pendientes', 'En Ejecucion']
    qs = ordenes_operativas_qs().filter(tecnico_responsable__isnull=False)
    qs = _filter_ordenes(qs, filters, fecha_field='fecha_creacion')
    aggregated = (
        qs.values('tecnico_responsable__nombre_interno')
        .annotate(
            ejecutados=Count('id', filter=Q(estado__in=ESTADOS_EJECUTADOS)),
            pendientes=Count('id', filter=Q(estado__in=ESTADOS_PENDIENTES_OT)),
            en_ejecucion=Count('id', filter=Q(estado='EN_EJECUCION')),
        )
        .order_by('-ejecutados')
    )
    por_tecnico: Dict[str, List[int]] = {}
    for item in aggregated:
        nombre = item['tecnico_responsable__nombre_interno'] or ''
        por_tecnico[nombre] = [item['ejecutados'], item['pendientes'], item['en_ejecucion']]
    for visita in _iter_visitas_moreapp(filters):
        nombre = (visita['tecnico'] or '').strip() or 'MoreApp'
        por_tecnico.setdefault(nombre, [0, 0, 0])
        if _es_ejecutado_moreapp(visita['estado']):
            por_tecnico[nombre][0] += 1
        else:
            por_tecnico[nombre][1] += 1
    rows = [
        [nombre, vals[0], vals[1], vals[2]]
        for nombre, vals in sorted(por_tecnico.items(), key=lambda item: item[1][0], reverse=True)
    ]
    return headers, rows


def report_trabajos_por_empresa(filters: Dict[str, Any]) -> ReportResult:
    headers = ['Empresa', 'Total OT', 'Ejecutadas', 'Pendientes']
    qs = ordenes_operativas_qs().filter(cliente__isnull=False)
    qs = _filter_ordenes(qs, filters, fecha_field='fecha_creacion')
    aggregated = (
        qs.values('cliente__empresa')
        .annotate(
            total=Count('id'),
            ejecutadas=Count('id', filter=Q(estado__in=ESTADOS_EJECUTADOS)),
            pendientes=Count('id', filter=Q(estado__in=ESTADOS_PENDIENTES_OT)),
        )
        .order_by('-total')
    )
    rows = [
        [item['cliente__empresa'] or 'SIN EMPRESA', item['total'], item['ejecutadas'], item['pendientes']]
        for item in aggregated
    ]
    return headers, rows


def report_trabajos_pendientes_por_causa(filters: Dict[str, Any]) -> ReportResult:
    headers = ['Tipo Trabajo', 'Estado OT', 'Cantidad']
    qs = ordenes_operativas_qs().filter(estado__in=ESTADOS_PENDIENTES_OT)
    if filters.get('estado_ot'):
        qs = ordenes_operativas_qs()
    qs = _filter_ordenes(qs, filters, fecha_field='fecha_creacion')
    aggregated = (
        qs.values('tipo_trabajo', 'estado')
        .annotate(cantidad=Count('id'))
        .order_by('-cantidad')
    )
    tipo_map = dict(OrdenTrabajo.TIPO_TRABAJO_CHOICES)
    estado_map = dict(OrdenTrabajo.ESTADO_CHOICES)
    rows = [
        [tipo_map.get(item['tipo_trabajo'], item['tipo_trabajo']), estado_map.get(item['estado'], item['estado']), item['cantidad']]
        for item in aggregated
    ]
    causas: Dict[str, int] = {}
    for visita in _iter_visitas_moreapp(filters):
        if not _es_incidencia_moreapp(visita['estado']):
            continue
        causa = (visita['diagnostico'] or 'INCIDENCIA').strip() or 'INCIDENCIA'
        causas[causa] = causas.get(causa, 0) + 1
    for causa, cantidad in sorted(causas.items(), key=lambda item: item[1], reverse=True):
        rows.append([causa, 'Incidencia MoreApp', cantidad])
    return headers, rows


def report_trabajos_diarios(filters: Dict[str, Any]) -> ReportResult:
    headers = ['Fecha', 'OT Creadas', 'OT Ejecutadas', 'Visitas MoreApp', 'Ejecutadas MoreApp']
    qs = ordenes_operativas_qs().filter(fecha_creacion__isnull=False)
    qs = _filter_ordenes(qs, filters, fecha_field='fecha_creacion')
    creadas = qs.values('fecha_creacion__date').annotate(cantidad=Count('id')).order_by('fecha_creacion__date')
    ejecutadas_qs = ordenes_operativas_qs().filter(estado__in=ESTADOS_EJECUTADOS)
    ejecutadas_qs = _filter_ordenes(ejecutadas_qs, {**filters, 'estado_ot': None}, fecha_field='fecha_creacion')
    ejecutadas = {
        item['fecha_creacion__date']: item['cantidad']
        for item in ejecutadas_qs.values('fecha_creacion__date').annotate(cantidad=Count('id'))
        if item['fecha_creacion__date'] is not None
    }
    visitas_dia: Dict[Any, int] = {}
    ejecutadas_ma: Dict[Any, int] = {}
    for visita in _iter_visitas_moreapp(filters):
        if not visita['fecha']:
            continue
        dia = visita['fecha'].date()
        visitas_dia[dia] = visitas_dia.get(dia, 0) + 1
        if _es_ejecutado_moreapp(visita['estado']):
            ejecutadas_ma[dia] = ejecutadas_ma.get(dia, 0) + 1
    dias = set()
    rows = []
    for item in creadas:
        fecha = item['fecha_creacion__date']
        if fecha is None:
            continue
        dias.add(fecha)
        rows.append([
            fecha.strftime('%Y-%m-%d'),
            item['cantidad'],
            ejecutadas.get(fecha, 0),
            visitas_dia.get(fecha, 0),
            ejecutadas_ma.get(fecha, 0),
        ])
    for dia in sorted(visitas_dia.keys(), reverse=True):
        if dia in dias:
            continue
        rows.append([
            dia.strftime('%Y-%m-%d'),
            0,
            0,
            visitas_dia.get(dia, 0),
            ejecutadas_ma.get(dia, 0),
        ])
    return headers, rows


def report_resultado_diario_tecnico(filters: Dict[str, Any]) -> ReportResult:
    headers = ['Fecha', 'Tecnico', 'Ejecutadas', 'Pendientes']
    qs = ordenes_operativas_qs().filter(tecnico_responsable__isnull=False)
    qs = _filter_ordenes(qs, filters, fecha_field='fecha_creacion')
    aggregated = (
        qs.values('fecha_creacion__date', 'tecnico_responsable__nombre_interno')
        .annotate(
            ejecutadas=Count('id', filter=Q(estado__in=ESTADOS_EJECUTADOS)),
            pendientes=Count('id', filter=Q(estado__in=ESTADOS_PENDIENTES_OT)),
        )
        .order_by('-fecha_creacion__date')
    )
    rows = [
        [
            item['fecha_creacion__date'].strftime('%Y-%m-%d') if item['fecha_creacion__date'] else '',
            item['tecnico_responsable__nombre_interno'],
            item['ejecutadas'],
            item['pendientes'],
        ]
        for item in aggregated
    ]
    extra: Dict[Tuple[str, str], List[int]] = {}
    for visita in _iter_visitas_moreapp(filters):
        if not visita['fecha'] or not visita['tecnico']:
            continue
        clave = (visita['fecha'].date().strftime('%Y-%m-%d'), visita['tecnico'])
        extra.setdefault(clave, [0, 0])
        if _es_ejecutado_moreapp(visita['estado']):
            extra[clave][0] += 1
        else:
            extra[clave][1] += 1
    for (fecha, tecnico), vals in extra.items():
        rows.append([fecha, tecnico, vals[0], vals[1]])
    return headers, rows


def report_clientes_reincidentes(filters: Dict[str, Any]) -> ReportResult:
    headers = ['Numero Cliente', 'Nombre', 'Comuna', 'Visitas 6 Meses']
    desde = six_month_window_start()
    qs = ordenes_operativas_qs().filter(fecha_creacion__date__gte=desde).exclude(estado='CANCELADA')
    qs = _filter_ordenes(qs, {**filters, 'fecha_desde': None, 'fecha_hasta': None}, fecha_field='fecha_creacion')
    aggregated = (
        qs.values('cliente_id', 'cliente__numero_cliente', 'cliente__customer_name', 'cliente__comuna')
        .annotate(visitas=Count('id'))
        .order_by('-visitas')
    )
    por_codigo: Dict[str, Dict[str, Any]] = {}
    for item in aggregated:
        codigo = item['cliente__numero_cliente'] or ''
        if not codigo:
            continue
        por_codigo[codigo] = {
            'nombre': item['cliente__customer_name'] or '',
            'comuna': item['cliente__comuna'] or '',
            'visitas': int(item['visitas'] or 0),
        }
    for visita in _iter_visitas_moreapp({**filters, 'fecha_desde': desde, 'fecha_hasta': None}):
        codigo = visita['cliente_codigo']
        if not codigo:
            continue
        fila = por_codigo.setdefault(codigo, {'nombre': '', 'comuna': str(visita['datos'].get('cliente_comuna') or ''), 'visitas': 0})
        fila['visitas'] += 1
        if not fila['nombre']:
            fila['nombre'] = str(visita['datos'].get('cliente_nombre') or '')
    rows = [
        [codigo, data['nombre'], data['comuna'], data['visitas']]
        for codigo, data in sorted(por_codigo.items(), key=lambda item: item[1]['visitas'], reverse=True)
        if data['visitas'] > 2
    ]
    return headers, rows


def report_clientes_estado_visita(filters: Dict[str, Any]) -> ReportResult:
    keywords = ['cerrado', 'deshabitado', 'no permite', 'no permite acceso']
    q = Q(estado_restriccion__in=('CERRADO', 'DESHABITADO', 'NO_PERMITE', 'IP_BLOQUEADA', 'IP_FUERA_SERVICIO', 'IP_EN_REVISION'))
    for kw in keywords:
        q |= Q(trabajo__icontains=kw) | Q(note__icontains=kw)
    qs = _filter_clientes(
        _clientes_activos_alarma_qs().filter(q),
        filters,
    ).order_by('numero_cliente')
    headers = CLIENTE_HEADERS + ['Restricción', 'Justificación', 'Trabajo/Nota']
    rows = []
    for cliente in qs:
        row = _cliente_row(cliente)
        row.append(cliente.get_estado_restriccion_display() if cliente.estado_restriccion else '')
        row.append(cliente.justificacion_restriccion or '')
        row.append((cliente.trabajo or '') + ' | ' + (cliente.note or ''))
        rows.append(row)
    return headers, rows


def _clientes_activos_alarma_qs():
    """Base para alarmas de calidad (PDF punto 7): todos los clientes activos."""
    return Cliente.objects.filter(activo=True).exclude(numero_cliente__in=['', '0'])


def _clientes_por_valor_duplicado(campo: str, filters: Optional[Dict[str, Any]] = None) -> ReportResult:
    """
    Excel de calidad: muestra el valor duplicado y cada ficha involucrada.
    No se limita a clientes 'operativos' (OT/MoreApp), para coincidir con el dashboard.
    """
    label_valor = 'IP' if campo == 'ip' else ('Serie medidor' if campo == 'meter_serial_n_1' else 'Valor')
    headers = [
        label_valor,
        'Fichas con este valor',
        'ID ficha',
        'Numero Cliente',
        'Nombre',
        'Direccion',
        'Comuna',
        'Otras fichas (ID / Nº cliente)',
    ]
    base = _filter_clientes(_clientes_activos_alarma_qs(), filters or {})
    if not base.exists():
        return headers, []

    duplicados = (
        base.exclude(**{f'{campo}__isnull': True})
        .exclude(**{campo: ''})
        .values(campo)
        .annotate(total=Count('id'))
        .filter(total__gt=1)
        .order_by(campo)
    )
    valores = list(duplicados)
    if not valores:
        return headers, []

    mapa_total = {item[campo]: item['total'] for item in valores}
    valor_list = list(mapa_total.keys())
    clientes = list(
        base.filter(**{f'{campo}__in': valor_list}).order_by(campo, 'numero_cliente', 'id')
    )

    por_valor = {}
    for cliente in clientes:
        valor = getattr(cliente, campo)
        por_valor.setdefault(valor, []).append(cliente)

    rows = []
    for valor, grupo in por_valor.items():
        for cliente in grupo:
            otros = [
                f'#{c.id} / {c.numero_cliente}'
                for c in grupo
                if c.id != cliente.id
            ]
            rows.append([
                valor,
                mapa_total.get(valor, len(grupo)),
                cliente.id,
                cliente.numero_cliente,
                cliente.customer_name or '',
                cliente.direccion or cliente.installation_address or '',
                cliente.comuna or '',
                ', '.join(otros),
            ])
    return headers, rows


def report_clientes_ip_duplicada(filters: Dict[str, Any]) -> ReportResult:
    return _clientes_por_valor_duplicado('ip', filters)


def report_clientes_medidor_duplicado(filters: Dict[str, Any]) -> ReportResult:
    return _clientes_por_valor_duplicado('meter_serial_n_1', filters)


def report_clientes_pendientes_stb(filters: Dict[str, Any]) -> ReportResult:
    qs = _filter_clientes(
        _clientes_activos_alarma_qs().filter(estado_stb='PENDIENTE'),
        filters,
    ).order_by('numero_cliente')
    rows = [_cliente_row(c) for c in qs]
    return CLIENTE_HEADERS, rows


def report_clientes_pendientes_sci4(filters: Dict[str, Any]) -> ReportResult:
    qs = _filter_clientes(
        _clientes_activos_alarma_qs().filter(estado_sci4='PENDIENTE'),
        filters,
    ).order_by('numero_cliente')
    rows = [_cliente_row(c) for c in qs]
    return CLIENTE_HEADERS, rows


def report_clientes_disciplina_mercado(filters: Dict[str, Any]) -> ReportResult:
    qs = _filter_clientes(
        _clientes_activos_alarma_qs().filter(
            Q(note__icontains='disciplina') | Q(trabajo__icontains='disciplina') | Q(note__icontains='mercado')
        ),
        filters,
    ).order_by('numero_cliente')
    rows = [_cliente_row(c) for c in qs]
    return CLIENTE_HEADERS, rows


def report_clientes_sin_comunicacion(filters: Dict[str, Any]) -> ReportResult:
    qs = _filter_clientes(
        _clientes_activos_alarma_qs().filter(
            estado_telemetria__in={'SIN_COMUNICACION', 'NO_COMUNICA'},
        ),
        filters,
    ).order_by('numero_cliente')
    rows = [_cliente_row(c) for c in qs]
    return CLIENTE_HEADERS, rows


def report_clientes_sin_suministro(filters: Dict[str, Any]) -> ReportResult:
    qs = _filter_clientes(
        _clientes_activos_alarma_qs().filter(
            Q(tipo_suministro__isnull=True) | Q(tipo_suministro='') | Q(note__icontains='sin suministro')
        ),
        filters,
    ).order_by('numero_cliente')
    rows = [_cliente_row(c) for c in qs]
    return CLIENTE_HEADERS, rows


def report_clientes_sin_medidor(filters: Dict[str, Any]) -> ReportResult:
    qs = _filter_clientes(
        _clientes_activos_alarma_qs().filter(
            Q(estado_telemetria='SIN_MEDIDOR')
            | Q(meter_serial_n_1__isnull=True)
            | Q(meter_serial_n_1='')
        ),
        filters,
    ).order_by('numero_cliente')
    rows = [_cliente_row(c) for c in qs]
    return CLIENTE_HEADERS, rows


def report_clientes_sim_sin_datos(filters: Dict[str, Any]) -> ReportResult:
    qs = _filter_clientes(
        _clientes_activos_alarma_qs().filter(sim_estado='SIN_DATOS'),
        filters,
    ).order_by('numero_cliente')
    rows = [_cliente_row(c) for c in qs]
    return CLIENTE_HEADERS, rows


def report_clientes_modem_sin_respuesta(filters: Dict[str, Any]) -> ReportResult:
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
    qs = _filter_clientes(
        _clientes_activos_alarma_qs().filter(q),
        filters,
    ).order_by('numero_cliente')
    rows = [_cliente_row(c) for c in qs]
    return CLIENTE_HEADERS, rows


def report_clientes_medidor_terreno_distinto(filters: Dict[str, Any]) -> ReportResult:
    try:
        from ordenes_trabajo.models import IntegracionMoreApp, OrdenTrabajo
    except Exception:
        return CLIENTE_HEADERS, []

    qs_ma = IntegracionMoreApp.objects.filter(
        eliminado=False,
        estado_revision__in=('PENDIENTE', 'CON_ADVERTENCIA'),
    ).filter(Q(descripcion_alerta__icontains='distinto'))

    codigos = set()
    orden_ids = set()
    for reg in qs_ma.only('datos_procesados', 'orden_id').iterator(chunk_size=300):
        datos = reg.datos_procesados if isinstance(reg.datos_procesados, dict) else {}
        codigo = str(datos.get('cliente_codigo') or '').strip()
        if codigo:
            codigos.add(codigo)
        if getattr(reg, 'orden_id', None):
            orden_ids.add(reg.orden_id)

    ids = set()
    if codigos:
        ids.update(
            Cliente.objects.filter(activo=True, numero_cliente__in=list(codigos)).values_list('id', flat=True)
        )
    if orden_ids:
        ids.update(
            OrdenTrabajo.objects.filter(id__in=orden_ids)
            .exclude(cliente_id__isnull=True)
            .values_list('cliente_id', flat=True)
        )
    qs = _filter_clientes(
        _clientes_activos_alarma_qs().filter(id__in=ids),
        filters,
    ).order_by('numero_cliente')
    rows = [_cliente_row(c) for c in qs]
    return CLIENTE_HEADERS, rows


def report_clientes_ejecutado_no_actualizado(filters: Dict[str, Any]) -> ReportResult:
    try:
        from ordenes_trabajo.models import OrdenTrabajo, IntegracionMoreApp
    except Exception:
        qs = _filter_clientes(
            _clientes_activos_alarma_qs().filter(
                Q(estado_stb='PENDIENTE') | Q(estado_sci4='PENDIENTE')
            ),
            filters,
        ).order_by('numero_cliente')
        return CLIENTE_HEADERS, [_cliente_row(c) for c in qs]

    estados_ejecutados = {
        'REALIZADA', 'VALIDADA', 'FINALIZADA', 'REALIZADA_PENDIENTE_COMPROBACION',
    }
    ids_ot = set(
        OrdenTrabajo.objects.filter(eliminado=False, estado__in=estados_ejecutados)
        .exclude(cliente_id__isnull=True)
        .values_list('cliente_id', flat=True)
    )
    codigos = set()
    for reg in (
        IntegracionMoreApp.objects.filter(eliminado=False)
        .exclude(estado_sincronizacion__in=('ERROR_JSON', 'ERROR_LECTURA', 'ERROR'))
        .only('datos_procesados')
        .iterator(chunk_size=500)
    ):
        datos = reg.datos_procesados if isinstance(reg.datos_procesados, dict) else {}
        # #region agent log
        try:
            if not str(datos.get('estado') or '').strip():
                import json as _dbg_json, time as _dbg_time
                _n = getattr(report_clientes_ejecutado_no_actualizado, '_dbg_vacios', 0) + 1
                report_clientes_ejecutado_no_actualizado._dbg_vacios = _n
                if _n <= 3:
                    open(r'c:\Users\DelcoChile TI\Desktop\APPS PROG\DELCO_INVT\.cursor\debug-7618a8.log', 'a', encoding='utf-8').write(_dbg_json.dumps({'sessionId': '7618a8', 'runId': 'pre-fix', 'hypothesisId': 'A', 'location': 'reportes/services.py:report_clientes_ejecutado_no_actualizado', 'message': 'informe omitido por estado guardado vacio', 'data': {'pk': reg.pk, 'omitidos': _n}, 'timestamp': int(_dbg_time.time() * 1000)}) + '\n')
        except Exception:
            pass
        # #endregion
        if not _es_ejecutado_moreapp(str(datos.get('estado') or '')):
            continue
        codigo = str(datos.get('cliente_codigo') or '').strip()
        if codigo:
            codigos.add(codigo)
    ids_ma = set(
        Cliente.objects.filter(activo=True, numero_cliente__in=list(codigos)).values_list('id', flat=True)
    ) if codigos else set()
    ids = ids_ot | ids_ma
    qs = _filter_clientes(
        _clientes_activos_alarma_qs().filter(id__in=ids).filter(
            Q(estado_stb='PENDIENTE') | Q(estado_sci4='PENDIENTE')
        ),
        filters,
    ).order_by('numero_cliente')
    rows = [_cliente_row(c) for c in qs]
    return CLIENTE_HEADERS, rows


REPORT_CATALOG: Dict[str, Dict[str, Any]] = {
    'clientes_completos': {
        'title': 'Base completa de clientes',
        'description': 'Clientes con trabajo registrado (OT o MoreApp procesado).',
        'supports_date_range': False,
        'supports_tecnico': False,
        'supports_empresa': True,
        'supports_estado': False,
        'supports_tipo': False,
        'supports_comuna': True,
        'runner': report_clientes_completos,
    },
    'clientes_ejecutados': {
        'title': 'Clientes ejecutados',
        'description': 'Clientes con OT ejecutada/validada o visita MoreApp en estado EJECUTADO.',
        'supports_date_range': True,
        'supports_tecnico': True,
        'supports_empresa': True,
        'supports_estado': True,
        'supports_tipo': True,
        'supports_comuna': True,
        'runner': report_clientes_ejecutados,
    },
    'clientes_pendientes': {
        'title': 'Clientes pendientes',
        'description': 'Clientes con OT, revisión MoreApp o tarea MoreApp aún abierta.',
        'supports_date_range': False,
        'supports_tecnico': False,
        'supports_empresa': True,
        'supports_estado': False,
        'supports_tipo': False,
        'supports_comuna': True,
        'runner': report_clientes_pendientes,
    },
    'ot_cerradas_sin_ejecutar': {
        'title': 'Órdenes cerradas sin ejecutar',
        'description': 'OT anuladas sin fecha de inicio de ejecución.',
        'supports_date_range': True,
        'supports_tecnico': True,
        'supports_empresa': True,
        'supports_estado': True,
        'supports_tipo': True,
        'supports_comuna': True,
        'runner': report_ot_cerradas_sin_ejecutar,
    },
    'trabajos_por_fecha': {
        'title': 'Trabajos por rango de fechas',
        'description': 'Detalle de OT en el período (por defecto solo ejecutadas).',
        'supports_date_range': True,
        'supports_tecnico': True,
        'supports_empresa': True,
        'supports_estado': True,
        'supports_tipo': True,
        'supports_comuna': True,
        'runner': report_trabajos_por_fecha,
    },
    'trabajos_por_tecnico': {
        'title': 'Trabajos por técnico',
        'description': 'Resumen de productividad por técnico.',
        'supports_date_range': True,
        'supports_tecnico': True,
        'supports_empresa': True,
        'supports_estado': True,
        'supports_tipo': True,
        'supports_comuna': True,
        'runner': report_trabajos_por_tecnico,
    },
    'trabajos_por_empresa': {
        'title': 'Trabajos por empresa',
        'description': 'Resumen de OT agrupadas por empresa del cliente.',
        'supports_date_range': True,
        'supports_tecnico': True,
        'supports_empresa': True,
        'supports_estado': True,
        'supports_tipo': True,
        'supports_comuna': True,
        'runner': report_trabajos_por_empresa,
    },
    'trabajos_pendientes_causa': {
        'title': 'Trabajos pendientes por causa',
        'description': 'Agrupación por tipo/estado de OT e incidencias MoreApp (diagnóstico).',
        'supports_date_range': True,
        'supports_tecnico': True,
        'supports_empresa': True,
        'supports_estado': True,
        'supports_tipo': True,
        'supports_comuna': True,
        'runner': report_trabajos_pendientes_por_causa,
    },
    'trabajos_diarios': {
        'title': 'Cantidad de trabajos diarios',
        'description': 'OT y visitas MoreApp creadas/ejecutadas por día.',
        'supports_date_range': True,
        'supports_tecnico': True,
        'supports_empresa': True,
        'supports_estado': True,
        'supports_tipo': True,
        'supports_comuna': True,
        'runner': report_trabajos_diarios,
    },
    'resultado_diario_tecnico': {
        'title': 'Resultado diario por técnico',
        'description': 'Ejecutadas y pendientes por técnico y fecha.',
        'supports_date_range': True,
        'supports_tecnico': True,
        'supports_empresa': True,
        'supports_estado': True,
        'supports_tipo': True,
        'supports_comuna': True,
        'runner': report_resultado_diario_tecnico,
    },
    'clientes_reincidentes': {
        'title': 'Clientes visitados más de 2 veces en 6 meses',
        'description': 'Reincidencia operativa por cliente.',
        'supports_date_range': False,
        'supports_tecnico': False,
        'supports_empresa': True,
        'supports_estado': False,
        'supports_tipo': False,
        'supports_comuna': True,
                'alarm_quality': True,
        'runner': report_clientes_reincidentes,
    },
    'clientes_ip_duplicada': {
        'title': 'Clientes con IP repetida',
        'description': 'Fichas activas que comparten la misma IP (problema de calidad de datos).',
        'supports_date_range': False,
        'supports_tecnico': False,
        'supports_empresa': True,
        'supports_estado': False,
        'supports_tipo': False,
        'supports_comuna': True,
        'alarm_quality': True,
        'runner': report_clientes_ip_duplicada,
    },
    'clientes_medidor_duplicado': {
        'title': 'Clientes con medidor repetido',
        'description': 'Fichas activas que comparten la misma serie de medidor.',
        'supports_date_range': False,
        'supports_tecnico': False,
        'supports_empresa': True,
        'supports_estado': False,
        'supports_tipo': False,
        'supports_comuna': True,
        'alarm_quality': True,
        'runner': report_clientes_medidor_duplicado,
    },
    'clientes_pendientes_stb': {
        'title': 'Clientes pendientes de actualización STB',
        'description': 'Clientes que aún no están actualizados en StarBeat.',
        'supports_date_range': False,
        'supports_tecnico': False,
        'supports_empresa': True,
        'supports_estado': False,
        'supports_tipo': False,
        'supports_comuna': True,
                'alarm_quality': True,
        'runner': report_clientes_pendientes_stb,
    },
    'clientes_pendientes_sci4': {
        'title': 'Clientes pendientes de actualización SCi4',
        'description': 'Clientes que aún no están actualizados en SCi4.',
        'supports_date_range': False,
        'supports_tecnico': False,
        'supports_empresa': True,
        'supports_estado': False,
        'supports_tipo': False,
        'supports_comuna': True,
                'alarm_quality': True,
        'runner': report_clientes_pendientes_sci4,
    },
    'clientes_disciplina_mercado': {
        'title': 'Clientes derivados a Disciplina de Mercado',
        'description': 'Casos marcados para seguimiento con Disciplina de Mercado.',
        'supports_date_range': False,
        'supports_tecnico': False,
        'supports_empresa': True,
        'supports_estado': False,
        'supports_tipo': False,
        'supports_comuna': True,
                'alarm_quality': True,
        'runner': report_clientes_disciplina_mercado,
    },
    'clientes_sin_comunicacion': {
        'title': 'Clientes sin comunicación',
        'description': 'Clientes cuya telemetría no reporta comunicación activa.',
        'supports_date_range': False,
        'supports_tecnico': False,
        'supports_empresa': True,
        'supports_estado': False,
        'supports_tipo': False,
        'supports_comuna': True,
                'alarm_quality': True,
        'runner': report_clientes_sin_comunicacion,
    },
    'clientes_sin_suministro': {
        'title': 'Clientes sin suministro',
        'description': 'Clientes sin tipo de suministro registrado o con indicio en notas operativas.',
        'supports_date_range': False,
        'supports_tecnico': False,
        'supports_empresa': True,
        'supports_estado': False,
        'supports_tipo': False,
        'supports_comuna': True,
                'alarm_quality': True,
        'runner': report_clientes_sin_suministro,
    },
    'clientes_sin_medidor': {
        'title': 'Clientes sin medidor',
        'description': 'Clientes sin serie de medidor o marcados como sin medidor en telemetría.',
        'supports_date_range': False,
        'supports_tecnico': False,
        'supports_empresa': True,
        'supports_estado': False,
        'supports_tipo': False,
        'supports_comuna': True,
                'alarm_quality': True,
        'runner': report_clientes_sin_medidor,
    },
    'clientes_sim_sin_datos': {
        'title': 'Clientes con SIM sin datos',
        'description': 'Clientes cuya SIM está marcada sin plan de datos.',
        'supports_date_range': False,
        'supports_tecnico': False,
        'supports_empresa': True,
        'supports_estado': False,
        'supports_tipo': False,
        'supports_comuna': True,
                'alarm_quality': True,
        'runner': report_clientes_sim_sin_datos,
    },
    'clientes_modem_sin_respuesta': {
        'title': 'Clientes con módem sin respuesta',
        'description': 'Clientes con indicios de módem sin respuesta o telemetría caída con módem informado.',
        'supports_date_range': False,
        'supports_tecnico': False,
        'supports_empresa': True,
        'supports_estado': False,
        'supports_tipo': False,
        'supports_comuna': True,
                'alarm_quality': True,
        'runner': report_clientes_modem_sin_respuesta,
    },
    'clientes_medidor_terreno_distinto': {
        'title': 'Medidor en terreno distinto al sistema',
        'description': 'Clientes con alerta MoreApp de medidor informado distinto al registrado.',
        'supports_date_range': False,
        'supports_tecnico': False,
        'supports_empresa': True,
        'supports_estado': False,
        'supports_tipo': False,
        'supports_comuna': True,
                'alarm_quality': True,
        'runner': report_clientes_medidor_terreno_distinto,
    },
    'clientes_ejecutado_no_actualizado': {
        'title': 'Ejecutado en terreno, no actualizado en sistema',
        'description': 'Clientes con trabajo ejecutado pero STB o SCi4 aún pendiente.',
        'supports_date_range': False,
        'supports_tecnico': False,
        'supports_empresa': True,
        'supports_estado': False,
        'supports_tipo': False,
        'supports_comuna': True,
                'alarm_quality': True,
        'runner': report_clientes_ejecutado_no_actualizado,
    },
    'clientes_estado_visita': {
        'title': 'Clientes cerrados, deshabitados o sin acceso',
        'description': 'Clientes con visitas no concretadas por acceso o estado del domicilio.',
        'supports_date_range': False,
        'supports_tecnico': False,
        'supports_empresa': True,
        'supports_estado': False,
        'supports_tipo': False,
        'supports_comuna': True,
                'alarm_quality': True,
        'runner': report_clientes_estado_visita,
    },
}


def run_report(slug: str, filters: Dict[str, Any]) -> ReportResult:
    meta = REPORT_CATALOG.get(slug)
    if not meta:
        raise KeyError(f'Reporte no encontrado: {slug}')
    runner: Callable = meta['runner']
    return runner(filters)
