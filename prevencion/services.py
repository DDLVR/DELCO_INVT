import calendar
from datetime import date, timedelta
from typing import Any, Dict, List, Optional

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from .models import ArticuloEpp, FichaPersonal, HistorialVehiculo, MovimientoEpp, StockEpp, Vehiculo

DIAS_AVISO_DOCUMENTOS = 30
DIAS_AVISO_REPOSICION = 15
_CACHE_CONTADOR = 'prevencion:contador_alertas'


def sumar_meses(fecha: date, meses: int) -> date:
    total = fecha.month - 1 + meses
    anio = fecha.year + total // 12
    mes = total % 12 + 1
    dia = min(fecha.day, calendar.monthrange(anio, mes)[1])
    return date(anio, mes, dia)


def registrar_movimiento_epp(
    *,
    articulo: ArticuloEpp,
    tipo: str,
    cantidad: int,
    talla: str = '',
    trabajador=None,
    fecha: Optional[date] = None,
    motivo: str = '',
    registrado_por=None,
) -> MovimientoEpp:
    talla = (talla or '').strip().upper()
    fecha = fecha or timezone.localdate()
    if tipo not in dict(MovimientoEpp.TIPO_CHOICES):
        raise ValidationError('Tipo de movimiento no válido.')
    if not cantidad or int(cantidad) <= 0:
        raise ValidationError('La cantidad debe ser mayor que cero.')
    cantidad = int(cantidad)
    if talla not in articulo.lista_tallas():
        raise ValidationError('La talla «%s» no corresponde a %s.' % (talla or 'única', articulo.nombre))
    if tipo in MovimientoEpp.CON_TRABAJADOR and trabajador is None:
        raise ValidationError('Indica el trabajador que recibe o devuelve el EPP.')
    if tipo not in MovimientoEpp.CON_TRABAJADOR:
        trabajador = None

    with transaction.atomic():
        StockEpp.objects.get_or_create(articulo=articulo, talla=talla)
        stock = StockEpp.objects.select_for_update().get(articulo=articulo, talla=talla)
        signo = 1 if tipo in MovimientoEpp.SUMAN else -1
        nuevo = stock.cantidad + signo * cantidad
        if nuevo < 0:
            raise ValidationError(
                'No hay stock suficiente de %s%s: hay %s y se piden %s.'
                % (articulo.nombre, ' talla %s' % talla if talla else '', stock.cantidad, cantidad)
            )
        stock.cantidad = nuevo
        stock.save(update_fields=['cantidad'])
        reposicion = None
        if tipo == MovimientoEpp.ENTREGA and articulo.vida_util_meses:
            reposicion = sumar_meses(fecha, articulo.vida_util_meses)
        movimiento = MovimientoEpp.objects.create(
            articulo=articulo,
            talla=talla,
            tipo=tipo,
            cantidad=cantidad,
            trabajador=trabajador,
            fecha=fecha,
            fecha_reposicion=reposicion,
            motivo=(motivo or '')[:255],
            stock_resultante=nuevo,
            registrado_por=registrado_por,
        )
    cache.delete(_CACHE_CONTADOR)
    return movimiento


def _alerta_documento(objeto, etiqueta, documento, vence, hoy, url):
    dias = (vence - hoy).days
    return {
        'objeto': etiqueta,
        'documento': documento,
        'vence': vence,
        'dias': dias,
        'vencido': dias < 0,
        'url': url,
        'tipo': objeto,
    }


