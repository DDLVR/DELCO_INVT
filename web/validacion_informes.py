"""Cola de validación de informes MoreApp: antigüedad, llegada y filtros."""

from __future__ import annotations

from datetime import timedelta
from typing import List

from django.utils import timezone

# Un informe cuya fecha de envío es mucho anterior a su llegada se importó tarde
# (listado/exportación histórica). No entra a la cola operativa por defecto.
DIAS_ANTIGUO_AL_LLEGAR = 45


def fecha_envio_moreapp(registro):
    """Fecha de envío del informe en MoreApp, o None."""
    from integraciones.moreapp_fechas import parse_moreapp_when

    datos = registro.datos_recibidos if isinstance(getattr(registro, "datos_recibidos", None), dict) else {}
    info = datos.get("info") if isinstance(datos.get("info"), dict) else {}
    meta = datos.get("meta") if isinstance(datos.get("meta"), dict) else {}
    for valor in (info.get("date"), meta.get("registrationDate"), datos.get("date")):
        parsed = parse_moreapp_when(valor)
        if parsed is not None:
            return parsed
    return None


def es_historico_tardio(registro, dias: int = DIAS_ANTIGUO_AL_LLEGAR) -> bool:
    """True si el informe se envió mucho antes de entrar al sistema."""
    envio = fecha_envio_moreapp(registro)
    llegada = getattr(registro, "fecha_recepcion", None)
    if envio is None or llegada is None:
        return False
    try:
        delta = llegada - envio
    except TypeError:
        return False
    return delta.total_seconds() > max(1, int(dias)) * 86400


def ids_historicos_tardios(qs) -> List[int]:
    """IDs de informes abiertos que llegaron demasiado antiguos."""
    ids: List[int] = []
    for reg in qs.only("id", "fecha_recepcion", "datos_recibidos").iterator(chunk_size=300):
        if es_historico_tardio(reg):
            ids.append(reg.id)
    return ids


def excluir_historicos_tardios(qs):
    ids = ids_historicos_tardios(qs)
    if ids:
        return qs.exclude(pk__in=ids)
    return qs


def filtrar_solo_historicos_tardios(qs):
    ids = ids_historicos_tardios(qs)
    if not ids:
        return qs.none()
    return qs.filter(pk__in=ids)


def aplicar_filtros_llegada(qs, *, fecha_desde="", fecha_hasta="", periodo=""):
    from web.services.listado import parse_fecha_iso

    desde = parse_fecha_iso(fecha_desde) if fecha_desde else None
    hasta = parse_fecha_iso(fecha_hasta) if fecha_hasta else None
    if desde:
        qs = qs.filter(fecha_recepcion__date__gte=desde)
    if hasta:
        qs = qs.filter(fecha_recepcion__date__lte=hasta)
    periodo = (periodo or "").strip()
    if periodo == "1":
        qs = qs.filter(fecha_recepcion__date=timezone.localdate())
    elif periodo in ("7", "30"):
        qs = qs.filter(fecha_recepcion__gte=timezone.now() - timedelta(days=int(periodo)))
    return qs


def _epoch_ms_expr(expr, *, es_columna_fecha: bool = False):
    """Epoch en ms desde epoch numérico (API) o ISO ``YYYY-MM-DDTHH:MM:SS`` (webhook/FTPS).

    MySQL convierte ``'2026-12-21T15:00Z' + 0`` en 2026: sin esto, los informes con
    fecha ISO quedaban al fondo de la lista.
    """
    from django.db.models import FloatField, Func
    from django.db.models.functions import Cast

    class _EpochMs(Func):
        output_field = FloatField()

        def _con_plantilla(self, compiler, plantilla):
            sql, params = compiler.compile(self.source_expressions[0])
            veces = plantilla.count("{t}")
            return plantilla.replace("{t}", f"({sql})"), list(params) * veces

        def as_mysql(self, compiler, connection, **extra):
            if es_columna_fecha:
                return self._con_plantilla(
                    compiler, "(TIMESTAMPDIFF(SECOND, '1970-01-01 00:00:00', {t}) * 1000.0)"
                )
            return self._con_plantilla(
                compiler,
                "(CASE WHEN {t} REGEXP '^[0-9]+([.][0-9]+)?$' THEN ({t} + 0.0) "
                "WHEN SUBSTRING({t}, 11, 1) = 'T' THEN "
                "(TIMESTAMPDIFF(SECOND, '1970-01-01 00:00:00', REPLACE(LEFT({t}, 19), 'T', ' ')) * 1000.0) "
                "ELSE NULL END)",
            )

        def as_sqlite(self, compiler, connection, **extra):
            if es_columna_fecha:
                return self._con_plantilla(compiler, "((julianday({t}) - 2440587.5) * 86400000.0)")
            return self._con_plantilla(
                compiler,
                "(CASE WHEN {t} <> '' AND {t} NOT GLOB '*[^0-9.]*' THEN CAST({t} AS REAL) "
                "WHEN substr({t}, 11, 1) = 'T' THEN "
                "((julianday(substr({t}, 1, 19)) - 2440587.5) * 86400000.0) "
                "ELSE NULL END)",
            )

        def as_sql(self, compiler, connection, **extra):
            return compiler.compile(Cast(self.source_expressions[0], FloatField()))

    return _EpochMs(expr)


