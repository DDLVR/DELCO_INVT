import os
import re
import uuid
from datetime import date, timedelta

from django.conf import settings
from django.db import models
from django.utils import timezone


def ruta_foto_vehiculo(instance, filename):
    extension = os.path.splitext(filename or '')[1].lower() or '.jpg'
    return 'prevencion/vehiculos/%s/%s%s' % (instance.patente or 'sin-patente', uuid.uuid4().hex, extension)


def ruta_foto_historial(instance, filename):
    extension = os.path.splitext(filename or '')[1].lower() or '.jpg'
    patente = instance.vehiculo.patente if getattr(instance, 'vehiculo_id', None) else 'sin-patente'
    return 'prevencion/historial/%s/%s%s' % (patente, uuid.uuid4().hex, extension)


class Vehiculo(models.Model):
    TIPO_CHOICES = [
        ('CAMIONETA', 'Camioneta'),
        ('AUTOMOVIL', 'Automóvil'),
        ('FURGON', 'Furgón'),
        ('CAMION', 'Camión'),
        ('MOTO', 'Moto'),
        ('OTRO', 'Otro'),
    ]
    ESTADO_CHOICES = [
        ('OPERATIVO', 'Operativo'),
        ('EN_MANTENCION', 'En mantención'),
        ('FUERA_DE_SERVICIO', 'Fuera de servicio'),
        ('DADO_DE_BAJA', 'Dado de baja'),
    ]
    VENCIMIENTOS_FIJOS = (
        ('gases_vence', 'Emisión de gases'),
        ('permiso_circulacion_vence', 'Permiso de circulación'),
        ('soap_vence', 'SOAP'),
        ('seguro_vence', 'Seguro'),
    )
    IMPLEMENTOS = (
        ('conos', 'Conos'),
        ('conos_plegables', 'Conos plegables'),
        ('barras_perimetrales', 'Barras perimetrales'),
        ('extintor', 'Extintor'),
        ('cunas', 'Cuñas de estacionamiento'),
        ('botiquin', 'Botiquín'),
        ('chaleco', 'Chaleco reflectante'),
        ('triangulos', 'Triángulos'),
        ('gata', 'Gata y herramientas'),
        ('llave_ruedas', 'Llave para cambiar neumáticos'),
        ('neumatico_repuesto', 'Neumático de repuesto'),
    )
    FOTOS = (
        ('foto_frente', 'Frente'),
        ('foto_lateral_izquierdo', 'Costado izquierdo'),
        ('foto_lateral_derecho', 'Costado derecho'),
        ('foto_trasera', 'Parte trasera'),
    )

    patente = models.CharField(max_length=10, unique=True)
    marca = models.CharField(max_length=60, blank=True)
    modelo = models.CharField(max_length=60, blank=True)
    anio = models.PositiveSmallIntegerField('Año', null=True, blank=True)
    tipo = models.CharField(max_length=20, choices=TIPO_CHOICES, default='CAMIONETA')
    color = models.CharField(max_length=30, blank=True)
    kilometraje = models.PositiveIntegerField(null=True, blank=True)
    estado = models.CharField(max_length=20, choices=ESTADO_CHOICES, default='OPERATIVO')
    conductor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='vehiculos_asignados',
        verbose_name='Conductor asignado',
    )
    homologado = models.BooleanField(
        'Vehículo homologado',
        default=False,
        help_text='Vehículo nuevo con homologación vigente: se controla el vencimiento de la homologación '
                  'en lugar de la revisión técnica.',
    )
    homologacion_vence = models.DateField('Homologación vence', null=True, blank=True)
    revision_tecnica_vence = models.DateField('Revisión técnica vence', null=True, blank=True)
    gases_vence = models.DateField('Certificado de emisión de gases vence', null=True, blank=True)
    permiso_circulacion_vence = models.DateField('Permiso de circulación vence', null=True, blank=True)
    soap_vence = models.DateField('SOAP vence', null=True, blank=True)
    seguro_vence = models.DateField('Seguro vence', null=True, blank=True)
    foto_frente = models.FileField('Foto frente', upload_to=ruta_foto_vehiculo, blank=True)
    foto_lateral_izquierdo = models.FileField('Foto costado izquierdo', upload_to=ruta_foto_vehiculo, blank=True)
    foto_lateral_derecho = models.FileField('Foto costado derecho', upload_to=ruta_foto_vehiculo, blank=True)
    foto_trasera = models.FileField('Foto parte trasera', upload_to=ruta_foto_vehiculo, blank=True)
    implementos = models.JSONField(
        'Implementos de seguridad',
        default=dict,
        blank=True,
        help_text='{clave de IMPLEMENTOS: cantidad}; además "extintor_vence" en formato AAAA-MM-DD.',
    )
    observaciones = models.TextField(blank=True)
    fecha_creacion = models.DateTimeField(auto_now_add=True)
    fecha_actualizacion = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['patente']
        verbose_name = 'Vehículo'
        verbose_name_plural = 'Vehículos'

    def __str__(self):
        detalle = ' '.join(part for part in (self.marca, self.modelo) if part)
        return '%s · %s' % (self.patente, detalle) if detalle else self.patente

    @staticmethod
    def normalizar_patente(valor):
        return re.sub(r'[^A-Z0-9]', '', (valor or '').upper())

    def save(self, *args, **kwargs):
        self.patente = self.normalizar_patente(self.patente)
        super().save(*args, **kwargs)

    def vencimientos(self):
        """(campo, documento, fecha) que se controlan: homologación o revisión técnica según corresponda."""
        if self.homologado:
            principal = ('homologacion_vence', 'Homologación')
        else:
            principal = ('revision_tecnica_vence', 'Revisión técnica')
        return [(campo, nombre, getattr(self, campo)) for campo, nombre in (principal,) + self.VENCIMIENTOS_FIJOS]

    def fotos(self):
        return [(campo, nombre, getattr(self, campo)) for campo, nombre in self.FOTOS]

    def cantidad_implemento(self, clave):
        try:
            return max(int((self.implementos or {}).get(clave) or 0), 0)
        except (TypeError, ValueError):
            return 0

    def lista_implementos(self):
        return [
            {'clave': clave, 'nombre': nombre, 'cantidad': self.cantidad_implemento(clave)}
            for clave, nombre in self.IMPLEMENTOS
        ]

    def implementos_faltantes(self):
        return [item['nombre'] for item in self.lista_implementos() if not item['cantidad']]

    def extintor_vence(self):
        if not self.cantidad_implemento('extintor'):
            return None
        try:
            return date.fromisoformat((self.implementos or {}).get('extintor_vence') or '')
        except ValueError:
            return None


