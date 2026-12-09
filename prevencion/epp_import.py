"""Plantilla e importación de artículos EPP desde planilla (Excel/CSV)."""

import csv
import io
import re
import unicodedata
from datetime import date, datetime
from typing import Any, Dict, List, Optional, Tuple

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone

from .models import ArticuloEpp
from .services import invalidar_contador, registrar_movimiento_epp

# Encabezados exactos del listado de prevención (orden de la planilla).
COLUMNAS_PLANILLA = [
    ('categoria', 'Categoría'),
    ('nombre', 'EPP / accesorio de protección'),
    ('unidad', 'Unidad'),
    ('marca_modelo', 'Marca / modelo / talla'),
    ('lote_codigo', 'Lote / serie / código del producto'),
    ('fecha_compra', 'Fecha de compra'),
    ('cantidad_comprada', 'Cantidad compra'),
    ('proveedor', 'Proveedor'),
    ('certificacion', 'Certificación / N° de certificado'),
    ('fecha_certificacion', 'Fecha de certificación o ensayo'),
    ('fecha_vencimiento', 'Fecha de vencimiento'),
    ('estado_vencimiento', 'Estado del vencimiento'),  # solo lectura / se ignora al importar
    ('observaciones', 'Observaciones / respaldo'),
    ('fuente_listado', 'Fuente del listado'),
]

_ALIAS_ENCABEZADOS = {
    'epp accesorio de proteccion': 'nombre',
    'epp': 'nombre',
    'accesorio de proteccion': 'nombre',
    'nombre': 'nombre',
    'cantidad comprada': 'cantidad_comprada',
    'cantidad compra': 'cantidad_comprada',
    'certificacion n de certificado': 'certificacion',
    'certificacion / n de certificado': 'certificacion',
    'certificacion no de certificado': 'certificacion',
    'lote serie codigo del producto': 'lote_codigo',
    'marca modelo talla': 'marca_modelo',
    'fecha de certificacion o ensayo': 'fecha_certificacion',
    'observaciones respaldo': 'observaciones',
    'fuente del listado': 'fuente_listado',
    'estado del vencimiento': 'estado_vencimiento',
}


def _normalizar(texto: str) -> str:
    texto = unicodedata.normalize('NFKD', (texto or '').strip().lower())
    texto = ''.join(c for c in texto if not unicodedata.combining(c))
    texto = re.sub(r'[^a-z0-9]+', ' ', texto)
    return re.sub(r'\s+', ' ', texto).strip()


def _mapa_categorias() -> Dict[str, str]:
    mapa = {}
    for codigo, etiqueta in ArticuloEpp.CATEGORIA_CHOICES:
        mapa[_normalizar(codigo)] = codigo
        mapa[_normalizar(etiqueta)] = codigo
    # Atajos frecuentes
    mapa.update({
        'proteccion caidas': 'CAIDAS',
        'caidas': 'CAIDAS',
        'contra caidas': 'CAIDAS',
        'proteccion solar': 'SOLAR',
        'proteccion visual': 'VISUAL',
        'vestuario': 'VESTUARIO',
        'vestuario de proteccion': 'VESTUARIO',
        'pies': 'CALZADO',
        'ojos': 'VISUAL',
        'ojos y cara': 'VISUAL',
    })
    return mapa


def _parse_fecha(valor) -> Optional[date]:
    if valor in (None, ''):
        return None
    if isinstance(valor, datetime):
        return valor.date()
    if isinstance(valor, date):
        return valor
    texto = str(valor).strip()
    if not texto:
        return None
    for fmt in ('%Y-%m-%d', '%d-%m-%Y', '%d/%m/%Y', '%d.%m.%Y', '%Y/%m/%d'):
        try:
            return datetime.strptime(texto[:10], fmt).date()
        except ValueError:
            continue
    raise ValidationError('Fecha no válida: %s' % texto)


def _parse_entero(valor) -> Optional[int]:
    if valor in (None, ''):
        return None
    if isinstance(valor, (int, float)):
        return int(valor)
    texto = str(valor).strip().replace(',', '.').split('.')[0]
    if not texto:
        return None
    try:
        return int(texto)
    except ValueError:
        raise ValidationError('Cantidad no válida: %s' % valor)


