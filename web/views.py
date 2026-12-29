
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.decorators import login_required
from django.shortcuts import render, redirect, get_object_or_404
from django.contrib import messages
from django.http import JsonResponse, HttpResponse
from django.db import models
from inventario.models import MovimientoInventario, MovimientoItem, Ubicacion, Medidor, SimCard, Modem
from django.views.decorators.http import require_POST
from django.conf import settings
from .decorators import admin_or_administrativo

@login_required
@admin_or_administrativo
@require_POST
def inventario_eliminar_view(request, pk):
    """Soft-delete de equipo: oculta en inventario y deja snapshot en movimientos."""
    from web.services.eliminaciones import (
        ENTIDAD_MEDIDOR,
        ENTIDAD_MODEM,
        ENTIDAD_SIM,
        registrar_eliminacion,
    )

    tipo = request.POST.get('tipo', 'medidor')
    motivo = request.POST.get('motivo', '').strip()
    try:
        if tipo == 'medidor':
            equipo = get_object_or_404(Medidor, pk=pk, eliminado=False)
            entidad = ENTIDAD_MEDIDOR
        elif tipo == 'sim':
            equipo = get_object_or_404(SimCard, pk=pk, eliminado=False)
            entidad = ENTIDAD_SIM
        elif tipo == 'modem':
            equipo = get_object_or_404(Modem, pk=pk, eliminado=False)
            entidad = ENTIDAD_MODEM
        else:
            return JsonResponse({'success': False, 'message': 'Tipo de equipo no válido'})

        _, creado = registrar_eliminacion(
            entidad,
            equipo,
            request.user,
            motivo=motivo,
            crear_item_inventario=True,
        )
        if not creado:
            return JsonResponse({'success': False, 'message': 'El equipo ya estaba eliminado'})
        return JsonResponse({
            'success': True,
            'message': f'{tipo.capitalize()} eliminado. Quedó registrado en Movimientos.',
        })
    except Exception as e:
        import traceback
        traceback.print_exc()
        return JsonResponse({'success': False, 'message': f'Error al eliminar: {str(e)}'})


@login_required
@admin_or_administrativo
@require_POST
def inventario_eliminar_masivo_view(request):
    """Soft-delete de la selección: mismos equipos, mismo registro en Movimientos."""
    from web.services.eliminaciones import (
        ENTIDAD_MEDIDOR,
        ENTIDAD_MODEM,
        ENTIDAD_SIM,
        registrar_eliminacion,
    )

    tipo = (request.POST.get('tipo') or 'medidor').strip().lower()
    ids_raw = (request.POST.get('ids') or '').strip()
    if tipo == 'medidor':
        modelo, entidad = Medidor, ENTIDAD_MEDIDOR
    elif tipo == 'sim':
        modelo, entidad = SimCard, ENTIDAD_SIM
    elif tipo == 'modem':
        modelo, entidad = Modem, ENTIDAD_MODEM
    else:
        return JsonResponse({'success': False, 'message': 'Tipo de equipo no válido'})

    ids = [int(x) for x in ids_raw.split(',') if x.strip().isdigit()]
    if not ids:
        return JsonResponse({
            'success': False,
            'message': 'Marca al menos un equipo en la lista antes de continuar.',
        })

    equipos = list(modelo.objects.filter(pk__in=ids, eliminado=False))
    if not equipos:
        return JsonResponse({
            'success': False,
            'message': 'No se encontraron equipos activos para eliminar.',
        })

    motivo = (request.POST.get('motivo') or '').strip()
    eliminados = 0
    try:
        for equipo in equipos:
            _, creado = registrar_eliminacion(
                entidad,
                equipo,
                request.user,
                motivo=motivo,
                crear_item_inventario=True,
            )
            if creado:
                eliminados += 1
    except Exception as e:
        import traceback
        traceback.print_exc()
        return JsonResponse({'success': False, 'message': f'Error al eliminar: {str(e)}'})

    if not eliminados:
        return JsonResponse({'success': False, 'message': 'Los equipos ya estaban eliminados.'})
    return JsonResponse({
        'success': True,
        'eliminados': eliminados,
        'message': f'Se eliminaron {eliminados} equipo(s). Quedaron registrados en Movimientos.',
    })
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.decorators import login_required
from django.shortcuts import render, redirect, get_object_or_404
from django.contrib import messages
from django.http import JsonResponse, HttpResponse
from django.views.decorators.http import require_http_methods
from django.views.decorators.csrf import csrf_exempt
from django.db.models import Q, Count
import json
import ast
import re
import logging
import traceback
import hmac
from io import BytesIO
from datetime import datetime
from urllib.parse import quote_plus, urlencode
from .decorators import role_required, admin_or_administrativo
from inventario.models import Medidor, SimCard, Modem, EstadoInventario, Ubicacion
from clientes.models import Cliente
try:
    from clientes.models import ESTADO_RESTRICCION_CHOICES as _ESTADO_RESTRICCION_CHOICES_MODULO
except ImportError:  # pragma: no cover - compat deploy parcial
    _ESTADO_RESTRICCION_CHOICES_MODULO = None
from importaciones.utils import (
    importar_equipos_excel,
    importar_clientes_excel,
    normalizar_archivo_importacion,
    exportar_equipos_excel,
    exportar_equipos_excel_completo,
    generar_plantilla_inventario,
    tutorial_importacion_inventario,
    exportar_clientes_excel,
    exportar_clientes_excel_completo,
)
from importaciones.models import ImportacionExcel, ImportacionExcelError
from web.services.validators import (
    merge_issues,
    normalize_ip_value,
    validate_ip_duplicate_on_active_clients,
    validate_ip_format,
    validate_ip_port_coherence,
    validate_ip_restricted_status,
    validate_meter_required_fields,
    validate_meter_uniqueness,
    validate_modem_assignment,
    validate_modem_inventory_status,
    validate_restriccion_con_justificacion,
)
from web.services.dashboard_metrics import (
    build_kpis_operacionales_pdf,
    build_kpis_tareas_moreapp,
    build_panel_alarmas_analistas,
    count_clientes_con_ip_duplicada,
    count_clientes_con_medidor_duplicado,
    count_clientes_sin_actualizacion_sci4,
    count_clientes_sin_actualizacion_stb,
)
from web.services.dashboard_moreapp_forms import build_dashboard_formularios_moreapp
from web.services.listado import consulta_sin_pagina, fecha_legible, leer_textos_get, paginar_consulta, parse_fecha_iso
from web.services.audit import AuditEvent, audit_field_changes, register_audit_event

logger = logging.getLogger(__name__)

_ESTADO_RESTRICCION_CHOICES_FALLBACK = [
    ('', 'Sin restricción'),
    ('IP_BLOQUEADA', 'IP bloqueada'),
    ('IP_FUERA_SERVICIO', 'IP fuera de servicio'),
    ('IP_EN_REVISION', 'IP en revisión'),
    ('CERRADO', 'Cerrado'),
    ('DESHABITADO', 'Deshabitado'),
    ('NO_PERMITE', 'No permite acceso'),
]


def _cliente_estado_restriccion_choices():
    """Choices de restricción cliente (compatible con deploys parciales)."""
    choices = getattr(Cliente, 'ESTADO_RESTRICCION_CHOICES', None)
    if choices:
        return choices
    if _ESTADO_RESTRICCION_CHOICES_MODULO:
        return _ESTADO_RESTRICCION_CHOICES_MODULO
    try:
        field = Cliente._meta.get_field('estado_restriccion')
        if getattr(field, 'choices', None):
            return list(field.choices)
    except Exception:
        pass
    return list(_ESTADO_RESTRICCION_CHOICES_FALLBACK)


def _cliente_choice_codes(field_name, fallback=()):
    try:
        field = Cliente._meta.get_field(field_name)
        if getattr(field, 'choices', None):
            return {str(c) for c, _ in field.choices if c != ''}
    except Exception:
        pass
    return {str(c) for c, _ in fallback if c != ''}


def _parse_fecha_registro_cliente(raw):
    """Acepta YYYY-MM-DD o DD/MM/YYYY; vacío → None."""
    from datetime import datetime

    text = (raw or '').strip()
    if not text:
        return None
    for fmt in ('%Y-%m-%d', '%d/%m/%Y', '%d-%m-%Y'):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return False  # inválida


def _ordenes_trabajo_habilitadas():
    return getattr(settings, 'ORDENES_TRABAJO_HABILITADAS', True)


def _extraer_submission_moreapp(observacion: str) -> str:
    """Saca el submission id desde la observación de un movimiento MOREAPP."""
    if not observacion:
        return ''
    match = re.search(r'submission:\s*([a-f0-9]+)', str(observacion), re.IGNORECASE)
    return match.group(1).strip() if match else ''


def _tipo_movimiento_desde_estado(estado_nombre):
    """Mapea un cambio de estado a tipo de Kardex. Sin traslado físico queda AJUSTE."""
    nombre = (estado_nombre or '').strip().lower()
    if 'bodega' in nombre:
        return 'RECEPCION'
    if 'instal' in nombre:
        return 'INSTALACION'
    if 'retir' in nombre or 'baja' in nombre:
        return 'RETIRO'
    if 'repar' in nombre or 'devuel' in nombre:
        return 'DEVOLUCION'
    if 'trayecto' in nombre:
        return 'ENTREGA'
    return 'AJUSTE'


def _obtener_estado_inventario(nombre, descripcion=''):
    estado, _ = EstadoInventario.objects.get_or_create(
        nombre=nombre,
        defaults={'descripcion': descripcion},
    )
    return estado


def _registrar_movimiento_inventario(
    equipo,
    tipo_item,
    usuario,
    observacion,
    tipo_movimiento=None,
    origen=None,
    destino=None,
    cambio_estado=False,
):
    """Registra movimiento en Kardex para cambios de inventario."""
    ubicacion_actual = getattr(equipo, 'ubicacion_actual', None)
    if ubicacion_actual is None:
        ubicacion_actual = Ubicacion.objects.filter(nombre__icontains='Bodega').first()
    if ubicacion_actual is None:
        ubicacion_actual = Ubicacion.objects.create(tipo='BODEGA_DELCO', nombre='Bodega Principal')

    origen_mov = origen or ubicacion_actual
    destino_mov = destino or ubicacion_actual

    if not tipo_movimiento:
        if cambio_estado:
            estado_nombre = equipo.estado_inventario.nombre if getattr(equipo, 'estado_inventario', None) else ''
            tipo_movimiento = _tipo_movimiento_desde_estado(estado_nombre)
        else:
            tipo_movimiento = 'CORRECCION'

    movimiento = MovimientoInventario.objects.create(
        tipo=tipo_movimiento,
        origen=origen_mov,
        destino=destino_mov,
        responsable=usuario,
        observacion=observacion,
    )

    item_kwargs = {
        'movimiento': movimiento,
        'tipo_equipo': tipo_item,
        'cantidad': 1,
    }
    if tipo_item == 'MEDIDOR':
        item_kwargs['medidor'] = equipo
    elif tipo_item == 'SIM':
        item_kwargs['simcard'] = equipo
    elif tipo_item == 'MODEM':
        item_kwargs['modem'] = equipo

    MovimientoItem.objects.create(**item_kwargs)


def _responsable_cambio(antes_id, antes_otro, nuevo, manual):
    """True solo si el responsable guardado es distinto del que ya tenía el equipo."""
    if not (nuevo or manual):
        return False
    nuevo_id = getattr(nuevo, 'pk', None)
    return nuevo_id != antes_id or (manual or '') != (antes_otro or '')


def _aplicar_llegada_bodega(equipo, tipo, estado_previo_id):
    """Al pasar a un estado de bodega el equipo deja de estar a cargo de alguien y vuelve a una bodega física.

    Devuelve la ubicación de origen cuando hubo traslado (para el Kardex).
    """
    estado = getattr(equipo, 'estado_inventario', None)
    if not estado or estado.id == estado_previo_id or 'bodega' not in (estado.nombre or '').lower():
        return None
    origen = None
    ubicacion_previa = getattr(equipo, 'ubicacion_actual', None)
    if getattr(ubicacion_previa, 'tipo', '') not in ('BODEGA_DELCO', 'BODEGA_CONTRATISTA'):
        origen = ubicacion_previa
        equipo.ubicacion_actual = (
            Ubicacion.objects.filter(nombre__iexact='Bodega Principal').first()
            or Ubicacion.objects.create(tipo='BODEGA_DELCO', nombre='Bodega Principal')
        )
    equipo.en_custodia_de = None
    if tipo != 'sim':
        equipo.entregado_a = None
    equipo.entregado_a_otro = ''
    return origen


def _alinear_cliente_con_medidor(medidor):
    """Si el inventario asigna un medidor, la ficha lo muestra cuando aún no tiene otro."""
    cliente = medidor.cliente
    if cliente is None:
        Cliente.objects.filter(medidor_actual=medidor).update(medidor_actual=None)
        return
    campos = []
    if not cliente.medidor_actual_id or cliente.medidor_actual_id == medidor.pk:
        if cliente.medidor_actual_id != medidor.pk:
            cliente.medidor_actual = medidor
            campos.append('medidor_actual')
        if not (cliente.meter_serial_n_1 or '').strip() and medidor.serie:
            cliente.meter_serial_n_1 = medidor.serie
            campos.append('meter_serial_n_1')
    if campos:
        cliente.save(update_fields=campos)


def _vincular_medidor_de_ficha(cliente, medidor):
    """El medidor del inventario queda apuntando a la ficha que lo declara."""
    anterior_id = cliente.medidor_actual_id
    if medidor is not None and medidor.cliente_id != cliente.pk:
        medidor.cliente = cliente
        medidor.save(update_fields=['cliente'])
    if anterior_id and (medidor is None or anterior_id != medidor.pk):
        Medidor.objects.filter(pk=anterior_id, cliente_id=cliente.pk).update(cliente=None)


def _consumir_aviso_export_reportes(request):
    """Muestra aviso pendiente de export PDF→Excel (la descarga no renderiza HTML)."""
    aviso = request.session.pop('reportes_aviso_export', None)
    if aviso:
        messages.warning(request, aviso)


def login_view(request):
    """Autenticación de usuarios con RUT"""
    if request.user.is_authenticated:
        return redirect('dashboard')

    if request.method == "POST":
        rut = (request.POST.get("username") or "").strip().upper()
        password = request.POST.get("password")
        compacto = rut.replace('.', '').replace(' ', '')
        cuerpo = compacto.replace('-', '')
        formas = {rut, compacto, cuerpo}
        if len(cuerpo) >= 2:
            formas.add(cuerpo[:-1] + '-' + cuerpo[-1])
        from usuarios.models import Usuario
        try:
            candidatos = {
                (usuario.rut or '').upper(): usuario
                for usuario in Usuario.objects.filter(rut__in=list(formas))
            }
            usuario = next((candidatos[forma] for forma in formas if forma in candidatos), None)
            if not usuario:
                messages.error(request, "RUT no encontrado en el sistema.")
            else:
                user = authenticate(request, username=usuario.rut, password=password)
                if user is not None:
                    login(request, user)
                    request.session.cycle_key()
                    request.session['auth_login_ts'] = int(datetime.now().timestamp())
                    request.session.set_expiry(int(getattr(settings, 'ABSOLUTE_SESSION_TIMEOUT_SECONDS', 28800)))
                    messages.success(request, f"Bienvenido {usuario.nombre_interno}!")
                    return redirect('dashboard')
                messages.error(request, "Contraseña incorrecta.")
        except Exception as e:
            messages.error(request, f"Error: {str(e)}")

    return render(request, "auth/login.html")


def logout_view(request):
    """Cierre de sesión"""
    logout(request)
    return redirect('login')


@login_required
def dashboard_view(request):
    """Dashboard principal - redirige según rol"""
    _consumir_aviso_export_reportes(request)

    rol = request.user.rol
    if rol == 'PREVENCIONISTA':
        return redirect('prevencion:panel')
    context = {
        'rol': rol,
        'usuario': request.user,
        'ordenes_habilitadas': _ordenes_trabajo_habilitadas(),
    }
    
    # ADMIN y ADMINISTRATIVO: solo MySQL al abrir (sync/receptor fuera de Passenger).
    if rol in ['ADMIN', 'ADMINISTRATIVO']:
        from django.core.cache import cache

        sync_nuevos = cache.get('moreapp:nuevos_aviso')
        if sync_nuevos:
            cache.delete('moreapp:nuevos_aviso')
        if sync_nuevos:
            messages.info(
                request,
                f'LLegaron {sync_nuevos} informe(s) MoreApp nuevos. '
                'Revise la cola de pendientes para validar el trabajo.',
            )

        if _ordenes_trabajo_habilitadas():
            from ordenes_trabajo.models import OrdenTrabajo, IntegracionMoreApp
            from ordenes_trabajo.services import six_month_window_start
            from ordenes_trabajo.utils import contadores_colas_ordenes
            from reportes.services import ESTADOS_PENDIENTES_OT

            ot_qs = OrdenTrabajo.objects.filter(eliminado=False)
            context['total_ordenes'] = ot_qs.count()
            context['ordenes_pendientes'] = ot_qs.filter(estado__in=ESTADOS_PENDIENTES_OT).count()
            # Cerradas = validadas/finalizadas (no confundir con post-MoreApp)
            context['ordenes_completadas'] = ot_qs.filter(
                estado__in={'VALIDADA', 'FINALIZADA', 'REALIZADA'}
            ).count()
            context['ordenes_por_validar'] = ot_qs.filter(
                estado__in={'REALIZADA_PENDIENTE_COMPROBACION', 'PENDIENTE_VALIDACION'}
            ).count()
            context['ordenes_canceladas'] = ot_qs.filter(estado='CANCELADA').count()
            context['ordenes_cerradas_sin_ejecutar'] = ot_qs.filter(
                estado='CANCELADA',
                fecha_inicio_ejecucion__isnull=True,
            ).count()
            context['ot_colas'] = contadores_colas_ordenes(ot_qs)
            context['moreapp_sin_ot'] = IntegracionMoreApp.objects.filter(
                orden__isnull=True,
                eliminado=False,
            ).exclude(estado_sincronizacion__in=('ERROR_JSON', 'ERROR_LECTURA', 'ERROR')).count()
            context['clientes_reincidentes'] = (
                OrdenTrabajo.objects.filter(
                    eliminado=False,
                    fecha_creacion__date__gte=six_month_window_start(),
                )
                .exclude(estado='CANCELADA')
                .values('cliente_id')
                .annotate(visitas=Count('id'))
                .filter(visitas__gt=2)
                .count()
            )
        else:
            context['total_ordenes'] = 0
            context['ordenes_pendientes'] = 0
            context['ordenes_completadas'] = 0
            context['ordenes_por_validar'] = 0
            context['ordenes_canceladas'] = 0
            context['ordenes_cerradas_sin_ejecutar'] = 0
            context['ot_colas'] = {}
            context['moreapp_sin_ot'] = 0
            context['clientes_reincidentes'] = 0

        from web.perf_cache import cache_get_or_set, TTL_CORTO, TTL_MEDIO

        def _alarmas_panel():
            return build_panel_alarmas_analistas()

        alarmas = cache_get_or_set('dashboard:alarmas_analistas', _alarmas_panel, TTL_CORTO)
        context['alarmas_analistas'] = alarmas
        context['alarmas_analistas_activas'] = sum(1 for a in alarmas if int(a.get('count') or 0) > 0)
        context['clientes_ip_duplicada'] = next((a['count'] for a in alarmas if a['key'] == 'ip_duplicada'), 0)
        context['clientes_medidor_duplicado'] = next((a['count'] for a in alarmas if a['key'] == 'medidor_duplicado'), 0)
        context['clientes_pendientes_stb'] = next((a['count'] for a in alarmas if a['key'] == 'pendiente_stb'), 0)
        context['clientes_pendientes_sci4'] = next((a['count'] for a in alarmas if a['key'] == 'pendiente_sci4'), 0)
        context['kpis_operacionales'] = cache_get_or_set(
            'dashboard:kpis_operacionales_pdf',
            build_kpis_operacionales_pdf,
            TTL_CORTO,
        )
        
        # Usuarios
        def _kpis_inventario_dashboard():
            return {
                'usuarios_activos': request.user.__class__.objects.filter(is_active=True).count(),
                'total_tecnicos': request.user.__class__.objects.filter(rol='TECNICO', is_active=True).count(),
                'total_administrativos': request.user.__class__.objects.filter(rol='ADMINISTRATIVO', is_active=True).count(),
                'total_medidores': Medidor.objects.filter(eliminado=False).count(),
                'medidores_bodega': Medidor.objects.filter(eliminado=False, estado_inventario__nombre='En bodega').count(),
                'medidores_instalados': Medidor.objects.filter(eliminado=False, estado_inventario__nombre='Instalado').count(),
                'total_sims': SimCard.objects.filter(eliminado=False).count(),
                'sims_bodega': SimCard.objects.filter(eliminado=False, estado_inventario__nombre='En bodega').count(),
                'sims_instaladas': SimCard.objects.filter(eliminado=False, estado_inventario__nombre='Instalado').count(),
                'total_modems': Modem.objects.filter(eliminado=False).count(),
                'modems_bodega': Modem.objects.filter(eliminado=False, estado_inventario__nombre='En bodega').count(),
                'modems_instalados': Modem.objects.filter(eliminado=False, estado_inventario__nombre='Instalado').count(),
                'total_clientes': (
                    Cliente.objects.filter(activo=True)
                    .exclude(numero_cliente__in=['', '0'])
                    .values('numero_cliente')
                    .distinct()
                    .count()
                ),
                'medidores_por_estado': list(
                    Medidor.objects.filter(eliminado=False).values('estado_inventario__nombre')
                    .annotate(cantidad=Count('id'))
                    .order_by('-cantidad')[:5]
                ),
                'sims_por_estado': list(
                    SimCard.objects.filter(eliminado=False).values('estado_inventario__nombre')
                    .annotate(cantidad=Count('id'))
                    .order_by('-cantidad')[:5]
                ),
                'modems_por_estado': list(
                    Modem.objects.filter(eliminado=False).values('estado_inventario__nombre')
                    .annotate(cantidad=Count('id'))
                    .order_by('-cantidad')[:5]
                ),
                'movimientos_tipo_breakdown': list(
                    MovimientoInventario.objects.values('tipo')
                    .annotate(c=Count('id'))
                    .order_by('-c')
                ),
                'movimientos_origen_breakdown': list(
                    MovimientoInventario.objects.values('origen_sistema')
                    .annotate(c=Count('id'))
                    .order_by('-c')
                ),
            }

        inv = cache_get_or_set('dashboard:admin_inv_kpis', _kpis_inventario_dashboard, TTL_CORTO)
        context.update(inv)

        # Calcular porcentajes para barras de progreso (evitar división por cero)
        context['medidores_instalados_pct'] = round((context['medidores_instalados'] / context['total_medidores'] * 100) if context['total_medidores'] > 0 else 0)
        context['medidores_bodega_pct'] = round((context['medidores_bodega'] / context['total_medidores'] * 100) if context['total_medidores'] > 0 else 0)
        
        context['sims_instaladas_pct'] = round((context['sims_instaladas'] / context['total_sims'] * 100) if context['total_sims'] > 0 else 0)
        context['sims_bodega_pct'] = round((context['sims_bodega'] / context['total_sims'] * 100) if context['total_sims'] > 0 else 0)
        
        context['modems_instalados_pct'] = round((context['modems_instalados'] / context['total_modems'] * 100) if context['total_modems'] > 0 else 0)
        context['modems_bodega_pct'] = round((context['modems_bodega'] / context['total_modems'] * 100) if context['total_modems'] > 0 else 0)
        
        # Movimientos de inventario (últimos 7 días)
        from datetime import timedelta
        from django.utils import timezone
        ahora = timezone.now()
        fecha_hace_7_dias = ahora - timedelta(days=7)

        context['movimientos_recientes'] = MovimientoInventario.objects.filter(
            fecha_hora__gte=fecha_hace_7_dias
        ).count()
        context['movimientos_hoy'] = MovimientoInventario.objects.filter(
            fecha_hora__date=timezone.localdate()
        ).count()

        # Indicadores operativos (Puntos 6 y 11) — mismos criterios que el banner/badge
        try:
            from ordenes_trabajo.models import IntegracionMoreApp
            from web.moreapp_avisos import _conteos_globales_aviso

            aviso_conteos = _conteos_globales_aviso(request.user)
            context['moreapp_pendientes'] = int(aviso_conteos.get('pendientes') or 0)
            context['moreapp_con_advertencia'] = int(aviso_conteos.get('advertencias') or 0)
            # Envejecimiento: registros con revisión pendiente > 7 días (Punto 11)
            from web.validacion_informes import excluir_historicos_tardios

            umbral_7d = ahora - timedelta(days=7)
            from web.validacion_asignacion import filtrar_informes_por_validacion

            context['moreapp_envejecidos'] = excluir_historicos_tardios(
                filtrar_informes_por_validacion(
                    IntegracionMoreApp.objects.filter(
                        estado_revision__in=('PENDIENTE', 'CON_ADVERTENCIA'),
                        eliminado=False,
                        fecha_recepcion__lt=umbral_7d,
                    ),
                    request.user,
                )
            ).count()
            context['kpis_tareas_moreapp'] = build_kpis_tareas_moreapp()
        except Exception:
            context['moreapp_pendientes'] = 0
            context['moreapp_con_advertencia'] = 0
            context['moreapp_envejecidos'] = 0
            context['kpis_tareas_moreapp'] = {}
        try:
            from web.services.dashboard_moreapp_forms import charts_dashboard_rapidos

            charts, _charts_pendiente = charts_dashboard_rapidos()
            context['moreapp_form_charts'] = charts
        except Exception:
            context['moreapp_form_charts'] = {
                'por_formulario': [],
                'telemetria_estado': [],
                'telemetria_diagnostico': [],
                'telemetria_muestra': 0,
                'telemetria_total': 0,
                'efectividad_pct': None,
                'telemetria_conteo_completo': False,
                'telemetria_diag_completo': False,
                'error': '',
            }

        return render(request, 'dashboards/admin_dashboard.html', context)
    elif rol == 'TECNICO':
        from ordenes_trabajo.models import OrdenTrabajo
        mis_ordenes_qs = OrdenTrabajo.objects.filter(
            tecnico_responsable=request.user,
            eliminado=False,
        )
        context['mis_ordenes'] = mis_ordenes_qs.order_by('-fecha_creacion')[:10]
        context['mis_ordenes_total'] = mis_ordenes_qs.count()
        context['en_ejecucion'] = mis_ordenes_qs.filter(estado='EN_EJECUCION').count()
        context['finalizadas'] = mis_ordenes_qs.filter(
            estado__in={'REALIZADA', 'VALIDADA', 'FINALIZADA'}
        ).count()
        return render(request, 'dashboards/tecnico_dashboard.html', context)
    
    # GERENCIA: KPIs y reportes
    elif rol == 'GERENCIA':
        from ordenes_trabajo.models import OrdenTrabajo
        total = OrdenTrabajo.objects.filter(eliminado=False).count()
        finalizadas = OrdenTrabajo.objects.filter(
            eliminado=False,
            estado__in={'REALIZADA', 'VALIDADA', 'FINALIZADA'}
        ).count()
        context['ordenes_finalizadas'] = finalizadas
        context['tasa_cumplimiento'] = f'{round((finalizadas / total) * 100) if total else 0}%'
        context['clientes_ip_duplicada'] = count_clientes_con_ip_duplicada()
        context['clientes_medidor_duplicado'] = count_clientes_con_medidor_duplicado()
        return render(request, 'dashboards/gerencia_dashboard.html', context)
    
    # AUDITOR: Auditoría y logs
    elif rol == 'AUDITOR':
        from ordenes_trabajo.models import OrdenTrabajo
        context['ultimas_ordenes'] = OrdenTrabajo.objects.filter(
            eliminado=False,
        ).select_related(
            'cliente', 'tecnico_responsable'
        ).order_by('-fecha_creacion')[:20]
        context['clientes_ip_duplicada'] = count_clientes_con_ip_duplicada()
        context['clientes_medidor_duplicado'] = count_clientes_con_medidor_duplicado()
        return render(request, 'dashboards/auditor_dashboard.html', context)
    
    # Default
    return render(request, 'dashboard.html', context)


# ========== VISTAS OPERATIVAS (Puntos 2, 8, 9, 11) ==========

def _contadores_pendientes_moreapp(usuario=None):
    """Contadores de la cola operativa MoreApp en una sola consulta."""
    from datetime import timedelta
    from django.db.models import Count, Q
    from django.utils import timezone
    from ordenes_trabajo.models import IntegracionMoreApp
    from web.validacion_informes import resumen_cola_operativa
    from web.validacion_asignacion import filtrar_informes_por_validacion

    umbral_7d = timezone.now() - timedelta(days=7)
    abiertos_estados = ('PENDIENTE', 'CON_ADVERTENCIA')
    base = IntegracionMoreApp.objects.filter(eliminado=False).aggregate(
        REVISADO=Count('id', filter=Q(estado_revision='REVISADO')),
        DESCARTADO=Count('id', filter=Q(estado_revision='DESCARTADO')),
        CRITICA=Count('id', filter=Q(
            descripcion_alerta__icontains='ALERTA_CRITICA',
            estado_revision__in=abiertos_estados,
        )),
    )
    if usuario is not None:
        base['REVISADO'] = filtrar_informes_por_validacion(
            IntegracionMoreApp.objects.filter(eliminado=False, estado_revision='REVISADO'),
            usuario,
        ).count()
    abiertos = IntegracionMoreApp.objects.filter(
        eliminado=False,
        estado_revision__in=abiertos_estados,
    )
    if usuario is not None:
        abiertos = filtrar_informes_por_validacion(abiertos, usuario)
    resumen = resumen_cola_operativa(abiertos)
    base.update({
        'PENDIENTE': resumen['PENDIENTE'],
        'CON_ADVERTENCIA': resumen['CON_ADVERTENCIA'],
        'envejecidos': resumen['envejecidos'],
        'historicos': resumen['historicos'],
        'llegaron_hoy': resumen['llegaron_hoy'],
        'por_validar': resumen['por_validar'],
        'historicos_ids': resumen['historicos_ids'],
        'umbral_7d': umbral_7d,
    })
    return base


def _destino_moreapp_interno(valor, default):
    """Acepta solo volver a la cola de validación o al detalle/listado MoreApp."""
    from urllib.parse import urlsplit
    import re

    texto = (valor or '').strip()
    if not texto or any(ch in texto for ch in ('\r', '\n', '\\')):
        return default
    partes = urlsplit(texto)
    if partes.scheme or partes.netloc:
        return default
    path = partes.path or ''
    if not path.startswith('/'):
        return default
    permitidas = {
        '/operacional/validacion-moreapp',
        '/reportes/moreapp',
    }
    detalle = re.compile(r'^/reportes/moreapp/\d+/?$')
    normal = path.rstrip('/') or '/'
    if normal not in permitidas and not detalle.match(path):
        return default
    consulta = f'?{partes.query}' if partes.query else ''
    return path + consulta


def _textos_busqueda_moreapp(validados):
    """{id: (texto de la fila sin tildes, id de MoreApp)}. En caché corta; la clave cambia al llegar o validar informes."""
    from django.core.cache import cache
    from django.db.models import Count, Max
    from integraciones.reader import cliente_visible_desde_informe
    from ordenes_trabajo.models import IntegracionMoreApp
    from web.informe_revision import texto_para_lista

    base = IntegracionMoreApp.objects.filter(
        eliminado=False,
        estado_revision__in=('REVISADO',) if validados else ('PENDIENTE', 'CON_ADVERTENCIA'),
    )
    marca = base.aggregate(n=Count('pk'), ultimo=Max('pk'), proceso=Max('fecha_procesamiento'))
    proceso = marca['proceso'].timestamp() if marca['proceso'] else 0
    clave = 'moreapp_busqueda:%d:%s:%s:%s' % (bool(validados), marca['n'], marca['ultimo'], int(proceso))
    textos = cache.get(clave)
    if textos is None:
        textos = {}
        for reg in base.only(
            'id', 'nombre_formulario', 'moreapp_submission_id', 'numero_correlativo', 'revisado_nombre',
            'descripcion_alerta', 'datos_procesados', 'datos_recibidos',
        ).iterator(chunk_size=200):
            codigo, nombre = cliente_visible_desde_informe(reg)
            fila = _texto_sin_acentos(' '.join((
                reg.nombre_formulario or '',
                '#%s' % (reg.numero_correlativo or reg.pk), codigo, nombre,
                _tecnico_visible_moreapp(reg), reg.revisado_nombre or '', texto_para_lista(reg),
            )))
            textos[reg.pk] = (fila, (reg.moreapp_submission_id or '').casefold())
        cache.set(clave, textos, 120)
    return textos


def _buscar_informes_moreapp(qs, texto, validados=False):
    """Búsqueda rápida: cada palabra debe aparecer en la fila. No distingue tildes ni mayúsculas."""
    palabras = _texto_sin_acentos(texto).split()[:6]
    if not palabras:
        return qs
    # El id de MoreApp no se ve en la lista: solo cuenta si se pega completo o casi.
    return qs.filter(pk__in=[
        pk for pk, (fila, envio) in _textos_busqueda_moreapp(validados).items()
        if all(palabra in fila or (len(palabra) >= 8 and palabra in envio) for palabra in palabras)
    ])


def _preparar_filas_validacion(registros, umbral_7d):
    """Datos visibles de cada fila de la cola."""
    from integraciones.reader import cliente_visible_desde_informe
    from web.informe_revision import texto_para_lista
    from web.validacion_informes import es_historico_tardio, fecha_envio_moreapp

    for reg in registros:
        codigo, nombre = cliente_visible_desde_informe(reg)
        reg.cliente_codigo_visible = codigo
        reg.cliente_visible = nombre or codigo
        reg.fecha_envio = fecha_envio_moreapp(reg)
        reg.tecnico_visible = _tecnico_visible_moreapp(reg)
        reg.historico_tardio = es_historico_tardio(reg)
        reg.envejecido = bool(
            reg.estado_revision in ('PENDIENTE', 'CON_ADVERTENCIA')
            and reg.fecha_recepcion
            and reg.fecha_recepcion < umbral_7d
            and not reg.historico_tardio
        )
        reg.alerta_preview = texto_para_lista(reg)


