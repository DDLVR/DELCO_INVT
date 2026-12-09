import os

from django import forms
from django.core.files.uploadedfile import UploadedFile

from .models import ArticuloEpp, FichaPersonal, HistorialVehiculo, MovimientoEpp, Vehiculo
from .services import personal_activo


class _Bootstrap:
    def _aplicar_clases(self):
        for field in self.fields.values():
            widget = field.widget
            if isinstance(widget, (forms.Select, forms.SelectMultiple)):
                widget.attrs.setdefault('class', 'form-select')
            elif isinstance(widget, forms.CheckboxInput):
                widget.attrs.setdefault('class', 'form-check-input')
            else:
                widget.attrs.setdefault('class', 'form-control')


class _TrabajadorField(forms.ModelChoiceField):
    def label_from_instance(self, obj):
        return '%s (%s)' % (obj.nombre_interno or obj.nombre or obj.email, obj.get_rol_display())


_FECHA = forms.DateInput(attrs={'type': 'date'}, format='%Y-%m-%d')


FOTO_EXTENSIONES = ('.jpg', '.jpeg', '.png', '.webp')
FOTO_MAX_MB = 10


def validar_foto(archivo):
    if not isinstance(archivo, UploadedFile):
        return archivo
    if os.path.splitext(archivo.name or '')[1].lower() not in FOTO_EXTENSIONES:
        raise forms.ValidationError('La foto debe ser JPG, PNG o WEBP.')
    if archivo.size > FOTO_MAX_MB * 1024 * 1024:
        raise forms.ValidationError('La foto supera el máximo de %s MB.' % FOTO_MAX_MB)
    try:
        from PIL import Image
    except ImportError:
        return archivo
    try:
        Image.open(archivo).verify()
    except Exception:
        raise forms.ValidationError('El archivo no es una imagen válida.')
    finally:
        archivo.seek(0)
    return archivo


