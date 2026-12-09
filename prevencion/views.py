import mimetypes

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db.models import Count, Q, Sum
from django.http import FileResponse, Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

from web.decorators import role_required

from .epp_import import generar_plantilla_epp, importar_epp_planilla
from .forms import (
    ArticuloEppForm,
    DevolucionMantencionForm,
    FichaPersonalForm,
    HistorialVehiculoForm,
    ImplementosVehiculoForm,
    ImportarEppForm,
    MovimientoEppForm,
    VehiculoForm,
)
from .models import ArticuloEpp, FichaPersonal, HistorialVehiculo, MovimientoEpp, StockEpp, Vehiculo
from .services import (
    DIAS_AVISO_DOCUMENTOS,
    alertas_documentos,
    devolver_mantencion,
    invalidar_contador,
    mantencion_abierta,
    registrar_historial_vehiculo,
    personal_activo,
    registrar_movimiento_epp,
    reposiciones_pendientes,
    stock_bajo,
)

ROLES_PREVENCION = ['ADMIN', 'PREVENCIONISTA']


def _acceso(view):
    return login_required(role_required(ROLES_PREVENCION)(view))


@_acceso
def panel_view(request):
    alertas = alertas_documentos()
    context = {
        'alertas': alertas,
        'vencidos': sum(1 for alerta in alertas if alerta['vencido']),
        'stock_bajo': stock_bajo(),
        'reposiciones': reposiciones_pendientes(),
        'dias_aviso': DIAS_AVISO_DOCUMENTOS,
        'contadores': {
            'vehiculos': Vehiculo.objects.exclude(estado='DADO_DE_BAJA').count(),
            'personal': personal_activo().count(),
            'fichas': FichaPersonal.objects.filter(usuario__is_active=True).count(),
            'articulos': ArticuloEpp.objects.filter(activo=True).count(),
            'unidades': StockEpp.objects.filter(articulo__activo=True).aggregate(t=Sum('cantidad'))['t'] or 0,
        },
        'ultimos_movimientos': MovimientoEpp.objects.select_related('articulo', 'trabajador')[:8],
    }
    return render(request, 'prevencion/panel.html', context)


# Vehículos

@_acceso
def vehiculos_list_view(request):
    q = (request.GET.get('q') or '').strip()
    estado = (request.GET.get('estado') or '').strip()
    vehiculos = Vehiculo.objects.select_related('conductor')
    if q:
        vehiculos = vehiculos.filter(
            Q(patente__icontains=Vehiculo.normalizar_patente(q) or q)
            | Q(marca__icontains=q)
            | Q(modelo__icontains=q)
            | Q(conductor__nombre_interno__icontains=q)
        )
    if estado:
        vehiculos = vehiculos.filter(estado=estado)
    hoy = timezone.localdate()
    filas = []
    for vehiculo in vehiculos:
        documentos = [
            {'nombre': nombre, 'vence': vence, 'dias': (vence - hoy).days if vence else None}
            for _campo, nombre, vence in vehiculo.vencimientos()
        ]
        extintor_vence = vehiculo.extintor_vence()
        filas.append({
            'vehiculo': vehiculo,
            'documentos': documentos,
            'faltantes': vehiculo.implementos_faltantes(),
            'extintor_vence': extintor_vence,
            'extintor_dias': (extintor_vence - hoy).days if extintor_vence else None,
        })
    return render(request, 'prevencion/vehiculos_list.html', {
        'filas': filas,
        'q': q,
        'estado': estado,
        'estados': Vehiculo.ESTADO_CHOICES,
        'dias_aviso': DIAS_AVISO_DOCUMENTOS,
    })