@role_required(['ADMIN', 'ADMINISTRATIVO'])
def validacion_moreapp_view(request):
    """Cola de informes MoreApp que un administrativo todavía no valida."""
    from datetime import timedelta
    from django.utils import timezone
    from ordenes_trabajo.models import IntegracionMoreApp
    from web.moreapp_avisos import marcar_aviso_moreapp_visto

    marcar_aviso_moreapp_visto(request)
    # La tirada API vive en /validacion-moreapp/sync/ (poll + Traer ahora).
    # No lanzar background aquí: pelea el lock con /sync/ y en Passenger el hilo muere.
    from web.moreapp_avisos import (
        invalidar_caches_aviso_moreapp,
        reclasificar_informes_si_corresponde,
    )

    if reclasificar_informes_si_corresponde():
        invalidar_caches_aviso_moreapp()

    from web.validacion_informes import (
        aplicar_filtros_llegada,
        filtrar_solo_historicos_tardios,
        ordenar_por_llegada,
    )

    textos = leer_textos_get(
        request,
        ("cola", "q", "formulario", "tecnico", "cliente", "fecha_desde", "fecha_hasta", "periodo", "orden", "revisado"),
        ("cola", "orden", "periodo"),
    )
    cola = textos["cola"]
    if cola not in ('pendientes', 'advertencia', 'envejecidos', 'validados', 'historicos', 'todos'):
        cola = ''
    buscar = textos["q"]
    formulario = textos["formulario"]
    tecnico = textos["tecnico"]
    cliente = textos["cliente"]
    revisado = textos["revisado"]
    fecha_desde = textos["fecha_desde"]
    fecha_hasta = textos["fecha_hasta"]
    periodo = textos["periodo"] if textos["periodo"] in ("1", "7", "30") else ""
    orden = textos["orden"] if textos["orden"] in ("recientes", "antiguos") else "recientes"
    umbral_7d = timezone.now() - timedelta(days=7)
    abiertos = IntegracionMoreApp.objects.filter(
        eliminado=False,
        estado_revision__in=('PENDIENTE', 'CON_ADVERTENCIA'),
    )
    from web.validacion_asignacion import filtrar_informes_por_validacion

    contadores = _contadores_pendientes_moreapp(request.user)
    historicos_ids = contadores.get('historicos_ids') or []
    abiertos = filtrar_informes_por_validacion(abiertos, request.user)

    if cola == 'validados':
        qs = IntegracionMoreApp.objects.filter(
            eliminado=False,
            estado_revision='REVISADO',
        )
        qs = filtrar_informes_por_validacion(qs, request.user)
        qs = ordenar_por_llegada(qs, orden, validados=True)
    else:
        qs = abiertos
        if cola == 'historicos':
            qs = filtrar_solo_historicos_tardios(qs)
        elif cola != 'todos':
            if historicos_ids:
                qs = qs.exclude(pk__in=historicos_ids)
        qs = ordenar_por_llegada(qs, orden)
        if cola == 'pendientes':
            qs = qs.filter(estado_revision='PENDIENTE')
        elif cola == 'advertencia':
            qs = qs.filter(estado_revision='CON_ADVERTENCIA')
        elif cola == 'envejecidos':
            qs = qs.filter(
                estado_revision__in=('PENDIENTE', 'CON_ADVERTENCIA'),
                fecha_recepcion__lt=umbral_7d,
            )
    if buscar:
        qs = _buscar_informes_moreapp(qs, buscar, validados=cola == 'validados')
    if formulario:
        if IntegracionMoreApp.objects.filter(eliminado=False, nombre_formulario__iexact=formulario).exists():
            qs = qs.filter(
                Q(nombre_formulario__iexact=formulario)
                | Q(nombre_formulario__istartswith=formulario + " -")
                | Q(nombre_formulario__istartswith=formulario + " ")
            )
        else:
            qs = qs.filter(nombre_formulario__icontains=formulario)
    if tecnico:
        from usuarios.models import Usuario

        consulta_tecnico = (
            Q(datos_procesados__tecnico_responsable__icontains=tecnico)
            | Q(datos_procesados__tecnico_certelec__icontains=tecnico)
        )
        textos_tecnico = [tecnico]
        personas = Usuario.objects.filter(is_active=True).filter(
            Q(nombre_interno__icontains=tecnico)
            | Q(nombre__icontains=tecnico)
            | Q(apellido__icontains=tecnico)
        )[:20]
        for persona in personas:
            completo = " ".join(filter(None, [persona.nombre, persona.apellido])).strip()
            for texto in (persona.nombre_interno, completo):
                if texto:
                    textos_tecnico.append(texto)
                    consulta_tecnico |= Q(datos_procesados__tecnico_responsable__icontains=texto)
        ids_tecnico = _ids_por_tecnico_visible(qs, textos_tecnico)
        qs = qs.filter(consulta_tecnico | Q(pk__in=ids_tecnico))
    if cliente:
        # Solo campos del informe MoreApp (incl. NROCLIENTE en data.buscar).
        qs_antes_cliente = qs
        qs = qs.filter(
            Q(datos_procesados__cliente_nombre__icontains=cliente)
            | Q(datos_procesados__cliente_codigo__icontains=cliente)
            | Q(datos_procesados__cliente_comuna__icontains=cliente)
            | Q(datos_recibidos__data__buscar__NROCLIENTE__icontains=cliente)
            | Q(datos_recibidos__data__clienteParaMantenimiento__NROCLIENTE__icontains=cliente)
            | Q(datos_recibidos__data__buscarCliente__CLIENTE1__icontains=cliente)
            | Q(datos_recibidos__data__cliente__icontains=cliente)
        )
        # #region agent log
        try:
            import json as _dbg_json, time as _dbg_time
            _en_filtro = set(qs.values_list('pk', flat=True)[:5000])
            _con_bloque = set(qs_antes_cliente.filter(
                Q(datos_recibidos__data__Buscar_cliente__NROCLIENTE__icontains=cliente)
            ).values_list('pk', flat=True)[:5000])
            open(r'c:\Users\DelcoChile TI\Desktop\APPS PROG\DELCO_INVT\.cursor\debug-7618a8.log', 'a', encoding='utf-8').write(_dbg_json.dumps({'sessionId': '7618a8', 'hypothesisId': 'F', 'location': 'web/views.py:validacion cliente', 'message': 'filtro de cliente sin Buscar_cliente', 'data': {'coincidencias_filtro_actual': len(_en_filtro), 'con_Buscar_cliente': len(_con_bloque), 'omitidos_por_filtro': len(_con_bloque - _en_filtro)}, 'timestamp': int(_dbg_time.time() * 1000)}) + '\n')
        except Exception:
            pass
        # #endregion
    if revisado:
        qs = qs.filter(revisado_nombre__icontains=revisado)
    qs = aplicar_filtros_llegada(
        qs,
        fecha_desde=fecha_desde,
        fecha_hasta=fecha_hasta,
        periodo=periodo,
    )
    if cola == 'validados':
        qs = ordenar_por_llegada(qs, orden, validados=True)
    else:
        qs = ordenar_por_llegada(qs, orden)

    page_obj, per_page = paginar_consulta(request, qs)
    registros = list(page_obj.object_list)
    _preparar_filas_validacion(registros, umbral_7d)
    query_params = consulta_sin_pagina(request.GET)
    query_params.pop('parcial', None)
    hay_filtros = bool(
        cola or buscar or formulario or tecnico or cliente or revisado
        or fecha_desde or fecha_hasta or periodo or (orden and orden != "recientes")
    )
    volver_a = request.path + ('?' + query_params.urlencode() if query_params else '')

    # Buscador y scroll: solo las filas, sin armar las opciones de los filtros.
    if request.GET.get('parcial') == 'filas':
        from django.template.loader import render_to_string

        return JsonResponse({
            'html': render_to_string('operacional/_filas_validacion.html', {
                'registros': registros, 'cola': cola, 'buscar': buscar,
                'hay_filtros': hay_filtros, 'volver_a': volver_a,
            }, request=request),
            'has_next': page_obj.has_next(),
            'hasta': page_obj.end_index(),
            'total': page_obj.paginator.count,
        })

    base_formularios = IntegracionMoreApp.objects.filter(eliminado=False).exclude(nombre_formulario="")
    if cola == "validados":
        base_formularios = base_formularios.filter(estado_revision="REVISADO")
    else:
        base_formularios = base_formularios.filter(estado_revision__in=("PENDIENTE", "CON_ADVERTENCIA"))
    base_formularios = filtrar_informes_por_validacion(base_formularios, request.user)
    formularios_filtro = list(
        base_formularios.values_list("nombre_formulario", flat=True)
        .distinct()
        .order_by("nombre_formulario")
    )
    from web.services.listado import agregar_opcion_unica, pastilla_filtro, quitar_de_consulta

    tecnicos_filtro = []
    vistos_tecnicos = set()
    from usuarios.models import Usuario

    for interno, nombre, apellido in Usuario.objects.filter(
        rol="TECNICO", is_active=True
    ).order_by("nombre_interno").values_list("nombre_interno", "nombre", "apellido"):
        agregar_opcion_unica(tecnicos_filtro, vistos_tecnicos, interno)
        agregar_opcion_unica(
            tecnicos_filtro,
            vistos_tecnicos,
            " ".join(part for part in (nombre, apellido) if part).strip(),
        )
    for campo in ("datos_procesados__tecnico_responsable", "datos_procesados__tecnico_certelec"):
        for nombre in base_formularios.values_list(campo, flat=True).distinct().iterator():
            if isinstance(nombre, str):
                agregar_opcion_unica(tecnicos_filtro, vistos_tecnicos, nombre)
    for reg in base_formularios.only("datos_procesados", "datos_recibidos").iterator(chunk_size=200):
        datos = reg.datos_procesados if isinstance(reg.datos_procesados, dict) else {}
        if str(datos.get("tecnico_responsable") or "").strip():
            continue
        agregar_opcion_unica(tecnicos_filtro, vistos_tecnicos, _tecnico_visible_moreapp(reg))
    tecnicos_filtro.sort(key=lambda item: item.casefold())

    clientes_filtro = []
    vistos_clientes = set()
    # Una sola pasada: codigo/nombre procesados + NROCLIENTE del formulario.
    for fila in base_formularios.values_list(
        "datos_procesados__cliente_codigo",
        "datos_procesados__cliente_nombre",
        "datos_recibidos__data__buscar__NROCLIENTE",
        "datos_recibidos__data__clienteParaMantenimiento__NROCLIENTE",
    ).iterator(chunk_size=500):
        for valor in fila:
            if valor is None or valor == "":
                continue
            agregar_opcion_unica(clientes_filtro, vistos_clientes, valor)
    clientes_filtro.sort(key=lambda item: item.casefold())

    etiquetas_cola = {
        "pendientes": "Sin advertencia",
        "advertencia": "Con advertencia",
        "envejecidos": "Más de 7 días",
        "historicos": "Históricos antiguos",
        "todos": "Todos por validar",
        "validados": "Validados",
    }
    etiquetas_periodo = {"1": "Hoy", "7": "Últimos 7 días", "30": "Últimos 30 días"}
    filtros_activos = []
    for pastilla in (
        pastilla_filtro(request.GET, ("cola",), "Cola", etiquetas_cola.get(cola, cola) if cola else ""),
        pastilla_filtro(request.GET, ("formulario",), "Formulario", formulario),
        pastilla_filtro(request.GET, ("tecnico",), "Técnico", tecnico),
        pastilla_filtro(request.GET, ("cliente",), "Cliente", cliente),
        pastilla_filtro(request.GET, ("revisado",), "Validó", revisado),
        pastilla_filtro(
            request.GET,
            ("fecha_desde", "fecha_hasta"),
            "Llegada",
            "%s → %s" % (
                fecha_legible(fecha_desde) if fecha_desde else "…",
                fecha_legible(fecha_hasta) if fecha_hasta else "…",
            ) if (fecha_desde or fecha_hasta) else "",
        ),
        pastilla_filtro(request.GET, ("periodo",), "Periodo", etiquetas_periodo.get(periodo, periodo) if periodo else ""),
        pastilla_filtro(
            request.GET,
            ("orden",),
            "Orden",
            "Más antiguos primero" if orden == "antiguos" else "Más recientes primero",
        ) if orden and orden != "recientes" else None,
    ):
        if pastilla:
            filtros_activos.append(pastilla)
    query_sin_filtros = quitar_de_consulta(
        request.GET,
        "cola", "q", "formulario", "tecnico", "cliente", "revisado",
        "fecha_desde", "fecha_hasta", "periodo", "orden",
    )
    descarga_desde = fecha_desde
    descarga_hasta = fecha_hasta
    if cola == 'validados':
        descarga_estado = 'validados'
    elif cola in ('pendientes', 'advertencia', 'envejecidos', 'historicos', 'todos'):
        descarga_estado = 'pendientes'
    else:
        descarga_estado = 'validados'
    from web.moreapp_ops import construir_ops_status_moreapp
    from django.utils import timezone as _tz_updates

    ultimo_registro = construir_ops_status_moreapp().get('ultimo_registro')
    return render(request, 'operacional/validacion_moreapp.html', {
        'registros': registros,
        'page_obj': page_obj,
        'volver_a': volver_a,
        'cola': cola,
        'buscar': buscar,
        'formulario': formulario,
        'tecnico': tecnico,
        'cliente': cliente,
        'revisado': revisado,
        'fecha_desde': fecha_desde,
        'fecha_hasta': fecha_hasta,
        'fecha_desde_legible': fecha_legible(fecha_desde) if fecha_desde else "",
        'fecha_hasta_legible': fecha_legible(fecha_hasta) if fecha_hasta else "",
        'periodo': periodo,
        'orden': orden,
        'hay_filtros': hay_filtros,
        'formularios_filtro': formularios_filtro,
        'tecnicos_filtro': tecnicos_filtro,
        'clientes_filtro': clientes_filtro,
        'filtros_activos': filtros_activos,
        'query_sin_filtros': query_sin_filtros,
        'per_page': per_page,
        'contadores': contadores,
        'puede_validar': True,
        'descarga_estado': descarga_estado,
        'descarga_desde': descarga_desde,
        'descarga_hasta': descarga_hasta,
        'validacion_ingest_seconds': int(getattr(settings, 'MOREAPP_VALIDACION_INGEST_SECONDS', 25) or 25),
        'receptor_enabled': bool(getattr(settings, 'MOREAPP_RECEPTOR_ENABLED', False)),
        'ultimo_registro': ultimo_registro,
        'updates_since': _tz_updates.now().isoformat(),
        'updates_after_id': max((getattr(r, 'pk', 0) or 0) for r in registros) if registros else 0,
    })


def _flag_truthy(valor) -> bool:
    return str(valor or '').strip().lower() in ('1', 'true', 'yes', 'on')


@login_required
@role_required(['ADMIN', 'ADMINISTRATIVO'])
@require_http_methods(["GET"])
def validacion_moreapp_updates_view(request):
    """Polling incremental: solo MySQL (nuevos/cambios + contadores). No dispara sync."""
    from web.moreapp_updates import snapshot_cambios

    payload = snapshot_cambios(
        request.user,
        since_raw=request.GET.get('since'),
        after_id_raw=request.GET.get('after_id') or request.GET.get('since_id'),
        limit=request.GET.get('limit') or 40,
    )
    # #region agent log
    try:
        import json as _json, time as _time
        with open(r'c:\Users\DelcoChile TI\Desktop\APPS PROG\DELCO_INVT\.cursor\debug-7618a8.log', 'a', encoding='utf-8') as _f:
            _f.write(_json.dumps({'sessionId': '7618a8', 'hypothesisId': 'H1', 'location': 'web.views.validacion_moreapp_updates_view', 'message': 'updates poll', 'data': {'since': request.GET.get('since'), 'after_id': request.GET.get('after_id'), 'nuevos': len(payload.get('nuevos') or []), 'cambios': len(payload.get('cambios') or []), 'por_validar': (payload.get('contadores') or {}).get('por_validar')}, 'timestamp': int(_time.time() * 1000), 'runId': 'verify-recepcion'}) + '\n')
    except Exception:
        pass
    # #endregion
    return JsonResponse(payload)


@login_required
@role_required(['ADMIN', 'ADMINISTRATIVO'])
@require_http_methods(["GET", "POST"])
def validacion_moreapp_sync_view(request):
    """GET: solo contadores MySQL. POST force: dispara sync al receptor sin bloquear."""
    from integraciones.moreapp_api_ingest import intervalo_ingest_validacion
    from web.moreapp_ops import construir_ops_status_moreapp

    from integraciones.moreapp_disparo import poll_config_ui

    force = _flag_truthy(request.GET.get('force') or request.POST.get('force'))
    xhr = bool(request.headers.get('X-Requested-With'))
    receptor = bool(getattr(settings, 'MOREAPP_RECEPTOR_ENABLED', False))
    ops = construir_ops_status_moreapp()
    sync_estado = str(ops.get('sync_estado') or '')
    poll = poll_config_ui()

    # Sin receptor continuo: destrabar corriendo zombie y drenar en_cola (dev / sin cron).
    if request.method == 'GET' and not receptor and sync_estado in ('en_cola', 'corriendo'):
        from integraciones.moreapp_disparo import drenar_en_cola_local_si_aplica

        if drenar_en_cola_local_si_aplica():
            ops = construir_ops_status_moreapp()
            sync_estado = str(ops.get('sync_estado') or sync_estado)

    disparo = None
    if request.method == 'POST' and force:
        from integraciones.moreapp_disparo import CANAL_API, disparar_sync_urgente

        disparo = disparar_sync_urgente(CANAL_API, origen='manual_web', force=True)
        if disparo.get('poll'):
            poll = disparo['poll']
        # Releer BD tras el disparo (no usar ops previo al POST).
        ops = construir_ops_status_moreapp()
        sync_estado = str(ops.get('sync_estado') or '')
        if disparo.get('sincronizando') and sync_estado not in ('en_cola', 'corriendo'):
            sync_estado = 'en_cola'

    contadores = _contadores_pendientes_moreapp(request.user)
    # Reposo ≠ idle: terminales son ok (éxito) o error (fallo); activos en_cola/corriendo.
    final = bool(ops.get('sync_final')) if 'sync_final' in ops else sync_estado in ('ok', 'error')
    sync_fase = str(ops.get('sync_fase') or '')
    if disparo and disparo.get('sincronizando') and sync_estado in ('en_cola', 'corriendo'):
        sync_fase = 'espera'
    # #region agent log
    try:
        import json as _json, time as _time
        with open(r'c:\Users\DelcoChile TI\Desktop\APPS PROG\DELCO_INVT\.cursor\debug-7618a8.log', 'a', encoding='utf-8') as _f:
            _f.write(_json.dumps({'sessionId': '7618a8', 'hypothesisId': 'H4', 'location': 'web.views.validacion_moreapp_sync_view', 'message': 'sync poll/disparo snapshot', 'data': {'method': request.method, 'force': force, 'sync_estado': sync_estado, 'sincronizando': sync_estado in ('en_cola', 'corriendo'), 'receptor': receptor, 'via': (disparo or {}).get('via'), 'reutilizado': (disparo or {}).get('reutilizado')}, 'timestamp': int(_time.time() * 1000), 'runId': 'post-fix'}) + '\n')
    except Exception:
        pass
    # #endregion
    payload = {
        'ok': True,
        'por_validar': int(contadores.get('por_validar') or 0),
        'llegaron_hoy': int(contadores.get('llegaron_hoy') or 0),
        'nuevos': 0,
        'errores': 0,
        'intervalo': intervalo_ingest_validacion(),
        'api_enabled': bool(getattr(settings, 'MOREAPP_API_ENABLED', False)),
        'receptor_enabled': receptor,
        'force': force,
        'sincronizando': sync_estado in ('en_cola', 'corriendo'),
        'sync_estado': sync_estado,
        'sync_fase': sync_fase,
        'sync_fase_texto': str(ops.get('sync_fase_texto') or ''),
        'sync_final': final,
        'sync_ok': sync_estado == 'ok',
        'sync_error': sync_estado == 'error',
        'sync_ultimo_error': str(ops.get('sync_ultimo_error') or ''),
        'ultimo_registro': ops.get('ultimo_registro'),
        'poll': poll,
        'disparo': disparo,
    }
    if request.method == 'POST' and not xhr:
        messages.info(request, 'Sincronizando… Los informes aparecerán en la cola al completar.')
        return redirect('validacion_moreapp')
    return JsonResponse(payload)


@login_required
@role_required(['ADMIN', 'ADMINISTRATIVO'])
def validacion_moreapp_descargar_view(request):
    """Descarga informes validados o pendientes, con rango de fechas."""
    from web.services.export_filenames import nombre_exportacion_con_fecha
    from web.validacion_informes import excel_informes_validacion, queryset_descarga_informes

    estado = (request.GET.get('estado') or 'validados').strip().lower()
    desde = (request.GET.get('desde') or '').strip()
    hasta = (request.GET.get('hasta') or '').strip()
    qs, estado = queryset_descarga_informes(estado, desde, hasta)
    from web.validacion_asignacion import filtrar_informes_por_validacion

    qs = filtrar_informes_por_validacion(qs, request.user)
    wb = excel_informes_validacion(qs.iterator(chunk_size=200))
    nombres = {
        'validados': 'informes_validados.xlsx',
        'pendientes': 'informes_por_validar.xlsx',
        'todos': 'informes_validacion.xlsx',
    }
    response = HttpResponse(
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    )
    filename = nombre_exportacion_con_fecha(nombres.get(estado, 'informes_validacion.xlsx'))
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    wb.save(response)
    return response


@role_required(['ADMIN', 'ADMINISTRATIVO'])
def pendientes_operativos_view(request):
    """Tareas MoreApp que todavía no se completan, para visualizarlas."""
    from integraciones.models import MoreAppTareaEnviada
    from integraciones.moreapp_cuentas import anotar_destinatarios_visibles
    from integraciones.moreapp_tareas_views import (
        _colas_conteo_tareas,
        _nombres_grupos_guardados,
        _queryset_tareas_filtrado,
    )
    from web.moreapp_avisos import marcar_aviso_moreapp_visto

    marcar_aviso_moreapp_visto(request)

    textos = leer_textos_get(request, ("cola", "buscar"), ("cola",))
    cola_filtro = textos["cola"]
    if cola_filtro == 'completadas':
        cola_filtro = ''
    buscar = textos["buscar"]
    qs = _queryset_tareas_filtrado(request, solo_abiertas=True).order_by('-fecha_creacion', '-id')
    colas = _colas_conteo_tareas()
    colas['abiertas'] = (
        int(colas.get('pendientes') or 0)
        + int(colas.get('en_campo') or 0)
        + int(colas.get('errores') or 0)
    )
    page_obj, per_page = paginar_consulta(request, qs)
    tareas = list(page_obj.object_list)
    for tarea in tareas:
        tarea.grupos_nombres = _nombres_grupos_guardados(tarea.grupos)
    anotar_destinatarios_visibles(tareas)
    query_params = consulta_sin_pagina(request.GET)
    return render(request, 'operacional/pendientes.html', {
        'tareas': tareas,
        'page_obj': page_obj,
        'query_string': query_params.urlencode(),
        'cola_filtro': cola_filtro,
        'buscar': buscar,
        'colas_conteo': colas,
        'estados_abiertos': (
            MoreAppTareaEnviada.ESTADO_PENDIENTE,
            MoreAppTareaEnviada.ESTADO_ASIGNADA,
            MoreAppTareaEnviada.ESTADO_ERROR,
        ),
    })


_ESTADOS_SYNC_INCOMPLETOS = {
    'PENDIENTE', 'PROCESANDO', 'ERROR', 'ERROR_JSON', 'ERROR_LECTURA',
}


def informe_moreapp_completo(registro) -> bool:
    """El informe llegó con las respuestas del formulario y no quedó a medias."""
    if (getattr(registro, 'estado_sincronizacion', None) or '') in _ESTADOS_SYNC_INCOMPLETOS:
        return False
    payload = registro.datos_recibidos if isinstance(registro.datos_recibidos, dict) else {}
    data = payload.get('data') if isinstance(payload, dict) else None
    return isinstance(data, dict) and bool(data)


def _nombre_cuenta_usuario(usuario) -> str:
    partes = [
        str(getattr(usuario, 'nombre', '') or '').strip(),
        str(getattr(usuario, 'apellido', '') or '').strip(),
    ]
    nombre = ' '.join(parte for parte in partes if parte)
    return nombre or str(getattr(usuario, 'nombre_interno', '') or '').strip() or str(getattr(usuario, 'rut', '') or '').strip()


@role_required(['ADMIN', 'ADMINISTRATIVO'])
@require_POST
def moreapp_marcar_revision_view(request, pk):
    """
    Valida o descarta un informe MoreApp desde el apartado del detalle.
    Solo un informe completo se puede validar o descartar.
    """
    from django.urls import reverse
    from django.utils import timezone
    from ordenes_trabajo.models import IntegracionMoreApp
    from web.moreapp_avisos import invalidar_caches_aviso_moreapp

    ESTADOS_VALIDOS = {'REVISADO', 'DESCARTADO', 'CON_ADVERTENCIA', 'PENDIENTE'}
    nuevo_estado = request.POST.get('estado_revision', '').strip().upper()
    es_ajax = request.headers.get('X-Requested-With') == 'XMLHttpRequest'
    if nuevo_estado not in ESTADOS_VALIDOS:
        if es_ajax:
            return JsonResponse({'success': False, 'error': 'Estado no válido'}, status=400)
        messages.error(request, 'Estado de revisión no válido')
        return redirect('reportes_moreapp_detalle', pk=pk)

    registro = get_object_or_404(IntegracionMoreApp, pk=pk, eliminado=False)
    from web.validacion_asignacion import usuario_puede_validar_informe

    if not usuario_puede_validar_informe(request.user, registro):
        if es_ajax:
            return JsonResponse({'success': False, 'error': 'Este formulario no está asignado a tu rol'}, status=403)
        messages.error(request, 'Este formulario no está asignado a tu rol para validarlo.')
        return redirect('reportes_moreapp_detalle', pk=pk)
    if nuevo_estado in ('REVISADO', 'DESCARTADO') and not informe_moreapp_completo(registro):
        if es_ajax:
            return JsonResponse({'success': False, 'error': 'El informe todavía no está completo'}, status=400)
        messages.error(request, 'El informe todavía no está completo. Se puede validar cuando llegue completo.')
        return redirect('reportes_moreapp_detalle', pk=pk)

    from django.db import transaction

    estado_anterior = registro.estado_revision
    operativo_msg = ''

    try:
        with transaction.atomic():
            registro.estado_revision = nuevo_estado
            update_fields = [
                'estado_revision',
                'revisado_por',
                'revisado_nombre',
                'fecha_revision',
            ]
            if nuevo_estado in ('REVISADO', 'DESCARTADO'):
                registro.revisado_por = request.user
                registro.revisado_nombre = _nombre_cuenta_usuario(request.user)
                registro.fecha_revision = timezone.now()
            else:
                registro.revisado_por = None
                registro.revisado_nombre = ''
                registro.fecha_revision = None
            registro.save(update_fields=update_fields)

            # REVISADO + inventario/ficha atómicos; rollback si falla cualquier paso.
            if nuevo_estado == 'REVISADO' and estado_anterior != 'REVISADO':
                from integraciones.reader import reprocesar_registro_moreapp

                resultado_op = reprocesar_registro_moreapp(registro) or {}
                if resultado_op.get('fatal'):
                    raise ValueError(
                        resultado_op.get('message')
                        or 'No se pudo aplicar inventario/ficha'
                    )
                if resultado_op.get('message'):
                    operativo_msg = str(resultado_op.get('message'))
    except Exception as exc:
        # Rollback ya aplicado por atomic(); 422 = fallo de negocio, no 500.
        logger.warning(
            'Fallo atómico al validar MoreApp id=%s (rollback): %s',
            pk,
            exc,
        )
        registro.refresh_from_db(fields=['estado_revision'])
        err = (
            'No se pudo validar: falló la actualización de inventario/ficha. '
            'El informe sigue en %s.' % (registro.get_estado_revision_display(),)
        )
        if es_ajax:
            return JsonResponse({'success': False, 'error': err}, status=422)
        messages.error(request, err)
        return redirect('reportes_moreapp_detalle', pk=pk)

    invalidar_caches_aviso_moreapp()
    if nuevo_estado == 'REVISADO':
        motivo = 'Validación administrativa del informe MoreApp'
        mensaje = f'Informe validado por {registro.revisado_nombre}.'
        if operativo_msg:
            mensaje = f'{mensaje} {operativo_msg}'
    elif nuevo_estado == 'DESCARTADO':
        motivo = 'Informe MoreApp descartado en la validación administrativa'
        mensaje = f'Informe descartado por {registro.revisado_nombre}.'
    else:
        motivo = 'Cambio de estado de revisión operativa MoreApp'
        mensaje = f'Estado de revisión actualizado a: {registro.get_estado_revision_display()}'
    register_audit_event(
        AuditEvent(
            actor_id=getattr(request.user, 'id', None),
            action='MOREAPP_REVISION_UPDATE',
            entity='IntegracionMoreApp',
            entity_id=str(registro.pk),
            field_name='estado_revision',
            old_value=estado_anterior,
            new_value=nuevo_estado,
            reason=motivo,
        )
    )

    if not es_ajax:
        messages.success(request, mensaje)
        return redirect(_destino_moreapp_interno(
            request.POST.get('next'),
            reverse('reportes_moreapp_detalle', kwargs={'pk': pk}),
        ))

    return JsonResponse({
        'success': True,
        'estado_revision': nuevo_estado,
        'estado_anterior': estado_anterior,
        'estado_revision_display': dict(IntegracionMoreApp.ESTADO_REVISION_CHOICES).get(nuevo_estado, nuevo_estado),
        'contadores': _contadores_pendientes_moreapp(request.user),
        'operativo_msg': operativo_msg,
    })


@role_required(['ADMIN', 'ADMINISTRATIVO'])
@require_POST
def moreapp_corregir_view(request, pk):
    """Guarda datos corregidos de un informe por validar. El inventario se mueve recién al validar."""
    from django.db import transaction
    from django.urls import reverse
    from ordenes_trabajo.models import IntegracionMoreApp
    from web.informe_revision import guardar_correcciones
    from web.moreapp_avisos import invalidar_caches_aviso_moreapp
    from web.validacion_asignacion import usuario_puede_validar_informe

    destino = _destino_moreapp_interno(
        request.POST.get('next'), reverse('reportes_moreapp_detalle', kwargs={'pk': pk}))
    with transaction.atomic():
        registro = get_object_or_404(
            IntegracionMoreApp.objects.select_for_update(), pk=pk, eliminado=False)
        if not usuario_puede_validar_informe(request.user, registro):
            messages.error(request, 'Este formulario no está asignado a tu rol para corregirlo.')
            return redirect(destino)
        if registro.estado_revision not in ('PENDIENTE', 'CON_ADVERTENCIA') or not informe_moreapp_completo(registro):
            messages.error(request, 'Solo se pueden corregir informes completos que falta validar.')
            return redirect(destino)
        resultado = guardar_correcciones(
            registro, request.POST.dict(), _nombre_cuenta_usuario(request.user))

    cambios = resultado['cambios']
    if not cambios:
        messages.info(request, 'No había cambios que guardar.')
        return redirect(destino)
    invalidar_caches_aviso_moreapp()
    register_audit_event(
        AuditEvent(
            actor_id=getattr(request.user, 'id', None),
            action='MOREAPP_CORRECCION',
            entity='IntegracionMoreApp',
            entity_id=str(registro.pk),
            field_name='correcciones',
            old_value={clave: cambio['antes'] for clave, cambio in cambios.items()},
            new_value={clave: cambio['despues'] for clave, cambio in cambios.items()},
            reason='Corrección administrativa de datos del informe MoreApp',
        )
    )
    quedan = len(resultado['problemas'] or [])
    if quedan:
        messages.warning(request, 'Corrección guardada. Todavía queda%s %d punto%s por revisar.' % (
            '' if quedan == 1 else 'n', quedan, '' if quedan == 1 else 's'))
    else:
        messages.success(request, 'Corrección guardada. El informe quedó listo para validar.')
    return redirect(destino)


@role_required(['ADMIN', 'ADMINISTRATIVO'])
@require_POST
def moreapp_reprocesar_view(request, pk):
    """Reaplica las actualizaciones de inventario para un registro MoreApp."""
    from ordenes_trabajo.models import IntegracionMoreApp
    from integraciones.reader import reprocesar_registro_moreapp

    registro = get_object_or_404(IntegracionMoreApp, pk=pk, eliminado=False)
    resultado = reprocesar_registro_moreapp(registro)

    if resultado.get('success'):
        messages.success(request, resultado.get('message', 'Registro reprocesado.'))
    else:
        messages.warning(request, resultado.get('message', 'No se pudo actualizar inventario.'))

    return redirect('reportes_moreapp_detalle', pk=pk)


# ========== VISTAS DE INVENTARIO ==========

def _texto_sin_acentos(valor: str) -> str:
    import unicodedata
    texto = unicodedata.normalize('NFKD', str(valor or ''))
    return ''.join(ch for ch in texto if not unicodedata.combining(ch)).casefold().strip()


def _ids_estado_por_busqueda(texto: str):
    """Resuelve nombres de estado (con/sin acentos) a IDs de EstadoInventario."""
    busq = _texto_sin_acentos(texto)
    if not busq:
        return []

    aliases = {
        'trayecto': 'en trayecto',
        'bodega': 'en bodega',
        'devuelto': 'devuelta',
        'sin conexion': 'sin conexion',
        'problemas': 'con problemas',
        'reparacion': 'en reparacion',
        'baja': 'dado de baja',
    }
    busq = aliases.get(busq, busq)

    exactos = []
    parciales = []
    for estado in EstadoInventario.objects.all().only('id', 'nombre'):
        nombre_n = _texto_sin_acentos(estado.nombre)
        if not nombre_n:
            continue
        if nombre_n == busq:
            exactos.append(estado.id)
        elif len(busq) >= 3 and (busq in nombre_n or nombre_n.startswith(busq)):
            parciales.append(estado.id)
    return exactos or parciales


def _etiqueta_estado_filtro(estado_filtro):
    """Nombre visible del filtro de estado, venga como id o como texto escrito."""
    texto = str(estado_filtro or '').strip()
    if not texto:
        return ''
    if texto.isdigit():
        nombre = EstadoInventario.objects.filter(pk=int(texto)).values_list('nombre', flat=True).first()
        return nombre or texto
    return texto


def _aplicar_rango_fecha(qs, campo, desde, hasta):
    """Filtra un DateField. Fechas que no son YYYY-MM-DD se ignoran."""
    dia_desde = parse_fecha_iso((desde or "").strip()) if desde else None
    dia_hasta = parse_fecha_iso((hasta or "").strip()) if hasta else None
    if dia_desde and dia_hasta and dia_desde > dia_hasta:
        dia_desde, dia_hasta = dia_hasta, dia_desde
    if dia_desde:
        qs = qs.filter(**{"%s__gte" % campo: dia_desde})
    if dia_hasta:
        qs = qs.filter(**{"%s__lte" % campo: dia_hasta})
    return qs


CAMPOS_BUSQUEDA_RAPIDA = {
    'medidor': [
        'serie', 'sku', 'marca', 'caja', 'tipo_medidor', 'proyecto',
        'entregado_a__nombre_interno', 'entregado_a_otro', 'entregado_a_info',
        'cliente__numero_cliente', 'cliente__customer_name', 'cliente_otro',
    ],
    'sim': [
        'imei', 'operador', 'abonado', 'direccion_ip', 'ip_fija', 'apn', 'marca', 'proyecto',
        'en_custodia_de__nombre_interno', 'entregado_a_nombre', 'entregado_a_otro',
        'cliente__numero_cliente', 'cliente__customer_name', 'cliente_otro',
    ],
    'modem': [
        'marca', 'modelo', 'imei', 'serie', 'caja', 'proyecto',
        'tecnico_responsable', 'entregado_a__nombre_interno', 'entregado_a_otro',
        'cliente__numero_cliente', 'cliente__customer_name', 'cliente_otro',
    ],
}


def _aplicar_busqueda_rapida(equipos, tipo, texto):
    """Cada palabra debe aparecer en alguna columna (estado incluido); se combinan con Y."""
    campos = CAMPOS_BUSQUEDA_RAPIDA.get(tipo, CAMPOS_BUSQUEDA_RAPIDA['medidor'])
    for palabra in (texto or '').split()[:6]:
        query = Q()
        for campo in campos:
            query |= Q(**{f'{campo}__icontains': palabra})
        ids_estado = _ids_estado_por_busqueda(palabra)
        if ids_estado:
            query |= Q(estado_inventario_id__in=ids_estado)
        equipos = equipos.filter(query)
    return equipos