def _resolver_encabezados(headers: List[str]) -> Dict[str, int]:
    por_campo = {}
    for idx, header in enumerate(headers):
        clave = _normalizar(header)
        if not clave:
            continue
        campo = None
        for codigo, etiqueta in COLUMNAS_PLANILLA:
            if clave == _normalizar(etiqueta) or clave == _normalizar(codigo):
                campo = codigo
                break
        if campo is None:
            campo = _ALIAS_ENCABEZADOS.get(clave)
        if campo and campo not in por_campo:
            por_campo[campo] = idx
    if 'nombre' not in por_campo:
        raise ValidationError(
            'Falta la columna «EPP / accesorio de protección» (o Nombre) en la planilla.'
        )
    if 'categoria' not in por_campo:
        raise ValidationError('Falta la columna «Categoría» en la planilla.')
    return por_campo


def _leer_filas(archivo) -> Tuple[List[str], List[List[Any]]]:
    nombre = (getattr(archivo, 'name', '') or '').lower()
    contenido = archivo.read()
    if hasattr(archivo, 'seek'):
        archivo.seek(0)
    if nombre.endswith(('.xlsx', '.xlsm')):
        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(contenido), data_only=True, read_only=True)
        ws = wb.active
        filas = []
        for fila in ws.iter_rows(values_only=True):
            filas.append([('' if c is None else c) for c in fila])
        wb.close()
        if not filas:
            raise ValidationError('La planilla está vacía.')
        return [str(h) for h in filas[0]], filas[1:]
    if nombre.endswith('.csv'):
        for encoding in ('utf-8-sig', 'utf-8', 'cp1252', 'latin-1'):
            try:
                texto = contenido.decode(encoding)
                break
            except UnicodeDecodeError:
                texto = None
        if texto is None:
            raise ValidationError('No se pudo leer el CSV (codificación).')
        sample = texto[:2048]
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=';,;\t')
        except csv.Error:
            dialect = csv.excel
        reader = csv.reader(io.StringIO(texto), dialect)
        filas = list(reader)
        if not filas:
            raise ValidationError('La planilla está vacía.')
        return [str(h) for h in filas[0]], filas[1:]
    raise ValidationError('Usa un archivo .xlsx o .csv.')


def generar_plantilla_epp():
    """Workbook Excel vacío con las columnas del listado de EPP."""
    import openpyxl
    from openpyxl.comments import Comment
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.datavalidation import DataValidation

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = 'EPP'
    headers = [etiqueta for _, etiqueta in COLUMNAS_PLANILLA]
    ws.append(headers)

    header_fill = PatternFill(start_color='0D7377', end_color='0D7377', fill_type='solid')
    header_font = Font(bold=True, color='FFFFFF', size=11, name='Calibri')
    obligatorio_fill = PatternFill(start_color='C65911', end_color='C65911', fill_type='solid')
    for col, (_, etiqueta) in enumerate(COLUMNAS_PLANILLA, start=1):
        cell = ws.cell(row=1, column=col)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(wrap_text=True, vertical='center')
        if etiqueta in ('Categoría', 'EPP / accesorio de protección'):
            cell.fill = obligatorio_fill
            cell.comment = Comment('Columna obligatoria.', 'DELCO')
        ws.column_dimensions[get_column_letter(col)].width = min(max(len(etiqueta) + 4, 14), 36)
    ws.row_dimensions[1].height = 36
    ws.auto_filter.ref = 'A1:%s1' % get_column_letter(len(headers))
    ws.freeze_panes = 'A2'

    cats = '"%s"' % ','.join(etiqueta for _, etiqueta in ArticuloEpp.CATEGORIA_CHOICES)
    dv = DataValidation(type='list', formula1=cats, allow_blank=True)
    dv.error = 'Elige una categoría de la lista'
    dv.errorTitle = 'Categoría'
    ws.add_data_validation(dv)
    dv.add('A2:A500')

    # Fila de ejemplo
    ws.append([
        'Cabeza', 'Casco dieléctrico', 'unidad', '3M H-700', 'Lote-001',
        date(2026, 1, 15), 10, 'Seguridad Sur', 'NCh 461', date(2025, 12, 1),
        date(2028, 12, 1), '', 'Factura 123', 'Planilla EPP 2026',
    ])

    guia = wb.create_sheet('Cómo llenarla')
    guia['A1'] = 'Cómo llenar la planilla de EPP'
    guia['A1'].font = Font(bold=True, size=14)
    lineas = [
        '1. Completa una fila por artículo, desde la fila 2 (la fila 2 es un ejemplo: bórrala o reemplázala).',
        '2. Obligatorios: Categoría y EPP / accesorio de protección.',
        '3. Categoría: usa exactamente una de: %s.' % ', '.join(
            etiqueta for _, etiqueta in ArticuloEpp.CATEGORIA_CHOICES
        ),
        '4. Fechas: día-mes-año (ej. 15-01-2026) o el formato de fecha de Excel.',
        '5. «Estado del vencimiento» se calcula solo en el sistema; puedes dejarlo vacío.',
        '6. Si indicas «Cantidad compra», se ingresa ese stock a bodega al importar (talla única).',
        '7. Si el mismo nombre + marca/modelo ya existe, se actualiza ese artículo.',
        '8. Guarda como .xlsx (o exporta a .csv) y súbelo en Prevención → EPP → Subir planilla.',
    ]
    for idx, linea in enumerate(lineas, start=3):
        guia.cell(row=idx, column=1, value=linea)
    guia.column_dimensions['A'].width = 110
    return wb