class HistorialVehiculo(models.Model):
    ASIGNACION = 'ASIGNACION'
    INCIDENCIA = 'INCIDENCIA'
    REVISION = 'REVISION'
    MANTENCION = 'MANTENCION'
    OTRO = 'OTRO'
    TIPO_CHOICES = [
        (ASIGNACION, 'Asignación de conductor'),
        (INCIDENCIA, 'Incidencia'),
        (REVISION, 'Revisión técnica'),
        (MANTENCION, 'Mantención'),
        (OTRO, 'Otro registro'),
    ]
    RESULTADO_CHOICES = [
        ('APROBADA', 'Aprobada'),
        ('RECHAZADA', 'Rechazada'),
    ]
    FOTOS = (
        ('foto_1', 'Foto 1'),
        ('foto_2', 'Foto 2'),
        ('foto_3', 'Foto 3'),
    )

    vehiculo = models.ForeignKey(Vehiculo, on_delete=models.CASCADE, related_name='historial')
    tipo = models.CharField(max_length=12, choices=TIPO_CHOICES)
    fecha = models.DateField(default=timezone.localdate)
    fecha_termino = models.DateField('Devuelto el', null=True, blank=True)
    resultado = models.CharField(max_length=10, choices=RESULTADO_CHOICES, blank=True)
    conductor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='historial_vehiculos',
        verbose_name='Responsable / conductor',
        help_text='En incidencias es el responsable; en asignaciones, el conductor.',
    )
    kilometraje = models.PositiveIntegerField(null=True, blank=True)
    detalle = models.TextField('Detalle / motivo', blank=True)
    nota_termino = models.TextField('Nota de devolución', blank=True)
    foto_1 = models.FileField('Foto 1', upload_to=ruta_foto_historial, blank=True)
    foto_2 = models.FileField('Foto 2', upload_to=ruta_foto_historial, blank=True)
    foto_3 = models.FileField('Foto 3', upload_to=ruta_foto_historial, blank=True)
    registrado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='historial_vehiculos_registrados',
    )
    fecha_registro = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-fecha', '-id']
        verbose_name = 'Registro de historial de vehículo'
        verbose_name_plural = 'Historial de vehículos'

    def __str__(self):
        return '%s %s %s' % (self.vehiculo.patente, self.get_tipo_display(), self.fecha)

    @property
    def mantencion_abierta(self):
        return self.tipo == self.MANTENCION and self.fecha_termino is None

    @property
    def dias_mantencion(self):
        if self.tipo != self.MANTENCION:
            return None
        return ((self.fecha_termino or timezone.localdate()) - self.fecha).days

    def fotos(self):
        return [(campo, nombre, getattr(self, campo)) for campo, nombre in self.FOTOS if getattr(self, campo)]