@login_required
@role_required(['ADMIN', 'ADMINISTRATIVO', 'GERENCIA', 'AUDITOR', 'TECNICO'])
def inventario_list_view(request):
    """Listado de equipos en inventario con filtros"""
    from usuarios.models import Usuario
    
    tipo = request.GET.get('tipo', 'medidor')
    if tipo == 'todos':
        tipo = 'medidor'
    busqueda = request.GET.get('q', '').strip()
    campo_busqueda = request.GET.get('campo', 'all').strip()
    estado_filtro = request.GET.get('estado', '').strip()
    ubicacion_filtro = request.GET.get('ubicacion', '')
    proyecto_filtro = request.GET.get('proyecto', '').strip()
    caja_filtro = request.GET.get('caja', '').strip()
    tipo_medidor_filtro = request.GET.get('tipo_medidor', '').strip()
    fecha_recepcion_desde = request.GET.get('fecha_recepcion_desde', '').strip()
    fecha_recepcion_hasta = request.GET.get('fecha_recepcion_hasta', '').strip()
    fecha_entrega_desde = request.GET.get('fecha_entrega_desde', '').strip()
    fecha_entrega_hasta = request.GET.get('fecha_entrega_hasta', '').strip()

    # Si buscan por texto de estado, resolver a IDs (soporta Sin Conexion / Sin Conexión)
    estado_ids_busqueda = []
    if busqueda and campo_busqueda == 'estado':
        estado_ids_busqueda = _ids_estado_por_busqueda(busqueda)
        if len(estado_ids_busqueda) == 1 and not estado_filtro:
            estado_filtro = str(estado_ids_busqueda[0])

    # Tamaño de página permitido (optimizado)
    per_page_options = [10, 25, 50, 100]

    # Obtener datos base (excluye soft-deleted)
    if tipo == 'medidor':
        equipos = Medidor.objects.filter(eliminado=False).select_related(
            'estado_inventario', 'ubicacion_actual', 'cliente', 'entregado_a'
        ).order_by('serie')
        titulo = 'Medidores'
    elif tipo == 'sim':
        equipos = SimCard.objects.filter(eliminado=False).select_related(
            'estado_inventario', 'ubicacion_actual', 'cliente', 'en_custodia_de', 'medidor'
        ).order_by('imei')
        titulo = 'SIM Cards'
    elif tipo == 'modem':
        equipos = Modem.objects.filter(eliminado=False).select_related(
            'estado_inventario', 'ubicacion_actual', 'cliente', 'entregado_a'
        ).order_by('-id')
        titulo = 'Módems'
    else:
        equipos = Medidor.objects.filter(eliminado=False).select_related(
            'estado_inventario', 'ubicacion_actual', 'cliente', 'entregado_a'
        ).order_by('-id')
        titulo = 'Medidores'
        tipo = 'medidor'
    
    # TECNICO: Solo ve equipos asignados a él
    if request.user.rol == 'TECNICO':
        if tipo == 'sim':
            # SimCard usa 'en_custodia_de' en lugar de 'entregado_a'
            equipos = equipos.filter(en_custodia_de=request.user)
        else:
            # Medidor y Modem usan 'entregado_a'
            equipos = equipos.filter(entregado_a=request.user)
    
    # Aplicar filtros
    if estado_filtro:
        if str(estado_filtro).isdigit():
            equipos = equipos.filter(estado_inventario_id=int(estado_filtro))
        else:
            ids_estado = _ids_estado_por_busqueda(estado_filtro)
            equipos = equipos.filter(estado_inventario_id__in=ids_estado) if ids_estado else equipos.none()
    elif estado_ids_busqueda and campo_busqueda == 'estado':
        equipos = equipos.filter(estado_inventario_id__in=estado_ids_busqueda)
    
    if ubicacion_filtro:
        equipos = equipos.filter(ubicacion_actual_id=ubicacion_filtro)

    if proyecto_filtro:
        equipos = equipos.filter(proyecto__icontains=proyecto_filtro)

    if caja_filtro and tipo in ('medidor', 'modem'):
        equipos = equipos.filter(caja__icontains=caja_filtro)

    if tipo == 'medidor' and tipo_medidor_filtro:
        equipos = equipos.filter(tipo_medidor__iexact=tipo_medidor_filtro)

    total_por_verificar = equipos.exclude(advertencia_importacion='').count()
    por_verificar = request.GET.get('por_verificar') == '1'
    if por_verificar:
        equipos = equipos.exclude(advertencia_importacion='')

    equipos = _aplicar_rango_fecha(equipos, 'fecha_recepcion', fecha_recepcion_desde, fecha_recepcion_hasta)
    equipos = _aplicar_rango_fecha(equipos, 'fecha_entrega', fecha_entrega_desde, fecha_entrega_hasta)

    # Búsqueda global por servidor (evita filtrar solo el bloque cargado)
    # Si campo=estado, el filtro ya se resolvió arriba por IDs (con/sin acentos).
    if busqueda and campo_busqueda != 'estado':
        if tipo == 'medidor':
            campos_por_tipo = {
                'serie': 'serie__icontains',
                'sku': 'sku__icontains',
                'marca': 'marca__icontains',
                'caja': 'caja__icontains',
                'tipo_medidor': 'tipo_medidor__icontains',
                'entregado_a': [
                    'entregado_a__nombre_interno__icontains',
                    'entregado_a_otro__icontains',
                    'entregado_a_info__icontains',
                ],
                'proyecto': 'proyecto__icontains',
                'cliente': [
                    'cliente__numero_cliente__icontains',
                    'cliente__customer_name__icontains',
                    'cliente_otro__icontains',
                ],
            }
            campos_all = [
                'serie__icontains',
                'sku__icontains',
                'marca__icontains',
                'caja__icontains',
                'tipo_medidor__icontains',
                'entregado_a__nombre_interno__icontains',
                'entregado_a_otro__icontains',
                'entregado_a_info__icontains',
                'proyecto__icontains',
                'estado_inventario__nombre__icontains',
                'cliente__numero_cliente__icontains',
                'cliente__customer_name__icontains',
                'cliente_otro__icontains',
            ]
        elif tipo == 'sim':
            campos_por_tipo = {
                'imei': 'imei__icontains',
                'operador': 'operador__icontains',
                'abonado': 'abonado__icontains',
                'direccion_ip': ['direccion_ip__icontains', 'ip_fija__icontains'],
                'apn': 'apn__icontains',
                'marca': 'marca__icontains',
                # La custodia real vive en en_custodia_de; el texto del Excel en entregado_a_nombre.
                'entregado_a': [
                    'en_custodia_de__nombre_interno__icontains',
                    'entregado_a_nombre__icontains',
                    'entregado_a_otro__icontains',
                ],
                'proyecto': 'proyecto__icontains',
                'cliente': [
                    'cliente__numero_cliente__icontains',
                    'cliente__customer_name__icontains',
                    'cliente_otro__icontains',
                ],
            }
            campos_all = [
                'imei__icontains',
                'operador__icontains',
                'abonado__icontains',
                'direccion_ip__icontains',
                'ip_fija__icontains',
                'apn__icontains',
                'marca__icontains',
                'en_custodia_de__nombre_interno__icontains',
                'entregado_a_nombre__icontains',
                'entregado_a_otro__icontains',
                'proyecto__icontains',
                'estado_inventario__nombre__icontains',
                'cliente__numero_cliente__icontains',
                'cliente__customer_name__icontains',
                'cliente_otro__icontains',
            ]
        else:
            campos_por_tipo = {
                'marca': 'marca__icontains',
                'modelo': 'modelo__icontains',
                'imei': 'imei__icontains',
                'serie': 'serie__icontains',
                'caja': 'caja__icontains',
                # El asignado real puede estar en entregado_a (FK) y no en el texto del Excel.
                'tecnico': [
                    'tecnico_responsable__icontains',
                    'entregado_a__nombre_interno__icontains',
                    'entregado_a_otro__icontains',
                ],
                'cliente': [
                    'cliente__numero_cliente__icontains',
                    'cliente__customer_name__icontains',
                    'cliente_otro__icontains',
                ],
                'proyecto': 'proyecto__icontains',
            }
            campos_all = [
                'marca__icontains',
                'modelo__icontains',
                'imei__icontains',
                'serie__icontains',
                'caja__icontains',
                'tecnico_responsable__icontains',
                'entregado_a__nombre_interno__icontains',
                'entregado_a_otro__icontains',
                'estado_inventario__nombre__icontains',
                'cliente__numero_cliente__icontains',
                'cliente__customer_name__icontains',
                'cliente_otro__icontains',
                'proyecto__icontains',
            ]

        if tipo == 'medidor' and campo_busqueda == 'modulo':
            val = busqueda.lower()
            if val in {'si', 'sí', 'true', '1', 'yes'}:
                equipos = equipos.filter(modulo=True)
            elif val in {'no', 'false', '0'}:
                equipos = equipos.filter(modulo=False)
            else:
                equipos = equipos.none()
        elif campo_busqueda in campos_por_tipo:
            lookups = campos_por_tipo[campo_busqueda]
            if isinstance(lookups, (list, tuple)):
                q_campo = Q()
                for lookup in lookups:
                    q_campo |= Q(**{lookup: busqueda})
                equipos = equipos.filter(q_campo)
            else:
                equipos = equipos.filter(**{lookups: busqueda})
        else:
            query = Q()
            for lookup in campos_all:
                query |= Q(**{lookup: busqueda})
            ids_estado = _ids_estado_por_busqueda(busqueda)
            if ids_estado:
                query |= Q(estado_inventario_id__in=ids_estado)
            if tipo == 'medidor':
                val = busqueda.lower()
                if val in {'si', 'sí', 'true', '1', 'yes'}:
                    query |= Q(modulo=True)
                elif val in {'no', 'false', '0'}:
                    query |= Q(modulo=False)
            equipos = equipos.filter(query)

    busqueda_rapida = request.GET.get('buscar', '').strip()
    if busqueda_rapida:
        equipos = _aplicar_busqueda_rapida(equipos, tipo, busqueda_rapida)

    # count() en QuerySet evita materializar todo el inventario en memoria
    if hasattr(equipos, 'count') and not isinstance(equipos, list):
        total_filtrado = equipos.count()
    else:
        total_filtrado = len(equipos)
    page_obj, per_page = paginar_consulta(request, equipos, opciones=per_page_options)
    equipos = page_obj.object_list

    # Compatibilidad: evitar que el template acceda a atributos que aun no existen
    # en algunas bases/productivos donde no se aplicaron migraciones recientes.
    for equipo in equipos:
        if tipo == 'medidor':
            equipo.tecnico_display = (
                getattr(getattr(equipo, 'entregado_a', None), 'nombre_interno', '')
                or getattr(equipo, 'entregado_a_otro', '')
                or getattr(equipo, 'entregado_a_info', '')
                or ''
            )
            equipo.cliente_display = (
                getattr(getattr(equipo, 'cliente', None), 'numero_cliente', '')
                or getattr(equipo, 'cliente_otro', '')
                or ''
            )
        elif tipo == 'sim':
            equipo.tecnico_display = (
                getattr(getattr(equipo, 'en_custodia_de', None), 'nombre_interno', '')
                or getattr(equipo, 'entregado_a_otro', '')
                or getattr(equipo, 'entregado_a_nombre', '')
                or ''
            )
            equipo.cliente_display = (
                getattr(getattr(equipo, 'cliente', None), 'numero_cliente', '')
                or getattr(equipo, 'cliente_otro', '')
                or ''
            )
        else:
            equipo.tecnico_display = (
                getattr(equipo, 'tecnico_responsable', '')
                or getattr(getattr(equipo, 'entregado_a', None), 'nombre_interno', '')
                or getattr(equipo, 'entregado_a_otro', '')
                or ''
            )
            equipo.cliente_display = (
                getattr(getattr(equipo, 'cliente', None), 'numero_cliente', '')
                or getattr(equipo, 'cliente_otro', '')
                or ''
            )

    if request.GET.get('parcial') == 'filas':
        from django.template.loader import render_to_string

        return JsonResponse({
            'html': render_to_string('inventario/_filas_inventario.html', {
                'equipos': equipos, 'tipo': tipo, 'page_obj': page_obj, 'por_verificar': por_verificar,
            }, request=request),
            'has_next': page_obj.has_next(),
            'hasta': page_obj.end_index(),
            'total': total_filtrado,
        })

    query_params = consulta_sin_pagina(request.GET)
    query_string = query_params.urlencode()
    
    # Obtener opciones para filtros (solo estados de negocio definidos)
    if tipo in ('medidor', 'modem'):
        estados_permitidos = ['En bodega', 'En Trayecto', 'Instalado', 'Retirado', 'En reparación', 'Dado de baja', 'En peaje']
        estados_disponibles = list(EstadoInventario.objects.filter(nombre__in=estados_permitidos))
        estados_disponibles.sort(key=lambda e: (e.nombre or '').casefold())
    elif tipo == 'sim':
        estados_permitidos = [
            'En bodega', 'En Trayecto', 'Instalado', 'Retirado',
            'Devuelta', 'Sin Conexión', 'Con Problemas',
            'En reparación', 'Dado de baja',
        ]
        ids_usados = SimCard.objects.exclude(estado_inventario_id__isnull=True).values_list(
            'estado_inventario_id', flat=True
        ).distinct()
        estados_disponibles = list(
            EstadoInventario.objects.filter(
                Q(nombre__in=estados_permitidos) | Q(id__in=ids_usados)
            ).distinct()
        )
        estados_disponibles.sort(key=lambda e: (e.nombre or '').casefold())
    else:
        estados_permitidos = ['En bodega', 'En Trayecto', 'Instalado', 'Retirado', 'En reparación', 'Dado de baja']
        estados_disponibles = list(EstadoInventario.objects.filter(nombre__in=estados_permitidos))
        estados_disponibles.sort(key=lambda e: (e.nombre or '').casefold())
    from web.perf_cache import cache_get_or_set, TTL_MEDIO

    ubicaciones_disponibles = Ubicacion.objects.all()
    usuarios = Usuario.objects.filter(rol='TECNICO', is_active=True).order_by('nombre_interno')
    # Cliente/medidor se eligen por autocomplete (APIs); no cargar miles de opciones al HTML.

    def _proyectos_lista():
        return sorted(set(
            list(Medidor.objects.exclude(proyecto='').exclude(proyecto__isnull=True)
                 .values_list('proyecto', flat=True).distinct()[:200])
            + list(SimCard.objects.exclude(proyecto='').exclude(proyecto__isnull=True)
                   .values_list('proyecto', flat=True).distinct()[:200])
            + list(Modem.objects.exclude(proyecto='').exclude(proyecto__isnull=True)
                   .values_list('proyecto', flat=True).distinct()[:200])
        ))

    proyectos_disponibles = cache_get_or_set('inventario:proyectos', _proyectos_lista, TTL_MEDIO)

    sim_resumen = None
    if tipo == 'sim':
        base_sim = SimCard.objects.filter(eliminado=False)
        total_sim = base_sim.count()
        por_estado = list(
            base_sim.values('estado_inventario_id', 'estado_inventario__nombre')
            .annotate(total=Count('id'))
            .order_by('-total')
        )
        sim_resumen = {
            'total': total_sim,
            'con_ip': base_sim.exclude(Q(direccion_ip='') | Q(direccion_ip__isnull=True)).count(),
            'con_abonado': base_sim.exclude(Q(abonado='') | Q(abonado__isnull=True)).count(),
            'con_entregado': base_sim.exclude(Q(entregado_a_nombre='') | Q(entregado_a_nombre__isnull=True)).count(),
            'con_cliente': base_sim.filter(cliente_id__isnull=False).count(),
            'por_estado': por_estado,
        }
    
    context = {
        'equipos': equipos,
        'tipo': tipo,
        'titulo': titulo,
        'estados_disponibles': estados_disponibles,
        'ubicaciones_disponibles': ubicaciones_disponibles,
        'usuarios': usuarios,
        'estado_seleccionado': str(estado_filtro).strip() if estado_filtro else '',
        'estado_filtro_label': _etiqueta_estado_filtro(estado_filtro),
        'ubicacion_seleccionada': ubicacion_filtro,
        'proyecto_seleccionado': proyecto_filtro,
        'caja_seleccionada': caja_filtro,
        'tipo_medidor_seleccionado': tipo_medidor_filtro,
        'por_verificar': por_verificar,
        'total_por_verificar': total_por_verificar,
        'proyectos_disponibles': proyectos_disponibles,
        'tipo_medidor_choices': Medidor.TIPO_MEDIDOR_CHOICES,
        'total_medidores_directos': Medidor.objects.filter(tipo_medidor='DIRECTO', eliminado=False).count(),
        'total_medidores_indirectos': Medidor.objects.filter(tipo_medidor='INDIRECTO', eliminado=False).count(),
        'sim_resumen': sim_resumen,
        'busqueda': busqueda,
        'campo_busqueda': campo_busqueda,
        'busqueda_rapida': busqueda_rapida,
        'tutorial_importacion': tutorial_importacion_inventario(
            {'sim': 'SIM', 'modem': 'MODEMS'}.get(tipo, 'MEDIDORES')
        ),
        'fecha_recepcion_desde': fecha_legible(fecha_recepcion_desde),
        'fecha_recepcion_hasta': fecha_legible(fecha_recepcion_hasta),
        'fecha_entrega_desde': fecha_legible(fecha_entrega_desde),
        'fecha_entrega_hasta': fecha_legible(fecha_entrega_hasta),
        'total_filtrado': total_filtrado,
        'page_obj': page_obj,
        'query_string': query_string,
        'per_page': per_page,
        'per_page_options': per_page_options,
    }
    return render(request, 'inventario/list.html', context)



@login_required
@role_required(['ADMIN', 'ADMINISTRATIVO', 'GERENCIA', 'AUDITOR', 'TECNICO'])
@require_http_methods(["GET"])
def inventario_obtener_datos_view(request, pk):
    """Obtiene datos de un equipo en formato JSON"""
    
    tipo = request.GET.get('tipo', 'medidor')
    
    try:
        # Obtener el equipo según tipo (solo activos; los eliminados no se consultan)
        if tipo == 'medidor':
            equipo = get_object_or_404(Medidor, pk=pk, eliminado=False)
        elif tipo == 'sim':
            equipo = get_object_or_404(SimCard, pk=pk, eliminado=False)
        elif tipo == 'modem':
            equipo = get_object_or_404(Modem, pk=pk, eliminado=False)
        else:
            return JsonResponse({
                'success': False,
                'message': 'Tipo de equipo no válido'
            })
        
        # Si es TECNICO, verificar que el equipo sea suyo
        if request.user.rol == 'TECNICO':
            if tipo == 'sim':
                # SimCard usa 'en_custodia_de'
                if equipo.en_custodia_de != request.user:
                    return JsonResponse({
                        'success': False,
                        'message': 'No tienes permiso para ver este equipo'
                    }, status=403)
            else:
                # Medidor y Modem usan 'entregado_a'
                if equipo.entregado_a != request.user:
                    return JsonResponse({
                        'success': False,
                        'message': 'No tienes permiso para ver este equipo'
                    }, status=403)
        
        # Preparar datos según tipo
        if tipo == 'sim':
            datos = {
                'id': equipo.id,
                'tipo': tipo,
                'imei': getattr(equipo, 'imei', '') or '',
                'operador': getattr(equipo, 'operador', '') or '',
                'abonado': getattr(equipo, 'abonado', '') or '',
                'direccion_ip': getattr(equipo, 'direccion_ip', '') or '',
                'apn': getattr(equipo, 'apn', '') or '',
                'marca': getattr(equipo, 'marca', '') or '',
                'fecha_instalacion': equipo.fecha_instalacion.strftime('%Y-%m-%d') if equipo.fecha_instalacion else '',
                'fecha_recepcion': equipo.fecha_recepcion.strftime('%Y-%m-%d') if equipo.fecha_recepcion else '',
                'entregado_a_nombre': getattr(equipo, 'entregado_a_nombre', '') or '',
                'en_custodia_de_id': getattr(equipo, 'en_custodia_de_id', '') or '',
                'entregado_a_valor': str(getattr(equipo, 'en_custodia_de_id', '') or '') or ('CERTELEC' if getattr(equipo, 'entregado_a_otro', '') == 'Certelec' else ''),
                'fecha_entrega': equipo.fecha_entrega.strftime('%Y-%m-%d') if equipo.fecha_entrega else '',
                'estado_id': getattr(equipo, 'estado_inventario_id', '') or '',
                'cliente_id': getattr(equipo, 'cliente_id', '') or '',
                'cliente_numero': equipo.cliente.numero_cliente if getattr(equipo, 'cliente', None) else '',
                'cliente_label': (
                    f"{equipo.cliente.numero_cliente} - {equipo.cliente.direccion}"
                    if getattr(equipo, 'cliente', None) else ''
                ),
                'cliente_otro': getattr(equipo, 'cliente_otro', '') or '',
                'medidor_id': getattr(equipo, 'medidor_id', '') or '',
                'medidor_label': (
                    f"{equipo.medidor.serie} - {equipo.medidor.marca or 'S/M'}"
                    if getattr(equipo, 'medidor', None) else ''
                ),
                'medidor_otro': getattr(equipo, 'medidor_otro', '') or '',
                'proyecto': getattr(equipo, 'proyecto', '') or '',
            }
        elif tipo == 'modem':
            # Para módems: devolver campos VERDE (solo lectura) y AMARILLO (editables)
            datos = {
                'id': equipo.id,
                'tipo': tipo,
                # VERDE (solo lectura) - incluye IP y Puerto como datos importantes
                'marca': getattr(equipo, 'marca', '') or '',
                'modelo': getattr(equipo, 'modelo', '') or '',
                'imei': getattr(equipo, 'imei', '') or '',
                'serie': getattr(equipo, 'serie', '') or '',
                'ip': getattr(equipo, 'ip', '') or '',
                'puerto': getattr(equipo, 'puerto', '') or '',
                'fecha_recepcion': equipo.fecha_recepcion.strftime('%Y-%m-%d') if equipo.fecha_recepcion else '',
                'fecha_entrega': equipo.fecha_entrega.strftime('%Y-%m-%d') if equipo.fecha_entrega else '',
                'caja': getattr(equipo, 'caja', '') or '',
                'tecnico_responsable': getattr(equipo, 'tecnico_responsable', '') or '',
                # AMARILLO (editables)
                'estado_id': getattr(equipo, 'estado_inventario_id', '') or '',
                'cliente_id': getattr(equipo, 'cliente_id', '') or '',
                'cliente_label': (
                    f"{equipo.cliente.numero_cliente} - {equipo.cliente.direccion}"
                    if getattr(equipo, 'cliente', None) else ''
                ),
                'cliente_otro': getattr(equipo, 'cliente_otro', '') or '',
                'medidor_id': getattr(equipo, 'medidor_id', '') or '',
                'medidor_label': (
                    f"{equipo.medidor.serie} - {equipo.medidor.marca or 'S/M'}"
                    if getattr(equipo, 'medidor', None) else ''
                ),
                'medidor_otro': getattr(equipo, 'medidor_otro', '') or '',
                'observaciones': getattr(equipo, 'observaciones', '') or '',
                'marca_secundaria': getattr(equipo, 'marca_secundaria', '') or '',
                'retirado': getattr(equipo, 'retirado', '') or '',
                'serie_secundaria': getattr(equipo, 'serie_secundaria', '') or '',
                'irregularidad': getattr(equipo, 'irregularidad', '') or '',
                'proyecto': getattr(equipo, 'proyecto', '') or '',
                'entregado_a_id': getattr(equipo, 'entregado_a_id', '') or '',
                'entregado_a_valor': str(getattr(equipo, 'entregado_a_id', '') or '') or ('CERTELEC' if getattr(equipo, 'entregado_a_otro', '') == 'Certelec' else ''),
            }
        else:
            # Para Medidor
            datos = {
                'id': equipo.id,
                'tipo': tipo,
                'fecha_recepcion': equipo.fecha_recepcion.strftime('%Y-%m-%d') if equipo.fecha_recepcion else '',
                'bodega': getattr(equipo, 'bodega', '') or '',
                'marca': getattr(equipo, 'marca', '') or '',
                'sku': getattr(equipo, 'sku', '') or '',
                'caja': getattr(equipo, 'caja', '') or '',
                'serie': getattr(equipo, 'serie', '') or '',
                'modulo': 'SI' if getattr(equipo, 'modulo', None) is True else ('NO' if getattr(equipo, 'modulo', None) is False else ''),
                'entregado_a_info': getattr(equipo, 'entregado_a_info', '') or '',
                'observaciones': getattr(equipo, 'observaciones', '') or '',
                'cliente_numero': equipo.cliente.numero_cliente if getattr(equipo, 'cliente', None) else '',
                'cliente_label': (
                    f"{equipo.cliente.numero_cliente} - {equipo.cliente.direccion}"
                    if getattr(equipo, 'cliente', None) else ''
                ),
                'cliente_otro': getattr(equipo, 'cliente_otro', '') or '',
                'fecha_entrega': equipo.fecha_entrega.strftime('%Y-%m-%d') if equipo.fecha_entrega else '',
                'estado_id': getattr(equipo, 'estado_inventario_id', '') or '',
                'entregado_a_id': getattr(equipo, 'entregado_a_id', '') or '',
                'entregado_a_valor': str(getattr(equipo, 'entregado_a_id', '') or '') or ('CERTELEC' if getattr(equipo, 'entregado_a_otro', '') == 'Certelec' else ''),
                'cliente_id': getattr(equipo, 'cliente_id', '') or '',
                'proyecto': getattr(equipo, 'proyecto', '') or '',
                'tipo_medidor': getattr(equipo, 'tipo_medidor', '') or '',
            }
        datos['advertencia_importacion'] = equipo.advertencia_importacion or ''
        
        return JsonResponse({
            'success': True,
            'data': datos
        })
    
    except Exception as e:
        import traceback
        traceback.print_exc()
        return JsonResponse({
            'success': False,
            'message': f'Error al obtener datos: {str(e)}'
        })


CAMPOS_PLANILLA_POR_VERIFICAR = {
    'medidor': {'fecha_recepcion': 'Fecha Recepción', 'marca': 'Marca', 'sku': 'SKU', 'modulo': 'Módulo'},
    'sim': {
        'operador': 'Operador', 'abonado': 'Abonado', 'direccion_ip': 'Dirección IP', 'apn': 'APN',
        'fecha_recepcion': 'Fecha Recepción', 'marca': 'Marca', 'fecha_instalacion': 'Fecha Instalación',
    },
    'modem': {'marca': 'Marca', 'modelo': 'Modelo', 'imei': 'IMEI', 'fecha_recepcion': 'Fecha Recepción'},
}


def _corregir_planilla_por_verificar(equipo, tipo, post):
    """Aplica los datos de planilla corregidos (``planilla_<campo>``) de un equipo con advertencia.

    Devuelve (etiquetas cambiadas, mensaje de error o '').
    """
    from django.utils.dateparse import parse_date
    from importaciones.utils import _parse_si_no

    cambiados = []
    for campo, etiqueta in CAMPOS_PLANILLA_POR_VERIFICAR.get(tipo, {}).items():
        clave = f'planilla_{campo}'
        if clave not in post:
            continue
        texto = post.get(clave, '').strip()
        if campo.startswith('fecha_'):
            valor = parse_date(texto) if texto else None
            if texto and valor is None:
                return cambiados, f'{etiqueta}: fecha no válida (usa AAAA-MM-DD)'
        elif campo == 'modulo':
            valor = _parse_si_no(texto) if texto else None
            if texto and valor is None:
                return cambiados, 'Módulo: escribe SI o NO'
        elif campo == 'imei':
            valor = texto or None
            if valor and type(equipo).objects.filter(imei=valor).exclude(pk=equipo.pk).exists():
                return cambiados, f'IMEI {valor} ya pertenece a otro módem'
        else:
            valor = texto
        if getattr(equipo, campo) != valor:
            setattr(equipo, campo, valor)
            cambiados.append(etiqueta)
    return cambiados, ''


@login_required
@role_required(['ADMIN', 'ADMINISTRATIVO', 'TECNICO'])
@require_http_methods(["POST"])
def inventario_modificar_view(request, pk):
    """Modifica datos de un equipo en inventario"""
    
    from usuarios.models import Usuario
    
    tipo = request.POST.get('tipo', 'medidor')
    
    try:
        # Obtener el equipo según tipo (solo activos; los eliminados no se editan)
        if tipo == 'medidor':
            equipo = get_object_or_404(Medidor, pk=pk, eliminado=False)
        elif tipo == 'sim':
            equipo = get_object_or_404(SimCard, pk=pk, eliminado=False)
        elif tipo == 'modem':
            equipo = get_object_or_404(Modem, pk=pk, eliminado=False)
        else:
            return JsonResponse({
                'success': False,
                'message': 'Tipo de equipo no válido'
            })
        
        # Si es TECNICO, verificar que el equipo sea suyo
        if request.user.rol == 'TECNICO':
            if tipo == 'sim':
                # SimCard usa 'en_custodia_de'
                if equipo.en_custodia_de != request.user:
                    return JsonResponse({
                        'success': False,
                        'message': 'No tienes permiso para modificar este equipo'
                    }, status=403)
            else:
                # Medidor y Modem usan 'entregado_a'
                if equipo.entregado_a != request.user:
                    return JsonResponse({
                        'success': False,
                        'message': 'No tienes permiso para modificar este equipo'
                    }, status=403)

        def _resolver_cliente(valor_selector, valor_otro):
            valor_selector = (valor_selector or '').strip()
            valor_otro = (valor_otro or '').strip()
            if valor_selector == 'OTRO':
                return None, valor_otro
            if valor_selector:
                try:
                    return Cliente.objects.get(pk=int(valor_selector)), ''
                except (ValueError, TypeError, Cliente.DoesNotExist):
                    return None, valor_otro
            return None, valor_otro

        def _resolver_medidor(valor_selector, valor_otro):
            valor_selector = (valor_selector or '').strip()
            valor_otro = (valor_otro or '').strip()
            if valor_selector == 'OTRO':
                return None, valor_otro
            if valor_selector:
                try:
                    return Medidor.objects.get(pk=int(valor_selector), eliminado=False), ''
                except (ValueError, TypeError, Medidor.DoesNotExist):
                    return None, valor_otro
            return None, valor_otro

        def _resolver_responsable(valor_selector):
            valor_selector = (valor_selector or '').strip()
            if valor_selector == 'CERTELEC':
                return None, 'Certelec'
            if valor_selector:
                try:
                    return Usuario.objects.get(pk=int(valor_selector)), ''
                except (ValueError, TypeError, Usuario.DoesNotExist):
                    return None, ''
            return None, ''

        # Snapshot para detectar qué cambió
        if tipo == 'medidor':
            before = {
                'fecha_entrega': equipo.fecha_entrega,
                'estado_id': equipo.estado_inventario_id,
                'entregado_a_id': equipo.entregado_a_id,
                'entregado_a_otro': equipo.entregado_a_otro,
                'cliente_id': equipo.cliente_id,
                'cliente_otro': equipo.cliente_otro,
                'proyecto': equipo.proyecto,
                'tipo_medidor': equipo.tipo_medidor,
            }
        elif tipo == 'sim':
            before = {
                'fecha_entrega': equipo.fecha_entrega,
                'estado_id': equipo.estado_inventario_id,
                'en_custodia_de_id': equipo.en_custodia_de_id,
                'entregado_a_otro': equipo.entregado_a_otro,
                'cliente_id': equipo.cliente_id,
                'cliente_otro': equipo.cliente_otro,
                'medidor_id': equipo.medidor_id,
                'medidor_otro': equipo.medidor_otro,
                'proyecto': equipo.proyecto,
            }
        else:
            before = {
                'fecha_entrega': equipo.fecha_entrega,
                'estado_id': equipo.estado_inventario_id,
                'entregado_a_id': equipo.entregado_a_id,
                'entregado_a_otro': equipo.entregado_a_otro,
                'cliente_id': equipo.cliente_id,
                'cliente_otro': equipo.cliente_otro,
                'medidor_id': equipo.medidor_id,
                'medidor_otro': equipo.medidor_otro,
                'ip': equipo.ip,
                'puerto': equipo.puerto,
                'marca_secundaria': equipo.marca_secundaria,
                'observaciones': equipo.observaciones,
                'retirado': equipo.retirado,
                'serie_secundaria': equipo.serie_secundaria,
                'irregularidad': equipo.irregularidad,
                'proyecto': equipo.proyecto,
            }
        
        # Actualizar campos según tipo
        if tipo == 'sim':
            # Para SIM Card - campos verdes que puede modificar el administrativo
            fecha_entrega = request.POST.get('fecha_entrega', '').strip()
            estado_id = request.POST.get('estado_sim', '').strip() or request.POST.get('estado', '').strip()
            cliente_id = request.POST.get('cliente', '').strip()
            cliente_texto = request.POST.get('cliente_otro', '').strip() or request.POST.get('cliente_texto', '').strip()
            en_custodia_de_id = request.POST.get('entregado_a_id', '').strip()
            medidor_id = request.POST.get('medidor', '').strip()
            medidor_otro = request.POST.get('medidor_otro', '').strip()
            proyecto = request.POST.get('proyecto', '').strip()
            cliente_obj, cliente_manual = _resolver_cliente(cliente_id, cliente_texto)
            medidor_obj, medidor_manual = _resolver_medidor(medidor_id, medidor_otro)
            custodia_obj, custodia_manual = _resolver_responsable(en_custodia_de_id)
            custodia_antes_id = equipo.en_custodia_de_id
            custodia_antes_otro = equipo.entregado_a_otro
            
            equipo.fecha_entrega = fecha_entrega or None
            
            if estado_id:
                try:
                    estado_obj = EstadoInventario.objects.get(pk=int(estado_id))
                    equipo.estado_inventario = estado_obj
                except (ValueError, TypeError, EstadoInventario.DoesNotExist):
                    pass
            
            if cliente_obj or cliente_manual or cliente_id == 'OTRO':
                equipo.cliente = cliente_obj
                equipo.cliente_otro = cliente_manual
            else:
                equipo.cliente = None
                equipo.cliente_otro = ''
            
            if en_custodia_de_id:
                equipo.en_custodia_de = custodia_obj
                equipo.entregado_a_otro = custodia_manual
            else:
                equipo.en_custodia_de = None
                equipo.entregado_a_otro = ''

            if medidor_obj or medidor_manual or medidor_id == 'OTRO':
                equipo.medidor = medidor_obj
                equipo.medidor_otro = medidor_manual
            else:
                equipo.medidor = None
                equipo.medidor_otro = ''

            if _responsable_cambio(custodia_antes_id, custodia_antes_otro, custodia_obj, custodia_manual):
                equipo.estado_inventario = _obtener_estado_inventario(
                    'En Trayecto',
                    'Equipo entregado a tecnico o tercero y en traslado operativo',
                )
            equipo.proyecto = proyecto
        elif tipo == 'modem':
            # Para Módems - solo campos AMARILLO (editables por administrativo)
            cliente_id = request.POST.get('cliente', '').strip()
            cliente_otro = request.POST.get('cliente_otro', '').strip()
            medidor_id = request.POST.get('medidor', '').strip()
            medidor_otro = request.POST.get('medidor_otro', '').strip()
            ip = request.POST.get('ip', '').strip()
            puerto = request.POST.get('puerto', '').strip()
            marca_secundaria = request.POST.get('marca_secundaria', '').strip()
            observaciones = request.POST.get('observaciones', '').strip()
            entregado_a_id_modem = request.POST.get('entregado_a_id', '').strip()
            retirado = request.POST.get('retirado', '').strip()
            serie_secundaria = request.POST.get('serie_secundaria', '').strip()
            irregularidad = request.POST.get('irregularidad', '').strip()
            proyecto = request.POST.get('proyecto', '').strip()
            cliente_obj, cliente_manual = _resolver_cliente(cliente_id, cliente_otro)
            medidor_obj, medidor_manual = _resolver_medidor(medidor_id, medidor_otro)
            entregado_a_obj_modem, entregado_a_manual_modem = _resolver_responsable(entregado_a_id_modem)
            entregado_antes_id = equipo.entregado_a_id
            entregado_antes_otro = equipo.entregado_a_otro

            fecha_entrega = request.POST.get('fecha_entrega', '').strip()
            if fecha_entrega:
                equipo.fecha_entrega = fecha_entrega
            else:
                equipo.fecha_entrega = None
            
            if cliente_obj or cliente_manual or cliente_id == 'OTRO':
                equipo.cliente = cliente_obj
                equipo.cliente_otro = cliente_manual
            else:
                equipo.cliente = None
                equipo.cliente_otro = ''
            
            if medidor_obj or medidor_manual or medidor_id == 'OTRO':
                equipo.medidor = medidor_obj
                equipo.medidor_otro = medidor_manual
            else:
                equipo.medidor = None
                equipo.medidor_otro = ''

            # Campos azules editables
            if entregado_a_id_modem:
                equipo.entregado_a = entregado_a_obj_modem
                equipo.entregado_a_otro = entregado_a_manual_modem
            else:
                equipo.entregado_a = None
                equipo.entregado_a_otro = ''
            equipo.ip = ip
            equipo.puerto = puerto
            equipo.marca_secundaria = marca_secundaria
            equipo.observaciones = observaciones
            equipo.retirado = retirado
            equipo.serie_secundaria = serie_secundaria
            equipo.irregularidad = irregularidad
            equipo.proyecto = proyecto

            estado_modem = request.POST.get('estado_modem', '').strip()
            if estado_modem:
                try:
                    estado_obj = EstadoInventario.objects.get(pk=int(estado_modem))
                    equipo.estado_inventario = estado_obj
                except (ValueError, TypeError, EstadoInventario.DoesNotExist):
                    pass
            if _responsable_cambio(entregado_antes_id, entregado_antes_otro, entregado_a_obj_modem, entregado_a_manual_modem):
                equipo.estado_inventario = _obtener_estado_inventario(
                    'En Trayecto',
                    'Equipo entregado a tecnico o tercero y en traslado operativo',
                )
        else:
            # Para Medidor - todos los campos editables
            fecha_entrega = request.POST.get('fecha_entrega', '').strip()
            estado_id = request.POST.get('estado_medidor', '').strip()
            entregado_a_id = request.POST.get('entregado_a', '').strip()
            cliente_id = request.POST.get('cliente', '').strip()
            cliente_texto = request.POST.get('cliente_otro', '').strip() or request.POST.get('cliente_texto', '').strip()
            proyecto = request.POST.get('proyecto', '').strip()
            tipo_medidor = request.POST.get('tipo_medidor', '').strip().upper()
            cliente_obj, cliente_manual = _resolver_cliente(cliente_id, cliente_texto)
            entregado_a_obj, entregado_a_manual = _resolver_responsable(entregado_a_id)
            entregado_antes_id = equipo.entregado_a_id
            entregado_antes_otro = equipo.entregado_a_otro

            if tipo_medidor not in {'DIRECTO', 'INDIRECTO'}:
                return JsonResponse({
                    'success': False,
                    'message': 'El tipo de medidor es obligatorio (DIRECTO o INDIRECTO)'
                }, status=400)
            
            equipo.fecha_entrega = fecha_entrega or None
            
            if estado_id:
                try:
                    estado_obj = EstadoInventario.objects.get(pk=int(estado_id))
                    equipo.estado_inventario = estado_obj
                except (ValueError, TypeError, EstadoInventario.DoesNotExist):
                    pass
            
            if entregado_a_id:
                equipo.entregado_a = entregado_a_obj
                equipo.entregado_a_otro = entregado_a_manual
            else:
                equipo.entregado_a = None
                equipo.entregado_a_otro = ''
            
            if cliente_obj or cliente_manual or cliente_id == 'OTRO':
                equipo.cliente = cliente_obj
                equipo.cliente_otro = cliente_manual
            else:
                equipo.cliente = None
                equipo.cliente_otro = ''
            if _responsable_cambio(entregado_antes_id, entregado_antes_otro, entregado_a_obj, entregado_a_manual):
                equipo.estado_inventario = _obtener_estado_inventario(
                    'En Trayecto',
                    'Equipo entregado a tecnico o tercero y en traslado operativo',
                )
            equipo.proyecto = proyecto
            equipo.tipo_medidor = tipo_medidor
        
        cambios_planilla = []
        puede_aprobar = request.user.rol in ('ADMIN', 'ADMINISTRATIVO')
        if puede_aprobar and equipo.advertencia_importacion:
            cambios_planilla, error_planilla = _corregir_planilla_por_verificar(equipo, tipo, request.POST)
            if error_planilla:
                return JsonResponse({'success': False, 'message': error_planilla}, status=400)
            if request.POST.get('aprobar_advertencia') == '1':
                equipo.advertencia_importacion = ''
                cambios_planilla.append('Advertencia de importación aprobada')

        origen_recepcion = _aplicar_llegada_bodega(equipo, tipo, before['estado_id'])

        # Guardar cambios
        equipo.save()
        if tipo == 'medidor':
            _alinear_cliente_con_medidor(equipo)

        # Detectar cambios y registrar Kardex
        if tipo == 'medidor':
            after = {
                'fecha_entrega': equipo.fecha_entrega,
                'estado_id': equipo.estado_inventario_id,
                'entregado_a_id': equipo.entregado_a_id,
                'entregado_a_otro': equipo.entregado_a_otro,
                'cliente_id': equipo.cliente_id,
                'cliente_otro': equipo.cliente_otro,
                'proyecto': equipo.proyecto,
                'tipo_medidor': equipo.tipo_medidor,
            }
            etiquetas = {
                'fecha_entrega': 'Fecha Entrega',
                'estado_id': 'Estado',
                'entregado_a_id': 'Entregado A',
                'entregado_a_otro': 'Entregado A',
                'cliente_id': 'Cliente',
                'cliente_otro': 'Cliente',
                'proyecto': 'Proyecto',
                'tipo_medidor': 'Tipo Medidor',
            }
            tipo_item = 'MEDIDOR'
            identificador = equipo.serie
        elif tipo == 'sim':
            after = {
                'fecha_entrega': equipo.fecha_entrega,
                'estado_id': equipo.estado_inventario_id,
                'en_custodia_de_id': equipo.en_custodia_de_id,
                'entregado_a_otro': equipo.entregado_a_otro,
                'cliente_id': equipo.cliente_id,
                'cliente_otro': equipo.cliente_otro,
                'medidor_id': equipo.medidor_id,
                'medidor_otro': equipo.medidor_otro,
                'proyecto': equipo.proyecto,
            }
            etiquetas = {
                'fecha_entrega': 'Fecha Entrega',
                'estado_id': 'Estado',
                'en_custodia_de_id': 'Entregado A',
                'entregado_a_otro': 'Entregado A',
                'cliente_id': 'Cliente',
                'cliente_otro': 'Cliente',
                'medidor_id': 'Medidor',
                'medidor_otro': 'Medidor',
                'proyecto': 'Proyecto',
            }
            tipo_item = 'SIM'
            identificador = equipo.imei or equipo.abonado or str(equipo.pk)
        else:
            after = {
                'fecha_entrega': equipo.fecha_entrega,
                'estado_id': equipo.estado_inventario_id,
                'entregado_a_id': equipo.entregado_a_id,
                'entregado_a_otro': equipo.entregado_a_otro,
                'cliente_id': equipo.cliente_id,
                'cliente_otro': equipo.cliente_otro,
                'medidor_id': equipo.medidor_id,
                'medidor_otro': equipo.medidor_otro,
                'ip': equipo.ip,
                'puerto': equipo.puerto,
                'marca_secundaria': equipo.marca_secundaria,
                'observaciones': equipo.observaciones,
                'retirado': equipo.retirado,
                'serie_secundaria': equipo.serie_secundaria,
                'irregularidad': equipo.irregularidad,
                'proyecto': equipo.proyecto,
            }
            etiquetas = {
                'fecha_entrega': 'Fecha Entrega',
                'estado_id': 'Estado',
                'entregado_a_id': 'Entregado A',
                'entregado_a_otro': 'Entregado A',
                'cliente_id': 'Cliente',
                'cliente_otro': 'Cliente',
                'medidor_id': 'Medidor',
                'medidor_otro': 'Medidor',
                'ip': 'IP',
                'puerto': 'Puerto',
                'marca_secundaria': 'Marca',
                'observaciones': 'Obs',
                'retirado': 'Retirado',
                'serie_secundaria': 'Serie',
                'irregularidad': 'Irregularidad',
                'proyecto': 'Proyecto',
            }
            tipo_item = 'MODEM'
            identificador = equipo.serie

        campos_cambiados = [etiquetas[k] for k in etiquetas.keys() if before.get(k) != after.get(k)]
        campos_cambiados += cambios_planilla
        if campos_cambiados:
            observacion = f'Modificación {tipo_item} {identificador}. Campos: {", ".join(campos_cambiados)}'
            _registrar_movimiento_inventario(
                equipo, tipo_item, request.user, observacion,
                origen=origen_recepcion,
                cambio_estado='Estado' in campos_cambiados,
            )
            audit_field_changes(
                actor_id=getattr(request.user, 'id', None),
                action='INVENTORY_UPDATE',
                entity=tipo_item,
                entity_id=str(equipo.pk),
                before=before,
                after=after,
                reason=f'Modificación inventario {tipo_item} {identificador}',
            )
        
        return JsonResponse({
            'success': True,
            'message': f'{tipo.capitalize()} modificado exitosamente'
        })
    
    except Exception as e:
        import traceback
        traceback.print_exc()
        return JsonResponse({
            'success': False,
            'message': f'Error al modificar: {str(e)}'
        })