def _guardar_vehiculo(request, instance=None):
    if request.method == 'POST':
        form = VehiculoForm(request.POST, request.FILES, instance=instance)
    else:
        form = VehiculoForm(instance=instance)
    conductor_anterior = instance.conductor_id if instance else None
    if request.method == 'POST' and form.is_valid():
        vehiculo = form.save()
        if vehiculo.conductor_id != conductor_anterior:
            HistorialVehiculo.objects.create(
                vehiculo=vehiculo,
                tipo=HistorialVehiculo.ASIGNACION,
                conductor=vehiculo.conductor,
                kilometraje=vehiculo.kilometraje,
                detalle='Registrado al %s el vehículo.' % ('crear' if instance is None else 'editar'),
                registrado_por=request.user,
            )
        invalidar_contador()
        if instance is None:
            messages.success(request, 'Vehículo %s creado. Ahora registra sus implementos de seguridad.' % vehiculo.patente)
            return redirect('prevencion:vehiculo_implementos', pk=vehiculo.pk)
        messages.success(request, 'Vehículo %s guardado.' % vehiculo.patente)
        return redirect('prevencion:vehiculo_detalle', pk=vehiculo.pk)
    guardadas = form.fotos_guardadas
    fotos = [
        {
            'campo': form[campo],
            'nombre': nombre,
            'url': reverse('prevencion:vehiculo_foto', args=[instance.pk, campo])
            if instance and guardadas.get(campo) else '',
        }
        for campo, nombre in Vehiculo.FOTOS
    ]
    return render(request, 'prevencion/vehiculo_form.html', {
        'form': form,
        'vehiculo': instance,
        'fotos': fotos,
    })


@_acceso
def vehiculo_crear_view(request):
    return _guardar_vehiculo(request)


@_acceso
def vehiculo_editar_view(request, pk):
    return _guardar_vehiculo(request, get_object_or_404(Vehiculo, pk=pk))


@_acceso
def vehiculo_detalle_view(request, pk):
    vehiculo = get_object_or_404(Vehiculo.objects.select_related('conductor'), pk=pk)
    hoy = timezone.localdate()

    def _plazo(vence):
        return (vence - hoy).days if vence else None

    extintor_vence = vehiculo.extintor_vence()
    implementos = vehiculo.lista_implementos()
    return render(request, 'prevencion/vehiculo_detalle.html', {
        'vehiculo': vehiculo,
        'documentos': [
            {'nombre': nombre, 'vence': vence, 'dias': _plazo(vence)}
            for _campo, nombre, vence in vehiculo.vencimientos()
        ],
        'fotos': [
            {'nombre': nombre, 'url': reverse('prevencion:vehiculo_foto', args=[vehiculo.pk, campo]) if archivo else ''}
            for campo, nombre, archivo in vehiculo.fotos()
        ],
        'implementos': implementos,
        'implementos_completos': sum(1 for item in implementos if item['cantidad']),
        'extintor_vence': extintor_vence,
        'extintor_dias': _plazo(extintor_vence),
        'dias_aviso': DIAS_AVISO_DOCUMENTOS,
        'historial': vehiculo.historial.select_related('conductor', 'registrado_por'),
        'mantencion': mantencion_abierta(vehiculo),
        'tipos_historial': HistorialVehiculo.TIPO_CHOICES,
        'hoy': hoy,
    })


@_acceso
def vehiculo_historial_nuevo_view(request, pk):
    vehiculo = get_object_or_404(Vehiculo, pk=pk)
    inicial = {
        'tipo': request.GET.get('tipo') or HistorialVehiculo.INCIDENCIA,
        'fecha': timezone.localdate(),
        'conductor': vehiculo.conductor_id,
        'kilometraje': vehiculo.kilometraje,
    }
    if request.method == 'POST':
        form = HistorialVehiculoForm(request.POST, request.FILES, initial=inicial)
    else:
        form = HistorialVehiculoForm(initial=inicial)
    if request.method == 'POST' and form.is_valid():
        datos = form.cleaned_data
        try:
            registro = registrar_historial_vehiculo(
                vehiculo=vehiculo,
                tipo=datos['tipo'],
                fecha=datos['fecha'],
                detalle=datos.get('detalle') or '',
                conductor=datos.get('conductor'),
                resultado=datos.get('resultado') or '',
                kilometraje=datos.get('kilometraje'),
                revision_vence=datos.get('revision_vence'),
                fotos={campo: datos.get(campo) for campo, _ in HistorialVehiculo.FOTOS},
                registrado_por=request.user,
            )
        except ValidationError as exc:
            form.add_error(None, ' '.join(exc.messages))
        else:
            messages.success(request, 'Se guardó «%s» en el historial de %s.'
                             % (registro.get_tipo_display(), vehiculo.patente))
            return redirect('prevencion:vehiculo_detalle', pk=vehiculo.pk)
    return render(request, 'prevencion/vehiculo_historial_form.html', {
        'form': form,
        'vehiculo': vehiculo,
        'mantencion': mantencion_abierta(vehiculo),
    })