class FichaPersonal(models.Model):
    """Datos de prevención de un usuario de la plataforma."""

    VENCIMIENTOS = (
        ('licencia_vence', 'Licencia de conducir'),
        ('examen_ocupacional_vence', 'Examen ocupacional'),
    )

    usuario = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='ficha_prevencion',
    )
    cargo = models.CharField(max_length=100, blank=True)
    area = models.CharField('Área', max_length=100, blank=True)
    fecha_ingreso = models.DateField(null=True, blank=True)
    telefono = models.CharField('Teléfono', max_length=30, blank=True)
    contacto_emergencia = models.CharField('Contacto de emergencia', max_length=120, blank=True)
    telefono_emergencia = models.CharField('Teléfono de emergencia', max_length=30, blank=True)
    licencia_clase = models.CharField('Clase de licencia', max_length=20, blank=True)
    licencia_vence = models.DateField('Licencia vence', null=True, blank=True)
    examen_ocupacional_vence = models.DateField('Examen ocupacional vence', null=True, blank=True)
    talla_ropa = models.CharField('Talla de ropa', max_length=10, blank=True)
    talla_pantalon = models.CharField('Talla de pantalón', max_length=10, blank=True)
    talla_calzado = models.CharField('Talla de calzado', max_length=10, blank=True)
    observaciones = models.TextField(blank=True)
    fecha_actualizacion = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = 'Ficha de personal'
        verbose_name_plural = 'Fichas de personal'

    def __str__(self):
        return 'Ficha de %s' % self.usuario