@login_required
@admin_or_administrativo
@require_http_methods(["POST"])
def inventario_crear_view(request):
    """Crea un equipo individual en inventario y registra movimiento de recepción."""

    from django.db import IntegrityError

    tipo = request.POST.get('tipo', 'medidor').strip().lower()

    try:
        estado_id = request.POST.get('estado_id', '').strip()
        estado_obj = None
        if estado_id:
            try:
                estado_obj = EstadoInventario.objects.get(pk=int(estado_id))
            except (ValueError, TypeError, EstadoInventario.DoesNotExist):
                estado_obj = None

        if tipo == 'medidor':
            serie = request.POST.get('serie', '').strip()
            tipo_medidor = request.POST.get('tipo_medidor', '').strip().upper()
            if not serie:
                return JsonResponse({'success': False, 'message': 'La serie del medidor es obligatoria'})
            if tipo_medidor not in {'DIRECTO', 'INDIRECTO'}:
                return JsonResponse({'success': False, 'message': 'El tipo de medidor es obligatorio (DIRECTO o INDIRECTO)'})

            equipo = Medidor.objects.create(
                serie=serie,
                marca=request.POST.get('marca', '').strip(),
                caja=request.POST.get('caja', '').strip() or None,
                fecha_recepcion=request.POST.get('fecha_recepcion', '').strip() or None,
                estado_inventario=estado_obj,
                proyecto=request.POST.get('proyecto', '').strip(),
                tipo_medidor=tipo_medidor,
            )
            tipo_item = 'MEDIDOR'
            identificador = equipo.serie

        elif tipo == 'sim':
            imei = request.POST.get('imei', '').strip()
            if not imei:
                return JsonResponse({'success': False, 'message': 'El IMEI de la SIM es obligatorio'})

            equipo = SimCard.objects.create(
                imei=imei,
                operador=request.POST.get('operador', '').strip(),
                abonado=request.POST.get('abonado', '').strip(),
                direccion_ip=request.POST.get('direccion_ip', '').strip(),
                apn=request.POST.get('apn', '').strip(),
                fecha_recepcion=request.POST.get('fecha_recepcion', '').strip() or None,
                estado_inventario=estado_obj,
                proyecto=request.POST.get('proyecto', '').strip(),
            )
            tipo_item = 'SIM'
            identificador = equipo.imei or str(equipo.pk)

        elif tipo == 'modem':
            serie = request.POST.get('serie', '').strip()
            if not serie:
                return JsonResponse({'success': False, 'message': 'La serie del módem es obligatoria'})

            equipo = Modem.objects.create(
                serie=serie,
                marca=request.POST.get('marca', '').strip(),
                modelo=request.POST.get('modelo', '').strip(),
                imei=request.POST.get('imei', '').strip() or None,
                caja=request.POST.get('caja', '').strip() or None,
                fecha_recepcion=request.POST.get('fecha_recepcion', '').strip() or None,
                estado_inventario=estado_obj,
                proyecto=request.POST.get('proyecto', '').strip(),
            )
            tipo_item = 'MODEM'
            identificador = equipo.serie
        else:
            return JsonResponse({'success': False, 'message': 'Tipo de equipo no válido'})

        _registrar_movimiento_inventario(
            equipo,
            tipo_item,
            request.user,
            f'Alta manual de {tipo_item} {identificador}',
            tipo_movimiento='RECEPCION',
        )

        payload = {
            'success': True,
            'message': f'{tipo.capitalize()} creado correctamente',
            'tipo': tipo,
            'identificador': identificador,
        }
        if tipo == 'medidor':
            payload['serie'] = equipo.serie
            payload['marca'] = equipo.marca or ''
            payload['tipo_medidor'] = equipo.tipo_medidor or ''
            payload['tipo_medidor_display'] = equipo.get_tipo_medidor_display() if hasattr(equipo, 'get_tipo_medidor_display') else ''
        return JsonResponse(payload)

    except IntegrityError as exc:
        return JsonResponse({'success': False, 'message': f'Dato duplicado: {exc}'})
    except Exception as exc:
        return JsonResponse({'success': False, 'message': f'Error al crear equipo: {exc}'})


@login_required
@admin_or_administrativo
@require_http_methods(["POST"])
def inventario_modificar_masivo_view(request):
    """
    Edición múltiple unificada: combina cambios de campos (estado, cliente, proyecto,
    tipo medidor, etc.) con trazabilidad completa.
    """
    from usuarios.models import Usuario

    tipo = request.POST.get('tipo', 'medidor').strip().lower()
    ids_raw = request.POST.get('ids', '').strip()
    if not ids_raw:
        return JsonResponse({'success': False, 'message': 'Marca al menos un equipo en la lista antes de continuar.'})

    try:
        ids = [int(x) for x in ids_raw.split(',') if x.strip().isdigit()]
    except Exception:
        ids = []

    if not ids:
        return JsonResponse({'success': False, 'message': 'La selección de equipos no es válida. Vuelve a marcarlos e intenta de nuevo.'})

    if tipo == 'medidor':
        queryset = Medidor.objects.filter(pk__in=ids, eliminado=False)
        tipo_item = 'MEDIDOR'
    elif tipo == 'sim':
        queryset = SimCard.objects.filter(pk__in=ids, eliminado=False)
        tipo_item = 'SIM'
    elif tipo == 'modem':
        queryset = Modem.objects.filter(pk__in=ids, eliminado=False)
        tipo_item = 'MODEM'
    else:
        return JsonResponse({'success': False, 'message': 'Tipo de equipo no reconocido.'})

    # --- Campos de edición ---
    estado_id = request.POST.get('estado_id', '').strip()
    estado_obj = None
    if estado_id:
        try:
            estado_obj = EstadoInventario.objects.get(pk=int(estado_id))
        except (ValueError, TypeError, EstadoInventario.DoesNotExist):
            pass

    cliente_texto = request.POST.get('cliente_texto', '').strip()
    cliente_id = request.POST.get('cliente_id', '').strip()
    entregado_a_id = request.POST.get('entregado_a_id', '').strip()
    entregado_a_nombre_bulk = request.POST.get('entregado_a_nombre', '').strip()
    medidor_id = request.POST.get('medidor_id', '').strip()
    proyecto = request.POST.get('proyecto', '').strip()
    tipo_medidor = request.POST.get('tipo_medidor', '').strip().upper()
    observacion = request.POST.get('observacion', '').strip()

    cliente_obj = None
    if cliente_texto:
        cliente_obj = Cliente.objects.filter(numero_cliente=cliente_texto, activo=True).first()
        if not cliente_obj:
            cliente_obj = Cliente.objects.create(
                numero_cliente=cliente_texto,
                direccion=f'Cliente {cliente_texto}',
                comuna='Por definir'
            )
    elif cliente_id:
        try:
            cliente_obj = Cliente.objects.get(pk=int(cliente_id))
        except (ValueError, TypeError, Cliente.DoesNotExist):
            pass

    entregado_obj = None
    if entregado_a_id:
        try:
            entregado_obj = Usuario.objects.get(pk=int(entregado_a_id))
        except (ValueError, TypeError, Usuario.DoesNotExist):
            pass

    medidor_obj = None
    if medidor_id:
        try:
            medidor_obj = Medidor.objects.get(pk=int(medidor_id), eliminado=False)
        except (ValueError, TypeError, Medidor.DoesNotExist):
            pass

    actualizados = 0
    sin_cambios = 0

    from django.db import transaction
    with transaction.atomic():
        for equipo in queryset:
            antes = {
                'estado_id': getattr(equipo, 'estado_inventario_id', None),
                'cliente_id': getattr(equipo, 'cliente_id', None),
                'proyecto': getattr(equipo, 'proyecto', '') or '',
                'entregado_a_id': getattr(equipo, 'entregado_a_id', None),
                'en_custodia_de_id': getattr(equipo, 'en_custodia_de_id', None),
                'medidor_id': getattr(equipo, 'medidor_id', None),
                'tipo_medidor': getattr(equipo, 'tipo_medidor', '') or '',
            }
            campos = []

            if estado_obj and getattr(equipo, 'estado_inventario_id', None) != estado_obj.id:
                equipo.estado_inventario = estado_obj
                campos.append('Estado')

            if tipo == 'medidor':
                if entregado_obj and equipo.entregado_a_id != entregado_obj.id:
                    equipo.entregado_a = entregado_obj
                    campos.append('Entregado A')
                if cliente_obj and equipo.cliente_id != cliente_obj.id:
                    equipo.cliente = cliente_obj
                    campos.append('Cliente')
                if proyecto and equipo.proyecto != proyecto:
                    equipo.proyecto = proyecto
                    campos.append('Proyecto')
                if tipo_medidor in {'DIRECTO', 'INDIRECTO'} and equipo.tipo_medidor != tipo_medidor:
                    equipo.tipo_medidor = tipo_medidor
                    campos.append('Tipo Medidor')

            elif tipo == 'sim':
                if entregado_obj and equipo.en_custodia_de_id != entregado_obj.id:
                    equipo.en_custodia_de = entregado_obj
                    campos.append('Entregado A')
                if cliente_obj and equipo.cliente_id != cliente_obj.id:
                    equipo.cliente = cliente_obj
                    campos.append('Cliente')
                if medidor_obj and equipo.medidor_id != medidor_obj.id:
                    equipo.medidor = medidor_obj
                    campos.append('Medidor')
                if proyecto and equipo.proyecto != proyecto:
                    equipo.proyecto = proyecto
                    campos.append('Proyecto')

            elif tipo == 'modem':
                if entregado_obj and equipo.entregado_a_id != entregado_obj.id:
                    equipo.entregado_a = entregado_obj
                    campos.append('Entregado A')
                if cliente_obj and equipo.cliente_id != cliente_obj.id:
                    equipo.cliente = cliente_obj
                    campos.append('Cliente')
                if medidor_obj and equipo.medidor_id != medidor_obj.id:
                    equipo.medidor = medidor_obj
                    campos.append('Medidor')
                if proyecto and equipo.proyecto != proyecto:
                    equipo.proyecto = proyecto
                    campos.append('Proyecto')

            if not campos:
                sin_cambios += 1
                continue

            responsable_cambio = (
                (tipo == 'medidor' and entregado_obj and antes['entregado_a_id'] != entregado_obj.id)
                or (tipo == 'sim' and entregado_obj and antes['en_custodia_de_id'] != entregado_obj.id)
                or (tipo == 'modem' and entregado_obj and antes['entregado_a_id'] != entregado_obj.id)
            )
            if responsable_cambio:
                equipo.estado_inventario = _obtener_estado_inventario(
                    'En Trayecto',
                    'Equipo entregado a tecnico o tercero y en traslado operativo',
                )
                if 'Estado' not in campos:
                    campos.append('Estado')

            origen_recepcion = _aplicar_llegada_bodega(equipo, tipo, antes['estado_id'])
            if (
                getattr(equipo, 'entregado_a_id', None) != antes['entregado_a_id']
                or getattr(equipo, 'en_custodia_de_id', None) != antes['en_custodia_de_id']
            ) and 'Entregado A' not in campos:
                campos.append('Entregado A')

            equipo.save()
            if tipo == 'medidor':
                _alinear_cliente_con_medidor(equipo)
            despues = {
                'estado_id': getattr(equipo, 'estado_inventario_id', None),
                'cliente_id': getattr(equipo, 'cliente_id', None),
                'proyecto': getattr(equipo, 'proyecto', '') or '',
                'entregado_a_id': getattr(equipo, 'entregado_a_id', None),
                'en_custodia_de_id': getattr(equipo, 'en_custodia_de_id', None),
                'medidor_id': getattr(equipo, 'medidor_id', None),
                'tipo_medidor': getattr(equipo, 'tipo_medidor', '') or '',
            }
            audit_field_changes(
                actor_id=getattr(request.user, 'id', None),
                action='INVENTORY_BULK_EDIT',
                entity=tipo_item,
                entity_id=str(equipo.pk),
                before=antes,
                after=despues,
                reason=observacion or 'Edición múltiple',
            )

            if tipo_item == 'MEDIDOR':
                identificador = equipo.serie
            elif tipo_item == 'SIM':
                identificador = equipo.imei or equipo.abonado or str(equipo.pk)
            else:
                identificador = equipo.serie

            detalle = observacion or f'Edición múltiple {tipo_item}'
            _registrar_movimiento_inventario(
                equipo, tipo_item, request.user,
                f'Edición múltiple {tipo_item} {identificador}. Campos: {", ".join(campos)}. {detalle}',
                origen=origen_recepcion,
                cambio_estado='Estado' in campos,
            )
            actualizados += 1

    return JsonResponse({
        'success': True,
        'message': (
            f'Se actualizaron {actualizados} equipo(s).'
            + (f' {sin_cambios} ya tenían esos mismos datos.' if sin_cambios else '')
        ).strip(),
        'actualizados': actualizados,
        'sin_cambios': sin_cambios,
    })


@login_required
@role_required(['ADMIN', 'ADMINISTRATIVO', 'TECNICO'])
@require_http_methods(["GET"])
def inventario_plantilla_view(request):
    """Descarga la planilla vacía con las columnas de importación del tipo pedido."""
    tipo = (request.GET.get('tipo') or 'medidor').strip().lower()
    if tipo == 'sim':
        tipo_nombre, archivo = 'SIM', 'plantilla-sim.xlsx'
    elif tipo == 'modem':
        tipo_nombre, archivo = 'MODEMS', 'plantilla-modems.xlsx'
    else:
        tipo_nombre, archivo = 'MEDIDORES', 'plantilla-medidores.xlsx'

    wb = generar_plantilla_inventario(tipo_nombre)
    response = HttpResponse(
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    )
    from web.services.export_filenames import nombre_exportacion_con_fecha
    response['Content-Disposition'] = (
        f'attachment; filename="{nombre_exportacion_con_fecha(archivo)}"'
    )
    wb.save(response)
    return response


@login_required
@role_required(['ADMIN', 'ADMINISTRATIVO', 'TECNICO'])
@require_http_methods(["GET"])
def inventario_exportar_view(request):
    """Exporta equipos a archivo Excel"""
    
    tipo = request.GET.get('tipo', 'medidor')
    modo = (request.GET.get('modo') or 'resumen').strip().lower()
    search = (request.GET.get('search') or request.GET.get('q') or '').strip()
    search_field = (request.GET.get('search_field') or request.GET.get('campo') or 'all').strip()
    limit_raw = (request.GET.get('limit') or '-1').strip()
    proyecto_filtro = (request.GET.get('proyecto') or '').strip()
    caja_filtro = (request.GET.get('caja') or '').strip()
    tipo_medidor_filtro = (request.GET.get('tipo_medidor') or '').strip()
    estado_filtro = (request.GET.get('estado') or '').strip()
    fecha_recepcion_desde = (request.GET.get('fecha_recepcion_desde') or '').strip()
    fecha_recepcion_hasta = (request.GET.get('fecha_recepcion_hasta') or '').strip()
    fecha_entrega_desde = (request.GET.get('fecha_entrega_desde') or '').strip()
    fecha_entrega_hasta = (request.GET.get('fecha_entrega_hasta') or '').strip()
    
    # Obtener datos base (solo activos: los soft-eliminados no se exportan)
    if tipo == 'medidor':
        equipos = Medidor.objects.filter(eliminado=False).select_related('entregado_a', 'estado_inventario', 'cliente', 'en_custodia_de', 'ubicacion_actual').order_by('serie')
        tipo_nombre = 'MEDIDORES'
        nombre_seccion = 'Medidores'
    elif tipo == 'sim':
        equipos = SimCard.objects.filter(eliminado=False).select_related('estado_inventario', 'cliente', 'medidor', 'ubicacion_actual', 'en_custodia_de').order_by('imei')
        tipo_nombre = 'SIM'
        nombre_seccion = 'SIM-Cards'
    elif tipo == 'modem':
        equipos = Modem.objects.filter(eliminado=False).select_related('cliente', 'medidor', 'entregado_a', 'estado_inventario', 'en_custodia_de', 'ubicacion_actual').order_by('serie')
        tipo_nombre = 'MODEMS'
        nombre_seccion = 'Modems'
    else:
        equipos = Medidor.objects.filter(eliminado=False).select_related('entregado_a', 'estado_inventario', 'cliente', 'en_custodia_de', 'ubicacion_actual').order_by('serie')
        tipo_nombre = 'MEDIDORES'
        nombre_seccion = 'Medidores'
    
    # Si es TECNICO, filtrar solo su equipo
    if request.user.rol == 'TECNICO':
        if tipo == 'sim':
            # SimCard usa 'en_custodia_de'
            equipos = equipos.filter(en_custodia_de=request.user)
        else:
            # Medidor y Modem usan 'entregado_a'
            equipos = equipos.filter(entregado_a=request.user)

    if proyecto_filtro:
        equipos = equipos.filter(proyecto__icontains=proyecto_filtro)

    if caja_filtro and tipo in ('medidor', 'modem'):
        equipos = equipos.filter(caja__icontains=caja_filtro)

    if tipo == 'medidor' and tipo_medidor_filtro:
        equipos = equipos.filter(tipo_medidor__iexact=tipo_medidor_filtro)

    if estado_filtro:
        if estado_filtro.isdigit():
            equipos = equipos.filter(estado_inventario_id=int(estado_filtro))
        else:
            equipos = equipos.filter(estado_inventario__nombre__icontains=estado_filtro)

    equipos = _aplicar_rango_fecha(equipos, 'fecha_recepcion', fecha_recepcion_desde, fecha_recepcion_hasta)
    equipos = _aplicar_rango_fecha(equipos, 'fecha_entrega', fecha_entrega_desde, fecha_entrega_hasta)

    buscar_rapido = (request.GET.get('buscar') or '').strip()
    if buscar_rapido:
        equipos = _aplicar_busqueda_rapida(equipos, tipo, buscar_rapido)
    
    # Aplicar búsqueda (según filtros visibles en la tabla)
    if search:
        named_field_map = {
            'medidor': {
                'serie': 'serie',
                'marca': 'marca',
                'caja': 'caja',
                'tipo_medidor': 'tipo_medidor',
                'entregado_a': [
                    'entregado_a__nombre_interno',
                    'entregado_a_otro',
                    'entregado_a_info',
                ],
                'proyecto': 'proyecto',
                'estado': 'estado_inventario__nombre',
                'cliente': 'cliente__numero_cliente',
            },
            'sim': {
                'imei': 'imei',
                'operador': 'operador',
                'abonado': 'abonado',
                'direccion_ip': 'direccion_ip',
                'entregado_a': ['en_custodia_de__nombre_interno', 'entregado_a_nombre', 'entregado_a_otro'],
                'proyecto': 'proyecto',
                'estado': 'estado_inventario__nombre',
                'cliente': 'cliente__numero_cliente',
            },
            'modem': {
                'marca': 'marca',
                'modelo': 'modelo',
                'imei': 'imei',
                'serie': 'serie',
                'caja': 'caja',
                'tecnico': ['tecnico_responsable', 'entregado_a__nombre_interno', 'entregado_a_otro'],
                'entregado_a': ['tecnico_responsable', 'entregado_a__nombre_interno', 'entregado_a_otro'],
                'estado': 'estado_inventario__nombre',
                'cliente': 'cliente__numero_cliente',
                'proyecto': 'proyecto',
            },
        }
        if search_field == 'all':
            if tipo == 'medidor':
                equipos = equipos.filter(
                    Q(serie__icontains=search)
                    | Q(marca__icontains=search)
                    | Q(caja__icontains=search)
                    | Q(tipo_medidor__icontains=search)
                    | Q(entregado_a__nombre_interno__icontains=search)
                    | Q(entregado_a_otro__icontains=search)
                    | Q(entregado_a_info__icontains=search)
                    | Q(estado_inventario__nombre__icontains=search)
                    | Q(cliente__numero_cliente__icontains=search)
                    | Q(proyecto__icontains=search)
                )
            elif tipo == 'sim':
                equipos = equipos.filter(
                    Q(imei__icontains=search)
                    | Q(operador__icontains=search)
                    | Q(abonado__icontains=search)
                    | Q(direccion_ip__icontains=search)
                    | Q(ip_fija__icontains=search)
                    | Q(apn__icontains=search)
                    | Q(en_custodia_de__nombre_interno__icontains=search)
                    | Q(entregado_a_nombre__icontains=search)
                    | Q(entregado_a_otro__icontains=search)
                    | Q(estado_inventario__nombre__icontains=search)
                    | Q(cliente__numero_cliente__icontains=search)
                    | Q(proyecto__icontains=search)
                )
            else:
                equipos = equipos.filter(
                    Q(marca__icontains=search)
                    | Q(modelo__icontains=search)
                    | Q(imei__icontains=search)
                    | Q(serie__icontains=search)
                    | Q(caja__icontains=search)
                    | Q(tecnico_responsable__icontains=search)
                    | Q(entregado_a__nombre_interno__icontains=search)
                    | Q(entregado_a_otro__icontains=search)
                    | Q(estado_inventario__nombre__icontains=search)
                    | Q(cliente__numero_cliente__icontains=search)
                    | Q(proyecto__icontains=search)
                )
        else:
            field_map = {
                'medidor': {
                    '1': 'serie',
                    '2': 'marca',
                    '3': 'caja',
                    '5': 'tipo_medidor',
                    '8': 'entregado_a__nombre_interno',
                    '9': 'proyecto',
                    '10': 'estado_inventario__nombre',
                    '11': 'cliente__numero_cliente',
                },
                'sim': {
                    '1': 'imei',
                    '2': 'operador',
                    '3': 'abonado',
                    '7': ['en_custodia_de__nombre_interno', 'entregado_a_nombre', 'entregado_a_otro'],
                    '9': 'proyecto',
                    '10': 'estado_inventario__nombre',
                    '11': 'cliente__numero_cliente',
                },
                'modem': {
                    '1': 'marca',
                    '2': 'modelo',
                    '3': 'imei',
                    '4': 'serie',
                    '7': 'caja',
                    '8': ['tecnico_responsable', 'entregado_a__nombre_interno', 'entregado_a_otro'],
                    '9': 'estado_inventario__nombre',
                    '10': 'cliente__numero_cliente',
                    '11': 'proyecto',
                },
            }
            # Aceptar claves numéricas (legacy) y nombres de campo de la lista
            field_map[tipo].update(named_field_map.get(tipo, {}))

            if tipo == 'medidor' and search_field in ('4', 'modulo'):
                val = search.lower()
                if val in ['si', 'sí', 'true', '1', 'yes']:
                    equipos = equipos.filter(modulo=True)
                elif val in ['no', 'false', '0']:
                    equipos = equipos.filter(modulo=False)
                else:
                    equipos = equipos.none()
            else:
                campo = field_map.get(tipo, {}).get(search_field)
                if isinstance(campo, (list, tuple)):
                    q_campo = Q()
                    for c in campo:
                        q_campo |= Q(**{f'{c}__icontains': search})
                    equipos = equipos.filter(q_campo)
                elif campo:
                    equipos = equipos.filter(**{f'{campo}__icontains': search})

    # Aplicar cantidad visible (selector Mostrar)
    try:
        limit = int(limit_raw)
    except (TypeError, ValueError):
        limit = -1
    if limit != -1:
        equipos = equipos[:limit]
    
    # Generar archivo Excel
    if modo == 'completo':
        wb = exportar_equipos_excel_completo(equipos, tipo_nombre)
        sufijo_archivo = 'completo'
    else:
        wb = exportar_equipos_excel(equipos, tipo_nombre)
        sufijo_archivo = 'resumen'
    
    # Preparar respuesta HTTP
    response = HttpResponse(
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    )
    from web.services.export_filenames import nombre_exportacion_con_fecha
    filename = nombre_exportacion_con_fecha(f'{nombre_seccion}-{sufijo_archivo}.xlsx')
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    
    wb.save(response)
    return response


@login_required
@admin_or_administrativo
@require_http_methods(["POST"])
def inventario_importar_view(request):
    """Importa equipos desde archivo Excel"""
    
    tipo = request.POST.get('tipo', 'medidor')
    archivo = request.FILES.get('archivo')
    
    if not archivo:
        return JsonResponse({
            'success': False,
            'message': 'No se seleccionó ningún archivo'
        })
    
    try:
        # Mapear tipo a nombre de equipos
        if tipo == 'medidor':
            tipo_nombre = 'MEDIDORES'
        elif tipo == 'sim':
            tipo_nombre = 'SIM'
        elif tipo == 'modem':
            tipo_nombre = 'MODEMS'
        else:
            tipo_nombre = 'MEDIDORES'
        
        import hashlib
        from collections import Counter

        modo = (request.POST.get('modo') or '').strip().lower()
        sha = hashlib.sha256()
        for chunk in archivo.chunks():
            sha.update(chunk)
        firma = sha.hexdigest()
        archivo.seek(0)
        if modo == 'confirmar' and request.POST.get('firma') != firma:
            return JsonResponse({
                'success': False,
                'message': 'El archivo cambió desde la vista previa. Vuelve a revisarlo antes de confirmar.',
            })

        try:
            correcciones = json.loads(request.POST.get('correcciones') or '{}')
        except ValueError:
            correcciones = {}
        if not isinstance(correcciones, dict):
            correcciones = {}

        # Realizar importación (.xlsx o .csv)
        archivo = normalizar_archivo_importacion(archivo)
        simular = modo == 'previsualizar'
        importacion = importar_equipos_excel(
            archivo, request.user, tipo_nombre, simular=simular, correcciones=correcciones
        )

        errores_detalle = list(getattr(importacion, 'errores_detalle', []) or [])
        contador_errores = Counter(error['motivo'] for error in errores_detalle)
        errores_resumen = [
            {'motivo': motivo[:150], 'count': count}
            for motivo, count in contador_errores.most_common(5)
        ]

        return JsonResponse({
            'success': importacion.estado == 'COMPLETADO',
            'preview': simular,
            'firma': firma,
            'message': importacion.observaciones,
            'total_filas': importacion.total_filas,
            'exitosas': importacion.exitosas,
            'fallidas': importacion.fallidas,
            'creadas': getattr(importacion, 'creadas', 0),
            'actualizadas': getattr(importacion, 'actualizadas', 0),
            'sin_cambios': getattr(importacion, 'sin_cambios', 0),
            'con_advertencia': getattr(importacion, 'con_advertencia', 0),
            'advertencias': list(getattr(importacion, 'advertencias_detalle', []) or []),
            'ejemplos': getattr(importacion, 'ejemplos', {}),
            'errores': errores_detalle,
            'importacion_id': None if simular else importacion.id,
            'errores_resumen': errores_resumen,
            'warnings': list(getattr(importacion, 'warnings', []) or [])[:40],
        })
    
    except Exception as e:
        return JsonResponse({
            'success': False,
            'message': f'Error durante la importación: {str(e)}'
        })


@login_required
@admin_or_administrativo
def registro_errores_view(request):
    """Errores de importaciones Excel y de envíos MoreApp (nueva, listado, Excel, clientes)."""
    from django.urls import reverse

    from integraciones.models import MoreAppTareaEnviada

    q = request.GET.get('q', '').strip()
    seccion = (request.GET.get('seccion') or 'todas').strip().lower()
    if seccion not in ('todas', 'importaciones', 'moreapp'):
        seccion = 'todas'

    importaciones = ImportacionExcel.objects.filter(
        fallidas__gt=0
    ).order_by('-fecha_hora')
    if q:
        importaciones = importaciones.filter(
            Q(archivo_original__icontains=q)
            | Q(usuario_nombre__icontains=q)
            | Q(observaciones__icontains=q)
        )

    tareas_error = MoreAppTareaEnviada.objects.filter(
        estado=MoreAppTareaEnviada.ESTADO_ERROR,
    ).select_related('creado_por').order_by('-fecha_creacion')
    if q:
        tareas_error = tareas_error.filter(
            Q(form_name__icontains=q)
            | Q(mensaje__icontains=q)
            | Q(error__icontains=q)
            | Q(cuenta__icontains=q)
            | Q(titulo__icontains=q)
            | Q(creado_por__nombre_interno__icontains=q)
        )

    mostrar_importaciones = seccion in ('todas', 'importaciones')
    mostrar_moreapp = seccion in ('todas', 'moreapp')
    tareas_error_list = list(tareas_error[:200]) if mostrar_moreapp else []

    context = {
        'importaciones': importaciones if mostrar_importaciones else ImportacionExcel.objects.none(),
        'tareas_error': tareas_error_list,
        'q': q,
        'seccion': seccion,
        'total_importaciones': importaciones.count(),
        'total_filas_fallidas': sum(i.fallidas for i in importaciones),
        'total_tareas_error': tareas_error.count(),
        'url_todas': reverse('registro_errores') + (('?q=' + q) if q else ''),
        'url_importaciones': reverse('registro_errores') + '?seccion=importaciones' + (('&q=' + q) if q else ''),
        'url_moreapp': reverse('registro_errores') + '?seccion=moreapp' + (('&q=' + q) if q else ''),
        'mostrar_importaciones': mostrar_importaciones,
        'mostrar_moreapp': mostrar_moreapp,
    }

    return render(request, 'importaciones/registro_errores.html', context)


@login_required
@admin_or_administrativo
def importacion_errores_view(request, pk):
    """Vista detallada de errores de una importación"""
    importacion = get_object_or_404(ImportacionExcel, pk=pk)
    
    # Obtener todos los errores asociados
    errores = importacion.errores.all().order_by('numero_fila')
    
    context = {
        'importacion': importacion,
        'errores': errores,
        'total_errores': errores.count(),
    }
    
    return render(request, 'importaciones/errores.html', context)


@login_required
@admin_or_administrativo
def importacion_errores_excel_view(request, pk):
    """Excel con las filas fallidas: fila, motivo y las columnas originales."""
    import json as _json

    import openpyxl
    from openpyxl.styles import Font, PatternFill

    importacion = get_object_or_404(ImportacionExcel, pk=pk)
    errores = list(importacion.errores.all().order_by('numero_fila'))
    filas = []
    columnas = []
    for error in errores:
        try:
            datos = _json.loads(error.data_cruda or '{}')
        except (TypeError, ValueError):
            datos = {}
        if not isinstance(datos, dict):
            datos = {}
        for col in datos:
            if col not in columnas:
                columnas.append(col)
        filas.append((error, datos))

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = 'Errores'
    ws.append(['Fila', 'Motivo'] + columnas)
    for celda in ws[1]:
        celda.font = Font(bold=True, color='FFFFFF')
        celda.fill = PatternFill('solid', fgColor='C0392B')
    for error, datos in filas:
        ws.append([error.numero_fila, error.motivo] + [
            '' if datos.get(col) is None else str(datos.get(col)) for col in columnas
        ])
    ws.column_dimensions['B'].width = 70
    ws.freeze_panes = 'A2'

    response = HttpResponse(
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    )
    response['Content-Disposition'] = f'attachment; filename="errores_importacion_{importacion.pk}.xlsx"'
    wb.save(response)
    return response


@login_required
@admin_or_administrativo
def importacion_corregir_fila_view(request, importacion_id, error_id):
    """AJAX: Obtener detalles de error para edición o procesar corrección"""
    if request.method == 'GET':
        error = get_object_or_404(ImportacionExcelError, pk=error_id, importacion_id=importacion_id)
        
        return JsonResponse({
            'numero_fila': error.numero_fila,
            'motivo': error.motivo,
            'data_cruda': error.data_cruda,
            'error_id': error.id,
        })
    
    elif request.method == 'POST':
        # Procesar reintentos de datos corregidos
        error = get_object_or_404(ImportacionExcelError, pk=error_id, importacion_id=importacion_id)
        importacion = error.importacion
        
        try:
            datos_raw = request.POST.get('datos_corregidos', '').strip()
            datos_corregidos = _parsear_datos_crudos_para_correccion(datos_raw)
            
            # Determinar el tipo de equipo y procesar
            tipo_equipo = importacion.tipo
            
            if tipo_equipo == 'EQUIPOS':
                # Determinar el tipo específico (MEDIDORES, SIM, MODEMS)
                tipo_especifico = _inferir_tipo_equipo_desde_datos(datos_corregidos)
                resultado = _procesar_datos_corregidos(
                    datos_corregidos, 
                    request.user,
                    tipo_especifico
                )
                
                if resultado['success']:
                    # Marcar error como resuelto
                    error.motivo = f"✓ Corregido por {request.user.nombre_interno} el {datetime.now().strftime('%d/%m/%Y %H:%M')}"
                    error.save()
                    
                    # Actualizar estadísticas de importación
                    importacion.fallidas = max(0, importacion.fallidas - 1)
                    importacion.exitosas += 1
                    importacion.save()
                    
                    return JsonResponse({
                        'success': True,
                        'message': f'Dato corregido e importado: {resultado.get("detalle", "")}',
                        'reload': True
                    })
                else:
                    return JsonResponse({
                        'success': False,
                        'message': f'Error al procesar: {resultado.get("error", "Error desconocido")}'
                    })
            else:
                return JsonResponse({
                    'success': False,
                    'message': 'Tipo de importación no soportado para corrección'
                })
        
        except json.JSONDecodeError as e:
            return JsonResponse({
                'success': False,
                'message': f'Error en formato JSON: {str(e)}'
            })
        except Exception as e:
            return JsonResponse({
                'success': False,
                'message': f'Error al corregir: {str(e)}'
            })


def _parsear_datos_crudos_para_correccion(datos_raw):
    """Convierte el contenido de data_cruda a una lista Python utilizable."""
    if not datos_raw:
        raise ValueError('No se recibieron datos para corregir')

    normalizado = datos_raw.encode('utf-8').decode('unicode_escape')
    normalizado = normalizado.replace('\r', ' ').replace('\n', ' ').strip()

    def reemplazar_datetime(match):
        year, month, day = match.groups()
        return f"'{int(day):02d}-{int(month):02d}-{year}'"

    normalizado = re.sub(
        r'datetime\.datetime\((\d+),\s*(\d+),\s*(\d+)(?:,\s*\d+,\s*\d+(?:,\s*\d+)?)?\)',
        reemplazar_datetime,
        normalizado,
    )

    try:
        datos = ast.literal_eval(normalizado)
    except Exception as exc:
        raise ValueError(f'No se pudo interpretar la fila corregida: {exc}')

    if not isinstance(datos, list):
        raise ValueError('La corrección debe resolverse como una lista de valores')

    return datos


def _inferir_tipo_equipo_desde_datos(datos):
    """Infiere MEDIDORES, SIM o MODEMS según la estructura de la fila."""
    if not isinstance(datos, list):
        return 'MEDIDORES'
    if len(datos) >= 18:
        return 'MODEMS'
    if len(datos) >= 11:
        primer = datos[0]
        segundo = datos[1] if len(datos) > 1 else None
        primer_str = str(primer).strip() if primer is not None else ''
        segundo_str = str(segundo).strip() if segundo is not None else ''
        if primer_str.isdigit() and (hasattr(segundo, 'date') or '-' in segundo_str or '/' in segundo_str):
            return 'MEDIDORES'
        return 'SIM'
    return 'MEDIDORES'