def alertas_documentos(dias: int = DIAS_AVISO_DOCUMENTOS) -> List[Dict[str, Any]]:
    """Documentos de vehículos y personal vencidos o que vencen dentro de `dias`."""
    hoy = timezone.localdate()
    limite = hoy + timedelta(days=dias)
    alertas = []
    vehiculos = Vehiculo.objects.exclude(estado='DADO_DE_BAJA')
    for vehiculo in vehiculos:
        controles = [(documento, vence) for _campo, documento, vence in vehiculo.vencimientos()]
        controles.append(('Extintor', vehiculo.extintor_vence()))
        for documento, vence in controles:
            if vence and vence <= limite:
                alertas.append(_alerta_documento(
                    'Vehículo', str(vehiculo), documento, vence, hoy,
                    reverse('prevencion:vehiculo_detalle', args=[vehiculo.pk]),
                ))
    fichas = FichaPersonal.objects.filter(usuario__is_active=True).select_related('usuario')
    for ficha in fichas:
        for campo, documento in FichaPersonal.VENCIMIENTOS:
            vence = getattr(ficha, campo)
            if vence and vence <= limite:
                alertas.append(_alerta_documento(
                    'Personal', ficha.usuario.nombre_interno, documento, vence, hoy,
                    reverse('prevencion:personal_editar', args=[ficha.usuario_id]),
                ))
    for articulo in ArticuloEpp.objects.filter(activo=True, fecha_vencimiento__isnull=False):
        if articulo.fecha_vencimiento <= limite:
            alertas.append(_alerta_documento(
                'EPP', articulo.nombre, 'Vencimiento', articulo.fecha_vencimiento, hoy,
                reverse('prevencion:epp_editar', args=[articulo.pk]),
            ))
    alertas.sort(key=lambda item: item['vence'])
    return alertas


def stock_bajo() -> List[Dict[str, Any]]:
    """Tallas de artículos activos con stock en o bajo el mínimo (las tallas sin registro cuentan como 0)."""
    filas = []
    articulos = ArticuloEpp.objects.filter(activo=True, stock_minimo__gt=0).prefetch_related('stocks')
    for articulo in articulos:
        cantidades = {stock.talla: stock.cantidad for stock in articulo.stocks.all()}
        for talla in articulo.lista_tallas():
            cantidad = cantidades.get(talla, 0)
            if cantidad <= articulo.stock_minimo:
                filas.append({
                    'articulo': articulo,
                    'talla': talla,
                    'cantidad': cantidad,
                    'minimo': articulo.stock_minimo,
                })
    return filas


def reposiciones_pendientes(dias: int = DIAS_AVISO_REPOSICION) -> List[Dict[str, Any]]:
    """Última entrega de cada artículo a cada trabajador activo cuya fecha de reposición ya llegó o está cerca."""
    hoy = timezone.localdate()
    limite = hoy + timedelta(days=dias)
    vistos = set()
    pendientes = []
    entregas = (
        MovimientoEpp.objects.filter(tipo=MovimientoEpp.ENTREGA, trabajador__is_active=True)
        .select_related('articulo', 'trabajador')
        .order_by('-fecha', '-id')
    )
    for entrega in entregas:
        clave = (entrega.trabajador_id, entrega.articulo_id)
        if clave in vistos:
            continue
        vistos.add(clave)
        if entrega.fecha_reposicion and entrega.fecha_reposicion <= limite:
            pendientes.append({
                'entrega': entrega,
                'dias': (entrega.fecha_reposicion - hoy).days,
                'vencido': entrega.fecha_reposicion < hoy,
            })
    pendientes.sort(key=lambda item: item['entrega'].fecha_reposicion)
    return pendientes


def contador_alertas() -> int:
    """Total para el contador del menú: documentos vencidos, stock bajo y reposiciones vencidas."""
    total = cache.get(_CACHE_CONTADOR)
    if total is None:
        total = (
            sum(1 for alerta in alertas_documentos(0) if alerta['vencido'])
            + len(stock_bajo())
            + sum(1 for item in reposiciones_pendientes(0) if item['vencido'])
        )
        cache.set(_CACHE_CONTADOR, total, 120)
    return total


def mantencion_abierta(vehiculo) -> Optional[HistorialVehiculo]:
    return vehiculo.historial.filter(tipo=HistorialVehiculo.MANTENCION, fecha_termino__isnull=True).first()


def _actualizar_kilometraje(vehiculo, kilometraje, campos):
    if kilometraje and kilometraje > (vehiculo.kilometraje or 0):
        vehiculo.kilometraje = kilometraje
        campos.append('kilometraje')