@_acceso
def vehiculo_mantencion_devolver_view(request, pk, registro_id):
    registro = get_object_or_404(
        HistorialVehiculo.objects.select_related('vehiculo'),
        pk=registro_id, vehiculo_id=pk, tipo=HistorialVehiculo.MANTENCION,
    )
    vehiculo = registro.vehiculo
    if not registro.mantencion_abierta:
        messages.info(request, 'Esa mantención ya tiene registrada su devolución.')
        return redirect('prevencion:vehiculo_detalle', pk=vehiculo.pk)
    form = DevolucionMantencionForm(
        request.POST or None, initial={'fecha': timezone.localdate(), 'kilometraje': vehiculo.kilometraje},
    )
    if request.method == 'POST' and form.is_valid():
        try:
            devolver_mantencion(
                registro,
                fecha=form.cleaned_data['fecha'],
                nota=form.cleaned_data.get('nota') or '',
                kilometraje=form.cleaned_data.get('kilometraje'),
            )
        except ValidationError as exc:
            form.add_error(None, ' '.join(exc.messages))
        else:
            messages.success(request, 'Vehículo %s devuelto de mantención.' % vehiculo.patente)
            return redirect('prevencion:vehiculo_detalle', pk=vehiculo.pk)
    return render(request, 'prevencion/vehiculo_devolucion_form.html', {
        'form': form,
        'vehiculo': vehiculo,
        'registro': registro,
    })


@_acceso
def vehiculo_implementos_view(request, pk):
    vehiculo = get_object_or_404(Vehiculo, pk=pk)
    form = ImplementosVehiculoForm(request.POST or None, vehiculo=vehiculo)
    if request.method == 'POST' and form.is_valid():
        form.save()
        invalidar_contador()
        messages.success(request, 'Implementos del vehículo %s guardados.' % vehiculo.patente)
        return redirect('prevencion:vehiculo_detalle', pk=vehiculo.pk)
    return render(request, 'prevencion/vehiculo_implementos.html', {
        'form': form,
        'vehiculo': vehiculo,
        'campos': [form[clave] for clave, _ in Vehiculo.IMPLEMENTOS],
    })


@_acceso
def vehiculo_foto_view(request, pk, campo):
    if campo not in dict(Vehiculo.FOTOS):
        raise Http404
    foto = getattr(get_object_or_404(Vehiculo, pk=pk), campo)
    if not foto or not foto.storage.exists(foto.name):
        raise Http404
    tipo = mimetypes.guess_type(foto.name)[0] or 'application/octet-stream'
    respuesta = FileResponse(foto.open('rb'), content_type=tipo)
    respuesta['Cache-Control'] = 'private, max-age=3600'
    respuesta['X-Content-Type-Options'] = 'nosniff'
    return respuesta


@_acceso
def vehiculo_historial_foto_view(request, pk, registro_id, campo):
    if campo not in dict(HistorialVehiculo.FOTOS):
        raise Http404
    registro = get_object_or_404(HistorialVehiculo, pk=registro_id, vehiculo_id=pk)
    foto = getattr(registro, campo)
    if not foto or not foto.storage.exists(foto.name):
        raise Http404
    tipo = mimetypes.guess_type(foto.name)[0] or 'application/octet-stream'
    respuesta = FileResponse(foto.open('rb'), content_type=tipo)
    respuesta['Cache-Control'] = 'private, max-age=3600'
    respuesta['X-Content-Type-Options'] = 'nosniff'
    return respuesta


# Personal

@_acceso
def personal_list_view(request):
    q = (request.GET.get('q') or '').strip()
    usuarios = personal_activo().select_related('ficha_prevencion').annotate(
        epp_entregas=Count('epp_recibidos', filter=Q(epp_recibidos__tipo=MovimientoEpp.ENTREGA)),
    )
    if q:
        usuarios = usuarios.filter(
            Q(nombre_interno__icontains=q)
            | Q(nombre__icontains=q)
            | Q(apellido__icontains=q)
            | Q(rut__icontains=q)
            | Q(ficha_prevencion__cargo__icontains=q)
            | Q(ficha_prevencion__area__icontains=q)
        )
    hoy = timezone.localdate()
    filas = []
    for usuario in usuarios:
        ficha = getattr(usuario, 'ficha_prevencion', None)
        documentos = []
        for campo, nombre in FichaPersonal.VENCIMIENTOS:
            vence = getattr(ficha, campo) if ficha else None
            documentos.append({'nombre': nombre, 'vence': vence, 'dias': (vence - hoy).days if vence else None})
        filas.append({'usuario': usuario, 'ficha': ficha, 'documentos': documentos})
    return render(request, 'prevencion/personal_list.html', {
        'filas': filas,
        'q': q,
        'dias_aviso': DIAS_AVISO_DOCUMENTOS,
    })