def _procesar_datos_corregidos(datos, usuario, tipo_equipo):
    """
    Procesa datos corregidos manualmente por el usuario.
    Datos debe ser una lista: [fecha_recepcion, bodega, marca, caja, serie, modulo, ...]
    """
    try:
        from datetime import datetime as dt
        
        if tipo_equipo == 'MEDIDORES':
            if not isinstance(datos, list) or len(datos) < 11:
                return {
                    'success': False,
                    'error': 'Se requieren 11 campos: #, fecha_recepcion, bodega, marca, caja, medidor, modulo, fecha_entrega, entregado_a, estado, cliente'
                }

            correlativo = datos[0]
            fecha_recepcion = datos[1]
            bodega_ref = datos[2]
            marca = datos[3]
            caja = str(datos[4]).strip() if datos[4] is not None else ''
            serie = str(datos[5]).strip() if datos[5] is not None else ''
            modulo = str(datos[6]).strip() if len(datos) > 6 and datos[6] is not None else ''
            fecha_entrega = datos[7] if len(datos) > 7 else None
            entregado_a_info = str(datos[8]).strip() if len(datos) > 8 and datos[8] is not None else ''
            estado_nombre = str(datos[9]).strip() if len(datos) > 9 and datos[9] is not None else ''
            cliente_numero = str(datos[10]).strip() if len(datos) > 10 and datos[10] is not None else ''
            
            # Validaciones
            if not all([fecha_recepcion, serie]):
                return {
                    'success': False,
                    'error': 'Faltan campos requeridos'
                }
            
            # Verificar duplicados (solo serie es identificador único)
            if Medidor.objects.filter(serie=serie).exists():
                return {
                    'success': False,
                    'error': f'Ya existe medidor con serie {serie}'
                }
            
            # Convertir fechas admitiendo dd-mm-yyyy, dd/mm/yyyy y datetime
            def parse_fecha(valor):
                if not valor:
                    return None
                if hasattr(valor, 'date'):
                    return valor.date()
                if isinstance(valor, str):
                    for fmt in ('%d-%m-%Y', '%d/%m/%Y', '%Y-%m-%d'):
                        try:
                            return dt.strptime(valor.strip(), fmt).date()
                        except ValueError:
                            continue
                return None

            fecha_recepcion = parse_fecha(fecha_recepcion)
            fecha_entrega = parse_fecha(fecha_entrega)

            if not fecha_recepcion:
                return {
                    'success': False,
                    'error': 'La fecha de recepción no es válida'
                }
            
            # Obtener o crear ubicación
            bodega = Ubicacion.objects.filter(nombre__icontains='Bodega').first()
            if not bodega:
                bodega = Ubicacion.objects.create(
                    tipo='BODEGA_DELCO',
                    nombre='Bodega Principal'
                )
            
            estado = EstadoInventario.objects.filter(nombre__iexact=estado_nombre).first() if estado_nombre else None
            if not estado:
                estado = EstadoInventario.objects.filter(nombre='BODEGA').first()
            if not estado:
                estado = EstadoInventario.objects.create(nombre='BODEGA')

            cliente_obj = None
            if cliente_numero:
                cliente_obj = Cliente.objects.filter(numero_cliente=cliente_numero).first()
                if not cliente_obj:
                    cliente_obj = Cliente.objects.create(
                        numero_cliente=cliente_numero,
                        direccion=f'Cliente {cliente_numero}',
                        comuna='Por definir'
                    )

            modulo_bool = None
            if modulo:
                modulo_bool = modulo.lower() in ('si', 'sí', 'true', '1', 'yes')
            
            # Crear medidor
            medidor = Medidor.objects.create(
                fecha_recepcion=fecha_recepcion,
                bodega=str(bodega_ref).strip() if bodega_ref else '',
                marca=str(marca).strip() if marca else '',
                caja=caja,
                serie=serie,
                modulo=modulo_bool,
                fecha_entrega=fecha_entrega,
                entregado_a_info=entregado_a_info,
                estado_inventario=estado,
                cliente=cliente_obj,
                ubicacion_actual=bodega
            )

            observaciones = []
            if correlativo:
                observaciones.append(f'Correlativo: {correlativo}')
            if modulo:
                observaciones.append(f'Modulo original: {modulo}')
            if observaciones:
                medidor.observaciones = ' | '.join(observaciones)
                medidor.save(update_fields=['observaciones'])
            
            return {
                'success': True,
                'detalle': f'Medidor serie {serie} caja {caja}'
            }
        
        elif tipo_equipo == 'SIM':
            # Similar para SIM
            if not isinstance(datos, list) or len(datos) < 3:
                return {
                    'success': False,
                    'error': 'Se requieren al menos 3 campos: msisdn, proveedor, serie_plastico'
                }
            
            msisdn = str(datos[0]).strip()
            proveedor = str(datos[1]).strip()
            plastico = str(datos[2]).strip()
            ip = str(datos[3]).strip() if len(datos) > 3 else ''
            
            if SimCard.objects.filter(msisdn=msisdn).exists():
                return {
                    'success': False,
                    'error': f'Ya existe SIM con msisdn {msisdn}'
                }
            
            bodega = Ubicacion.objects.filter(nombre__icontains='Bodega').first()
            if not bodega:
                bodega = Ubicacion.objects.create(
                    tipo='BODEGA_DELCO',
                    nombre='Bodega Principal'
                )
            
            estado = EstadoInventario.objects.filter(nombre='BODEGA').first()
            if not estado:
                estado = EstadoInventario.objects.create(nombre='BODEGA')
            
            sim = SimCard.objects.create(
                msisdn=msisdn,
                proveedor=proveedor,
                serie_plastico=plastico,
                ip_fija=ip if ip else None,
                estado_inventario=estado,
                ubicacion_actual=bodega
            )
            
            return {
                'success': True,
                'detalle': f'SIM {msisdn}'
            }
        
        elif tipo_equipo == 'MODEMS':
            # Formato real de módems: 18 columnas (A-R)
            if not isinstance(datos, list) or len(datos) < 18:
                return {
                    'success': False,
                    'error': 'Se requieren 18 campos para módems según la plantilla A-R'
                }

            marca = str(datos[0]).strip() if datos[0] is not None else ''
            modelo = str(datos[1]).strip() if datos[1] is not None else ''
            imei = str(datos[2]).strip() if datos[2] is not None else ''
            serie = str(datos[3]).strip() if datos[3] is not None else ''
            fecha_recepcion = datos[4]
            fecha_entrega = datos[5]
            caja = str(datos[6]).strip() if datos[6] is not None else ''
            tecnico_responsable = str(datos[7]).strip() if datos[7] is not None else ''
            cliente_numero = str(datos[8]).strip() if datos[8] is not None else ''
            medidor_serie = str(datos[9]).strip() if datos[9] is not None else ''
            observaciones = str(datos[10]).strip() if datos[10] is not None else ''
            ip = str(datos[11]).strip() if datos[11] is not None else ''
            puerto = str(datos[12]).strip() if datos[12] is not None else ''
            marca_secundaria = str(datos[13]).strip() if datos[13] is not None else ''
            retirado = str(datos[14]).strip() if datos[14] is not None else ''
            serie_secundaria = str(datos[15]).strip() if datos[15] is not None else ''
            irregularidad = str(datos[16]).strip() if datos[16] is not None else ''
            proyecto = str(datos[17]).strip() if datos[17] is not None else ''
            
            if Modem.objects.filter(serie=serie).exists():
                return {
                    'success': False,
                    'error': f'Ya existe módem con serie {serie}'
                }

            def parse_fecha(valor):
                if not valor:
                    return None
                if hasattr(valor, 'date'):
                    return valor.date()
                if isinstance(valor, str):
                    for fmt in ('%d-%m-%Y', '%d/%m/%Y', '%Y-%m-%d'):
                        try:
                            return dt.strptime(valor.strip(), fmt).date()
                        except ValueError:
                            continue
                return None

            fecha_recepcion = parse_fecha(fecha_recepcion)
            fecha_entrega = parse_fecha(fecha_entrega)
            
            bodega = Ubicacion.objects.filter(nombre__icontains='Bodega').first()
            if not bodega:
                bodega = Ubicacion.objects.create(
                    tipo='BODEGA_DELCO',
                    nombre='Bodega Principal'
                )
            
            estado = EstadoInventario.objects.filter(nombre='BODEGA').first()
            if not estado:
                estado = EstadoInventario.objects.create(nombre='BODEGA')

            cliente_obj = None
            if cliente_numero:
                cliente_obj = Cliente.objects.filter(numero_cliente=cliente_numero).first()
                if not cliente_obj:
                    cliente_obj = Cliente.objects.create(
                        numero_cliente=cliente_numero,
                        direccion=f'Cliente {cliente_numero}',
                        comuna='Por definir'
                    )

            medidor_obj = None
            if medidor_serie:
                medidor_obj = Medidor.objects.filter(serie=medidor_serie).first()
            
            modem = Modem.objects.create(
                fecha_recepcion=fecha_recepcion,
                fecha_entrega=fecha_entrega,
                bodega='',
                marca=marca,
                modelo=modelo,
                imei=imei or None,
                caja=caja,
                serie=serie,
                tecnico_responsable=tecnico_responsable,
                cliente=cliente_obj,
                medidor=medidor_obj,
                observaciones=observaciones,
                ip=ip,
                puerto=puerto,
                marca_secundaria=marca_secundaria,
                retirado=retirado,
                serie_secundaria=serie_secundaria,
                irregularidad=irregularidad,
                proyecto=proyecto,
                estado_inventario=estado,
                ubicacion_actual=bodega
            )
            
            return {
                'success': True,
                'detalle': f'Módem serie {serie} marca {marca}'
            }

        else:
            return {
                'success': False,
                'error': 'Tipo de equipo no soportado'
            }
    
    except Exception as e:
        return {
            'success': False,
            'error': str(e)
        }


def profile_view(request):
    """Vista de perfil del usuario - retorna JSON con datos del usuario"""
    
    return JsonResponse({
        'rut': request.user.rut,
        'nombre_interno': request.user.nombre_interno,
        'nombre': request.user.nombre,
        'apellido': request.user.apellido,
        'email': request.user.email,
        'rol': request.user.rol,
        'is_active': request.user.is_active,
        'date_joined': (
            request.user.fecha_creacion.strftime('%d/%m/%Y %H:%M')
            if getattr(request.user, 'fecha_creacion', None)
            else ''
        ),
    })


@login_required
@role_required(['ADMIN'])
def usuarios_list_view(request):
    """Listar todos los usuarios activos y pasar roles para filtro select"""
    from usuarios.models import Usuario
    q = (request.GET.get('q') or '').strip()
    usuarios = Usuario.objects.filter(is_active=True).order_by('nombre_interno')
    if q:
        usuarios = usuarios.filter(
            Q(rut__icontains=q)
            | Q(nombre__icontains=q)
            | Q(apellido__icontains=q)
            | Q(email__icontains=q)
            | Q(nombre_interno__icontains=q)
            | Q(rol__icontains=q)
        )
    roles_order = ['ADMIN', 'ADMINISTRATIVO', 'SUPERVISOR', 'TECNICO', 'GERENCIA', 'AUDITOR', 'SOLO_LECTURA', 'PREVENCIONISTA']
    context = {
        'usuarios': usuarios,
        'roles_order': roles_order,
        'total_usuarios': usuarios.count(),
        'q': q,
        'seccion_usuarios': 'interno',
    }
    return render(request, 'usuarios/list.html', context)


@login_required
@role_required(['ADMIN'])
def usuario_crear_view(request):
    """Crear un nuevo usuario"""
    from usuarios.models import Usuario
    
    if request.method == "POST":
        rut = request.POST.get('rut', '').strip()
        nombre_interno = request.POST.get('nombre_interno', '').strip()
        email = request.POST.get('email', '').strip()
        nombre = request.POST.get('nombre', '').strip()
        apellido = request.POST.get('apellido', '').strip()
        password = request.POST.get('password', '').strip()
        rol = request.POST.get('rol', 'ADMINISTRATIVO').strip()
        
        # Validaciones
        if not all([rut, nombre_interno, email, password, rol]):
            messages.error(request, "Todos los campos son obligatorios")
            return redirect('usuario_crear')
        
        if Usuario.objects.filter(rut=rut).exists():
            messages.error(request, f"Ya existe un usuario con RUT {rut}")
            return redirect('usuario_crear')
        
        if Usuario.objects.filter(email=email).exists():
            messages.error(request, f"Ya existe un usuario con email {email}")
            return redirect('usuario_crear')

        try:
            usuario = Usuario.objects.create_user(
                rut=rut,
                email=email,
                password=password,
                nombre_interno=nombre_interno,
                nombre=nombre,
                apellido=apellido,
                rol=rol,
                is_active=True
            )
            messages.success(request, f"Usuario {nombre_interno} ({rol}) creado correctamente")
            return redirect('usuarios_list')
        except Exception as e:
            messages.error(request, f"Error al crear usuario: {str(e)}")
            return redirect('usuario_crear')
    
    roles = ['ADMIN', 'ADMINISTRATIVO', 'SUPERVISOR', 'TECNICO', 'GERENCIA', 'AUDITOR', 'SOLO_LECTURA', 'PREVENCIONISTA']
    context = {'roles': roles, 'seccion_usuarios': 'interno'}
    return render(request, 'usuarios/crear.html', context)


@login_required
@role_required(['ADMIN'])
def usuario_editar_view(request, pk):
    """Editar un usuario"""
    from usuarios.models import Usuario
    
    try:
        usuario = Usuario.objects.get(pk=pk)
    except Usuario.DoesNotExist:
        messages.error(request, "Usuario no encontrado")
        return redirect('usuarios_list')
    
    if request.method == "POST":
        nombre_interno = request.POST.get('nombre_interno', '').strip()
        rol = request.POST.get('rol', usuario.rol).strip()
        nueva_contrasena = request.POST.get('nueva_contrasena', '').strip()
        confirmar_contrasena = request.POST.get('confirmar_contrasena', '').strip()
        # Cambiar contraseña solo si ambos campos están llenos y coinciden
        if nueva_contrasena or confirmar_contrasena:
            if nueva_contrasena != confirmar_contrasena:
                error_msg = "Las contraseñas no coinciden"
                if request.headers.get('x-requested-with') == 'XMLHttpRequest':
                    return JsonResponse({'success': False, 'error': error_msg})
                messages.error(request, error_msg)
                return redirect('usuario_editar', pk=pk)
            usuario.set_password(nueva_contrasena)
        usuario.nombre_interno = nombre_interno
        usuario.rol = rol
        usuario.save()

        if request.headers.get('x-requested-with') == 'XMLHttpRequest':
            return JsonResponse({
                'success': True,
                'usuario': {
                    'id': usuario.id,
                    'nombre_interno': usuario.nombre_interno,
                    'nombre': usuario.nombre,
                    'apellido': usuario.apellido,
                    'email': usuario.email,
                    'rol': usuario.rol,
                }
            })
        messages.success(request, "Usuario actualizado correctamente")
        return redirect('usuarios_list')
    
    roles = ['ADMIN', 'ADMINISTRATIVO', 'SUPERVISOR', 'TECNICO', 'GERENCIA', 'AUDITOR', 'SOLO_LECTURA', 'PREVENCIONISTA']
    context = {
        'usuario': usuario,
        'roles': roles,
    }
    return render(request, 'usuarios/editar.html', context)


@login_required
@role_required(['ADMIN'])
def usuario_reset_password_view(request, pk):
    """Restablecer contraseña de un usuario (solo ADMIN)"""
    from usuarios.models import Usuario
    
    try:
        usuario = Usuario.objects.get(pk=pk)
    except Usuario.DoesNotExist:
        messages.error(request, "Usuario no encontrado")
        return redirect('usuarios_list')
    
    # No permitir cambiar contraseña de admins
    if usuario.rol == 'ADMIN':
        messages.error(request, "No se puede cambiar la contraseña de administradores desde aquí")
        return redirect('usuario_editar', pk=pk)
    
    if request.method == "POST":
        new_password = request.POST.get('new_password', '').strip()
        confirm_password = request.POST.get('confirm_password', '').strip()
        
        if not new_password:
            messages.error(request, "La contraseña no puede estar vacía")
            return redirect('usuario_editar', pk=pk)
        
        if new_password != confirm_password:
            messages.error(request, "Las contraseñas no coinciden")
            return redirect('usuario_editar', pk=pk)
        
        if len(new_password) < 6:
            messages.error(request, "La contraseña debe tener al menos 6 caracteres")
            return redirect('usuario_editar', pk=pk)
        
        usuario.set_password(new_password)
        usuario.save()
        
        messages.success(request, f"Contraseña de {usuario.nombre_interno} restablecida correctamente")
        return redirect('usuario_editar', pk=pk)
    
    return redirect('usuario_editar', pk=pk)


@login_required
def clientes_list_view(request):
    """Lista de clientes activos con paginación servidor (no carga todo el padrón en HTML)."""
    from django.db.models import Count
    from web.services.filtros_export import es_sin_proyecto, queryset_clientes_filtrado

    q = (request.GET.get('q') or '').strip()
    numero_cliente_filtro = (request.GET.get('numero_cliente') or '').strip()
    comuna_filtro = (request.GET.get('comuna') or '').strip()
    sector_filtro = (request.GET.get('sector') or '').strip()
    tipo_suministro_filtro = (request.GET.get('tipo_suministro') or '').strip()
    proyecto_filtro = (request.GET.get('proyecto') or '').strip()
    marca_filtro = (request.GET.get('marca') or request.GET.get('meter_manufacturer_id') or '').strip()
    serie_filtro = (request.GET.get('serie') or request.GET.get('meter_serial_n_1') or '').strip()
    empresa_filtro = (request.GET.get('empresa') or '').strip()
    ip_filtro = (request.GET.get('ip') or '').strip()
    nombre_filtro = (request.GET.get('nombre') or request.GET.get('customer_name') or '').strip()
    solo_duplicados = (request.GET.get('solo_duplicados') or '') == '1'
    alarma = (request.GET.get('alarma') or '').strip().lower()

    base_activos = queryset_clientes_filtrado(request, aplicar_filtros=False)
    clientes_qs = queryset_clientes_filtrado(request, aplicar_filtros=True)

    def _valores_filtro(campo):
        """Valores únicos para combos (sin repetir por espacios/mayúsculas)."""
        unicos = {}
        for valor in (
            base_activos.order_by()
            .exclude(**{f'{campo}__isnull': True})
            .exclude(**{campo: ''})
            .values_list(campo, flat=True)
            .distinct()
        ):
            if valor is None:
                continue
            texto = str(valor).strip()
            if not texto:
                continue
            # Ignorar valores basura frecuentes en imports
            if texto.casefold() in {'null', 'nulo', 'none', '-'}:
                continue
            # Proyecto: no listar variantes de "sin proyecto" (ya hay opción fija en el filtro)
            if campo == 'proyecto' and es_sin_proyecto(texto):
                continue
            clave = texto.casefold()
            if clave not in unicos:
                unicos[clave] = texto
        return sorted(unicos.values(), key=lambda item: item.casefold())

    from web.perf_cache import TTL_MEDIO, cache_get_or_set

    def _opciones_clientes():
        # order_by() limpia el ordenamiento: si no, sus campos entran al GROUP BY
        # y cada grupo cuenta 1 (nunca se detectarían duplicados).
        duplicados = (
            base_activos
            .order_by()
            .values('numero_cliente')
            .annotate(c=Count('id'))
            .filter(c__gt=1)
            .values_list('numero_cliente', flat=True)
        )
        return {
            'comunas': _valores_filtro('comuna'),
            'sectores': _valores_filtro('sector'),
            'tipos': _valores_filtro('tipo_suministro'),
            'proyectos': _valores_filtro('proyecto'),
            'marcas': _valores_filtro('meter_manufacturer_id'),
            'empresas': _valores_filtro('empresa'),
            'duplicados': sorted(duplicados),
        }

    opciones_clientes = cache_get_or_set('clientes:opciones_filtro', _opciones_clientes, TTL_MEDIO)
    comunas_disponibles = opciones_clientes['comunas']
    sectores_disponibles = opciones_clientes['sectores']
    tipos_suministro_disponibles = opciones_clientes['tipos']
    proyectos_disponibles = opciones_clientes['proyectos']
    marcas_disponibles = opciones_clientes['marcas']
    empresas_disponibles = opciones_clientes['empresas']
    numeros_duplicados = set(opciones_clientes['duplicados'])

    total_fichas = clientes_qs.count()
    total_clientes = clientes_qs.values('numero_cliente').distinct().count()
    page_obj, per_page = paginar_consulta(request, clientes_qs, opciones=(25, 50, 100, 200))
    ultima_importacion_clientes = ImportacionExcel.objects.filter(tipo='CLIENTES').order_by('-id').first()

    query_params = consulta_sin_pagina(request.GET)

    from web.services.dashboard_metrics import ALARMAS_CLIENTES_LABELS
    alarma_label = ALARMAS_CLIENTES_LABELS.get(alarma, '')
    puede_editar = request.user.rol in ['ADMIN', 'ADMINISTRATIVO', 'SUPERVISOR']

    context = {
        'clientes': page_obj.object_list,
        'page_obj': page_obj,
        'query_string': query_params.urlencode(),
        'q': q,
        'numero_cliente_seleccionado': numero_cliente_filtro,
        'comuna_seleccionada': comuna_filtro,
        'sector_seleccionado': sector_filtro,
        'tipo_suministro_seleccionado': tipo_suministro_filtro,
        'proyecto_seleccionado': proyecto_filtro,
        'marca_seleccionada': marca_filtro,
        'serie_seleccionada': serie_filtro,
        'empresa_seleccionada': empresa_filtro,
        'ip_seleccionada': ip_filtro,
        'nombre_seleccionado': nombre_filtro,
        'comunas_disponibles': comunas_disponibles,
        'sectores_disponibles': sectores_disponibles,
        'tipos_suministro_disponibles': tipos_suministro_disponibles,
        'proyectos_disponibles': proyectos_disponibles,
        'marcas_disponibles': marcas_disponibles,
        'empresas_disponibles': empresas_disponibles,
        'solo_duplicados': solo_duplicados,
        'alarma': alarma,
        'alarma_label': alarma_label,
        'per_page': per_page,
        'total_clientes': total_clientes,
        'total_fichas': total_fichas,
        'numeros_duplicados': numeros_duplicados,
        'numeros_duplicados_json': json.dumps(sorted(numeros_duplicados)),
        'total_numeros_duplicados': len(numeros_duplicados),
        'ultima_importacion_total_filas': ultima_importacion_clientes.total_filas if ultima_importacion_clientes else None,
        'puede_editar': puede_editar,
        'tipo_medidor_choices': Medidor.TIPO_MEDIDOR_CHOICES if puede_editar else [],
        'estados_disponibles': _estados_medidor_alta() if puede_editar else [],
        'paginacion_servidor': True,
        'estado_restriccion_choices': _cliente_estado_restriccion_choices(),
    }
    return render(request, 'clientes/list.html', context)


@login_required
@role_required(['ADMIN', 'ADMINISTRATIVO', 'GERENCIA', 'AUDITOR'])
def clientes_exportar_view(request):
    """Exportar clientes a Excel (respeta filtros activos salvo padrón completo)."""
    from web.services.filtros_export import queryset_clientes_filtrado
    from web.services.export_filenames import nombre_exportacion_con_fecha

    modo = (request.GET.get('modo') or 'filtrado').strip().lower()
    if modo in ('completo_padron', 'padron', 'todos', 'full'):
        clientes = queryset_clientes_filtrado(request, aplicar_filtros=False)
        filename = 'clientes_padron_completo.xlsx'
    elif modo in ('completo', 'historial'):
        from importaciones.utils import exportar_clientes_excel_completo
        clientes = queryset_clientes_filtrado(request, aplicar_filtros=True)
        wb = exportar_clientes_excel_completo(clientes)
        response = HttpResponse(
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        )
        filename = nombre_exportacion_con_fecha('clientes_completos.xlsx')
        response['Content-Disposition'] = f'attachment; filename="{filename}"'
        wb.save(response)
        return response
    else:
        clientes = queryset_clientes_filtrado(request, aplicar_filtros=True)
        filename = 'clientes_filtrado.xlsx'

    wb = exportar_clientes_excel(clientes)

    response = HttpResponse(
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    )
    filename = nombre_exportacion_con_fecha(filename)
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    wb.save(response)
    return response


@login_required
@role_required(['ADMIN', 'ADMINISTRATIVO', 'SUPERVISOR'])
def clientes_importar_view(request):
    """Importar clientes desde archivo Excel."""
    archivo = request.FILES.get('archivo')
    modo_importacion = (request.POST.get('modo_importacion', 'incremental') or 'incremental').strip().lower()
    sincronizar_completo = modo_importacion in ('sync', 'sincronizar', 'completo', 'full')
    if not archivo:
        return JsonResponse({'success': False, 'message': 'No se seleccionó ningún archivo'})

    filename = getattr(archivo, 'name', '')
    if not filename.lower().endswith(('.xlsx', '.csv')):
        return JsonResponse({'success': False, 'message': 'Solo se aceptan archivos Excel .xlsx o CSV .csv'})

    try:
        archivo = normalizar_archivo_importacion(archivo)
        importacion = importar_clientes_excel(archivo, request.user, sincronizar_completo=sincronizar_completo)
        errores = list(importacion.errores.values_list('motivo', flat=True).distinct()[:30])
        advertencias = list(dict.fromkeys(getattr(importacion, 'warnings', [])))[:40]
        warning_summary = getattr(importacion, 'warning_summary', {}) or {}
        clientes_unicos_archivo = int(warning_summary.get('clientes_unicos_detectados') or 0)
        clientes_unicos_sistema = (
            Cliente.objects.filter(activo=True)
            .exclude(numero_cliente__in=['', '0'])
            .values('numero_cliente')
            .distinct()
            .count()
        )

        if importacion.estado == 'COMPLETADO':
            message = (
                f'Importación completada: {clientes_unicos_archivo} clientes en el archivo '
                f'({importacion.exitosas} filas correctas'
                f'{f", {importacion.fallidas} con error" if importacion.fallidas else ""}). '
                f'En el sistema hay {clientes_unicos_sistema} clientes.'
            )
        else:
            message = (
                f'Importación con problemas: {importacion.exitosas} filas correctas '
                f'y {importacion.fallidas} con error. '
                f'Clientes en archivo: {clientes_unicos_archivo}. '
                f'En el sistema: {clientes_unicos_sistema}.'
            )

        return JsonResponse({
            'success': importacion.estado == 'COMPLETADO',
            'message': message,
            'details': importacion.observaciones,
            'modo_importacion': 'sincronizacion_completa' if sincronizar_completo else 'incremental',
            'errors': errores,
            'warnings': advertencias,
            'warning_summary': warning_summary,
            'exitosas': importacion.exitosas,
            'fallidas': importacion.fallidas,
            'total_filas': importacion.total_filas,
            'clientes_unicos_archivo': clientes_unicos_archivo,
            'clientes_unicos_sistema': clientes_unicos_sistema,
            'importacion_id': importacion.id,
        })
    except Exception as e:
        return JsonResponse({'success': False, 'message': f'Error durante la importación: {str(e)}'})


def _url_alta_cliente():
    from django.urls import reverse
    return reverse('clientes_list') + '?nuevo=1'


def _estados_medidor_alta():
    estados_permitidos = [
        'En bodega', 'En Trayecto', 'Instalado', 'Retirado',
        'En reparación', 'Dado de baja', 'En peaje',
    ]
    estados = list(EstadoInventario.objects.filter(nombre__in=estados_permitidos))
    estados.sort(key=lambda e: (e.nombre or '').casefold())
    return estados


@login_required
@role_required(['ADMIN', 'ADMINISTRATIVO'])
def cliente_crear_view(request):
    """Crear cliente (roles ADMIN y ADMINISTRATIVO). El formulario vive en el popup de la lista."""
    if request.method != 'POST':
        return redirect(_url_alta_cliente())
    numero_cliente = request.POST.get('numero_cliente', '').strip()
    comuna = request.POST.get('comuna', '').strip()
    tipo_suministro = request.POST.get('tipo_suministro', '').strip()
    sector = request.POST.get('sector', '').strip()
    customer_name = request.POST.get('customer_name', '').strip()
    installation_address = request.POST.get('installation_address', '').strip()
    # Dirección base se deriva de la instalación (ya no se pide por separado).
    direccion = installation_address
    proyecto = request.POST.get('proyecto', '').strip()
    medidor_opcion = request.POST.get('medidor_opcion', '').strip().lower()
    if medidor_opcion not in {'crear_medidor', 'sin_medidor', 'asignar_lista'}:
        # Compatibilidad: si viene serie sin opción, asumir asignación.
        if request.POST.get('meter_serial_n_1', '').strip():
            medidor_opcion = 'asignar_lista'
        else:
            medidor_opcion = ''
    sin_medidor = medidor_opcion == 'sin_medidor'
    meter_manufacturer_id = request.POST.get('meter_manufacturer_id', '').strip()
    meter_serial_n_1 = '' if sin_medidor else request.POST.get('meter_serial_n_1', '').strip()
    ultimo_acceso = request.POST.get('ultimo_acceso', '').strip()
    ultimo_perfil_carga = request.POST.get('ultimo_perfil_carga', '').strip()
    ultimo_reset = request.POST.get('ultimo_reset', '').strip()
    ultimo_registro_facturacion = request.POST.get('ultimo_registro_facturacion', '').strip()
    note = request.POST.get('note', '').strip()
    ip = normalize_ip_value(request.POST.get('ip', '').strip()) or ''
    puerto = request.POST.get('puerto', '').strip()
    modem = request.POST.get('modem', '').strip()
    fecha_registro = request.POST.get('fecha_registro', '').strip()
    estado_restriccion = (request.POST.get('estado_restriccion') or '').strip().upper()
    justificacion_restriccion = (request.POST.get('justificacion_restriccion') or '').strip()
    codigos_ok = {c for c, _ in _cliente_estado_restriccion_choices()}
    if estado_restriccion and estado_restriccion not in codigos_ok:
        estado_restriccion = ''

    proyecto_final = proyecto or None
    ultimo_perfil_carga_final = ultimo_perfil_carga or 'SIN PERFIL'
    meter_exists_other_active = bool(
        meter_serial_n_1
        and Cliente.objects.filter(meter_serial_n_1__iexact=meter_serial_n_1, activo=True).exists()
    )
    modem_assigned_other_active = bool(
        modem
        and Cliente.objects.filter(modem__iexact=modem, activo=True).exists()
    )
    ip_assigned_other_active = bool(
        ip
        and Cliente.objects.filter(ip__iexact=ip, activo=True).exists()
    )
    modem_estado = None
    if modem:
        modem_obj = Modem.objects.filter(serie__iexact=modem).select_related('estado_inventario').first()
        if modem_obj and modem_obj.estado_inventario:
            modem_estado = modem_obj.estado_inventario.nombre

    validation_issues = merge_issues(
        validate_ip_format(ip),
        validate_ip_port_coherence(ip, puerto),
        validate_ip_duplicate_on_active_clients(ip, ip_assigned_other_active),
        validate_ip_restricted_status(estado_restriccion, justificacion_restriccion, ip),
        validate_restriccion_con_justificacion(estado_restriccion, justificacion_restriccion),
        validate_meter_uniqueness(meter_serial_n_1, meter_exists_other_active),
        validate_meter_required_fields(meter_serial_n_1, meter_manufacturer_id),
        validate_modem_assignment(modem, modem_assigned_other_active),
        validate_modem_inventory_status(modem_estado),
    )

    blocking_errors = [issue for issue in validation_issues if issue.severity == 'error']
    if blocking_errors:
        for issue in blocking_errors:
            messages.error(request, issue.message)
        return redirect(_url_alta_cliente())

    for issue in validation_issues:
        if issue.severity == 'warning':
            messages.warning(request, issue.message)

    campos_obligatorios = [
        numero_cliente,
        comuna,
        tipo_suministro,
        sector,
        customer_name,
        installation_address,
    ]
    if not sin_medidor:
        campos_obligatorios.append(meter_serial_n_1)

    if not medidor_opcion or not all(campos_obligatorios):
        if not medidor_opcion or (not sin_medidor and not meter_serial_n_1):
            messages.error(
                request,
                'El medidor es obligatorio. Elige uno de la lista, créalo con el popup o selecciona “Sin medidor”.',
            )
        else:
            messages.error(request, 'Faltan campos obligatorios: asegúrate de completar todos los datos requeridos.')
        return redirect(_url_alta_cliente())

    if sin_medidor:
        duplicado_sin_medidor = Cliente.objects.filter(
            numero_cliente=numero_cliente,
            activo=True,
        ).filter(
            models.Q(meter_serial_n_1__isnull=True) | models.Q(meter_serial_n_1=''),
        ).exists()
        if duplicado_sin_medidor:
            messages.error(
                request,
                f'Ya existe un cliente activo con número {numero_cliente} sin medidor.',
            )
            return redirect(_url_alta_cliente())
    elif Cliente.objects.filter(
        numero_cliente=numero_cliente,
        meter_serial_n_1__iexact=meter_serial_n_1,
        activo=True,
    ).exists():
        messages.error(request, f'Ya existe un cliente activo con numero {numero_cliente} y la misma serie {meter_serial_n_1}.')
        return redirect(_url_alta_cliente())

    cliente_duplicado_serie_distinta = False
    if meter_serial_n_1:
        cliente_duplicado_serie_distinta = Cliente.objects.filter(
            numero_cliente=numero_cliente,
            activo=True,
        ).exclude(
            meter_serial_n_1__iexact=meter_serial_n_1,
        ).exists()
    elif not sin_medidor:
        cliente_duplicado_serie_distinta = Cliente.objects.filter(
            numero_cliente=numero_cliente,
            activo=True,
        ).exists()

    ip_duplicada_serie_distinta = False
    if ip:
        if meter_serial_n_1 and Cliente.objects.filter(
            ip__iexact=ip,
            meter_serial_n_1__iexact=meter_serial_n_1,
            activo=True,
        ).exists():
            messages.error(request, f'La IP {ip} ya está asignada a un cliente activo con la misma serie {meter_serial_n_1}.')
            return redirect(_url_alta_cliente())

        if meter_serial_n_1:
            ip_duplicada_serie_distinta = Cliente.objects.filter(
                ip__iexact=ip,
                activo=True,
            ).exclude(
                meter_serial_n_1__iexact=meter_serial_n_1,
            ).exists()
        else:
            ip_duplicada_serie_distinta = Cliente.objects.filter(
                ip__iexact=ip,
                activo=True,
            ).exists()

    medidor_obj = None
    if meter_serial_n_1:
        medidor_obj = Medidor.objects.filter(serie=meter_serial_n_1, eliminado=False).first()
        if not medidor_obj:
            messages.error(request, f'No existe un medidor con serie {meter_serial_n_1}. Créalo con el popup de medidor.')
            return redirect(_url_alta_cliente())
        if Cliente.objects.filter(medidor_actual=medidor_obj, activo=True).exists():
            messages.error(request, f'El medidor {meter_serial_n_1} ya está asignado a otro cliente o está duplicado.')
            return redirect(_url_alta_cliente())
        if not meter_manufacturer_id and medidor_obj.marca:
            meter_manufacturer_id = medidor_obj.marca

    nuevo_cliente = Cliente.objects.create(
        numero_cliente=numero_cliente,
        direccion=direccion,
        comuna=comuna,
        tipo_suministro=tipo_suministro,
        sector=sector,
        city=None,
        customer_name=customer_name,
        installation_address=installation_address,
        proyecto=proyecto_final,
        meter_manufacturer_id=meter_manufacturer_id or None,
        meter_serial_n_1=meter_serial_n_1 or None,
        client_type=None,
        ultimo_acceso=ultimo_acceso,
        ultimo_perfil_carga=ultimo_perfil_carga_final,
        ultimo_perfil_instrumentacion=None,
        ultimo_reset=ultimo_reset or None,
        ultimo_registro_facturacion=ultimo_registro_facturacion or None,
        note=note or None,
        trabajo=None,
        ip=ip or None,
        puerto=puerto or None,
        modem=modem or None,
        fecha_registro=fecha_registro or None,
        medidor_actual=medidor_obj,
        estado_telemetria='SIN_MEDIDOR' if sin_medidor else 'OPERATIVO',
        estado_restriccion=estado_restriccion,
        justificacion_restriccion=justificacion_restriccion if estado_restriccion else '',
        activo=True,
    )
    _vincular_medidor_de_ficha(nuevo_cliente, medidor_obj)
    from clientes.proyecto_historial import registrar_cambio_proyecto
    registrar_cambio_proyecto(
        nuevo_cliente,
        proyecto_final,
        usuario=request.user,
        motivo='Alta de cliente',
        actualizar_campo=True,
    )
    register_audit_event(
        AuditEvent(
            actor_id=getattr(request.user, 'id', None),
            action='CLIENT_CREATE',
            entity='Cliente',
            entity_id=str(nuevo_cliente.id),
            field_name='numero_cliente',
            old_value=None,
            new_value=numero_cliente,
            reason='Alta de cliente desde gestión manual',
        )
    )
    audit_field_changes(
        actor_id=getattr(request.user, 'id', None),
        action='CLIENT_CREATE_FIELD',
        entity='Cliente',
        entity_id=str(nuevo_cliente.id),
        before={'meter_serial_n_1': None, 'ip': None, 'puerto': None, 'modem': None},
        after={
            'meter_serial_n_1': meter_serial_n_1 or None,
            'ip': ip or None,
            'puerto': puerto or None,
            'modem': modem or None,
        },
        reason='Equipos y conectividad en alta de cliente',
    )
    if cliente_duplicado_serie_distinta:
        serie_msg = meter_serial_n_1 or 'sin medidor'
        messages.warning(
            request,
            f'Cliente duplicado detectado: el numero {numero_cliente} ya existía con otra serie. '
            f'Se creó el cliente con serie distinta ({serie_msg}).'
        )
    if ip_duplicada_serie_distinta:
        serie_msg = meter_serial_n_1 or 'sin medidor'
        messages.warning(
            request,
            f'IP duplicada detectada: la IP {ip} ya existía con otra serie de medidor. '
            f'Se creó el cliente con serie distinta ({serie_msg}).'
        )
    messages.success(request, f'Cliente {numero_cliente} creado correctamente.')
    return redirect('clientes_list')