def ordenar_por_llegada(qs, orden: str = "recientes", *, validados: bool = False):
    """Orden de la cola de validación.

    Pendientes: por fecha y hora de envío en MoreApp (``info.date`` /
    ``meta.registrationDate``); sin fecha de envío, por ``fecha_recepcion``. Así la
    columna «Llegó a MoreApp» coincide con el orden aunque el sync traiga lotes atrasados.
    """
    from django.db.models import F
    from django.db.models.fields.json import KeyTextTransform, KeyTransform
    from django.db.models.functions import Coalesce

    orden = (orden or "recientes").strip().lower()
    if validados:
        if orden == "antiguos":
            return qs.order_by("fecha_revision", "id")
        return qs.order_by("-fecha_revision", "-id")

    info = KeyTransform("info", "datos_recibidos")
    meta = KeyTransform("meta", "datos_recibidos")
    envio_ms = _epoch_ms_expr(KeyTextTransform("date", info))
    reg_ms = _epoch_ms_expr(KeyTextTransform("registrationDate", meta))
    llegada_ms = _epoch_ms_expr(F("fecha_recepcion"), es_columna_fecha=True)
    qs = qs.annotate(_orden_envio_ms=Coalesce(envio_ms, reg_ms, llegada_ms))
    if orden == "antiguos":
        return qs.order_by(
            F("_orden_envio_ms").asc(nulls_last=True),
            "fecha_recepcion",
            "id",
        )
    return qs.order_by(
        F("_orden_envio_ms").desc(nulls_last=True),
        "-fecha_recepcion",
        "-id",
    )


def queryset_descarga_informes(estado="validados", fecha_desde="", fecha_hasta=""):
    """Informes para descargar, por validación y rango de fechas."""
    from django.db.models import Q
    from ordenes_trabajo.models import IntegracionMoreApp
    from web.services.listado import parse_fecha_iso

    estado = (estado or "validados").strip().lower()
    if estado not in ("validados", "pendientes", "todos"):
        estado = "validados"
    desde = parse_fecha_iso(fecha_desde) if fecha_desde else None
    hasta = parse_fecha_iso(fecha_hasta) if fecha_hasta else None
    if desde and hasta and desde > hasta:
        desde, hasta = hasta, desde

    base = IntegracionMoreApp.objects.filter(eliminado=False)
    pendientes = Q(estado_revision__in=("PENDIENTE", "CON_ADVERTENCIA"))
    validados = Q(estado_revision="REVISADO")

    def rango(campo, inicio, fin):
        consulta = Q()
        if inicio:
            consulta &= Q(**{campo + "__date__gte": inicio})
        if fin:
            consulta &= Q(**{campo + "__date__lte": fin})
        return consulta

    if estado == "validados":
        qs = base.filter(validados)
        if desde or hasta:
            con_fecha = rango("fecha_revision", desde, hasta)
            sin_fecha = Q(fecha_revision__isnull=True) & rango("fecha_recepcion", desde, hasta)
            qs = qs.filter(con_fecha | sin_fecha)
        return qs.order_by("-fecha_revision", "-id"), estado
    if estado == "pendientes":
        qs = base.filter(pendientes)
        if desde or hasta:
            qs = qs.filter(rango("fecha_recepcion", desde, hasta))
        return qs.order_by("-fecha_recepcion", "-id"), estado

    qs = base.filter(pendientes | validados)
    if desde or hasta:
        validados_en_rango = validados & (
            rango("fecha_revision", desde, hasta)
            | (Q(fecha_revision__isnull=True) & rango("fecha_recepcion", desde, hasta))
        )
        pendientes_en_rango = pendientes & rango("fecha_recepcion", desde, hasta)
        qs = qs.filter(validados_en_rango | pendientes_en_rango)
    return qs.order_by("-fecha_recepcion", "-id"), estado


def _celda_excel(valor):
    texto = "" if valor is None else str(valor).strip()
    if texto[:1] in ("=", "+", "-", "@"):
        return "'" + texto
    return texto