class VehiculoForm(_Bootstrap, forms.ModelForm):
    conductor = _TrabajadorField(queryset=None, required=False, label='Conductor asignado',
                                 empty_label='Sin conductor asignado')

    class Meta:
        model = Vehiculo
        fields = [
            'patente', 'tipo', 'marca', 'modelo', 'anio', 'color', 'kilometraje', 'estado', 'conductor',
            'homologado', 'homologacion_vence', 'revision_tecnica_vence', 'gases_vence',
            'permiso_circulacion_vence', 'soap_vence', 'seguro_vence',
            'foto_frente', 'foto_lateral_izquierdo', 'foto_lateral_derecho', 'foto_trasera',
            'observaciones',
        ]
        widgets = {
            'homologacion_vence': _FECHA,
            'revision_tecnica_vence': _FECHA,
            'gases_vence': _FECHA,
            'permiso_circulacion_vence': _FECHA,
            'soap_vence': _FECHA,
            'seguro_vence': _FECHA,
            'observaciones': forms.Textarea(attrs={'rows': 3}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['conductor'].queryset = personal_activo()
        self.fields['patente'].widget.attrs['placeholder'] = 'ABCD12'
        self.fields['gases_vence'].label = 'Emisión de gases vence'
        self.fields['gases_vence'].help_text = 'Certificado de emisión de gases.'
        self.fotos_guardadas = {campo: getattr(self.instance, campo).name for campo, _ in Vehiculo.FOTOS}
        for campo, _ in Vehiculo.FOTOS:
            self.fields[campo].widget.attrs['accept'] = 'image/jpeg,image/png,image/webp'
        self._aplicar_clases()

    def clean(self):
        datos = super().clean()
        for campo, _ in Vehiculo.FOTOS:
            if campo in datos:
                try:
                    validar_foto(datos[campo])
                except forms.ValidationError as error:
                    self.add_error(campo, error)
        if datos.get('homologado'):
            if not datos.get('homologacion_vence'):
                self.add_error('homologacion_vence', 'Indica cuándo vence la homologación.')
        elif not datos.get('revision_tecnica_vence'):
            self.add_error('revision_tecnica_vence', 'Indica cuándo vence la revisión técnica.')
        return datos

    def save(self, commit=True):
        vehiculo = super().save(commit=commit)
        if commit:
            for campo, anterior in self.fotos_guardadas.items():
                if anterior and getattr(vehiculo, campo).name != anterior:
                    getattr(vehiculo, campo).storage.delete(anterior)
        return vehiculo

    def clean_patente(self):
        patente = Vehiculo.normalizar_patente(self.cleaned_data.get('patente'))
        if len(patente) < 5:
            raise forms.ValidationError('Escribe la patente completa, por ejemplo ABCD12.')
        repetida = Vehiculo.objects.filter(patente=patente).exclude(pk=self.instance.pk)
        if repetida.exists():
            raise forms.ValidationError('Ya existe un vehículo con la patente %s.' % patente)
        return patente


class ImplementosVehiculoForm(forms.Form):
    """Implementos de seguridad de un vehículo ya creado; se guardan en `Vehiculo.implementos`."""

    def __init__(self, *args, vehiculo, **kwargs):
        super().__init__(*args, **kwargs)
        self.vehiculo = vehiculo
        for clave, nombre in Vehiculo.IMPLEMENTOS:
            self.fields[clave] = forms.IntegerField(
                label=nombre, min_value=0, max_value=99, required=False,
                initial=vehiculo.cantidad_implemento(clave),
                widget=forms.NumberInput(attrs={'class': 'form-control'}),
            )
        self.fields['extintor_vence'] = forms.DateField(
            label='Extintor vence', required=False, initial=vehiculo.extintor_vence(),
            widget=forms.DateInput(attrs={'type': 'date', 'class': 'form-control'}, format='%Y-%m-%d'),
        )

    def clean(self):
        datos = super().clean()
        if datos.get('extintor') and not datos.get('extintor_vence'):
            self.add_error('extintor_vence', 'Indica cuándo vence la carga del extintor.')
        return datos

    def save(self):
        implementos = {clave: self.cleaned_data.get(clave) or 0 for clave, _ in Vehiculo.IMPLEMENTOS}
        if implementos['extintor'] and self.cleaned_data.get('extintor_vence'):
            implementos['extintor_vence'] = self.cleaned_data['extintor_vence'].isoformat()
        self.vehiculo.implementos = implementos
        self.vehiculo.save(update_fields=['implementos', 'fecha_actualizacion'])
        return self.vehiculo


class HistorialVehiculoForm(_Bootstrap, forms.Form):
    tipo = forms.ChoiceField(choices=HistorialVehiculo.TIPO_CHOICES, label='Tipo de registro')
    fecha = forms.DateField(widget=_FECHA, label='Fecha')
    conductor = _TrabajadorField(queryset=None, required=False, label='Responsable',
                                 empty_label='Elige al responsable')
    resultado = forms.ChoiceField(choices=[('', 'Elige el resultado')] + HistorialVehiculo.RESULTADO_CHOICES,
                                  required=False, label='Resultado')
    revision_vence = forms.DateField(widget=_FECHA, required=False, label='Próxima revisión vence',
                                     help_text='Si salió aprobada, actualiza el vencimiento de la revisión técnica.')
    kilometraje = forms.IntegerField(min_value=0, required=False, label='Kilometraje')
    detalle = forms.CharField(widget=forms.Textarea(attrs={'rows': 3}), required=False, label='Detalle / motivo')
    foto_1 = forms.FileField(required=False, label='Foto 1')
    foto_2 = forms.FileField(required=False, label='Foto 2')
    foto_3 = forms.FileField(required=False, label='Foto 3')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['conductor'].queryset = personal_activo()
        for campo, _ in HistorialVehiculo.FOTOS:
            self.fields[campo].widget.attrs['accept'] = 'image/jpeg,image/png,image/webp'
            self.fields[campo].widget.attrs['class'] = 'form-control'
        self._aplicar_clases()

    def clean(self):
        datos = super().clean()
        tipo = datos.get('tipo')
        if tipo == HistorialVehiculo.INCIDENCIA and not datos.get('conductor'):
            self.add_error('conductor', 'Indica el responsable de la incidencia.')
        if tipo == HistorialVehiculo.INCIDENCIA:
            for campo, _ in HistorialVehiculo.FOTOS:
                if campo in datos and datos[campo]:
                    try:
                        validar_foto(datos[campo])
                    except forms.ValidationError as error:
                        self.add_error(campo, error)
        return datos


class DevolucionMantencionForm(_Bootstrap, forms.Form):
    fecha = forms.DateField(widget=_FECHA, label='Fecha de devolución')
    kilometraje = forms.IntegerField(min_value=0, required=False, label='Kilometraje')
    nota = forms.CharField(widget=forms.Textarea(attrs={'rows': 3}), required=False, label='Qué se hizo',
                           help_text='Trabajos realizados, taller, observaciones.')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._aplicar_clases()


class FichaPersonalForm(_Bootstrap, forms.ModelForm):
    class Meta:
        model = FichaPersonal
        fields = [
            'cargo', 'area', 'fecha_ingreso', 'telefono', 'contacto_emergencia', 'telefono_emergencia',
            'licencia_clase', 'licencia_vence', 'examen_ocupacional_vence',
            'talla_ropa', 'talla_pantalon', 'talla_calzado', 'observaciones',
        ]
        widgets = {
            'fecha_ingreso': _FECHA,
            'licencia_vence': _FECHA,
            'examen_ocupacional_vence': _FECHA,
            'observaciones': forms.Textarea(attrs={'rows': 3}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['licencia_clase'].widget.attrs['placeholder'] = 'B, A2, A4…'
        self._aplicar_clases()


class ArticuloEppForm(_Bootstrap, forms.ModelForm):
    class Meta:
        model = ArticuloEpp
        fields = [
            'nombre', 'categoria', 'unidad', 'marca_modelo', 'tallas',
            'lote_codigo', 'fecha_compra', 'cantidad_comprada', 'proveedor',
            'certificacion', 'fecha_certificacion', 'fecha_vencimiento',
            'observaciones', 'fuente_listado',
            'vida_util_meses', 'stock_minimo', 'activo',
        ]
        labels = {
            'nombre': 'EPP / accesorio de protección',
        }
        widgets = {
            'fecha_compra': _FECHA,
            'fecha_certificacion': _FECHA,
            'fecha_vencimiento': _FECHA,
            'observaciones': forms.Textarea(attrs={'rows': 3}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['nombre'].widget.attrs['placeholder'] = 'Ej.: Casco dieléctrico, guantes nitrilo…'
        self.fields['unidad'].widget.attrs['placeholder'] = 'unidad, par, juego…'
        self.fields['marca_modelo'].widget.attrs['placeholder'] = 'Marca, modelo y/o talla de referencia'
        self.fields['tallas'].widget.attrs['placeholder'] = 'S, M, L, XL  ·  o  38, 39, 40, 41'
        self.fields['lote_codigo'].widget.attrs['placeholder'] = 'Lote, serie o código interno'
        self.fields['proveedor'].widget.attrs['placeholder'] = 'Nombre del proveedor'
        self.fields['certificacion'].widget.attrs['placeholder'] = 'Nº de certificado o norma'
        self.fields['fuente_listado'].widget.attrs['placeholder'] = 'Planilla, factura, auditoría…'
        self._aplicar_clases()

    def clean_tallas(self):
        tallas = []
        for talla in (self.cleaned_data.get('tallas') or '').split(','):
            talla = talla.strip().upper()
            if talla and talla not in tallas:
                tallas.append(talla)
        if self.instance.pk:
            con_stock = set(
                self.instance.stocks.filter(cantidad__gt=0).values_list('talla', flat=True)
            )
            quitadas = sorted(con_stock - set(tallas or ['']))
            if quitadas:
                raise forms.ValidationError(
                    'No puedes quitar tallas que todavía tienen stock: %s.'
                    % ', '.join(t or 'talla única' for t in quitadas)
                )
        return ', '.join(tallas)


class ImportarEppForm(_Bootstrap, forms.Form):
    archivo = forms.FileField(
        label='Planilla',
        help_text='Archivo .xlsx o .csv con las columnas del listado de EPP.',
    )
    fuente_listado = forms.CharField(
        required=False,
        max_length=120,
        label='Fuente del listado (si la fila no la trae)',
        widget=forms.TextInput(attrs={'placeholder': 'Planilla EPP 2026'}),
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['archivo'].widget.attrs.update({
            'class': 'form-control',
            'accept': '.xlsx,.xlsm,.csv,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet,text/csv',
        })
        self._aplicar_clases()

    def clean_archivo(self):
        archivo = self.cleaned_data['archivo']
        nombre = (archivo.name or '').lower()
        if not nombre.endswith(('.xlsx', '.xlsm', '.csv')):
            raise forms.ValidationError('Solo se aceptan archivos .xlsx o .csv.')
        if archivo.size and archivo.size > 8 * 1024 * 1024:
            raise forms.ValidationError('El archivo supera 8 MB.')
        return archivo

    def clean_tallas(self):
        tallas = []
        for talla in (self.cleaned_data.get('tallas') or '').split(','):
            talla = talla.strip().upper()
            if talla and talla not in tallas:
                tallas.append(talla)
        if self.instance.pk:
            con_stock = set(
                self.instance.stocks.filter(cantidad__gt=0).values_list('talla', flat=True)
            )
            quitadas = sorted(con_stock - set(tallas or ['']))
            if quitadas:
                raise forms.ValidationError(
                    'No puedes quitar tallas que todavía tienen stock: %s.'
                    % ', '.join(t or 'talla única' for t in quitadas)
                )
        return ', '.join(tallas)


class MovimientoEppForm(_Bootstrap, forms.Form):
    tipo = forms.ChoiceField(choices=MovimientoEpp.TIPO_CHOICES, label='Movimiento')
    articulo = forms.ModelChoiceField(queryset=ArticuloEpp.objects.none(), label='Artículo EPP')
    talla = forms.CharField(required=False, label='Talla', widget=forms.Select())
    cantidad = forms.IntegerField(min_value=1, initial=1)
    trabajador = _TrabajadorField(queryset=None, required=False, label='Trabajador',
                                  empty_label='Elige el trabajador')
    fecha = forms.DateField(widget=_FECHA)
    motivo = forms.CharField(required=False, max_length=255, label='Motivo / detalle')

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['articulo'].queryset = ArticuloEpp.objects.filter(activo=True)
        self.fields['trabajador'].queryset = personal_activo()
        self.fields['motivo'].widget.attrs['placeholder'] = 'Factura o proveedor, desgaste, pérdida…'
        self._aplicar_clases()

    def clean(self):
        datos = super().clean()
        if datos.get('tipo') in MovimientoEpp.CON_TRABAJADOR and not datos.get('trabajador'):
            self.add_error('trabajador', 'Indica quién recibe o devuelve el EPP.')
        return datos