@login_required
@role_required(['ADMIN', 'ADMINISTRATIVO'])
def cliente_editar_view(request, pk):
    """Editar cliente (roles ADMIN y ADMINISTRATIVO).

    La UI de edición vive en el historial (casillas inline). Este endpoint
    recibe el POST AJAX y sigue aceptando GET JSON para datos de la ficha.
    """
    from django.db import DatabaseError, IntegrityError
    from web.services.filtros_export import es_sin_proyecto

    cliente = get_object_or_404(Cliente, pk=pk, activo=True)

    def _quiere_json():
        """La ficha también pide JSON con format=json o ajax=1."""
        if request.GET.get('format') == 'json' or request.POST.get('ajax') == '1':
            return True
        accept = (request.headers.get('Accept') or '').lower()
        if 'application/json' in accept:
            return True
        return (request.headers.get('X-Requested-With') or '') == 'XMLHttpRequest'

    if request.method == 'GET' and _quiere_json():
        return JsonResponse({
            'success': True,
            'cliente': {
                'id': cliente.id,
                'numero_cliente': cliente.numero_cliente or '',
                'sector': cliente.sector or '',
                'tipo_suministro': cliente.tipo_suministro or '',
                'comuna': cliente.comuna or '',
                'customer_name': cliente.customer_name or '',
                'installation_address': cliente.installation_address or '',
                'direccion': cliente.direccion or '',
                'city': cliente.city or '',
                'empresa': cliente.empresa or '',
                'referencia': cliente.referencia or '',
                'proyecto': '' if es_sin_proyecto(cliente.proyecto) else (cliente.proyecto or ''),
                'meter_manufacturer_id': cliente.meter_manufacturer_id or '',
                'meter_serial_n_1': cliente.meter_serial_n_1 or '',
                'ip': cliente.ip or '',
                'puerto': cliente.puerto or '',
                'modem': cliente.modem or '',
                'estado_telemetria': cliente.estado_telemetria or '',
                'estado_stb': cliente.estado_stb or '',
                'estado_sci4': cliente.estado_sci4 or '',
                'estado_sci4_display': cliente.get_estado_sci4_display(),
                'sim_operador': cliente.sim_operador or '',
                'sim_iccid': cliente.sim_iccid or '',
                'sim_abonado': cliente.sim_abonado or '',
                'sim_estado': cliente.sim_estado or '',
                'estado_restriccion': cliente.estado_restriccion or '',
                'justificacion_restriccion': cliente.justificacion_restriccion or '',
                'ultimo_acceso': cliente.ultimo_acceso or '',
                'ultimo_perfil_carga': cliente.ultimo_perfil_carga or '',
                'ultimo_perfil_instrumentacion': cliente.ultimo_perfil_instrumentacion or '',
                'ultimo_reset': cliente.ultimo_reset or '',
                'ultimo_registro_facturacion': cliente.ultimo_registro_facturacion or '',
                'fecha_registro': cliente.fecha_registro.isoformat() if cliente.fecha_registro else '',
                'trabajo': cliente.trabajo or '',
                'note': cliente.note or '',
            },
        })

    if request.method == 'POST':
        numero_cliente = request.POST.get('numero_cliente', '').strip()
        sector = request.POST.get('sector', '').strip()
        tipo_suministro = request.POST.get('tipo_suministro', '').strip()
        comuna = request.POST.get('comuna', '').strip()
        customer_name = request.POST.get('customer_name', '').strip()
        installation_address = request.POST.get('installation_address', '').strip()
        direccion = request.POST.get('direccion', '').strip()
        city = request.POST.get('city', '').strip()
        empresa = request.POST.get('empresa', '').strip()
        referencia = request.POST.get('referencia', '').strip()
        proyecto = request.POST.get('proyecto', '').strip()
        meter_manufacturer_id = request.POST.get('meter_manufacturer_id', '').strip()
        meter_serial_n_1 = request.POST.get('meter_serial_n_1', '').strip()
        ip = request.POST.get('ip', '').strip()
        puerto = request.POST.get('puerto', '').strip()
        modem = request.POST.get('modem', '').strip()
        estado_telemetria = (request.POST.get('estado_telemetria') or '').strip().upper()
        estado_stb = (request.POST.get('estado_stb') or '').strip().upper()
        sim_operador = request.POST.get('sim_operador', '').strip()
        sim_iccid = request.POST.get('sim_iccid', '').strip()
        sim_abonado = request.POST.get('sim_abonado', '').strip()
        sim_estado = (request.POST.get('sim_estado') or '').strip().upper()
        estado_restriccion = (request.POST.get('estado_restriccion') or '').strip().upper()
        justificacion_restriccion = (request.POST.get('justificacion_restriccion') or '').strip()
        ultimo_acceso = request.POST.get('ultimo_acceso', '').strip()
        ultimo_perfil_carga = request.POST.get('ultimo_perfil_carga', '').strip()
        ultimo_perfil_instrumentacion = request.POST.get('ultimo_perfil_instrumentacion', '').strip()
        ultimo_reset = request.POST.get('ultimo_reset', '').strip()
        ultimo_registro_facturacion = request.POST.get('ultimo_registro_facturacion', '').strip()
        trabajo = request.POST.get('trabajo', '').strip()
        note = request.POST.get('note', '').strip()
        fecha_registro_raw = request.POST.get('fecha_registro', '').strip()
        next_url = (request.POST.get('next') or '').strip()

        codigos_ok = {c for c, _ in _cliente_estado_restriccion_choices()}
        if estado_restriccion and estado_restriccion not in codigos_ok:
            estado_restriccion = ''

        telemetria_ok = _cliente_choice_codes(
            'estado_telemetria',
            getattr(Cliente, 'ESTADO_TELEMETRIA_CHOICES', ()),
        )
        if estado_telemetria not in telemetria_ok:
            estado_telemetria = cliente.estado_telemetria or 'OPERATIVO'

        stb_ok = _cliente_choice_codes(
            'estado_stb',
            getattr(Cliente, 'ESTADO_SISTEMA_EXTERNO_CHOICES', ()),
        )
        if estado_stb not in stb_ok:
            estado_stb = cliente.estado_stb or 'SIN_REGISTRO'

        sim_ok = _cliente_choice_codes(
            'sim_estado',
            getattr(Cliente, 'ESTADO_SIM_CHOICES', ()),
        )
        if sim_estado and sim_estado not in sim_ok:
            sim_estado = ''

        fecha_registro = _parse_fecha_registro_cliente(fecha_registro_raw)

        before_values = {
            'numero_cliente': cliente.numero_cliente,
            'sector': cliente.sector,
            'tipo_suministro': cliente.tipo_suministro,
            'comuna': cliente.comuna,
            'customer_name': cliente.customer_name,
            'installation_address': cliente.installation_address,
            'direccion': cliente.direccion,
            'city': cliente.city,
            'empresa': cliente.empresa,
            'referencia': cliente.referencia,
            'meter_manufacturer_id': cliente.meter_manufacturer_id,
            'proyecto': cliente.proyecto,
            'meter_serial_n_1': cliente.meter_serial_n_1,
            'ip': cliente.ip,
            'puerto': cliente.puerto,
            'modem': cliente.modem,
            'estado_telemetria': cliente.estado_telemetria or '',
            'estado_stb': cliente.estado_stb or '',
            'sim_operador': cliente.sim_operador,
            'sim_iccid': cliente.sim_iccid,
            'sim_abonado': cliente.sim_abonado,
            'sim_estado': cliente.sim_estado or '',
            'medidor_actual_id': cliente.medidor_actual_id,
            'estado_restriccion': cliente.estado_restriccion or '',
            'justificacion_restriccion': cliente.justificacion_restriccion or '',
            'ultimo_acceso': cliente.ultimo_acceso,
            'ultimo_perfil_carga': cliente.ultimo_perfil_carga,
            'ultimo_perfil_instrumentacion': cliente.ultimo_perfil_instrumentacion,
            'ultimo_reset': cliente.ultimo_reset,
            'ultimo_registro_facturacion': cliente.ultimo_registro_facturacion,
            'fecha_registro': cliente.fecha_registro.isoformat() if cliente.fecha_registro else '',
            'trabajo': cliente.trabajo,
            'note': cliente.note,
        }

        # Si no envían número de cliente en edición, se conserva el actual.
        numero_cliente_final = numero_cliente or cliente.numero_cliente
        comuna_final = comuna or cliente.comuna or ''
        direccion_final = direccion or installation_address or cliente.direccion or ''

        def _responder_error(mensaje):
            if _quiere_json():
                return JsonResponse({'success': False, 'message': mensaje}, status=400)
            messages.error(request, mensaje)
            if next_url and next_url.startswith('/'):
                return redirect(next_url)
            return redirect('clientes_list')

        if fecha_registro is False:
            return _responder_error('Fecha registro inválida. Usa formato AAAA-MM-DD o DD/MM/AAAA.')

        ip = normalize_ip_value(ip) or ''
        ip_en_otro = bool(
            ip and Cliente.objects.filter(ip__iexact=ip, activo=True).exclude(pk=cliente.pk).exists()
        )
        errores_ip = [
            issue for issue in merge_issues(
                validate_ip_format(ip),
                validate_ip_port_coherence(ip, puerto),
                validate_ip_duplicate_on_active_clients(ip, ip_en_otro),
                validate_ip_restricted_status(estado_restriccion, justificacion_restriccion, ip),
            )
            if issue.severity == 'error'
        ]
        if errores_ip:
            return _responder_error(errores_ip[0].message)

        restriccion_issues = validate_restriccion_con_justificacion(
            estado_restriccion,
            justificacion_restriccion,
        )
        if restriccion_issues:
            return _responder_error(restriccion_issues[0].message)

        if Cliente.objects.filter(
            numero_cliente=numero_cliente_final,
            meter_serial_n_1__iexact=meter_serial_n_1,
            activo=True,
        ).exclude(pk=pk).exists():
            return _responder_error(
                f'Ya existe un cliente activo con numero {numero_cliente_final} y la misma serie {meter_serial_n_1}.'
            )

        if meter_serial_n_1 and Cliente.objects.filter(
            meter_serial_n_1__iexact=meter_serial_n_1,
            activo=True,
        ).exclude(pk=pk).exists():
            return _responder_error(
                f'El número de serie {meter_serial_n_1} ya está asignado a otro cliente activo.'
            )

        medidor_obj = None
        aviso_medidor = ''
        if meter_serial_n_1:
            medidor_obj = Medidor.objects.filter(
                serie__iexact=meter_serial_n_1,
                eliminado=False,
            ).first()
            if medidor_obj:
                if Cliente.objects.filter(
                    medidor_actual=medidor_obj,
                    activo=True,
                ).exclude(pk=pk).exists():
                    return _responder_error(
                        f'El medidor {meter_serial_n_1} ya está asignado a otro cliente activo.'
                    )
                if not meter_manufacturer_id and medidor_obj.marca:
                    meter_manufacturer_id = medidor_obj.marca
            else:
                # Serie informativa sin stock en inventario: no bloquear el resto de la ficha.
                aviso_medidor = (
                    f'La serie {meter_serial_n_1} no está en inventario; '
                    'se guardó en la ficha sin vincular medidor.'
                )
        elif cliente.medidor_actual_id:
            # Quitaron la serie: desvincular medidor
            medidor_obj = None

        cliente.numero_cliente = numero_cliente_final
        cliente.sector = sector or None
        cliente.tipo_suministro = tipo_suministro or None
        cliente.comuna = comuna_final
        cliente.customer_name = customer_name or None
        cliente.installation_address = installation_address or None
        cliente.direccion = direccion_final
        cliente.city = city or None
        cliente.empresa = empresa or None
        cliente.referencia = referencia or None
        cliente.meter_manufacturer_id = meter_manufacturer_id or None
        # proyecto se actualiza vía historial (no sobrescribir aquí)
        cliente.meter_serial_n_1 = meter_serial_n_1 or None
        cliente.medidor_actual = medidor_obj
        cliente.ip = ip or None
        cliente.puerto = puerto or None
        cliente.modem = modem or None
        cliente.estado_telemetria = estado_telemetria
        cliente.estado_stb = estado_stb
        cliente.sim_operador = sim_operador or None
        cliente.sim_iccid = sim_iccid or None
        cliente.sim_abonado = sim_abonado or None
        cliente.sim_estado = sim_estado or None
        cliente.estado_restriccion = estado_restriccion
        cliente.justificacion_restriccion = justificacion_restriccion if estado_restriccion else ''
        cliente.ultimo_acceso = ultimo_acceso or None
        cliente.ultimo_perfil_carga = ultimo_perfil_carga or None
        cliente.ultimo_perfil_instrumentacion = ultimo_perfil_instrumentacion or None
        cliente.ultimo_reset = ultimo_reset or None
        cliente.ultimo_registro_facturacion = ultimo_registro_facturacion or None
        cliente.fecha_registro = fecha_registro
        cliente.trabajo = trabajo or None
        cliente.note = note or None
        try:
            cliente.save()
        except IntegrityError as exc:
            logger.exception('IntegrityError al guardar cliente pk=%s', pk)
            msg = (
                'No se pudo guardar: hay un conflicto de datos en la base '
                '(por ejemplo medidor ya asignado a otro cliente). '
                f'Detalle: {exc}'
            )
            return _responder_error(msg)
        except DatabaseError as exc:
            logger.exception('DatabaseError al guardar cliente pk=%s', pk)
            return _responder_error(
                'No se pudo guardar por un error de base de datos. '
                'Revisa el registro de errores del servidor o contacta a soporte. '
                f'({exc.__class__.__name__})'
            )
        _vincular_medidor_de_ficha(cliente, medidor_obj)

        from clientes.proyecto_historial import registrar_cambio_proyecto
        try:
            registrar_cambio_proyecto(
                cliente,
                proyecto,
                usuario=request.user,
                motivo='Edición desde historial del cliente',
                actualizar_campo=True,
            )
        except (IntegrityError, DatabaseError) as exc:
            logger.exception('Error al actualizar proyecto del cliente pk=%s', pk)
            return _responder_error(
                'La ficha se guardó, pero falló el historial de proyecto. '
                f'Revisa e intenta de nuevo. ({exc.__class__.__name__})'
            )

        after_values = {
            'numero_cliente': cliente.numero_cliente,
            'sector': cliente.sector,
            'tipo_suministro': cliente.tipo_suministro,
            'comuna': cliente.comuna,
            'customer_name': cliente.customer_name,
            'installation_address': cliente.installation_address,
            'direccion': cliente.direccion,
            'city': cliente.city,
            'empresa': cliente.empresa,
            'referencia': cliente.referencia,
            'meter_manufacturer_id': cliente.meter_manufacturer_id,
            'proyecto': cliente.proyecto,
            'meter_serial_n_1': cliente.meter_serial_n_1,
            'ip': cliente.ip,
            'puerto': cliente.puerto,
            'modem': cliente.modem,
            'estado_telemetria': cliente.estado_telemetria or '',
            'estado_stb': cliente.estado_stb or '',
            'sim_operador': cliente.sim_operador,
            'sim_iccid': cliente.sim_iccid,
            'sim_abonado': cliente.sim_abonado,
            'sim_estado': cliente.sim_estado or '',
            'medidor_actual_id': cliente.medidor_actual_id,
            'estado_restriccion': cliente.estado_restriccion or '',
            'justificacion_restriccion': cliente.justificacion_restriccion or '',
            'ultimo_acceso': cliente.ultimo_acceso,
            'ultimo_perfil_carga': cliente.ultimo_perfil_carga,
            'ultimo_perfil_instrumentacion': cliente.ultimo_perfil_instrumentacion,
            'ultimo_reset': cliente.ultimo_reset,
            'ultimo_registro_facturacion': cliente.ultimo_registro_facturacion,
            'fecha_registro': cliente.fecha_registro.isoformat() if cliente.fecha_registro else '',
            'trabajo': cliente.trabajo,
            'note': cliente.note,
        }
        audit_field_changes(
            actor_id=getattr(request.user, 'id', None),
            action='CLIENT_UPDATE',
            entity='Cliente',
            entity_id=str(cliente.id),
            before=before_values,
            after=after_values,
            reason='Edición desde historial del cliente',
        )

        from clientes.sci4 import aplicar_pendiente_si_cambio_critico
        sci4_marcado, campos_sci4 = aplicar_pendiente_si_cambio_critico(
            cliente,
            before_values,
            after_values,
            actor_id=getattr(request.user, 'id', None),
        )
        cliente.refresh_from_db(fields=['estado_sci4'])

        mensaje_ok = f'Cliente {numero_cliente_final} actualizado correctamente.'
        if aviso_medidor:
            mensaje_ok += f' {aviso_medidor}'
        if sci4_marcado:
            mensaje_ok += (
                ' Quedó marcado como pendiente de actualización en SCi4 '
                f'por cambio en: {", ".join(campos_sci4)}.'
            )
        elif campos_sci4 and cliente.estado_sci4 == 'PENDIENTE':
            mensaje_ok += ' SCi4 sigue pendiente de sincronización externa.'

        if _quiere_json():
            return JsonResponse({
                'success': True,
                'message': mensaje_ok,
                'cliente': after_values,
                'cliente_id': cliente.id,
                'sci4_pendiente': cliente.estado_sci4 == 'PENDIENTE',
                'sci4_marcado': sci4_marcado,
                'aviso_medidor': aviso_medidor,
            })

        messages.success(request, mensaje_ok)
        if next_url and next_url.startswith('/'):
            return redirect(next_url)
        return redirect('clientes_list')

    # GET HTML: la edición es inline en el historial
    return redirect('cliente_historial', pk=pk)


@login_required
@role_required(['ADMIN', 'ADMINISTRATIVO', 'SUPERVISOR'])
@require_POST
def cliente_marcar_sci4_actualizado_view(request, pk):
    """Confirma revisión externa en SCi4: pasa estado a ACTUALIZADO."""
    from clientes.sci4 import marcar_sci4_actualizado

    cliente = get_object_or_404(Cliente, pk=pk, activo=True)
    motivo = (request.POST.get('motivo') or '').strip() or 'Validación externa en SCi4 confirmada'
    cambiado = marcar_sci4_actualizado(
        cliente,
        actor_id=getattr(request.user, 'id', None),
        reason=motivo,
    )

    quiere_json = (
        request.POST.get('ajax') == '1'
        or 'application/json' in (request.headers.get('Accept') or '').lower()
        or (request.headers.get('X-Requested-With') or '') == 'XMLHttpRequest'
    )
    if cambiado:
        mensaje = f'Cliente {cliente.numero_cliente} marcado como actualizado en SCi4.'
    else:
        mensaje = f'Cliente {cliente.numero_cliente} ya estaba actualizado en SCi4.'

    if quiere_json:
        return JsonResponse({
            'success': True,
            'message': mensaje,
            'estado_sci4': cliente.estado_sci4,
            'cambiado': cambiado,
        })

    if cambiado:
        messages.success(request, mensaje)
    else:
        messages.info(request, mensaje)
    return redirect('cliente_historial', pk=pk)


@login_required
@role_required(['ADMIN', 'ADMINISTRATIVO', 'SUPERVISOR'])
@require_POST
def cliente_marcar_stb_actualizado_view(request, pk):
    """Confirma revisión externa en StarBeat (STB): pasa estado a ACTUALIZADO."""
    from clientes.stb import marcar_stb_actualizado

    cliente = get_object_or_404(Cliente, pk=pk, activo=True)
    motivo = (request.POST.get('motivo') or '').strip() or 'Validación externa en StarBeat (STB) confirmada'
    cambiado = marcar_stb_actualizado(
        cliente,
        actor_id=getattr(request.user, 'id', None),
        reason=motivo,
    )

    quiere_json = (
        request.POST.get('ajax') == '1'
        or 'application/json' in (request.headers.get('Accept') or '').lower()
        or (request.headers.get('X-Requested-With') or '') == 'XMLHttpRequest'
    )
    if cambiado:
        mensaje = f'Cliente {cliente.numero_cliente} marcado como actualizado en STB.'
    else:
        mensaje = f'Cliente {cliente.numero_cliente} ya estaba actualizado en STB.'

    if quiere_json:
        return JsonResponse({
            'success': True,
            'message': mensaje,
            'estado_stb': cliente.estado_stb,
            'cambiado': cambiado,
        })

    if cambiado:
        messages.success(request, mensaje)
    else:
        messages.info(request, mensaje)
    return redirect('cliente_historial', pk=pk)


@login_required
@role_required(['ADMIN', 'ADMINISTRATIVO', 'SUPERVISOR'])
@require_POST
def cliente_derivar_disciplina_view(request, pk):
    """Marca o quita derivación a Disciplina de Mercado (PDF §7/§9)."""
    from django.utils import timezone
    from web.services.audit import AuditEvent, register_audit_event

    cliente = get_object_or_404(Cliente, pk=pk, activo=True)
    activar = (request.POST.get('activar') or '1').strip() != '0'
    motivo = (request.POST.get('motivo') or '').strip()
    anterior = bool(cliente.derivado_disciplina_mercado)

    if activar:
        if not motivo and not anterior:
            messages.error(request, 'Indica el motivo de la derivación a Disciplina de Mercado.')
            return redirect('cliente_historial', pk=pk)
        cliente.derivado_disciplina_mercado = True
        if motivo:
            cliente.derivado_disciplina_motivo = motivo
        if not cliente.derivado_disciplina_fecha:
            cliente.derivado_disciplina_fecha = timezone.now()
    else:
        cliente.derivado_disciplina_mercado = False

    cliente.save(update_fields=[
        'derivado_disciplina_mercado',
        'derivado_disciplina_motivo',
        'derivado_disciplina_fecha',
        'fecha_actualizacion',
    ])
    register_audit_event(
        AuditEvent(
            actor_id=getattr(request.user, 'id', None),
            action='CLIENT_UPDATE',
            entity='Cliente',
            entity_id=str(cliente.id),
            field_name='derivado_disciplina_mercado',
            old_value=str(anterior),
            new_value=str(cliente.derivado_disciplina_mercado),
            reason=motivo or ('Derivación activada' if activar else 'Derivación retirada'),
        )
    )
    if activar:
        messages.success(request, f'Cliente {cliente.numero_cliente} derivado a Disciplina de Mercado.')
    else:
        messages.info(request, f'Se retiró la derivación de Disciplina de Mercado del cliente {cliente.numero_cliente}.')
    return redirect('cliente_historial', pk=pk)

@login_required
def cliente_historial_view(request, pk):
    """Ficha completa del cliente: datos ocultos del listado, OT y alertas operativas."""
    from ordenes_trabajo.models import OrdenTrabajo, IntegracionMoreApp
    from ordenes_trabajo.services import (
        count_visits_last_6_months,
        has_open_ot_for_cliente,
        should_flag_reincidence,
    )
    from web.models import AuditLog
    from web.services.filtros_export import es_sin_proyecto
    from clientes.adjuntos import procesar_accion_adjunto
    from clientes.models import ClienteAdjunto, ClienteProyectoHistorial
    from clientes.proyecto_historial import (
        asegurar_historial_inicial,
        estado_proyecto_ui,
    )

    cliente = get_object_or_404(Cliente, pk=pk, activo=True)

    if request.method == 'POST':
        puede_gestionar = request.user.rol in ['ADMIN', 'ADMINISTRATIVO']
        accion = (request.POST.get('accion') or '').strip()
        from clientes.adjuntos import ACCIONES_ADJUNTO
        if accion in ACCIONES_ADJUNTO:
            quiere_json = (
                request.POST.get('ajax') == '1'
                or 'application/json' in (request.headers.get('Accept') or '').lower()
                or (request.headers.get('X-Requested-With') or '') == 'XMLHttpRequest'
            )
            if not puede_gestionar:
                mensaje = 'No tienes permiso para gestionar adjuntos del cliente.'
                if quiere_json:
                    return JsonResponse({'success': False, 'message': mensaje, 'resultados': []}, status=403)
                messages.error(request, mensaje)
                return redirect('cliente_historial', pk=pk)

            handled, ok, mensaje, resultados = procesar_accion_adjunto(cliente, request)
            if handled:
                if quiere_json:
                    return JsonResponse({
                        'success': bool(ok),
                        'message': mensaje,
                        'resultados': resultados or [],
                        'parcial': bool(ok) and any(not r.get('ok') for r in (resultados or [])),
                    }, status=200 if ok else 400)
                if ok:
                    messages.success(request, mensaje)
                else:
                    messages.error(request, mensaje)
            return redirect('cliente_historial', pk=pk)

    asegurar_historial_inicial(cliente)
    proyectos_historial = list(
        ClienteProyectoHistorial.objects.filter(cliente=cliente)
        .select_related('cambiado_por')
        .order_by('-vigente', '-fecha_inicio', '-id')
    )
    for item in proyectos_historial:
        codigo, etiqueta = estado_proyecto_ui(item)
        item.estado_codigo = codigo
        item.estado_etiqueta = etiqueta
    numero = (cliente.numero_cliente or '').strip()

    ordenes = (
        OrdenTrabajo.objects.filter(cliente=cliente, eliminado=False)
        .select_related('tecnico_responsable')
        .order_by('-fecha_creacion')[:50]
    )
    ordenes_abiertas = OrdenTrabajo.objects.filter(
        cliente=cliente,
        eliminado=False,
        estado__in=OrdenTrabajo.ESTADOS_ABIERTOS,
    ).count()
    ordenes_con_alerta = OrdenTrabajo.objects.filter(
        cliente=cliente,
        eliminado=False,
        alerta_duplicado=True,
    ).count()
    visitas_6m = count_visits_last_6_months(cliente.pk)

    fichas_mismo_numero = list(
        Cliente.objects.filter(activo=True, numero_cliente=numero)
        .exclude(pk=cliente.pk)
        .order_by('meter_serial_n_1', 'id')[:20]
    )

    alertas = []
    if fichas_mismo_numero:
        alertas.append({
            'nivel': 'danger',
            'titulo': 'Número de cliente duplicado',
            'detalle': (
                f'Hay {len(fichas_mismo_numero)} ficha(s) activa(s) más con el mismo '
                f'Nº {numero}.'
            ),
        })

    if cliente.ip:
        otros_ip = Cliente.objects.filter(
            activo=True,
            ip__iexact=str(cliente.ip).strip(),
        ).exclude(pk=cliente.pk).exclude(ip__isnull=True).exclude(ip='')
        if otros_ip.exists():
            alertas.append({
                'nivel': 'danger',
                'titulo': 'IP duplicada',
                'detalle': (
                    f'La IP {cliente.ip} también está en: '
                    + ', '.join(otros_ip.values_list('numero_cliente', flat=True)[:5])
                ),
            })
        if not (cliente.puerto or '').strip():
            alertas.append({
                'nivel': 'warning',
                'titulo': 'IP sin puerto',
                'detalle': 'Hay IP registrada pero no hay puerto asociado.',
            })

    if cliente.meter_serial_n_1:
        otros_medidor = Cliente.objects.filter(
            activo=True,
            meter_serial_n_1__iexact=str(cliente.meter_serial_n_1).strip(),
        ).exclude(pk=cliente.pk)
        if otros_medidor.exists():
            alertas.append({
                'nivel': 'danger',
                'titulo': 'Serie de medidor duplicada',
                'detalle': (
                    f'La serie {cliente.meter_serial_n_1} también está en: '
                    + ', '.join(otros_medidor.values_list('numero_cliente', flat=True)[:5])
                ),
            })

    if has_open_ot_for_cliente(cliente.pk):
        alertas.append({
            'nivel': 'warning',
            'titulo': 'OT abierta',
            'detalle': f'El cliente tiene {ordenes_abiertas} orden(es) de trabajo abierta(s).',
        })

    if ordenes_con_alerta:
        alertas.append({
            'nivel': 'warning',
            'titulo': 'OT con alerta de duplicado',
            'detalle': f'{ordenes_con_alerta} OT marcada(s) como posible trabajo duplicado.',
        })

    if should_flag_reincidence(visitas_6m):
        alertas.append({
            'nivel': 'warning',
            'titulo': 'Reincidencia de visitas',
            'detalle': (
                f'Más de 2 visitas en los últimos 6 meses ({visitas_6m} registros OT).'
            ),
        })

    if cliente.estado_stb == 'PENDIENTE':
        alertas.append({
            'nivel': 'warning',
            'titulo': 'Pendiente STB',
            'detalle': 'Cliente pendiente de actualización en StarBeat (STB).',
        })
    if cliente.estado_sci4 == 'PENDIENTE':
        alertas.append({
            'nivel': 'warning',
            'titulo': 'Pendiente SCi4',
            'detalle': 'Cliente pendiente de actualización en SCi4.',
        })
    if cliente.estado_telemetria in ('SIN_COMUNICACION', 'NO_COMUNICA', 'SIN_MEDIDOR'):
        alertas.append({
            'nivel': 'warning',
            'titulo': 'Estado de telemetría',
            'detalle': f'Telemetría: {cliente.get_estado_telemetria_display()}.',
        })
    if cliente.sim_estado in ('SIN_DATOS', 'DANADA', 'SIN_COBERTURA', 'SIN_IP'):
        alertas.append({
            'nivel': 'warning',
            'titulo': 'Estado de SIM',
            'detalle': f'SIM: {cliente.get_sim_estado_display()}.',
        })

    if (cliente.estado_restriccion or '').strip():
        from web.services.validators import (
            ESTADOS_IP_RESTRINGIDA,
            ESTADOS_VISITA_RESTRINGIDA,
        )
        estado_r = cliente.estado_restriccion
        es_ip = estado_r in ESTADOS_IP_RESTRINGIDA
        titulo = 'IP restringida' if es_ip else 'Antecedente de visita'
        detalle = cliente.get_estado_restriccion_display()
        motivo = (cliente.justificacion_restriccion or '').strip()
        if motivo:
            detalle = f'{detalle}. Justificación: {motivo}'
        else:
            detalle = f'{detalle}. Sin justificación registrada.'
        alertas.append({
            'nivel': 'danger' if es_ip else 'warning',
            'titulo': titulo,
            'detalle': detalle,
        })
    else:
        from web.services.validators import detect_antecedentes_visita_texto
        legacy = detect_antecedentes_visita_texto(cliente.trabajo, cliente.note)
        if legacy:
            alertas.append({
                'nivel': 'warning',
                'titulo': 'Antecedente de visita (notas)',
                'detalle': 'Detectado en trabajo/nota: ' + ', '.join(legacy),
            })

    if not alertas:
        alertas.append({
            'nivel': 'success',
            'titulo': 'Sin alertas detectadas',
            'detalle': 'No se encontraron inconsistencias operativas automáticas en esta ficha.',
        })

    moreapp_regs = []
    if numero:
        moreapp_qs = (
            IntegracionMoreApp.objects.filter(eliminado=False)
            .filter(
                models.Q(datos_procesados__cliente_codigo=numero)
                | models.Q(datos_procesados__cliente_codigo=str(numero))
            )
            .order_by('-fecha_recepcion')[:20]
        )
        moreapp_regs = list(moreapp_qs)
        if len(moreapp_regs) < 20:
            # Fallback por payload crudo / campos legacy (solo activos)
            vistos = {r.pk for r in moreapp_regs}
            for reg in IntegracionMoreApp.objects.filter(eliminado=False).order_by('-fecha_recepcion')[:200]:
                if reg.pk in vistos:
                    continue
                data = reg.datos_procesados or {}
                raw = (reg.datos_recibidos or {}).get('data') or {}
                candidatos = [
                    data.get('cliente'),
                    data.get('numero_cliente'),
                    data.get('codigo_cliente'),
                    data.get('cliente_codigo'),
                    raw.get('cliente'),
                ]
                buscar = raw.get('buscarCliente') or {}
                if isinstance(buscar, dict):
                    candidatos.append(buscar.get('CLIENTE1'))
                mant = raw.get('clienteParaMantenimiento') or {}
                if isinstance(mant, dict):
                    candidatos.append(mant.get('NROCLIENTE'))
                if any(str(c).strip() == numero for c in candidatos if c is not None):
                    moreapp_regs.append(reg)
                    vistos.add(reg.pk)
                if len(moreapp_regs) >= 20:
                    break

    auditoria = (
        AuditLog.objects.filter(
            entity='Cliente',
            entity_id=str(cliente.pk),
        )
        .select_related('actor')
        .order_by('-created_at')[:80]
    )

    from cargas.models import CargaAdministrativa, AdjuntoCarga
    from django.db.models import Prefetch
    from inventario.models import Medidor, SimCard, Modem

    cargas_admin = list(
        CargaAdministrativa.objects.filter(
            eliminado=False,
        ).filter(
            Q(cliente=cliente) | Q(orden__cliente=cliente)
        )
        .select_related('asignado_a', 'creado_por', 'orden')
        .prefetch_related(
            Prefetch(
                'adjuntos',
                queryset=AdjuntoCarga.objects.filter(eliminado=False),
            )
        )
        .distinct()
        .order_by('-fecha_creacion')[:50]
    )

    medidores_asociados = list(
        Medidor.objects.filter(cliente=cliente, eliminado=False)
        .select_related('estado_inventario', 'ubicacion_actual', 'en_custodia_de')
        .order_by('serie')[:100]
    )
    simcards_asociadas = list(
        SimCard.objects.filter(cliente=cliente, eliminado=False)
        .select_related('estado_inventario', 'ubicacion_actual')
        .order_by('imei')[:100]
    )
    modems_asociados = list(
        Modem.objects.filter(cliente=cliente, eliminado=False)
        .select_related('estado_inventario', 'ubicacion_actual')
        .order_by('serie')[:100]
    )
    equipos_asociados = []
    for m in medidores_asociados:
        ubic = m.ubicacion_actual
        equipos_asociados.append({
            'tipo': 'Medidor',
            'marca': m.marca or '—',
            'modelo': m.tipo_medidor or '—',
            'identificador': m.serie,
            'estado': m.estado_inventario.nombre if m.estado_inventario_id else '—',
            'ubicacion': (
                (ubic.direccion or ubic.nombre) if ubic else '—'
            ),
            'proyecto': m.proyecto or '—',
        })
    for s in simcards_asociadas:
        ubic = s.ubicacion_actual
        equipos_asociados.append({
            'tipo': 'SIM',
            'marca': s.operador or '—',
            'modelo': '—',
            'identificador': s.imei or s.abonado or f'SIM-{s.pk}',
            'estado': s.estado_inventario.nombre if s.estado_inventario_id else '—',
            'ubicacion': (ubic.direccion or ubic.nombre) if ubic else '—',
            'proyecto': s.proyecto or '—',
        })
    for mo in modems_asociados:
        ubic = mo.ubicacion_actual
        equipos_asociados.append({
            'tipo': 'Módem',
            'marca': mo.marca or '—',
            'modelo': mo.modelo or '—',
            'identificador': mo.serie,
            'estado': mo.estado_inventario.nombre if mo.estado_inventario_id else '—',
            'ubicacion': (ubic.direccion or ubic.nombre) if ubic else '—',
            'proyecto': mo.proyecto or '—',
        })

    from catalogos.models import Proyecto as ProyectoCatalogo
    proyectos_disponibles = sorted({
        (p or '').strip()
        for p in list(
            Cliente.objects.filter(activo=True)
            .exclude(proyecto__isnull=True)
            .exclude(proyecto='')
            .values_list('proyecto', flat=True)
        ) + list(
            ProyectoCatalogo.objects.filter(activo=True).values_list('nombre', flat=True)
        )
        if (p or '').strip() and not es_sin_proyecto(p)
    }, key=lambda x: x.casefold())

    puede_editar = request.user.rol in ['ADMIN', 'ADMINISTRATIVO', 'SUPERVISOR']
    adjuntos_cliente = list(
        ClienteAdjunto.objects.filter(cliente=cliente, eliminado=False)
        .select_related('subido_por')
        .order_by('-fecha_hora')
    )
    adjuntos_papelera = list(
        ClienteAdjunto.objects.filter(cliente=cliente, eliminado=True)
        .select_related('eliminado_por')
        .order_by('-fecha_eliminacion', '-id')
    ) if puede_editar else []

    context = {
        'cliente': cliente,
        'ordenes': ordenes,
        'ordenes_abiertas': ordenes_abiertas,
        'ordenes_con_alerta': ordenes_con_alerta,
        'visitas_6m': visitas_6m,
        'alertas': alertas,
        'tiene_alertas_criticas': any(a['nivel'] == 'danger' for a in alertas),
        'fichas_mismo_numero': fichas_mismo_numero,
        'moreapp_regs': moreapp_regs,
        'auditoria': auditoria,
        'cargas_admin': cargas_admin,
        'proyectos_historial': proyectos_historial,
        'equipos_asociados': equipos_asociados,
        'adjuntos_cliente': adjuntos_cliente,
        'adjuntos_papelera': adjuntos_papelera,
        'tipos_adjunto_cliente': ClienteAdjunto.TIPO_CHOICES,
        'puede_editar': puede_editar,
        'puede_gestionar_adjuntos': puede_editar,
        'puede_borrar_definitivo_adjunto': request.user.rol == 'ADMIN',
        'estado_restriccion_choices': _cliente_estado_restriccion_choices(),
        'estado_telemetria_choices': list(getattr(Cliente, 'ESTADO_TELEMETRIA_CHOICES', [])),
        'estado_sim_choices': [('', 'Sin estado')] + list(getattr(Cliente, 'ESTADO_SIM_CHOICES', [])),
        'estado_stb_choices': list(getattr(Cliente, 'ESTADO_SISTEMA_EXTERNO_CHOICES', [])),
        'proyectos_disponibles': proyectos_disponibles,
        'ordenes_habilitadas': _ordenes_trabajo_habilitadas(),
    }
    return render(request, 'clientes/historial.html', context)


@login_required
@role_required(['ADMIN', 'ADMINISTRATIVO'])
def cliente_eliminar_view(request, pk):
    """Soft-delete de cliente + snapshot en movimientos."""
    from web.services.eliminaciones import ENTIDAD_CLIENTE, registrar_eliminacion

    if request.method != 'POST':
        return redirect('clientes_list')

    cliente = get_object_or_404(Cliente, pk=pk, activo=True)
    cliente_numero = cliente.numero_cliente
    motivo = request.POST.get('motivo', '').strip()
    _, creado = registrar_eliminacion(
        ENTIDAD_CLIENTE,
        cliente,
        request.user,
        motivo=motivo or 'Eliminación lógica individual desde gestión',
    )
    if creado:
        messages.success(
            request,
            f'Cliente {cliente_numero} eliminado. Quedó registrado en Movimientos.',
        )
    else:
        messages.warning(request, f'El cliente {cliente_numero} ya estaba eliminado.')
    return redirect('clientes_list')


@login_required
@role_required(['ADMIN', 'ADMINISTRATIVO'])
@require_POST
def clientes_eliminar_masivo_view(request):
    """Soft-delete masivo de clientes + snapshot en movimientos."""
    from web.services.eliminaciones import ENTIDAD_CLIENTE, registrar_eliminacion

    ids = request.POST.getlist('cliente_ids')
    if not ids:
        messages.warning(request, 'No se seleccionaron clientes para eliminar.')
        return redirect('clientes_list')

    clientes = list(Cliente.objects.filter(pk__in=ids, activo=True))
    total = 0
    numeros = []
    for cliente in clientes:
        _, creado = registrar_eliminacion(
            ENTIDAD_CLIENTE,
            cliente,
            request.user,
            motivo='Eliminación lógica masiva desde gestión',
        )
        if creado:
            total += 1
            if len(numeros) < 10:
                numeros.append(cliente.numero_cliente)

    if total == 0:
        messages.warning(request, 'No se encontraron clientes activos para eliminar.')
    else:
        extra = ''
        if total > 10:
            extra = f' y {total - 10} más'
        numeros_txt = ', '.join(numeros)
        messages.success(
            request,
            f'Se eliminaron {total} clientes. Quedaron en Movimientos. {numeros_txt}{extra}'.strip()
        )
    return redirect('clientes_list')


@login_required
@role_required(['ADMIN', 'ADMINISTRATIVO'])
@require_http_methods(["POST"])
def clientes_modificar_masivo_view(request):
    """Edición masiva de campos de ficha (solo campos no vacíos)."""
    ids_raw = request.POST.get('ids', '') or request.POST.get('cliente_ids', '')
    if isinstance(ids_raw, list):
        ids = [int(x) for x in ids_raw if str(x).strip().isdigit()]
    else:
        ids = [int(x) for x in str(ids_raw).replace(' ', '').split(',') if x.isdigit()]
    ids = list(dict.fromkeys(ids))

    if not ids:
        return JsonResponse({'success': False, 'message': 'No hay clientes seleccionados.', 'actualizados': 0, 'omitidos': 0})

    sector = (request.POST.get('sector') or '').strip()
    comuna = (request.POST.get('comuna') or '').strip()
    tipo_suministro = (request.POST.get('tipo_suministro') or '').strip()
    proyecto = (request.POST.get('proyecto') or '').strip()

    if not any([sector, comuna, tipo_suministro, proyecto]):
        return JsonResponse({
            'success': False,
            'message': 'Completa al menos un campo para aplicar cambios.',
            'actualizados': 0,
            'omitidos': len(ids),
        })

    actualizados = 0
    omitidos = 0
    from clientes.proyecto_historial import registrar_cambio_proyecto

    for cliente in Cliente.objects.filter(pk__in=ids, activo=True):
        before_values = {
            'sector': cliente.sector,
            'comuna': cliente.comuna,
            'tipo_suministro': cliente.tipo_suministro,
            'proyecto': cliente.proyecto,
        }
        changed = False
        if sector and (cliente.sector or '') != sector:
            cliente.sector = sector
            changed = True
        if comuna and (cliente.comuna or '') != comuna:
            cliente.comuna = comuna
            changed = True
        if tipo_suministro and (cliente.tipo_suministro or '') != tipo_suministro:
            cliente.tipo_suministro = tipo_suministro
            changed = True

        if proyecto and (cliente.proyecto or '') != proyecto:
            proyecto_cambio = registrar_cambio_proyecto(
                cliente,
                proyecto,
                usuario=request.user,
                motivo='Cambio de proyecto (edición masiva)',
                actualizar_campo=True,
            )
            if proyecto_cambio:
                changed = True

        if changed:
            # Si solo cambió proyecto, registrar_cambio_proyecto ya guardó.
            # Si también hay sector/comuna/tipo, persistir esos campos.
            if sector or comuna or tipo_suministro:
                update_fields = ['fecha_actualizacion']
                if sector:
                    update_fields.append('sector')
                if comuna:
                    update_fields.append('comuna')
                if tipo_suministro:
                    update_fields.append('tipo_suministro')
                cliente.save(update_fields=update_fields)
            after_values = {
                'sector': cliente.sector,
                'comuna': cliente.comuna,
                'tipo_suministro': cliente.tipo_suministro,
                'proyecto': cliente.proyecto,
            }
            audit_field_changes(
                actor_id=getattr(request.user, 'id', None),
                action='CLIENT_UPDATE',
                entity='Cliente',
                entity_id=str(cliente.id),
                before=before_values,
                after=after_values,
                reason='Edición masiva desde listado de clientes',
            )
            actualizados += 1
        else:
            omitidos += 1

    omitidos += max(0, len(ids) - actualizados - omitidos)
    return JsonResponse({
        'success': True,
        'message': f'Se actualizaron {actualizados} cliente(s). {omitidos} sin cambios.',
        'actualizados': actualizados,
        'omitidos': omitidos,
    })