def registrar_historial_vehiculo(
    *,
    vehiculo: Vehiculo,
    tipo: str,
    fecha: Optional[date] = None,
    detalle: str = '',
    conductor=None,
    resultado: str = '',
    kilometraje: Optional[int] = None,
    revision_vence: Optional[date] = None,
    fotos=None,
    registrado_por=None,
) -> HistorialVehiculo:
    """Agrega un registro al historial y aplica su efecto en el vehículo (conductor, estado, vencimiento, km)."""
    if tipo == HistorialVehiculo.REVISION and resultado not in dict(HistorialVehiculo.RESULTADO_CHOICES):
        raise ValidationError('Indica si la revisión salió aprobada o rechazada.')
    if tipo == HistorialVehiculo.MANTENCION:
        if not (detalle or '').strip():
            raise ValidationError('Indica por qué se envía a mantención.')
        if mantencion_abierta(vehiculo):
            raise ValidationError('El vehículo ya está en mantención; registra primero su devolución.')
    if tipo in (HistorialVehiculo.INCIDENCIA, HistorialVehiculo.OTRO) and not (detalle or '').strip():
        raise ValidationError('Describe lo ocurrido.')
    if tipo == HistorialVehiculo.INCIDENCIA and conductor is None:
        raise ValidationError('Indica el responsable de la incidencia.')

    with transaction.atomic():
        campos = []
        if tipo == HistorialVehiculo.ASIGNACION and vehiculo.conductor_id != getattr(conductor, 'pk', None):
            vehiculo.conductor = conductor
            campos.append('conductor')
        if tipo == HistorialVehiculo.MANTENCION:
            vehiculo.estado = 'EN_MANTENCION'
            campos.append('estado')
        if tipo == HistorialVehiculo.REVISION and resultado == 'APROBADA' and revision_vence:
            if vehiculo.homologado:
                vehiculo.homologado = False
                campos.append('homologado')
            vehiculo.revision_tecnica_vence = revision_vence
            campos.append('revision_tecnica_vence')
            detalle = ('%s\nPróxima revisión: %s' % (detalle, revision_vence.strftime('%d-%m-%Y'))).strip()
        _actualizar_kilometraje(vehiculo, kilometraje, campos)
        if campos:
            vehiculo.save(update_fields=campos + ['fecha_actualizacion'])
        registro = HistorialVehiculo(
            vehiculo=vehiculo,
            tipo=tipo,
            fecha=fecha or timezone.localdate(),
            detalle=(detalle or '').strip(),
            conductor=conductor if tipo in (HistorialVehiculo.ASIGNACION, HistorialVehiculo.INCIDENCIA) else None,
            resultado=resultado if tipo == HistorialVehiculo.REVISION else '',
            kilometraje=kilometraje,
            registrado_por=registrado_por,
        )
        if tipo == HistorialVehiculo.INCIDENCIA and fotos:
            for campo, archivo in fotos.items():
                if campo in dict(HistorialVehiculo.FOTOS) and archivo:
                    setattr(registro, campo, archivo)
        registro.save()
    invalidar_contador()
    return registro


def devolver_mantencion(registro: HistorialVehiculo, *, fecha: date, nota: str = '',
                        kilometraje: Optional[int] = None) -> HistorialVehiculo:
    if not registro.mantencion_abierta:
        raise ValidationError('Esta mantención ya fue cerrada.')
    if fecha < registro.fecha:
        raise ValidationError('La devolución no puede ser anterior al envío (%s).' % registro.fecha.strftime('%d-%m-%Y'))
    with transaction.atomic():
        registro.fecha_termino = fecha
        registro.nota_termino = (nota or '').strip()
        registro.save(update_fields=['fecha_termino', 'nota_termino'])
        vehiculo = registro.vehiculo
        campos = []
        if vehiculo.estado == 'EN_MANTENCION':
            vehiculo.estado = 'OPERATIVO'
            campos.append('estado')
        _actualizar_kilometraje(vehiculo, kilometraje, campos)
        if campos:
            vehiculo.save(update_fields=campos + ['fecha_actualizacion'])
    invalidar_contador()
    return registro


def invalidar_contador():
    cache.delete(_CACHE_CONTADOR)


def personal_activo():
    return get_user_model().objects.filter(is_active=True).order_by('nombre_interno')