def _fecha_excel(valor):
    if not valor:
        return ""
    from django.utils import timezone

    if hasattr(valor, "hour"):
        if timezone.is_aware(valor):
            valor = timezone.localtime(valor)
        return valor.strftime("%d/%m/%Y")
    if hasattr(valor, "strftime"):
        return valor.strftime("%d/%m/%Y")
    texto = str(valor).strip()
    if len(texto) >= 10 and texto[4] == "-" and texto[7] == "-":
        return "%s/%s/%s" % (texto[8:10], texto[5:7], texto[0:4])
    return texto


def _estado_validacion_legible(registro):
    estado = getattr(registro, "estado_revision", "") or ""
    if estado == "REVISADO":
        return "Validado"
    if estado == "CON_ADVERTENCIA":
        return "Falta validar, con advertencia"
    if estado == "PENDIENTE":
        return "Falta validar"
    if estado == "DESCARTADO":
        return "Descartado"
    return estado


def excel_informes_validacion(registros):
    """Planilla con los datos que se revisan: trabajo, cliente, fechas y validación."""
    import openpyxl
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Informes"
    encabezados = [
        "Número",
        "Formulario",
        "Cliente",
        "N° cliente",
        "Dirección",
        "Comuna",
        "Técnico",
        "Qué se hizo",
        "Estado del trabajo",
        "Observación",
        "Validación",
        "Llegó a MoreApp",
        "Validó",
        "Fecha de validación",
    ]
    ws.append(encabezados)
    relleno = PatternFill("solid", fgColor="1A3A5C")
    for celda in ws[1]:
        celda.font = Font(bold=True, color="FFFFFF")
        celda.fill = relleno
        celda.alignment = Alignment(vertical="center", wrap_text=True)

    for reg in registros:
        datos = reg.datos_procesados if isinstance(reg.datos_procesados, dict) else {}
        trabajo = (
            datos.get("trabajo_principal")
            or datos.get("trabajo")
            or datos.get("actividad")
            or datos.get("diagnostico")
            or ""
        )
        from integraciones.reader import cliente_codigo_desde_informe, tecnico_responsable_visible

        tecnico = tecnico_responsable_visible(reg)
        ws.append(
            [
                _celda_excel(reg.numero_correlativo or reg.pk),
                _celda_excel(reg.nombre_formulario or "Informe"),
                _celda_excel(datos.get("cliente_nombre") or ""),
                _celda_excel(cliente_codigo_desde_informe(reg)),
                _celda_excel(datos.get("cliente_direccion") or ""),
                _celda_excel(datos.get("cliente_comuna") or ""),
                _celda_excel(tecnico),
                _celda_excel(trabajo),
                _celda_excel(datos.get("estado") or ""),
                _celda_excel(datos.get("observacion") or ""),
                _estado_validacion_legible(reg),
                _fecha_excel(fecha_envio_moreapp(reg)),
                _celda_excel(reg.revisado_nombre or ""),
                _fecha_excel(reg.fecha_revision),
            ]
        )

    anchos = [12, 28, 28, 14, 28, 18, 28, 24, 18, 42, 28, 16, 24, 18]
    for indice, ancho in enumerate(anchos, start=1):
        ws.column_dimensions[get_column_letter(indice)].width = ancho
    ws.auto_filter.ref = ws.dimensions
    ws.freeze_panes = "A2"
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToPage = True
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    return wb


def resumen_cola_operativa(abiertos) -> dict:
    """Conteos de la cola sin los informes históricos tardíos."""
    historicos_ids = set()
    umbral_7d = timezone.now() - timedelta(days=7)
    desde_24h = timezone.now() - timedelta(hours=24)
    pendientes = 0
    advertencias = 0
    envejecidos = 0
    llegaron_hoy = 0
    historicos = 0
    for reg in abiertos.only("id", "estado_revision", "fecha_recepcion", "datos_recibidos").iterator(chunk_size=300):
        if es_historico_tardio(reg):
            historicos += 1
            historicos_ids.add(reg.id)
            continue
        if reg.estado_revision == "PENDIENTE":
            pendientes += 1
        elif reg.estado_revision == "CON_ADVERTENCIA":
            advertencias += 1
        if reg.fecha_recepcion and reg.fecha_recepcion < umbral_7d:
            envejecidos += 1
        if reg.fecha_recepcion and reg.fecha_recepcion >= desde_24h:
            llegaron_hoy += 1
    return {
        "PENDIENTE": pendientes,
        "CON_ADVERTENCIA": advertencias,
        "por_validar": pendientes + advertencias,
        "envejecidos": envejecidos,
        "historicos": historicos,
        "llegaron_hoy": llegaron_hoy,
        "historicos_ids": list(historicos_ids),
    }