@login_required
@require_http_methods(["POST"])
def update_profile_view(request):
    """Actualizar perfil del usuario"""
    try:
        data = json.loads(request.body)
        nombre_interno = data.get('nombre_interno', '').strip()
        current_password = data.get('current_password', '').strip()
        new_password = data.get('new_password', '').strip()
        
        if not nombre_interno:
            return JsonResponse({'success': False, 'message': 'El nombre de usuario no puede estar vacío'})
        
        # Si se intenta cambiar contraseña
        if new_password:
            # Verificar contraseña actual
            if not request.user.check_password(current_password):
                return JsonResponse({'success': False, 'message': 'Contraseña actual incorrecta'})
            # Cambiar contraseña
            request.user.set_password(new_password)
        
        request.user.nombre_interno = nombre_interno
        request.user.save()
        
        return JsonResponse({'success': True, 'message': 'Perfil actualizado correctamente'})
    except json.JSONDecodeError:
        return JsonResponse({'success': False, 'message': 'Error en el formato de datos'})
    except Exception as e:
        return JsonResponse({'success': False, 'message': str(e)})


# =============================================================================
# VISTAS DE MOVIMIENTOS DE INVENTARIO
# =============================================================================

@login_required
@role_required(['ADMIN', 'ADMINISTRATIVO', 'GERENCIA', 'AUDITOR'])
def movimientos_list_view(request):
    """
    Listar todos los movimientos de inventario con filtros
    
    Según TDR: Visualizar entregas, recepciones, instalaciones, retiros, cambios
    """
    from inventario.models import MovimientoInventario
    from django.db.models import Q, Count
    from django.core.paginator import Paginator
    
    # Obtener parámetros de filtrado
    tipo_filtro = request.GET.get('tipo', '')
    fecha_desde = request.GET.get('fecha_desde', '')
    fecha_hasta = request.GET.get('fecha_hasta', '')
    responsable_id = request.GET.get('responsable', '')
    origen_id = request.GET.get('origen', '')
    destino_id = request.GET.get('destino', '')
    origen_sistema = request.GET.get('origen_sistema', '')
    entidad_eliminada = request.GET.get('entidad_eliminada', '')
    busqueda = request.GET.get('q', '')
    
    # Query base
    from django.db.models import Prefetch
    from inventario.models import MovimientoItem
    from web.services.movimientos_display import enriquecer_movimiento_ubicaciones

    movimientos = MovimientoInventario.objects.all().select_related(
        'origen', 'destino', 'responsable'
    ).prefetch_related(
        Prefetch(
            'items',
            queryset=MovimientoItem.objects.select_related(
                'medidor__cliente',
                'simcard__cliente',
                'modem__cliente',
            ),
        )
    ).order_by('-fecha_hora')
    
    # Aplicar filtros
    if tipo_filtro:
        movimientos = movimientos.filter(tipo=tipo_filtro)

    if entidad_eliminada:
        movimientos = movimientos.filter(
            tipo='ELIMINACION',
            entidad_eliminada=entidad_eliminada,
        )
    
    if fecha_desde or fecha_hasta:
        from datetime import time as _time
        from django.utils import timezone as _tz
        zona = _tz.get_current_timezone()
        if fecha_desde:
            dia_desde = parse_fecha_iso(fecha_desde)
            if dia_desde is not None:
                movimientos = movimientos.filter(
                    fecha_hora__gte=_tz.make_aware(datetime.combine(dia_desde, _time.min), zona),
                )
        if fecha_hasta:
            dia_hasta = parse_fecha_iso(fecha_hasta)
            if dia_hasta is not None:
                movimientos = movimientos.filter(
                    fecha_hora__lte=_tz.make_aware(datetime.combine(dia_hasta, _time.max), zona),
                )
    
    if responsable_id:
        movimientos = movimientos.filter(responsable_id=responsable_id)
    
    if origen_id:
        movimientos = movimientos.filter(origen_id=origen_id)
    
    if destino_id:
        movimientos = movimientos.filter(destino_id=destino_id)

    if origen_sistema:
        movimientos = movimientos.filter(origen_sistema=origen_sistema)
    
    if busqueda:
        movimientos = movimientos.filter(
            Q(observacion__icontains=busqueda) |
            Q(referencia_ot__icontains=busqueda) |
            Q(responsable__nombre_interno__icontains=busqueda) |
            Q(identificador_entidad__icontains=busqueda) |
            Q(entidad_id__icontains=busqueda)
        )
    
    # Anotar cantidad de items por movimiento
    movimientos = movimientos.annotate(total_items=Count('items'))
    
    # Estadísticas rápidas
    total_movimientos = movimientos.count()
    por_tipo = MovimientoInventario.objects.values('tipo').annotate(
        cantidad=Count('id')
    ).order_by('tipo')
    
    # Obtener listas para filtros
    responsables = request.user.__class__.objects.filter(
        is_active=True, rol__in=['TECNICO', 'ADMINISTRATIVO', 'ADMIN']
    ).order_by('nombre_interno')
    ubicaciones = Ubicacion.objects.all().order_by('nombre')
    
    # Paginacion del listado para navegar todo el historico manteniendo filtros.
    page_number = request.GET.get('page')
    paginator = Paginator(movimientos, 50)
    page_obj = paginator.get_page(page_number)

    movimientos_render = list(page_obj.object_list)
    submission_ids = set()
    for mov in movimientos_render:
        detalles = []
        for item in mov.items.all():
            if item.medidor:
                detalles.append(f'Medidor {item.medidor.serie}')
            elif item.simcard:
                identificador_sim = item.simcard.imei or item.simcard.abonado or item.simcard.id
                detalles.append(f'SIM {identificador_sim}')
            elif item.modem:
                detalles.append(f'Módem {item.modem.serie}')
            else:
                detalles.append(item.get_tipo_equipo_display())

        if detalles:
            mov.item_origen_display = ', '.join(detalles[:3])
            if len(detalles) > 3:
                mov.item_origen_display += f' (+{len(detalles) - 3} más)'
        elif mov.tipo == 'ELIMINACION' and mov.identificador_entidad:
            entidad_lbl = mov.get_entidad_eliminada_display() or mov.entidad_eliminada or 'Registro'
            mov.item_origen_display = f'{entidad_lbl}: {mov.identificador_entidad}'
        else:
            mov.item_origen_display = '-'

        enriquecer_movimiento_ubicaciones(mov)

        mov.moreapp_submission_id = ''
        mov.moreapp_registro_id = None
        if mov.origen_sistema == 'MOREAPP':
            sid = _extraer_submission_moreapp(mov.observacion or '')
            mov.moreapp_submission_id = sid
            if sid:
                submission_ids.add(sid)

    reporte_por_submission = {}
    if submission_ids:
        from ordenes_trabajo.models import IntegracionMoreApp
        for reporte in IntegracionMoreApp.objects.filter(
            eliminado=False,
            moreapp_submission_id__in=submission_ids,
        ).only('id', 'moreapp_submission_id'):
            reporte_por_submission[reporte.moreapp_submission_id] = reporte.id
        for mov in movimientos_render:
            if mov.moreapp_submission_id:
                mov.moreapp_registro_id = reporte_por_submission.get(mov.moreapp_submission_id)
    query_params = consulta_sin_pagina(request.GET)
    query_string = query_params.urlencode()

    context = {
        'movimientos': movimientos_render,
        'page_obj': page_obj,
        'query_string': query_string,
        'total_movimientos': total_movimientos,
        'por_tipo': por_tipo,
        'responsables': responsables,
        'ubicaciones': ubicaciones,
        'tipo_filtro': tipo_filtro,
        'fecha_desde': fecha_desde,
        'fecha_hasta': fecha_hasta,
        'responsable_id': responsable_id,
        'origen_id': origen_id,
        'destino_id': destino_id,
        'origen_sistema': origen_sistema,
        'entidad_eliminada': entidad_eliminada,
        'busqueda': busqueda,
        'tipos_movimiento': MovimientoInventario.TIPO_CHOICES,
        'origen_sistema_choices': MovimientoInventario.ORIGEN_SISTEMA_CHOICES,
        'entidades_eliminacion': MovimientoInventario.ENTIDAD_ELIMINADA_CHOICES,
        'ordenes_habilitadas': _ordenes_trabajo_habilitadas(),
        # Datos para gráfico (sobre TODOS los registros, no filtrados)
        'tipo_breakdown': list(
            MovimientoInventario.objects.values('tipo')
            .annotate(c=Count('id'))
            .order_by('-c')
        ),
        'origen_sistema_breakdown': list(
            MovimientoInventario.objects.values('origen_sistema')
            .annotate(c=Count('id'))
            .order_by('-c')
        ),
        'total_global': MovimientoInventario.objects.count(),
        'puede_ver_eliminaciones': request.user.rol in ['ADMIN', 'ADMINISTRATIVO', 'AUDITOR'],
    }
    
    return render(request, 'movimientos/list.html', context)


@login_required
@role_required(['ADMIN', 'ADMINISTRATIVO', 'GERENCIA', 'AUDITOR'])
def movimientos_detalle_view(request, movimiento_id):
    """
    Ver detalles completos de un movimiento específico
    
    Muestra todos los items involucrados y evidencias
    """
    from inventario.models import MovimientoInventario, MovimientoItem
    from web.services.movimientos_display import enriquecer_movimiento_ubicaciones
    
    movimiento = get_object_or_404(
        MovimientoInventario.objects.select_related(
            'origen', 'destino', 'responsable'
        ),
        id=movimiento_id
    )
    
    items = movimiento.items.all().select_related(
        'medidor__cliente', 'medidor__estado_inventario',
        'simcard__cliente', 'simcard__estado_inventario',
        'modem__cliente', 'modem__estado_inventario',
    )
    enriquecer_movimiento_ubicaciones(movimiento)

    items_detalle = []
    resumen_por_tipo = {
        'MEDIDOR': 0,
        'SIM': 0,
        'MODEM': 0,
    }

    for item in items:
        if item.medidor:
            resumen_por_tipo['MEDIDOR'] += 1
            items_detalle.append({
                'tipo': 'Medidor',
                'identificador': item.medidor.serie,
                'descripcion': ' | '.join(filter(None, [item.medidor.marca, item.medidor.caja, item.medidor.get_tipo_medidor_display()])),
                'cliente': getattr(getattr(item.medidor, 'cliente', None), 'customer_name', '') or getattr(getattr(item.medidor, 'cliente', None), 'numero_cliente', '') or '—',
                'estado': getattr(getattr(item.medidor, 'estado_inventario', None), 'nombre', '') or '—',
                'historial_tipo': 'MEDIDOR',
                'historial_id': item.medidor.id,
            })
        elif item.simcard:
            resumen_por_tipo['SIM'] += 1
            items_detalle.append({
                'tipo': 'SIM',
                'identificador': item.simcard.imei or item.simcard.abonado or str(item.simcard.id),
                'descripcion': ' | '.join(filter(None, [item.simcard.operador, item.simcard.abonado, item.simcard.direccion_ip])),
                'cliente': getattr(getattr(item.simcard, 'cliente', None), 'customer_name', '') or getattr(getattr(item.simcard, 'cliente', None), 'numero_cliente', '') or '—',
                'estado': getattr(getattr(item.simcard, 'estado_inventario', None), 'nombre', '') or '—',
                'historial_tipo': 'SIM',
                'historial_id': item.simcard.id,
            })
        elif item.modem:
            resumen_por_tipo['MODEM'] += 1
            items_detalle.append({
                'tipo': 'Módem',
                'identificador': item.modem.serie or item.modem.imei or str(item.modem.id),
                'descripcion': ' | '.join(filter(None, [item.modem.marca, item.modem.modelo, item.modem.imei])),
                'cliente': getattr(getattr(item.modem, 'cliente', None), 'customer_name', '') or getattr(getattr(item.modem, 'cliente', None), 'numero_cliente', '') or '—',
                'estado': getattr(getattr(item.modem, 'estado_inventario', None), 'nombre', '') or '—',
                'historial_tipo': 'MODEM',
                'historial_id': item.modem.id,
            })
        else:
            items_detalle.append({
                'tipo': item.get_tipo_equipo_display(),
                'identificador': '—',
                'descripcion': 'Ítem sin vínculo de equipo',
                'cliente': '—',
                'estado': '—',
                'historial_tipo': '',
                'historial_id': '',
            })
    
    snapshot_items = []
    if movimiento.tipo == 'ELIMINACION' and movimiento.datos_eliminacion:
        for clave, valor in movimiento.datos_eliminacion.items():
            if clave.startswith('_'):
                continue
            if isinstance(valor, (dict, list)):
                try:
                    valor_txt = json.dumps(valor, ensure_ascii=False, indent=2, default=str)
                except Exception:
                    valor_txt = str(valor)
            else:
                valor_txt = '' if valor is None else str(valor)
            if valor_txt == '':
                continue
            snapshot_items.append({'campo': clave, 'valor': valor_txt})

    moreapp_submission_id = ''
    moreapp_registro = None
    if movimiento.origen_sistema == 'MOREAPP':
        moreapp_submission_id = _extraer_submission_moreapp(movimiento.observacion or '')
        if moreapp_submission_id:
            from ordenes_trabajo.models import IntegracionMoreApp
            moreapp_registro = IntegracionMoreApp.objects.filter(
                eliminado=False,
                moreapp_submission_id=moreapp_submission_id,
            ).only('id', 'moreapp_submission_id', 'numero_correlativo', 'nombre_formulario').first()

    context = {
        'movimiento': movimiento,
        'items_detalle': items_detalle,
        'items_medidores_count': resumen_por_tipo['MEDIDOR'],
        'items_sims_count': resumen_por_tipo['SIM'],
        'items_modems_count': resumen_por_tipo['MODEM'],
        'total_items': items.count(),
        'ordenes_habilitadas': _ordenes_trabajo_habilitadas(),
        'snapshot_items': snapshot_items,
        'es_eliminacion': movimiento.tipo == 'ELIMINACION',
        'moreapp_submission_id': moreapp_submission_id,
        'moreapp_registro': moreapp_registro,
    }
    
    return render(request, 'movimientos/detalle.html', context)


@login_required
@role_required(['ADMIN', 'ADMINISTRATIVO', 'GERENCIA', 'AUDITOR'])
def movimientos_historial_equipo_view(request):
    """
    Ver historial completo de movimientos de un equipo específico
    
    Según TDR: "Trazabilidad histórica de cada equipo"
    """
    from inventario.models import MovimientoItem
    
    # Parámetros
    tipo_equipo = request.GET.get('tipo', '')  # MEDIDOR, SIM, MODEM
    equipo_id = request.GET.get('id', '')
    
    if not tipo_equipo or not equipo_id:
        messages.error(request, 'Debe especificar tipo de equipo e ID')
        return redirect('movimientos_list')
    
    # Obtener equipo
    equipo = None
    equipo_nombre = ''
    
    if tipo_equipo == 'MEDIDOR':
        equipo = get_object_or_404(Medidor, id=equipo_id)
        equipo_nombre = f"Medidor {equipo.serie}"
    elif tipo_equipo == 'SIM':
        equipo = get_object_or_404(SimCard, id=equipo_id)
        equipo_nombre = f"SIM {equipo.imei}"
    elif tipo_equipo == 'MODEM':
        equipo = get_object_or_404(Modem, id=equipo_id)
        equipo_nombre = f"Módem {equipo.imei}"
    else:
        messages.error(request, 'Tipo de equipo inválido')
        return redirect('movimientos_list')
    
    # Obtener movimientos del equipo
    if tipo_equipo == 'MEDIDOR':
        items = MovimientoItem.objects.filter(medidor=equipo)
    elif tipo_equipo == 'SIM':
        items = MovimientoItem.objects.filter(simcard=equipo)
    else:  # MODEM
        items = MovimientoItem.objects.filter(modem=equipo)
    
    items = items.select_related(
        'movimiento__origen',
        'movimiento__destino',
        'movimiento__responsable',
        'medidor__cliente',
        'simcard__cliente',
        'modem__cliente',
    ).order_by('-movimiento__fecha_hora')

    from web.services.movimientos_display import enriquecer_movimiento_ubicaciones
    items_list = list(items)
    for item in items_list:
        enriquecer_movimiento_ubicaciones(item.movimiento)
    items = items_list

    # Evaluar queryset y adjuntar reporte MoreApp a cada item para que el
    # template pueda acceder con item.reporte_moreapp sin templatetags extra.
    from ordenes_trabajo.models import IntegracionMoreApp
    import re as _re

    items_list = list(items)
    total_movimientos = len(items_list)

    # Recolectar todos los submission_id únicos de movimientos MOREAPP
    sid_map = {}  # submission_id → item.movimiento.id
    for item in items_list:
        mov = item.movimiento
        item.reporte_moreapp = None
        if mov.origen_sistema == 'MOREAPP' and mov.observacion:
            m = _re.search(r'submission:\s*([a-f0-9]+)', mov.observacion, _re.IGNORECASE)
            if m:
                sid_map.setdefault(m.group(1).strip(), []).append(item)

    # Consulta única para todos los submission_ids encontrados
    if sid_map:
        reportes = IntegracionMoreApp.objects.filter(
            eliminado=False,
            moreapp_submission_id__in=sid_map.keys(),
        ).only('id', 'moreapp_submission_id', 'estado_revision', 'estado_sincronizacion')
        for reporte in reportes:
            for item in sid_map.get(reporte.moreapp_submission_id, []):
                item.reporte_moreapp = reporte

    context = {
        'equipo': equipo,
        'equipo_nombre': equipo_nombre,
        'tipo_equipo': tipo_equipo,
        'items': items_list,
        'total_movimientos': total_movimientos,
        'ordenes_habilitadas': _ordenes_trabajo_habilitadas(),
    }

    return render(request, 'movimientos/historial.html', context)


@csrf_exempt
@require_http_methods(["POST"])
def movimientos_importar_moreapp_webhook(request):
    """Webhook MoreApp: auth + cola PENDIENTE/CON_ADVERTENCIA + respuesta rápida."""
    from integraciones.moreapp_canales import procesar_webhook_moreapp

    try:
        return procesar_webhook_moreapp(request)
    except Exception:
        logger.exception('Error procesando webhook MoreApp')
        return JsonResponse({'success': False, 'error': 'Error interno'}, status=500)



@login_required
@role_required(['ADMIN'])
def usuario_eliminar_view(request, pk):
    from usuarios.models import Usuario
    from django.contrib import messages
    from django.db.models.deletion import ProtectedError
    if request.method == "POST":
        try:
            usuario = Usuario.objects.get(pk=pk)
        except Usuario.DoesNotExist:
            messages.error(request, "Usuario no encontrado")
            return redirect('usuarios_list')
        # No permitir que un usuario se elimine a sí mismo
        if usuario == request.user:
            messages.error(request, "No puedes eliminar tu propio perfil.")
            return redirect('usuarios_list')
        try:
            usuario.delete()
            messages.success(request, "Usuario eliminado correctamente.")
        except ProtectedError:
            # Mantiene trazabilidad histórica cuando el usuario tiene movimientos registrados.
            if usuario.is_active:
                usuario.is_active = False
                usuario.save(update_fields=['is_active'])
            movimientos_asociados = usuario.movimientos_registrados.count()
            messages.warning(
                request,
                f"El usuario no puede eliminarse porque tiene {movimientos_asociados} movimientos asociados. "
                "Fue desactivado para ocultarlo del listado."
            )
        return redirect('usuarios_list')
    return redirect('usuarios_list')


# ─────────────────────────────────────────────────────────────────────────────
# REPORTES — Integraciones MoreApp
# ─────────────────────────────────────────────────────────────────────────────

ROLES_REPORTES_LECTURA = ('ADMIN', 'ADMINISTRATIVO', 'AUDITOR', 'GERENCIA')
ROLES_REPORTES_GESTION = ('ADMIN', 'ADMINISTRATIVO')


def _ejecutar_autosync_moreapp_si_corresponde():
    """Autosync FTPS/carpetas en intervalos; misma lógica que el botón Sincronizar.

    Si el receptor continuo está activo, Passenger no ejecuta este trabajo.
    """
    if getattr(settings, 'MOREAPP_RECEPTOR_ENABLED', False):
        return None
    if not getattr(settings, 'MOREAPP_AUTO_SYNC_ENABLED', True):
        return None

    from django.core.cache import cache
    from django.utils import timezone
    from integraciones.moreapp_canales import sincronizar_ftps_carpetas

    intervalo = int(getattr(settings, 'MOREAPP_AUTO_SYNC_INTERVAL_SECONDS', 300) or 300)
    if intervalo < 30:
        intervalo = 30

    key = 'moreapp:last_auto_sync_ts'
    ahora_ts = timezone.now().timestamp()
    ultimo_ts = cache.get(key)
    if ultimo_ts and (ahora_ts - float(ultimo_ts)) < intervalo:
        return None

    cache.set(key, ahora_ts, timeout=intervalo)
    try:
        return sincronizar_ftps_carpetas(
            origen='auto',
            max_segundos=getattr(settings, 'MOREAPP_WEB_SYNC_MAX_SEGUNDOS', 30),
            max_archivos=getattr(settings, 'MOREAPP_WEB_SYNC_MAX_ARCHIVOS', 40),
        )
    except Exception:
        logger.exception('Fallo en autosincronización MoreApp')
        return None


def _categorias_advertencia_registro(registro):
    """Devuelve categorías de advertencia normalizadas para un registro MoreApp."""
    categorias = set()
    for bloqueo in _extraer_bloqueos_operativos_registro(registro):
        motivo = bloqueo.get('motivo', '').lower()
        origen = bloqueo.get('origen', '')
        if origen == 'alerta_critica' or 'alerta_critica' in motivo:
            categorias.add('critica')
        elif 'no encontrada' in motivo or 'no encontrado' in motivo:
            categorias.add('equipo')
        elif 'no se puede instalar' in motivo:
            categorias.add('regla')
        elif 'doble trabajo' in motivo or 'ya instalado' in motivo:
            categorias.add('doble')

    desc = str(getattr(registro, 'descripcion_alerta', '') or '')
    if 'ALERTA_CRITICA' in desc.upper():
        categorias.add('critica')

    # El flag alerta_doble_trabajo se usó históricamente también para bloqueos de regla.
    # Solo contar como "doble" si no hay categoría más específica o el texto lo dice.
    if 'critica' not in categorias:
        desc_l = desc.lower()
        if 'doble trabajo' in desc_l or 'ALERTA_ASIGNACION' in desc.upper():
            categorias.add('doble')
        elif registro.alerta_doble_trabajo and not categorias:
            categorias.add('doble')

    return categorias


def _fecha_desde_json_moreapp(registro):
    """Obtiene fecha/hora preferente desde JSON MoreApp (campo `date`), con fallback seguro."""
    datos_recibidos = registro.datos_recibidos if isinstance(registro.datos_recibidos, dict) else {}
    bloque_data = datos_recibidos.get('data', {}) if isinstance(datos_recibidos, dict) else {}
    bloque_meta = datos_recibidos.get('meta', {}) if isinstance(datos_recibidos, dict) else {}
    datos_procesados = registro.datos_procesados if isinstance(registro.datos_procesados, dict) else {}

    candidatas = [
        str(datos_recibidos.get('date', '')).strip(),
        str(bloque_data.get('date', '')).strip() if isinstance(bloque_data, dict) else '',
        str(bloque_meta.get('registrationDate', '')).strip() if isinstance(bloque_meta, dict) else '',
        str(datos_procesados.get('fecha_registro', '')).strip(),
        str(bloque_data.get('fecha', '')).strip() if isinstance(bloque_data, dict) else '',
        str(datos_procesados.get('fecha_trabajo', '')).strip(),
    ]

    from django.utils import timezone

    primer_dt_sin_hora = None

    for candidata in candidatas:
        if not candidata:
            continue

        for valor in (candidata, candidata.replace('Z', '+00:00')):
            try:
                dt = datetime.fromisoformat(valor)
                if timezone.is_naive(dt):
                    dt = timezone.make_aware(dt, timezone.get_current_timezone())
                else:
                    dt = timezone.localtime(dt)

                if dt.hour != 0 or dt.minute != 0 or dt.second != 0 or dt.microsecond != 0:
                    return dt
                if primer_dt_sin_hora is None:
                    primer_dt_sin_hora = dt
            except ValueError:
                continue

        for fmt in ('%Y-%m-%d %H:%M:%S', '%Y-%m-%d %H:%M', '%Y-%m-%d', '%d/%m/%Y %H:%M', '%d/%m/%Y'):
            try:
                dt = datetime.strptime(candidata, fmt)
                dt = timezone.make_aware(dt, timezone.get_current_timezone())
                if dt.hour != 0 or dt.minute != 0:
                    return dt
                if primer_dt_sin_hora is None:
                    primer_dt_sin_hora = dt
            except ValueError:
                continue

    if primer_dt_sin_hora is not None:
        return primer_dt_sin_hora

    return registro.fecha_recepcion


def _tecnico_visible_moreapp(registro):
    """Devuelve el técnico responsable visible en listados MoreApp."""
    from integraciones.reader import tecnico_responsable_visible

    return tecnico_responsable_visible(registro)


def _nombres_tecnico_visible(qs):
    """{id: técnico visible en minúsculas}. Abre el informe completo solo si no tiene el dato guardado."""
    nombres = {}
    faltan = []
    for pk, nombre in qs.order_by().values_list('pk', 'datos_procesados__tecnico_responsable').iterator(chunk_size=500):
        nombre = str(nombre or '').strip()
        if nombre and nombre[:1] not in '{[':
            nombres[pk] = nombre.casefold()
        else:
            faltan.append(pk)
    for i in range(0, len(faltan), 500):
        lote = qs.model.objects.filter(pk__in=faltan[i:i + 500]).only('id', 'datos_procesados', 'datos_recibidos')
        for reg in lote:
            nombres[reg.pk] = _tecnico_visible_moreapp(reg).casefold()
    return nombres


def _ids_por_tecnico_visible(qs, textos):
    """IDs cuyo técnico responsable visible contiene alguno de los textos."""
    needles = [str(texto or '').strip().casefold() for texto in textos if str(texto or '').strip()]
    if not needles:
        return []
    return [
        pk for pk, nombre in _nombres_tecnico_visible(qs).items()
        if nombre and any(needle in nombre for needle in needles)
    ]


def _calcular_adv_breakdown(model_class):
    """Cuenta registros con advertencia agrupados en categorías (cache 60s)."""
    from django.db.models import Q as _Q
    from web.perf_cache import cache_get_or_set, TTL_CORTO

    def _calc():
        adv_equipo = 0
        adv_regla = 0
        adv_doble = 0
        adv_critica = 0
        qs = model_class.objects.filter(
            eliminado=False,
            estado_revision__in=('PENDIENTE', 'CON_ADVERTENCIA'),
        ).filter(
            _Q(estado_revision='CON_ADVERTENCIA') | _Q(alerta_doble_trabajo=True)
        ).only('datos_procesados', 'descripcion_alerta', 'alerta_doble_trabajo')
        for reg in qs.iterator(chunk_size=500):
            cats = _categorias_advertencia_registro(reg)
            adv_equipo += int('equipo' in cats)
            adv_regla += int('regla' in cats)
            adv_doble += int('doble' in cats)
            adv_critica += int('critica' in cats)
        return [
            {'categoria': 'Sin equipo en inventario', 'count': adv_equipo},
            {'categoria': 'Bloqueo de regla operativa', 'count': adv_regla},
            {'categoria': 'Doble trabajo / conflicto', 'count': adv_doble},
            {'categoria': 'Alerta crítica (otro cliente)', 'count': adv_critica},
        ]

    return cache_get_or_set('moreapp:adv_breakdown', _calc, TTL_CORTO)


# ═══════════════════════════════════════════════════════════════════════════
# API DE BÚSQUEDA PARA ÓRDENES DE TRABAJO (Autocomplete)
# ═══════════════════════════════════════════════════════════════════════════

@login_required
def api_buscar_clientes(request):
    """API para buscar clientes por número, nombre, dirección o comuna (autocomplete)."""
    query = request.GET.get('q', '').strip()
    if not query or len(query) < 2:
        return JsonResponse({'results': []})

    try:
        qs = (
            Cliente.objects.filter(activo=True)
            .exclude(numero_cliente='0')
            .filter(
                Q(numero_cliente__icontains=query)
                | Q(customer_name__icontains=query)
                | Q(direccion__icontains=query)
                | Q(installation_address__icontains=query)
                | Q(comuna__icontains=query)
            )
            .order_by('numero_cliente')
            .values('id', 'numero_cliente', 'customer_name', 'direccion', 'installation_address', 'comuna')[:20]
        )
        results = []
        for row in qs:
            nombre = (row.get('customer_name') or '').strip()
            direccion = (row.get('installation_address') or row.get('direccion') or '').strip()
            partes = [row['numero_cliente']]
            if nombre:
                partes.append(nombre)
            elif direccion:
                partes.append(direccion)
            label = ' · '.join(partes)
            if row.get('comuna'):
                label = f"{label} ({row['comuna']})"
            results.append({
                'id': row['id'],
                'numero_cliente': row['numero_cliente'],
                'customer_name': nombre,
                'direccion': direccion,
                'comuna': row.get('comuna') or '',
                'label': label,
            })
        return JsonResponse({'results': results})
    except Exception as e:
        return JsonResponse({'results': [], 'error': str(e)}, status=400)


@login_required
def api_buscar_tecnicos(request):
    """API para buscar personal asignable por nombre interno o nombre completo.

    Query params:
      q: texto (mín. 2)
      ambito=ot: incluye ADMINISTRATIVO además de TECNICO (asignación de OT).
                 Sin este param solo TECNICO (inventario / custodia).
    """
    from usuarios.models import Usuario
    from ordenes_trabajo.asignacion import ROLES_ASIGNABLES_OT, etiqueta_asignable

    query = request.GET.get('q', '').strip()
    if not query or len(query) < 2:
        return JsonResponse({'results': []})

    ambito = (request.GET.get('ambito') or '').strip().lower()
    if ambito in {'ot', 'orden', 'ordenes'}:
        roles = ROLES_ASIGNABLES_OT
    else:
        roles = ('TECNICO',)

    try:
        qs = (
            Usuario.objects.filter(rol__in=roles, is_active=True)
            .filter(
                Q(nombre_interno__icontains=query)
                | Q(nombre__icontains=query)
                | Q(apellido__icontains=query)
                | Q(email__icontains=query)
            )
            .order_by('rol', 'nombre_interno')[:20]
        )
        results = []
        for u in qs:
            completo = ' '.join(filter(None, [getattr(u, 'nombre', ''), getattr(u, 'apellido', '')])).strip()
            label = etiqueta_asignable(u) if ambito in {'ot', 'orden', 'ordenes'} else (
                u.nombre_interno or completo or str(u.pk)
            )
            if ambito not in {'ot', 'orden', 'ordenes'}:
                if completo and completo.casefold() != (u.nombre_interno or '').casefold():
                    label = f'{u.nombre_interno} · {completo}'
            results.append({
                'id': u.pk,
                'nombre_interno': u.nombre_interno or '',
                'nombre_completo': completo,
                'rol': u.rol,
                'label': label,
            })
        return JsonResponse({'results': results})
    except Exception as e:
        return JsonResponse({'results': [], 'error': str(e)}, status=400)


@login_required
def api_buscar_medidores(request):
    """API para buscar medidores por serie, caja, marca o tipo (autocomplete).

    Query params:
      q: texto (mín. 2)
      libres=1: solo medidores sin cliente asignado (alta de cliente)
    """
    from django.db.models.functions import Lower

    query = request.GET.get('q', '').strip()
    solo_libres = str(request.GET.get('libres', '') or '').strip().lower() in {'1', 'true', 'si', 'sí', 'yes'}

    if not query or len(query) < 2:
        return JsonResponse({'results': []})

    try:
        q_norm = query.lower()
        filtro = (
            Q(serie__icontains=query)
            | Q(caja__icontains=query)
            | Q(marca__icontains=query)
        )
        # Permitir buscar por tipo: "indirecto", "directo", INDIRECTO, DIRECTO
        if 'indirect' in q_norm:
            filtro |= Q(tipo_medidor='INDIRECTO')
        elif q_norm in {'directo', 'direct'} or query.upper() == 'DIRECTO':
            filtro |= Q(tipo_medidor='DIRECTO')
        if query.upper() in {'DIRECTO', 'INDIRECTO'}:
            filtro |= Q(tipo_medidor=query.upper())

        medidores = Medidor.objects.filter(eliminado=False).filter(filtro)

        if solo_libres:
            asignados_ids = list(
                Cliente.objects.filter(activo=True, medidor_actual_id__isnull=False)
                .values_list('medidor_actual_id', flat=True)
            )
            series_norm = [
                (s or '').strip().lower()
                for s in Cliente.objects.filter(activo=True)
                .exclude(Q(meter_serial_n_1__isnull=True) | Q(meter_serial_n_1=''))
                .values_list('meter_serial_n_1', flat=True)
                if (s or '').strip()
            ]
            medidores = medidores.exclude(id__in=asignados_ids)
            if series_norm:
                medidores = medidores.annotate(_serie_l=Lower('serie')).exclude(_serie_l__in=series_norm)

        from django.db.models import Prefetch
        from inventario.models import Modem, SimCard

        medidores_list = list(
            medidores.select_related('entregado_a', 'en_custodia_de')
            .prefetch_related(
                Prefetch(
                    'simcards_asociadas',
                    queryset=SimCard.objects.filter(eliminado=False),
                ),
                Prefetch(
                    'modems_asociados',
                    queryset=Modem.objects.filter(eliminado=False),
                ),
            )
            .order_by('serie')[:20]
        )

        results = []
        for med in medidores_list:
            custodia = (
                getattr(getattr(med, 'en_custodia_de', None), 'nombre_interno', None)
                or getattr(getattr(med, 'entregado_a', None), 'nombre_interno', None)
                or 'Bodega'
            )
            tipo_codigo = (getattr(med, 'tipo_medidor', '') or '').strip().upper()
            tipo_txt = med.get_tipo_medidor_display() if hasattr(med, 'get_tipo_medidor_display') else tipo_codigo
            if not tipo_txt and tipo_codigo:
                tipo_txt = 'Indirecto' if tipo_codigo == 'INDIRECTO' else ('Directo' if tipo_codigo == 'DIRECTO' else tipo_codigo)
            label = f"{med.serie} - {med.marca or 'S/M'}"
            if tipo_txt:
                label = f"{label} ({tipo_txt})"

            sims = list(med.simcards_asociadas.all())
            modems = list(med.modems_asociados.all())
            sim = sims[0] if sims else None
            modem = modems[0] if modems else None
            ip_val = ''
            puerto_val = ''
            modem_val = ''
            if modem:
                ip_val = (modem.ip or '').strip()
                puerto_val = (modem.puerto or '').strip()
                modem_val = (modem.serie or modem.modelo or modem.marca or '').strip()
            if not ip_val and sim:
                ip_val = (getattr(sim, 'direccion_ip', None) or getattr(sim, 'ip_fija', None) or '').strip()

            results.append({
                'id': med.id,
                'serie': med.serie,
                'caja': med.caja or '',
                'marca': med.marca or 'No especificada',
                'tipo_medidor': tipo_txt or '—',
                'tipo_medidor_codigo': tipo_codigo,
                'proyecto': (getattr(med, 'proyecto', None) or '').strip(),
                'custodia': custodia,
                'label': label,
                'ip': ip_val,
                'puerto': puerto_val,
                'modem': modem_val,
                'sim_operador': ((sim.operador if sim else '') or '').strip(),
                'sim_iccid': ((sim.imei if sim else '') or '').strip(),
                'sim_abonado': ((sim.abonado if sim else '') or '').strip(),
            })

        return JsonResponse({'results': results})
    except Exception as e:
        return JsonResponse({'results': [], 'error': str(e)}, status=400)


@login_required
def api_obtener_medidor(request, medidor_id):
    """API para obtener detalles completos de un medidor"""
    try:
        medidor = Medidor.objects.filter(eliminado=False).select_related(
            'en_custodia_de', 'entregado_a'
        ).get(id=medidor_id)
        custodia = (
            getattr(getattr(medidor, 'en_custodia_de', None), 'nombre_interno', None)
            or getattr(getattr(medidor, 'entregado_a', None), 'nombre_interno', None)
            or 'Bodega'
        )
        return JsonResponse({
            'id': medidor.id,
            'serie': medidor.serie,
            'caja': medidor.caja,
            'marca': medidor.marca or 'No especificada',
            'modelo': getattr(medidor, 'modelo', '') or 'No especificado',
            'tipo': medidor.get_tipo_medidor_display() if hasattr(medidor, 'get_tipo_medidor_display') else 'Estándar',
            'en_custodia': custodia,
        })
    except Medidor.DoesNotExist:
        return JsonResponse({'error': 'Medidor no encontrado'}, status=404)
    except Exception as e:
        return JsonResponse({'error': str(e)}, status=400)


_ORIGEN_BLOQUEO_META = {
    'pendiente_revision': {
        'label': 'Equipo no encontrado',
        'detalle': 'El identificador del informe no existe en inventario.',
        'badge': 'bg-warning text-dark',
        'icon': 'bi-search',
    },
    'regla_operativa': {
        'label': 'Regla operativa',
        'detalle': 'El cambio de estado fue bloqueado por una regla de negocio.',
        'badge': 'bg-danger',
        'icon': 'bi-shield-exclamation',
    },
    'doble_trabajo': {
        'label': 'Posible doble trabajo',
        'detalle': 'Conflicto de instalación o actividad reciente en el mismo cliente.',
        'badge': 'bg-warning text-dark',
        'icon': 'bi-people',
    },
    'alerta_critica': {
        'label': 'Alerta crítica',
        'detalle': 'Equipo ya asignado a otro cliente. No se reasignó automáticamente: corregir manualmente.',
        'badge': 'bg-danger',
        'icon': 'bi-exclamation-octagon-fill',
    },
    'alerta_operativa': {
        'label': 'Alerta operativa',
        'detalle': 'Inconsistencia detectada al cruzar datos del terreno con el sistema.',
        'badge': 'bg-secondary',
        'icon': 'bi-exclamation-triangle',
    },
}