def importar_epp_planilla(archivo, *, registrado_por=None, fuente_default: str = '') -> Dict[str, Any]:
    """
    Crea o actualiza artículos EPP desde la planilla.
    Retorna {creados, actualizados, omitidos, errores: [{fila, mensaje}], total}.
    """
    headers, filas = _leer_filas(archivo)
    columnas = _resolver_encabezados(headers)
    cats = _mapa_categorias()
    fuente_default = (fuente_default or '').strip()

    creados = actualizados = omitidos = 0
    errores: List[Dict[str, str]] = []

    def celda(fila, campo, default=''):
        idx = columnas.get(campo)
        if idx is None or idx >= len(fila):
            return default
        valor = fila[idx]
        return default if valor is None else valor

    with transaction.atomic():
        for num, fila in enumerate(filas, start=2):
            if not any(str(c).strip() for c in fila if c is not None):
                continue
            try:
                nombre = str(celda(fila, 'nombre') or '').strip()
                if not nombre:
                    raise ValidationError('Falta el nombre del EPP / accesorio.')
                cat_raw = str(celda(fila, 'categoria') or '').strip()
                categoria = cats.get(_normalizar(cat_raw))
                if not categoria:
                    raise ValidationError('Categoría no reconocida: %s' % (cat_raw or '(vacía)'))

                marca = str(celda(fila, 'marca_modelo') or '').strip()[:120]
                datos = {
                    'categoria': categoria,
                    'unidad': str(celda(fila, 'unidad') or '').strip()[:40],
                    'marca_modelo': marca,
                    'lote_codigo': str(celda(fila, 'lote_codigo') or '').strip()[:120],
                    'proveedor': str(celda(fila, 'proveedor') or '').strip()[:120],
                    'certificacion': str(celda(fila, 'certificacion') or '').strip()[:120],
                    'observaciones': str(celda(fila, 'observaciones') or '').strip(),
                    'fuente_listado': (
                        str(celda(fila, 'fuente_listado') or '').strip()[:120]
                        or fuente_default
                    )[:120],
                    'fecha_compra': _parse_fecha(celda(fila, 'fecha_compra')),
                    'fecha_certificacion': _parse_fecha(celda(fila, 'fecha_certificacion')),
                    'fecha_vencimiento': _parse_fecha(celda(fila, 'fecha_vencimiento')),
                    'cantidad_comprada': _parse_entero(celda(fila, 'cantidad_comprada')),
                    'activo': True,
                }

                articulo = ArticuloEpp.objects.filter(nombre=nombre, marca_modelo=marca).first()
                es_nuevo = articulo is None
                if es_nuevo:
                    articulo = ArticuloEpp(nombre=nombre)
                for campo, valor in datos.items():
                    setattr(articulo, campo, valor)
                articulo.save()

                cantidad = datos['cantidad_comprada'] or 0
                if cantidad > 0 and es_nuevo:
                    registrar_movimiento_epp(
                        articulo=articulo,
                        tipo='INGRESO',
                        cantidad=cantidad,
                        talla='',
                        fecha=datos['fecha_compra'] or timezone.localdate(),
                        motivo='Importación planilla%s' % (
                            (' · ' + datos['proveedor']) if datos['proveedor'] else ''
                        ),
                        registrado_por=registrado_por,
                    )

                if es_nuevo:
                    creados += 1
                else:
                    actualizados += 1
            except ValidationError as exc:
                omitidos += 1
                errores.append({'fila': str(num), 'mensaje': ' '.join(exc.messages)})
            except Exception as exc:  # noqa: BLE001 — reportar fila y seguir
                omitidos += 1
                errores.append({'fila': str(num), 'mensaje': str(exc)})

    invalidar_contador()
    return {
        'creados': creados,
        'actualizados': actualizados,
        'omitidos': omitidos,
        'errores': errores[:50],
        'total': creados + actualizados + omitidos,
    }