@_acceso
def personal_editar_view(request, usuario_id):
    usuario = get_object_or_404(get_user_model(), pk=usuario_id, is_active=True)
    ficha = FichaPersonal.objects.filter(usuario=usuario).first() or FichaPersonal(usuario=usuario)
    form = FichaPersonalForm(request.POST or None, instance=ficha)
    if request.method == 'POST' and form.is_valid():
        form.save()
        invalidar_contador()
        messages.success(request, 'Ficha de %s guardada.' % usuario.nombre_interno)
        return redirect('prevencion:personal')
    entregas = (
        MovimientoEpp.objects.filter(trabajador=usuario)
        .select_related('articulo')
        .order_by('-fecha', '-id')[:50]
    )
    return render(request, 'prevencion/personal_form.html', {
        'form': form,
        'persona': usuario,
        'entregas': entregas,
        'vehiculos': Vehiculo.objects.filter(conductor=usuario),
        'hoy': timezone.localdate(),
    })


# EPP

@_acceso
def epp_list_view(request):
    q = (request.GET.get('q') or '').strip()
    ver = request.GET.get('ver') or 'activos'
    categoria = (request.GET.get('categoria') or '').strip()
    categorias_validas = dict(ArticuloEpp.CATEGORIA_CHOICES)
    if categoria and categoria not in categorias_validas:
        categoria = ''
    articulos = ArticuloEpp.objects.prefetch_related('stocks')
    if ver == 'activos':
        articulos = articulos.filter(activo=True)
    elif ver == 'inactivos':
        articulos = articulos.filter(activo=False)
    if categoria:
        articulos = articulos.filter(categoria=categoria)
    if q:
        articulos = articulos.filter(
            Q(nombre__icontains=q) | Q(marca_modelo__icontains=q) | Q(certificacion__icontains=q)
        )
    por_categoria = {codigo: [] for codigo, _ in ArticuloEpp.CATEGORIA_CHOICES}
    for articulo in articulos:
        cantidades = {stock.talla: stock.cantidad for stock in articulo.stocks.all()}
        tallas = [
            {
                'talla': talla,
                'cantidad': cantidades.get(talla, 0),
                'bajo': articulo.stock_minimo > 0 and cantidades.get(talla, 0) <= articulo.stock_minimo,
            }
            for talla in articulo.lista_tallas()
        ]
        fila = {'articulo': articulo, 'tallas': tallas, 'total': sum(t['cantidad'] for t in tallas)}
        if articulo.categoria in por_categoria:
            por_categoria[articulo.categoria].append(fila)
    grupos = []
    for codigo, nombre in ArticuloEpp.CATEGORIA_CHOICES:
        filas = por_categoria[codigo]
        if not filas and (q or categoria):
            continue
        grupos.append({
            'codigo': codigo,
            'nombre': nombre,
            'filas': filas,
            'total_articulos': len(filas),
            'total_unidades': sum(f['total'] for f in filas),
        })
    return render(request, 'prevencion/epp_list.html', {
        'grupos': grupos,
        'q': q,
        'ver': ver,
        'categoria': categoria,
        'categorias': ArticuloEpp.CATEGORIA_CHOICES,
    })


def _guardar_articulo(request, instance=None, initial=None):
    form = ArticuloEppForm(request.POST or None, instance=instance, initial=initial)
    if request.method == 'POST' and form.is_valid():
        articulo = form.save()
        invalidar_contador()
        messages.success(request, 'Artículo «%s» guardado.' % articulo.nombre)
        return redirect('prevencion:epp')
    return render(request, 'prevencion/epp_form.html', {'form': form, 'articulo': instance})


@_acceso
def epp_crear_view(request):
    inicial = {}
    categoria = (request.GET.get('categoria') or '').strip()
    if categoria in dict(ArticuloEpp.CATEGORIA_CHOICES):
        inicial['categoria'] = categoria
    return _guardar_articulo(request, initial=inicial)


@_acceso
def epp_editar_view(request, pk):
    return _guardar_articulo(request, get_object_or_404(ArticuloEpp, pk=pk))