def _url_inventario_bloqueo(tipo_equipo: str, identificador: str) -> str:
    tipo = str(tipo_equipo or '').upper().strip()
    ident = str(identificador or '').strip()
    if not ident:
        return ''
    if tipo == 'MEDIDOR':
        return f'/inventario/?tipo=medidor&campo=serie&q={quote_plus(ident)}'
    if tipo == 'MODEM':
        return f'/inventario/?tipo=modem&campo=serie&q={quote_plus(ident)}'
    if tipo == 'SIM':
        return f'/inventario/?tipo=sim&campo=direccion_ip&q={quote_plus(ident)}'
    return ''


def _clasificar_origen_alerta(motivo: str) -> str:
    texto = str(motivo or '').lower()
    if (
        'alerta_critica' in texto
        or 'ya asignado' in texto
        or 'no se reasign' in texto
        or 'corregir manualmente' in texto
        or 'sin cambios automáticos' in texto
        or 'sin reasignación automática' in texto
    ):
        return 'alerta_critica'
    if 'doble trabajo' in texto or 'ya instalado' in texto or 'otro cliente' in texto:
        return 'doble_trabajo'
    if 'no se puede instalar' in texto or 'bloqueo_operativo' in texto:
        return 'regla_operativa'
    if 'no encontrad' in texto:
        return 'pendiente_revision'
    return 'alerta_operativa'


def _enriquecer_bloqueo_operativo(item: dict) -> dict:
    origen = item.get('origen') or 'alerta_operativa'
    meta = _ORIGEN_BLOQUEO_META.get(origen, _ORIGEN_BLOQUEO_META['alerta_operativa'])
    tipo_equipo = str(item.get('tipo_equipo', '')).upper().strip()
    identificador = str(item.get('identificador', '')).strip()
    motivo = str(item.get('motivo', '')).strip()
    enriquecido = {
        **item,
        'origen': origen,
        'origen_label': meta['label'],
        'origen_detalle': meta['detalle'],
        'origen_badge': meta['badge'],
        'origen_icon': meta['icon'],
        'tipo_equipo': tipo_equipo,
        'identificador': identificador,
        'motivo': motivo,
        'inventario_url': _url_inventario_bloqueo(tipo_equipo, identificador),
        'es_critica': origen == 'alerta_critica',
    }
    return enriquecido


def _parsear_marcador_alerta(prefijo: str, cuerpo: str, origen: str) -> dict:
    contexto = ''
    texto = str(cuerpo or '').strip()
    if ' | CONTEXTO:' in texto:
        texto, contexto = texto.split(' | CONTEXTO:', 1)
        contexto = contexto.strip().strip('|').strip()

    motivo = texto
    tipo_equipo = ''
    identificador = ''
    if ':' in texto:
        cabecera, motivo = texto.split(':', 1)
        motivo = motivo.strip()
        partes = cabecera.strip().split(None, 1)
        if partes:
            tipo_equipo = partes[0].upper()
        if len(partes) > 1:
            identificador = partes[1].strip()

    if contexto:
        motivo = f'{motivo} (contexto: {contexto})'

    return {
        'origen': origen,
        'tipo_equipo': tipo_equipo,
        'identificador': identificador,
        'motivo': motivo or prefijo,
    }


def _parsear_parte_descripcion_alerta(parte: str) -> dict:
    texto = str(parte or '').strip()
    if not texto:
        return {}

    upper = texto.upper()
    if upper.startswith('ALERTA_CRITICA'):
        cuerpo = texto.split('|', 1)[1].strip() if '|' in texto else texto
        return _parsear_marcador_alerta('ALERTA_CRITICA', cuerpo, 'alerta_critica')

    if upper.startswith('BLOQUEO_OPERATIVO'):
        cuerpo = texto.split('|', 1)[1].strip() if '|' in texto else texto
        return _parsear_marcador_alerta('BLOQUEO_OPERATIVO', cuerpo, 'regla_operativa')

    if upper.startswith('ALERTA_ASIGNACION'):
        cuerpo = texto.split('|', 1)[1].strip() if '|' in texto else texto
        return _parsear_marcador_alerta('ALERTA_ASIGNACION', cuerpo, 'doble_trabajo')

    if upper.startswith('ERROR_SYNC'):
        cuerpo = texto.split('|', 1)[1].strip() if '|' in texto else texto
        if '1366' in cuerpo or 'incorrect string value' in cuerpo.lower():
            return {
                'origen': 'alerta_operativa',
                'tipo_equipo': '',
                'identificador': '',
                'motivo': (
                    'Error al guardar movimiento: la base no aceptaba un carácter especial '
                    'en la observación. Corregido en el sistema; puedes volver a sincronizar.'
                ),
            }
        return {
            'origen': 'alerta_operativa',
            'tipo_equipo': '',
            'identificador': '',
            'motivo': f'Error de sincronización: {cuerpo[:200]}',
        }

    origen = _clasificar_origen_alerta(texto)
    return {
        'origen': origen,
        'tipo_equipo': '',
        'identificador': '',
        'motivo': texto,
    }


def _segmentar_descripcion_alerta(descripcion: str):
    """Parte descripcion_alerta por marcadores (no por cada '|')."""
    texto = str(descripcion or '').strip()
    if not texto:
        return []

    patron = re.compile(
        r'(?=(?:ALERTA_CRITICA|BLOQUEO_OPERATIVO|ALERTA_ASIGNACION|ERROR_SYNC)\s*\|)',
        re.IGNORECASE,
    )
    partes = [p.strip() for p in patron.split(texto) if p and p.strip()]
    if not partes:
        return [texto]
    return partes


def _numero_cliente_desde_moreapp(registro) -> str:
    """Extrae Nº cliente legible; prioriza NROCLIENTE del formulario MoreApp."""
    from integraciones.reader import cliente_codigo_desde_informe

    return cliente_codigo_desde_informe(registro)


def _extraer_bloqueos_operativos_registro(registro):
    """Devuelve lista normalizada de bloqueos/alertas operativas (incluye históricos)."""
    bloqueos = []

    datos = registro.datos_procesados if isinstance(registro.datos_procesados, dict) else {}
    resultado_operativo = datos.get('resultado_operativo', {}) if isinstance(datos, dict) else {}
    pendientes = resultado_operativo.get('pendientes_revision', []) if isinstance(resultado_operativo, dict) else []

    for p in pendientes:
        if not isinstance(p, dict):
            continue
        motivo = str(p.get('motivo', '')).strip()
        if not motivo:
            continue
        origen = 'pendiente_revision'
        if str(motivo).upper().startswith('CRITICO:') or 'alerta_critica' in motivo.lower():
            origen = 'alerta_critica'
            motivo = motivo.split(':', 1)[-1].strip() if ':' in motivo else motivo
        bloqueos.append({
            'origen': origen,
            'tipo_equipo': str(p.get('tipo_equipo', '')).upper().strip(),
            'identificador': str(p.get('identificador', '')).strip(),
            'motivo': motivo,
        })

    descripcion = str(registro.descripcion_alerta or '').strip()
    if descripcion:
        for parte in _segmentar_descripcion_alerta(descripcion):
            parsed = _parsear_parte_descripcion_alerta(parte)
            if parsed:
                bloqueos.append(parsed)

    vistos = set()
    resultado = []
    for item in bloqueos:
        motivo_norm = re.sub(r'\s+', ' ', str(item.get('motivo', '') or '')).strip().strip('|').strip()
        # Para dedupe, ignorar el "contexto: ..." (submission) que puede variar por un "|"
        motivo_clave = re.split(r'\s*\(contexto:', motivo_norm, maxsplit=1)[0].strip().lower()
        key = (
            item.get('origen', ''),
            item.get('tipo_equipo', ''),
            item.get('identificador', ''),
            motivo_clave,
        )
        if not motivo_clave or key in vistos:
            continue
        vistos.add(key)
        item = {**item, 'motivo': motivo_norm}
        resultado.append(_enriquecer_bloqueo_operativo(item))
    return resultado


def _humanizar_mensaje_sync_moreapp(mensaje: str) -> list:
    """Convierte BLOQUEO_OPERATIVO/ERROR_SYNC crudos en líneas legibles para UI."""
    texto = str(mensaje or '').strip()
    if not texto:
        return []

    lineas = []
    for parte in _segmentar_descripcion_alerta(texto):
        upper = parte.upper()
        if upper.startswith('ERROR_SYNC'):
            cuerpo = parte.split('|', 1)[1].strip() if '|' in parte else parte
            if '1366' in cuerpo or 'incorrect string value' in cuerpo.lower():
                lineas.append(
                    'Error al guardar el movimiento: la base no aceptaba un carácter especial '
                    'en la observación. Ya se corrigió; vuelve a sincronizar si el equipo sigue pendiente.'
                )
            else:
                corto = re.sub(r'\s+', ' ', cuerpo)[:140]
                lineas.append(f'Error técnico al sincronizar: {corto}')
            continue

        if upper.startswith(('BLOQUEO_OPERATIVO', 'ALERTA_CRITICA', 'ALERTA_ASIGNACION')):
            parsed = _parsear_parte_descripcion_alerta(parte)
            equipo = ' '.join(
                x for x in (parsed.get('tipo_equipo', ''), parsed.get('identificador', '')) if x
            ).strip()
            motivo = str(parsed.get('motivo', '') or '').strip()
            motivo = re.split(r'\s*\(contexto:', motivo, maxsplit=1)[0].strip()
            if equipo and motivo:
                lineas.append(f'{equipo}: {motivo}')
            elif motivo:
                lineas.append(motivo)
            elif equipo:
                lineas.append(f'{equipo}: revisión operativa requerida')
            continue

        corto = re.sub(r'\s+', ' ', parte).strip()
        if corto:
            lineas.append(corto[:180])

    # dedupe preservando orden
    vistos = set()
    resultado = []
    for linea in lineas:
        clave = linea.casefold()
        if clave in vistos:
            continue
        vistos.add(clave)
        resultado.append(linea)
    return resultado


@login_required
def reportes_moreapp_list(request):
    """Formularios que el admin dejó en registros, para revisar sus envíos MoreApp."""
    _consumir_aviso_export_reportes(request)

    if request.user.rol not in ROLES_REPORTES_LECTURA:
        messages.error(request, 'No tienes permiso para acceder a Reportes.')
        return redirect('dashboard')

    from integraciones.moreapp_formularios_views import contexto_formularios_asignados

    # Abrir reportes = solo MySQL; no llamar API MoreApp aquí.

    ve_todos = request.user.rol in ROLES_REPORTES_LECTURA
    context = contexto_formularios_asignados(request, todos=ve_todos)
    context['origen'] = 'reportes'
    context['ve_todos'] = ve_todos
    context['filtros_registros'] = urlencode({
        clave: valor for clave, valor in {
            'origen': 'reportes',
            'fecha_desde': (request.GET.get('fecha_desde') or '').strip(),
            'fecha_hasta': (request.GET.get('fecha_hasta') or '').strip(),
            'tecnico': (request.GET.get('tecnico') or '').strip(),
            'num_cliente': (request.GET.get('num_cliente') or '').strip(),
        }.items() if valor
    })
    context['fecha_desde'] = (request.GET.get('fecha_desde') or '').strip()
    context['fecha_hasta'] = (request.GET.get('fecha_hasta') or '').strip()
    context['tecnico'] = (request.GET.get('tecnico') or '').strip()
    context['num_cliente'] = (request.GET.get('num_cliente') or '').strip()
    context['tiene_filtros'] = bool(
        context.get('query') or context['fecha_desde'] or context['fecha_hasta']
        or context['tecnico'] or context['num_cliente']
    )
    return render(request, 'reportes/moreapp_registros_hub.html', context)


@login_required
def reportes_moreapp_informes_list(request):
    """Lista de informes MoreApp sincronizados (carpeta/FTPS)."""
    from ordenes_trabajo.models import IntegracionMoreApp

    _consumir_aviso_export_reportes(request)

    if request.user.rol not in ROLES_REPORTES_LECTURA:
        messages.error(request, 'No tienes permiso para acceder a Reportes.')
        return redirect('dashboard')

    # Solo MySQL al abrir; sync vía receptor / botón.

    qs_base = IntegracionMoreApp.objects.filter(eliminado=False).order_by('-fecha_recepcion')

    estado = request.GET.get('estado', '')
    alerta = request.GET.get('alerta', '')
    bloqueo = request.GET.get('bloqueo', '')
    revision = request.GET.get('revision', '')
    q = request.GET.get('q', '')
    formulario = request.GET.get('formulario', '')
    kpi = request.GET.get('kpi', '')
    qs = qs_base
    if estado:
        qs = qs.filter(estado_sincronizacion=estado)
    if alerta == '1':
        qs = qs.filter(alerta_doble_trabajo=True)
    if alerta == 'critica':
        qs = qs.filter(
            descripcion_alerta__icontains='ALERTA_CRITICA',
            estado_revision__in=('PENDIENTE', 'CON_ADVERTENCIA'),
        )
    if revision:
        qs = qs.filter(estado_revision=revision)
    if kpi == 'advertencia':
        qs = qs.filter(estado_revision='CON_ADVERTENCIA')
    if kpi == 'adv_critica':
        qs = qs.filter(
            descripcion_alerta__icontains='ALERTA_CRITICA',
            estado_revision__in=('PENDIENTE', 'CON_ADVERTENCIA'),
        )
    if q:
        qs = qs.filter(
            Q(nombre_formulario__icontains=q) |
            Q(moreapp_submission_id__icontains=q) |
            Q(datos_procesados__cliente_nombre__icontains=q) |
            Q(datos_procesados__cliente_codigo__icontains=q)
        )

    formularios = list(
        qs.values('nombre_formulario')
        .annotate(total=Count('id'))
        .order_by('nombre_formulario')
    )

    if formulario:
        qs = qs.filter(nombre_formulario=formulario)

    # Filtros que requieren parseo Python: reducen a IDs sin enriquecer todas las filas en HTML.
    # Los KPI de advertencia (equipo/regla/doble) usan la misma base que _calcular_adv_breakdown:
    # solo pendientes/con advertencia abiertas (no REVISADO ni cerrados).
    needs_python_filter = bloqueo == '1' or kpi in ('adv_equipo', 'adv_regla', 'adv_doble')
    if needs_python_filter:
        if kpi in ('adv_equipo', 'adv_regla', 'adv_doble'):
            qs = qs.filter(
                estado_revision__in=('PENDIENTE', 'CON_ADVERTENCIA'),
            ).filter(
                Q(estado_revision='CON_ADVERTENCIA') | Q(alerta_doble_trabajo=True)
            )
        matched_ids = []
        for reg in qs.only(
            'id', 'datos_procesados', 'descripcion_alerta', 'alerta_doble_trabajo',
        ).iterator(chunk_size=500):
            cats = _categorias_advertencia_registro(reg)
            if bloqueo == '1' and not _extraer_bloqueos_operativos_registro(reg):
                continue
            if kpi == 'adv_equipo' and 'equipo' not in cats:
                continue
            if kpi == 'adv_regla' and 'regla' not in cats:
                continue
            if kpi == 'adv_doble' and 'doble' not in cats:
                continue
            matched_ids.append(reg.pk)
        qs = IntegracionMoreApp.objects.filter(
            pk__in=matched_ids, eliminado=False
        ).order_by('-fecha_recepcion')

    total = qs.count()
    page_obj, per_page = paginar_consulta(request, qs)
    registros = list(page_obj.object_list)

    for reg in registros:
        bloqueos = _extraer_bloqueos_operativos_registro(reg)
        categorias_advertencia = _categorias_advertencia_registro(reg)
        reg.bloqueos_operativos = bloqueos
        reg.categorias_advertencia = categorias_advertencia
        reg.fecha_visible = _fecha_desde_json_moreapp(reg)
        reg.tecnico_visible = _tecnico_visible_moreapp(reg)
        reg.tiene_bloqueo_operativo = len(bloqueos) > 0
        reg.bloqueo_operativo_preview = bloqueos[0]['motivo'] if bloqueos else ''
        reg.es_alerta_critica = (
            'critica' in categorias_advertencia
            or 'ALERTA_CRITICA' in str(reg.descripcion_alerta or '').upper()
        )
        if bloqueos:
            primero = bloqueos[0]
            equipo_txt = ' '.join(
                filter(None, [primero.get('tipo_equipo'), primero.get('identificador')])
            ).strip()
            motivo = (primero.get('motivo') or '').strip()
            label = (primero.get('origen_label') or 'Advertencia').strip()
            preview = f'{label}: {equipo_txt + " — " if equipo_txt else ""}{motivo}'.strip()
            reg.alerta_preview = preview[:180]
        else:
            reg.alerta_preview = (reg.descripcion_alerta or '')[:180]
        reg.delete_url = f'/reportes/moreapp/{reg.pk}/eliminar/' if request.user.rol == 'ADMIN' else ''

    adv_breakdown = _calcular_adv_breakdown(IntegracionMoreApp)
    adv_counts = {
        'equipo': next((x['count'] for x in adv_breakdown if x['categoria'] == 'Sin equipo en inventario'), 0),
        'regla': next((x['count'] for x in adv_breakdown if x['categoria'] == 'Bloqueo de regla operativa'), 0),
        'doble': next((x['count'] for x in adv_breakdown if x['categoria'] == 'Doble trabajo / conflicto'), 0),
        'critica': next((x['count'] for x in adv_breakdown if x['categoria'] == 'Alerta crítica (otro cliente)'), 0),
    }

    from web.perf_cache import cache_get_or_set, TTL_CORTO

    def _kpis_moreapp():
        activos = IntegracionMoreApp.objects.filter(eliminado=False)
        return {
            'pendientes': activos.filter(estado_revision='PENDIENTE').count(),
            'con_advertencia': activos.filter(estado_revision='CON_ADVERTENCIA').count(),
            'alertas': activos.filter(alerta_doble_trabajo=True).count(),
            'errores': activos.filter(
                estado_sincronizacion__in=('ERROR_JSON', 'ERROR_LECTURA', 'ERROR')
            ).count(),
            'sinc_breakdown': list(
                activos.values('estado_sincronizacion')
                .annotate(c=Count('id'))
                .order_by('-c')
            ),
            'formula_breakdown': list(
                activos.values('nombre_formulario')
                .annotate(c=Count('id'))
                .order_by('-c')
            ),
        }

    kpis = cache_get_or_set('moreapp:list_kpis', _kpis_moreapp, TTL_CORTO)

    query_params = consulta_sin_pagina(request.GET)

    moreapp_ops = None
    if request.user.rol in ROLES_REPORTES_GESTION:
        from web.moreapp_ops import construir_ops_status_moreapp
        moreapp_ops = construir_ops_status_moreapp()

    context = {
        'registros': registros,
        'page_obj': page_obj,
        'query_string': query_params.urlencode(),
        'per_page': per_page,
        'estado_actual': estado,
        'alerta_actual': alerta,
        'bloqueo_actual': bloqueo,
        'revision_actual': revision,
        'q': q,
        'formulario_actual': formulario,
        'kpi_actual': kpi,
        'formularios': formularios,
        'total': total,
        'puede_eliminar_reportes': request.user.rol == 'ADMIN',
        'adv_counts': adv_counts,
        'pendientes': kpis['pendientes'],
        'con_advertencia': kpis['con_advertencia'],
        'alertas': kpis['alertas'],
        'errores': kpis['errores'],
        'estados_choices': IntegracionMoreApp.ESTADO_CHOICES,
        'revision_choices': IntegracionMoreApp.ESTADO_REVISION_CHOICES,
        'sinc_breakdown': kpis['sinc_breakdown'],
        'formula_breakdown': kpis['formula_breakdown'],
        'adv_breakdown': adv_breakdown,
        'moreapp_ops': moreapp_ops,
        'sync_alertas_legibles': request.session.pop('moreapp_sync_alertas_legibles', None),
    }
    return render(request, 'reportes/integraciones_list.html', context)


def _tecnicos_para_corregir():
    from usuarios.models import Usuario

    return list(
        Usuario.objects.filter(rol='TECNICO', is_active=True)
        .order_by('nombre_interno').values_list('nombre_interno', flat=True)
    )


@login_required
def reportes_moreapp_detalle(request, pk):
    """Detalle de un registro MoreApp individual."""
    from ordenes_trabajo.models import IntegracionMoreApp
    from inventario.models import MovimientoInventario

    if request.user.rol not in ROLES_REPORTES_LECTURA:
        messages.error(request, 'No tienes permiso para acceder a Reportes.')
        return redirect('dashboard')

    registro = get_object_or_404(IntegracionMoreApp, pk=pk, eliminado=False)
    datos_procesados = registro.datos_procesados if isinstance(registro.datos_procesados, dict) else {}
    resultado_operativo = datos_procesados.get('resultado_operativo', {}) if isinstance(datos_procesados, dict) else {}

    movimientos_operativos = list(
        MovimientoInventario.objects.filter(
            observacion__icontains=f'submission: {registro.moreapp_submission_id}'
        )
        .select_related('origen', 'destino', 'responsable')
        .prefetch_related('items__medidor', 'items__modem', 'items__simcard')
        .order_by('-fecha_hora')[:30]
    )

    for mov in movimientos_operativos:
        detalles = []
        for item in mov.items.all():
            if item.medidor:
                detalles.append(f'MEDIDOR {item.medidor.serie}')
            elif item.modem:
                detalles.append(f'MODEM {item.modem.serie}')
            elif item.simcard:
                sim_ident = item.simcard.direccion_ip or item.simcard.ip_fija or item.simcard.imei or item.simcard.abonado or item.simcard.pk
                detalles.append(f'SIM {sim_ident}')
            else:
                detalles.append(item.get_tipo_equipo_display())
        mov.detalle_items = ', '.join(detalles) if detalles else '-'

    if request.user.rol == 'ADMIN':
        registro_delete_url = f'/reportes/moreapp/{registro.pk}/eliminar/'
    else:
        registro_delete_url = ''

    # GPS + fotos (punto 6): enriquecer al vuelo si el registro aún no los tiene materializados
    from integraciones.moreapp_media import enriquecer_datos_media
    moreapp_geo = datos_procesados.get('geo') if isinstance(datos_procesados.get('geo'), dict) else {}
    moreapp_fotos = datos_procesados.get('fotos') if isinstance(datos_procesados.get('fotos'), list) else []
    if not moreapp_geo or not moreapp_fotos:
        payload = registro.datos_recibidos if isinstance(registro.datos_recibidos, dict) else {}
        enriquecidos = enriquecer_datos_media(
            datos_procesados,
            payload,
            ruta_carpeta=registro.ruta_carpeta or '',
            submission_id=registro.moreapp_submission_id or '',
        )
        moreapp_geo = enriquecidos.get('geo') or moreapp_geo or {}
        moreapp_fotos = enriquecidos.get('fotos') or moreapp_fotos or []
        # Persistir para no recalcular siempre
        if enriquecidos.get('geo') or enriquecidos.get('fotos'):
            registro.datos_procesados = {
                **datos_procesados,
                'geo': enriquecidos.get('geo') or datos_procesados.get('geo'),
                'fotos': enriquecidos.get('fotos') or [],
                'fotos_disponibles': enriquecidos.get('fotos_disponibles', 0),
                'fotos_total': enriquecidos.get('fotos_total', 0),
                'location': enriquecidos.get('location') or datos_procesados.get('location'),
            }
            try:
                registro.save(update_fields=['datos_procesados'])
            except Exception:
                logger.exception(
                    'No se pudo persistir geo/fotos MoreApp en registro id=%s',
                    getattr(registro, 'pk', None),
                )

    from integraciones.moreapp_respuestas import (
        contar_archivos,
        preparar_informe_amigable,
        respuestas_desde_registro,
    )

    from web.informe_revision import (
        ESTADOS_ABIERTOS,
        campos_corregibles,
        grupos_de_datos,
        revisar_informe,
    )
    from web.informe_secciones import campos_sin_rellenar, informe_por_secciones
    from web.validacion_asignacion import usuario_puede_validar_informe
    from web.validacion_informes import fecha_envio_moreapp

    puede_validar = usuario_puede_validar_informe(request.user, registro)
    puede_operar = request.user.rol in ('ADMIN', 'ADMINISTRATIVO')
    completo = informe_moreapp_completo(registro)
    puede_corregir = bool(
        puede_operar and puede_validar and completo and registro.estado_revision in ESTADOS_ABIERTOS)
    revision = revisar_informe(registro, simular=puede_corregir)
    campos_correccion = campos_corregibles(registro, revision) if puede_corregir else []

    registro.fecha_envio = fecha_envio_moreapp(registro)
    nombre_tecnico = _tecnico_visible_moreapp(registro)
    from integraciones.reader import nombre_tecnico_asistente_payload
    nombre_asistente = str((datos_procesados or {}).get('tecnico_asistente') or '').strip()
    if not nombre_asistente:
        nombre_asistente = nombre_tecnico_asistente_payload(getattr(registro, 'datos_recibidos', None))
    if nombre_tecnico or nombre_asistente:
        datos_procesados = dict(datos_procesados)
        if nombre_tecnico:
            datos_procesados['tecnico_responsable'] = nombre_tecnico
        if nombre_asistente:
            datos_procesados['tecnico_asistente'] = nombre_asistente
        registro.datos_procesados = datos_procesados
    respuestas_formulario = respuestas_desde_registro(registro) or []
    informe_vista = preparar_informe_amigable(
        respuestas_formulario,
        datos_procesados,
        moreapp_fotos,
    )
    # El encabezado ya dice cliente, técnico y fecha: no se repiten más abajo.
    from integraciones.reader import cliente_visible_desde_informe
    codigo_cliente, nombre_cliente = cliente_visible_desde_informe(registro)
    encabezado = [str(texto) for texto in (
        nombre_cliente or codigo_cliente, nombre_tecnico, informe_vista.get('fecha_trabajo')) if texto]
    en_encabezado = {texto.casefold() for texto in encabezado}
    resumen = [item for item in informe_vista.get('resumen') or []
               if str(item['value']).casefold() not in en_encabezado
               and not (item['label'] == 'Cliente' and encabezado and (nombre_cliente or codigo_cliente))]
    secciones = informe_por_secciones(registro, encabezado + [
        parte for item in resumen for parte in [item['value']] + str(item['value']).split(' · ')])
    return render(request, 'reportes/integracion_detalle.html', {
        'encabezado': encabezado,
        'secciones': secciones,
        'sin_rellenar': campos_sin_rellenar(registro),
        'registro': registro,
        'registro_delete_url': registro_delete_url,
        'resultado_operativo': resultado_operativo,
        'movimientos_operativos': movimientos_operativos,
        'mostrar_panel_operativo': puede_operar,
        'puede_validar_informe': puede_validar,
        'informe_completo': completo,
        'puede_corregir': puede_corregir,
        'revision': revision,
        'campos_correccion': campos_correccion,
        'hay_correcciones': any(campo['corregido'] for campo in campos_correccion),
        'tecnicos_opciones': _tecnicos_para_corregir() if puede_corregir else [],
        'es_alerta_critica': any(p['critica'] for p in revision['problemas']),
        'grupos_datos': [] if secciones else grupos_de_datos(registro, resumen),
        'moreapp_geo': moreapp_geo,
        'moreapp_fotos': moreapp_fotos,
        'moreapp_fotos_disponibles': sum(1 for f in moreapp_fotos if f.get('disponible')),
        'respuestas_formulario': informe_vista.get('respuestas') or [],
        'informe_resumen': resumen,
        'informe_fotos': informe_vista.get('fotos') or [],
        'informe_geo_campos': informe_vista.get('geo_campos') or [],
        'informe_fecha_trabajo': informe_vista.get('fecha_trabajo') or '',
        'fotos_respuestas_count': contar_archivos(respuestas_formulario),
        'volver_url': _destino_moreapp_interno(
            request.GET.get('next'),
            '/reportes/moreapp/',
        ),
    })


@login_required
def reportes_moreapp_sincronizar(request):
    """Dispara sync FTPS al receptor (respuesta rápida; no espera la descarga)."""
    from integraciones.moreapp_disparo import CANAL_FTPS, disparar_sync_urgente

    if request.user.rol not in ROLES_REPORTES_GESTION:
        messages.error(request, 'No tienes permiso.')
        return redirect('dashboard')

    if request.method != 'POST':
        return redirect('reportes_moreapp_list')

    xhr = bool(request.headers.get('X-Requested-With'))
    disparo = disparar_sync_urgente(CANAL_FTPS, origen='manual_web', force=False)
    if xhr:
        from web.moreapp_ops import construir_ops_status_moreapp

        ops = construir_ops_status_moreapp()
        estado = str(ops.get('sync_estado') or 'en_cola')
        return JsonResponse({
            'ok': True,
            'accepted': bool(disparo.get('accepted')),
            'sincronizando': bool(disparo.get('sincronizando')),
            'reutilizado': bool(disparo.get('reutilizado')),
            'via': disparo.get('via'),
            'sync_estado': estado,
            'sync_final': estado in ('ok', 'error'),
            'sync_ok': estado == 'ok',
            'sync_error': estado == 'error',
            'sync_ultimo_error': str(ops.get('sync_ultimo_error') or ''),
            'poll': disparo.get('poll') or {},
            'message': disparo.get('message') or 'Sincronizando…',
        })

    if disparo.get('accepted'):
        messages.info(request, 'Sincronizando… La lista se actualizará al completar.')
    else:
        messages.error(request, 'No se pudo iniciar la sincronización. Revisa el receptor / token interno.')
    return redirect('reportes_moreapp_list')



@login_required
@role_required(['ADMIN'])
def reportes_moreapp_eliminar(request, pk):
    """Soft-delete MoreApp: no reaparece en sync; snapshot en movimientos."""
    from ordenes_trabajo.models import IntegracionMoreApp
    from web.services.eliminaciones import ENTIDAD_MOREAPP, registrar_eliminacion
    from web.moreapp_avisos import invalidar_caches_aviso_moreapp

    if request.method != 'POST':
        return redirect('reportes_moreapp_list')

    registro = get_object_or_404(IntegracionMoreApp, pk=pk, eliminado=False)
    identificador = registro.moreapp_submission_id
    motivo = request.POST.get('motivo', '').strip()
    _, creado = registrar_eliminacion(
        ENTIDAD_MOREAPP,
        registro,
        request.user,
        motivo=motivo,
    )
    if creado:
        invalidar_caches_aviso_moreapp()
        messages.success(
            request,
            f'Registro MoreApp {identificador} eliminado. Quedó en Movimientos y no se reimportará.',
        )
    else:
        messages.warning(request, f'El registro MoreApp {identificador} ya estaba eliminado.')

    destino = request.POST.get('next', '').strip()
    if destino:
        return redirect(destino)
    return redirect('reportes_moreapp_list')


@login_required
@role_required(['ADMIN'])
@require_POST
def reportes_moreapp_eliminar_masivo(request):
    """Soft-delete masivo MoreApp + snapshot en movimientos."""
    from ordenes_trabajo.models import IntegracionMoreApp
    from web.services.eliminaciones import ENTIDAD_MOREAPP, registrar_eliminacion
    from web.moreapp_avisos import invalidar_caches_aviso_moreapp

    ids = []
    for raw in request.POST.getlist('ids'):
        try:
            ids.append(int(raw))
        except (TypeError, ValueError):
            continue

    if not ids:
        messages.warning(request, 'No seleccionaste ningún registro para eliminar.')
        destino = request.POST.get('next', '').strip()
        return redirect(destino or 'reportes_moreapp_list')

    registros = list(IntegracionMoreApp.objects.filter(pk__in=ids, eliminado=False))
    total = 0
    for registro in registros:
        _, creado = registrar_eliminacion(
            ENTIDAD_MOREAPP,
            registro,
            request.user,
            motivo='Eliminación masiva desde reportes MoreApp',
        )
        if creado:
            total += 1

    if total == 0:
        messages.warning(request, 'Los registros seleccionados ya no existen o ya estaban eliminados.')
    else:
        invalidar_caches_aviso_moreapp()
        messages.success(
            request,
            f'Se eliminaron {total} registro(s) MoreApp. Quedaron en Movimientos y no se reimportarán.',
        )

    destino = request.POST.get('next', '').strip()
    if destino:
        return redirect(destino)
    return redirect('reportes_moreapp_list')


def _entity_ids_por_referencia_auditoria(referencia: str):
    """Resuelve correlativo MoreApp, Nº cliente o ID interno a entity_id de auditoría."""
    valor = (referencia or '').strip()
    if not valor:
        return []

    ids = {valor}

    try:
        from ordenes_trabajo.models import IntegracionMoreApp
        if valor.isdigit():
            for pk in IntegracionMoreApp.objects.filter(
                numero_correlativo=int(valor)
            ).values_list('pk', flat=True)[:50]:
                ids.add(str(pk))
    except Exception:
        pass

    try:
        from clientes.models import Cliente
        for pk in Cliente.objects.filter(numero_cliente=valor).values_list('pk', flat=True)[:50]:
            ids.add(str(pk))
    except Exception:
        pass

    try:
        from integraciones.models import MoreAppTareaEnviada
        qs = MoreAppTareaEnviada.objects.filter(cuenta=valor)
        if valor.isdigit():
            qs = MoreAppTareaEnviada.objects.filter(pk=int(valor)) | qs
        for pk in qs.values_list('pk', flat=True)[:50]:
            ids.add(str(pk))
    except Exception:
        pass

    return list(ids)


def _enriquecer_referencia_auditoria(registros):
    """Agrega referencia_label legible (corr. MoreApp, Nº cliente, etc.)."""
    from ordenes_trabajo.models import IntegracionMoreApp
    from clientes.models import Cliente

    more_ids = [
        int(r.entity_id)
        for r in registros
        if r.entity == 'IntegracionMoreApp' and str(r.entity_id).isdigit()
    ]
    cliente_ids = [
        int(r.entity_id)
        for r in registros
        if r.entity == 'Cliente' and str(r.entity_id).isdigit()
    ]

    more_map = {}
    if more_ids:
        more_map = {
            str(pk): corr
            for pk, corr in IntegracionMoreApp.objects.filter(pk__in=more_ids).values_list(
                'pk', 'numero_correlativo'
            )
        }
    cliente_map = {}
    if cliente_ids:
        cliente_map = {
            str(pk): num
            for pk, num in Cliente.objects.filter(pk__in=cliente_ids).values_list(
                'pk', 'numero_cliente'
            )
        }

    for reg in registros:
        eid = str(reg.entity_id or '')
        if reg.entity == 'IntegracionMoreApp' and more_map.get(eid) is not None:
            reg.referencia_label = f'Corr. {more_map[eid]}'
        elif reg.entity == 'Cliente' and cliente_map.get(eid):
            reg.referencia_label = f'Nº {cliente_map[eid]}'
        elif reg.entity == 'OrdenTrabajo':
            reg.referencia_label = f'OT #{eid}'
        elif reg.entity == 'MoreAppTarea':
            cuenta = ''
            try:
                import json

                def _resumen_tarea(datos):
                    if not isinstance(datos, dict):
                        return None
                    partes = []
                    for clave, etiqueta in (
                        ('titulo', 'título'),
                        ('formulario', 'formulario'),
                        ('estado', 'estado'),
                        ('observaciones', 'obs.'),
                    ):
                        if datos.get(clave):
                            partes.append('%s: %s' % (etiqueta, datos[clave]))
                    dest = datos.get('destinatarios') or []
                    if dest:
                        partes.append('para: %s' % ', '.join(str(x) for x in dest[:4]))
                    return ' · '.join(partes) if partes else None

                parsed = json.loads(reg.new_value or '{}')
                actual = parsed.get('actual') if isinstance(parsed, dict) else {}
                if isinstance(actual, dict) and actual.get('cuenta'):
                    cuenta = ' · Nº %s' % actual['cuenta']
                resumen = _resumen_tarea(actual if isinstance(actual, dict) else {})
                if resumen:
                    reg.new_value = resumen
                try:
                    previo = json.loads(reg.old_value or '')
                    resumen_prev = _resumen_tarea(previo)
                    if resumen_prev:
                        reg.old_value = resumen_prev
                except Exception:
                    pass
            except Exception:
                pass
            reg.referencia_label = ('Tarea #%s%s' % (eid, cuenta)) if eid else '—'
        else:
            reg.referencia_label = f'#{eid}' if eid else '—'
    return registros


@login_required
@role_required(['ADMIN', 'ADMINISTRATIVO', 'AUDITOR', 'GERENCIA'])
def auditoria_list_view(request):
    """Historial de auditoría persistente (PDF punto 12)."""
    from web.models import AuditLog
    from web.services.audit_labels import ACCION_LABELS, ENTIDAD_LABELS, label_accion, label_entidad

    entity = request.GET.get('entity', '').strip()
    action = request.GET.get('action', '').strip()
    referencia = (
        request.GET.get('referencia', '').strip()
        or request.GET.get('entity_id', '').strip()
    )
    q = (request.GET.get('q') or '').strip()

    qs = AuditLog.objects.select_related('actor').order_by('-updated_at', '-created_at')
    if q:
        qs = qs.filter(
            Q(action__icontains=q)
            | Q(entity__icontains=q)
            | Q(entity_id__icontains=q)
            | Q(field_name__icontains=q)
            | Q(old_value__icontains=q)
            | Q(new_value__icontains=q)
            | Q(reason__icontains=q)
            | Q(actor__nombre_interno__icontains=q)
            | Q(actor__nombre__icontains=q)
            | Q(actor__apellido__icontains=q)
            | Q(actor__rut__icontains=q)
        )
    if entity:
        qs = qs.filter(entity__iexact=entity) if entity in ENTIDAD_LABELS else qs.filter(entity__icontains=entity)
    if action:
        qs = qs.filter(action=action)
    if referencia:
        qs = qs.filter(entity_id__in=_entity_ids_por_referencia_auditoria(referencia))

    acciones_db = list(
        AuditLog.objects.order_by('action').values_list('action', flat=True).distinct()[:80]
    )
    acciones_opciones = []
    vistas = set()
    for codigo in list(ACCION_LABELS.keys()) + acciones_db:
        if not codigo or codigo in vistas:
            continue
        vistas.add(codigo)
        acciones_opciones.append({'codigo': codigo, 'label': label_accion(codigo)})
    acciones_opciones.sort(key=lambda item: item['label'].casefold())

    entidades_db = list(
        AuditLog.objects.order_by('entity').values_list('entity', flat=True).distinct()[:80]
    )
    entidades_opciones = []
    vistas_ent = set()
    for codigo in list(ENTIDAD_LABELS.keys()) + entidades_db:
        if not codigo or codigo in vistas_ent:
            continue
        vistas_ent.add(codigo)
        entidades_opciones.append({'codigo': codigo, 'label': label_entidad(codigo)})
    entidades_opciones.sort(key=lambda item: item['label'].casefold())

    registros = _enriquecer_referencia_auditoria(list(qs[:500]))

    return render(request, 'auditoria/list.html', {
        'registros': registros,
        'entity': entity,
        'action': action,
        'referencia': referencia,
        'q': q,
        'total': qs.count(),
        'acciones_opciones': acciones_opciones,
        'entidades_opciones': entidades_opciones,
    })