class ArticuloEpp(models.Model):
    CATEGORIA_CHOICES = [
        ('CABEZA', 'Cabeza'),
        ('CALZADO', 'Calzado'),
        ('MANOS', 'Manos'),
        ('CAIDAS', 'Protección contra caídas'),
        ('SOLAR', 'Protección solar'),
        ('VISUAL', 'Protección visual'),
        ('VESTUARIO', 'Vestuario de protección'),
    ]

    nombre = models.CharField(max_length=120)
    categoria = models.CharField('Categoría', max_length=20, choices=CATEGORIA_CHOICES, default='CABEZA')
    unidad = models.CharField(
        'Unidad',
        max_length=40,
        blank=True,
        help_text='Ej.: unidad, par, juego, caja.',
    )
    marca_modelo = models.CharField('Marca / modelo / talla', max_length=120, blank=True)
    tallas = models.CharField(
        max_length=200,
        blank=True,
        help_text='Tallas para stock, separadas por coma (S, M, L o 38, 39, 40). Vacío = talla única.',
    )
    lote_codigo = models.CharField('Lote / serie / código del producto', max_length=120, blank=True)
    fecha_compra = models.DateField('Fecha de compra', null=True, blank=True)
    cantidad_comprada = models.PositiveIntegerField('Cantidad comprada', null=True, blank=True)
    proveedor = models.CharField('Proveedor', max_length=120, blank=True)
    certificacion = models.CharField('Certificación / Nº de certificado', max_length=120, blank=True)
    fecha_certificacion = models.DateField('Fecha de certificación o ensayo', null=True, blank=True)
    fecha_vencimiento = models.DateField('Fecha de vencimiento', null=True, blank=True)
    observaciones = models.TextField('Observaciones / respaldo', blank=True)
    fuente_listado = models.CharField('Fuente del listado', max_length=120, blank=True)
    vida_util_meses = models.PositiveSmallIntegerField(
        'Vida útil (meses)',
        null=True,
        blank=True,
        help_text='Con este dato se calcula cuándo reponer lo entregado.',
    )
    stock_minimo = models.PositiveIntegerField(
        'Stock mínimo por talla',
        default=0,
        help_text='Bajo esta cantidad se avisa en el panel. 0 = sin aviso.',
    )
    activo = models.BooleanField(default=True)
    fecha_creacion = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['categoria', 'nombre']
        verbose_name = 'Artículo EPP'
        verbose_name_plural = 'Artículos EPP'
        constraints = [
            models.UniqueConstraint(fields=['nombre', 'marca_modelo'], name='prevencion_epp_nombre_marca_unico'),
        ]

    def __str__(self):
        return '%s (%s)' % (self.nombre, self.marca_modelo) if self.marca_modelo else self.nombre

    def lista_tallas(self):
        tallas = []
        for talla in (self.tallas or '').split(','):
            talla = talla.strip().upper()
            if talla and talla not in tallas:
                tallas.append(talla)
        return tallas or ['']

    def estado_vencimiento(self, hoy=None, dias_aviso=30):
        """Estado calculado: no se guarda en la base."""
        if not self.fecha_vencimiento:
            return {'codigo': 'SIN_FECHA', 'etiqueta': 'Sin fecha', 'clase': 'secondary'}
        hoy = hoy or timezone.localdate()
        if self.fecha_vencimiento < hoy:
            return {'codigo': 'VENCIDO', 'etiqueta': 'Vencido', 'clase': 'danger'}
        if self.fecha_vencimiento <= hoy + timedelta(days=dias_aviso):
            return {'codigo': 'POR_VENCER', 'etiqueta': 'Por vencer', 'clase': 'warning'}
        return {'codigo': 'VIGENTE', 'etiqueta': 'Vigente', 'clase': 'success'}


class StockEpp(models.Model):
    articulo = models.ForeignKey(ArticuloEpp, on_delete=models.CASCADE, related_name='stocks')
    talla = models.CharField(max_length=20, blank=True)
    cantidad = models.IntegerField(default=0)

    class Meta:
        ordering = ['articulo', 'talla']
        constraints = [
            models.UniqueConstraint(fields=['articulo', 'talla'], name='prevencion_stock_articulo_talla_unico'),
            models.CheckConstraint(check=models.Q(cantidad__gte=0), name='prevencion_stock_no_negativo'),
        ]

    def __str__(self):
        return '%s %s: %s' % (self.articulo, self.talla or 'talla única', self.cantidad)


class MovimientoEpp(models.Model):
    INGRESO = 'INGRESO'
    ENTREGA = 'ENTREGA'
    DEVOLUCION = 'DEVOLUCION'
    BAJA = 'BAJA'
    TIPO_CHOICES = [
        (INGRESO, 'Ingreso a bodega'),
        (ENTREGA, 'Entrega a trabajador'),
        (DEVOLUCION, 'Devolución a bodega'),
        (BAJA, 'Baja (daño, pérdida o vencimiento)'),
    ]
    SUMAN = (INGRESO, DEVOLUCION)
    CON_TRABAJADOR = (ENTREGA, DEVOLUCION)

    articulo = models.ForeignKey(ArticuloEpp, on_delete=models.PROTECT, related_name='movimientos')
    talla = models.CharField(max_length=20, blank=True)
    tipo = models.CharField(max_length=12, choices=TIPO_CHOICES)
    cantidad = models.PositiveIntegerField()
    trabajador = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='epp_recibidos',
    )
    fecha = models.DateField(default=timezone.localdate)
    fecha_reposicion = models.DateField('Reponer el', null=True, blank=True)
    motivo = models.CharField('Motivo / detalle', max_length=255, blank=True)
    stock_resultante = models.IntegerField(default=0)
    registrado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='epp_movimientos_registrados',
    )
    fecha_registro = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-fecha', '-id']
        verbose_name = 'Movimiento EPP'
        verbose_name_plural = 'Movimientos EPP'

    def __str__(self):
        return '%s %s x%s' % (self.get_tipo_display(), self.articulo, self.cantidad)

    @property
    def signo(self):
        return 1 if self.tipo in self.SUMAN else -1