@_acceso
def epp_plantilla_view(request):
    import io
    buffer = io.BytesIO()
    generar_plantilla_epp().save(buffer)
    buffer.seek(0)
    respuesta = HttpResponse(
        buffer.getvalue(),
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )
    respuesta['Content-Disposition'] = 'attachment; filename="plantilla_epp_prevencion.xlsx"'
    return respuesta


@_acceso
def epp_importar_view(request):
    form = ImportarEppForm(request.POST or None, request.FILES or None)
    resultado = None
    if request.method == 'POST' and form.is_valid():
        try:
            resultado = importar_epp_planilla(
                form.cleaned_data['archivo'],
                registrado_por=request.user,
                fuente_default=form.cleaned_data.get('fuente_listado') or '',
            )
        except ValidationError as exc:
            form.add_error('archivo', ' '.join(exc.messages))
        else:
            messages.success(
                request,
                'Importación lista: %s creados, %s actualizados%s.' % (
                    resultado['creados'],
                    resultado['actualizados'],
                    (', %s con error' % resultado['omitidos']) if resultado['omitidos'] else '',
                ),
            )
            if resultado['creados'] or resultado['actualizados']:
                if not resultado['omitidos']:
                    return redirect('prevencion:epp')
    return render(request, 'prevencion/epp_importar.html', {
        'form': form,
        'resultado': resultado,
    })


@_acceso
def epp_movimiento_view(request):
    inicial = {
        'tipo': request.GET.get('tipo') or MovimientoEpp.ENTREGA,
        'articulo': request.GET.get('articulo') or None,
        'trabajador': request.GET.get('trabajador') or None,
        'fecha': timezone.localdate(),
    }
    form = MovimientoEppForm(request.POST or None, initial=inicial)
    if request.method == 'POST' and form.is_valid():
        datos = form.cleaned_data
        try:
            movimiento = registrar_movimiento_epp(
                articulo=datos['articulo'],
                tipo=datos['tipo'],
                cantidad=datos['cantidad'],
                talla=datos.get('talla') or '',
                trabajador=datos.get('trabajador'),
                fecha=datos['fecha'],
                motivo=datos.get('motivo') or '',
                registrado_por=request.user,
            )
        except ValidationError as exc:
            form.add_error(None, ' '.join(exc.messages))
        else:
            messages.success(
                request,
                '%s registrado: %s x%s. Quedan %s en bodega.'
                % (movimiento.get_tipo_display(), movimiento.articulo.nombre, movimiento.cantidad,
                   movimiento.stock_resultante),
            )
            if request.POST.get('seguir'):
                return redirect('%s?tipo=%s' % (request.path, movimiento.tipo))
            return redirect('prevencion:epp_movimientos')
    stocks = {}
    for stock in StockEpp.objects.filter(articulo__activo=True):
        stocks.setdefault(str(stock.articulo_id), {})[stock.talla] = stock.cantidad
    tallas = {
        str(articulo.pk): articulo.lista_tallas()
        for articulo in ArticuloEpp.objects.filter(activo=True)
    }
    return render(request, 'prevencion/epp_movimiento.html', {
        'form': form,
        'tallas_por_articulo': tallas,
        'stock_por_articulo': stocks,
        'talla_elegida': (request.POST.get('talla') if request.method == 'POST' else '') or '',
        'con_trabajador': list(MovimientoEpp.CON_TRABAJADOR),
    })


@_acceso
def epp_movimientos_view(request):
    tipo = (request.GET.get('tipo') or '').strip()
    articulo = (request.GET.get('articulo') or '').strip()
    trabajador = (request.GET.get('trabajador') or '').strip()
    movimientos = MovimientoEpp.objects.select_related('articulo', 'trabajador', 'registrado_por')
    if tipo:
        movimientos = movimientos.filter(tipo=tipo)
    if articulo.isdigit():
        movimientos = movimientos.filter(articulo_id=int(articulo))
    if trabajador.isdigit():
        movimientos = movimientos.filter(trabajador_id=int(trabajador))
    pagina = Paginator(movimientos, 50).get_page(request.GET.get('page'))
    return render(request, 'prevencion/epp_movimientos.html', {
        'pagina': pagina,
        'tipo': tipo,
        'articulo': articulo,
        'trabajador': trabajador,
        'tipos': MovimientoEpp.TIPO_CHOICES,
        'articulos': ArticuloEpp.objects.all(),
        'personal': personal_activo(),
        'hoy': timezone.localdate(),
    })
