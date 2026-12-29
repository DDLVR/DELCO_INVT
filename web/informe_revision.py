# coding: utf-8
"""Qué revisar en un informe MoreApp: problemas en lenguaje claro, correcciones y datos ordenados.

Las correcciones viven en ``datos_procesados['correcciones']``; el JSON original
(``datos_recibidos``) no se modifica y el inventario solo se mueve al validar.
"""

from __future__ import annotations

import re
from datetime import timedelta
from typing import Any, Dict, List, Optional

from django.urls import reverse
from django.utils import timezone

ESTADOS_ABIERTOS = ('PENDIENTE', 'CON_ADVERTENCIA')
MANTENIMIENTO = 'MANTENIMIENTO_TELEMETRIA_V3'
REGISTRO = 'REGISTRO_MEDIDORES_TELEMETRIA_V3'
LARGO_MAXIMO = 120

ETIQUETAS = {
    'cliente_codigo': 'N° de cliente',
    'tecnico_responsable': 'Técnico responsable',
    'estado': 'Estado del trabajo',
    'serial_number': 'Medidor',
    'medidor_encontrado_numero': 'Medidor encontrado',
    'cambio_medidor': '¿Se cambió el medidor?',
    'medidor_dejado_numero': 'Medidor dejado',
    'medidor_activo_numero': 'Medidor retirado',
    'modem_encontrado': 'Módem encontrado',
    'modem_dejado': 'Módem dejado',
    'modem_numero': 'Módem dejado',
    'sim_accion': 'Qué se hizo con la SIM',
    'sim_retirada': 'SIM retirada',
    'ip_dejada': 'IP dejada',
    'puerto_dejado': 'Puerto dejado',
}

OPCIONES = {
    'estado': ('EJECUTADO', 'INCIDENCIA'),
    'cambio_medidor': ('Si', 'No'),
    'sim_accion': ('Instalación de nueva SIM', 'Cambio de SIM', 'Se mantiene la misma SIM', 'No aplica'),
}

CAMPOS_POR_FORMULARIO = {
    MANTENIMIENTO: (
        'cliente_codigo', 'tecnico_responsable', 'estado',
        'cambio_medidor', 'medidor_encontrado_numero', 'medidor_dejado_numero',
        'modem_encontrado', 'modem_dejado',
        'sim_accion', 'sim_retirada', 'ip_dejada', 'puerto_dejado',
    ),
    REGISTRO: (
        'cliente_codigo', 'tecnico_responsable',
        'medidor_activo_numero', 'medidor_dejado_numero',
        'modem_numero', 'ip_dejada', 'puerto_dejado',
    ),
}
CAMPOS_BASE = ('cliente_codigo', 'tecnico_responsable', 'serial_number')

CAMPOS_POR_EQUIPO = {
    'MEDIDOR': ('medidor_dejado_numero', 'medidor_encontrado_numero', 'medidor_activo_numero', 'serial_number'),
    'MODEM': ('modem_dejado', 'modem_numero', 'modem_encontrado'),
    'SIM': ('ip_dejada', 'sim_retirada'),
}

NOMBRE_EQUIPO = {'MEDIDOR': 'medidor', 'MODEM': 'módem', 'SIM': 'SIM'}


def _texto(valor: Any) -> str:
    from integraciones.reader import _as_text

    return re.sub(r'\s+', ' ', _as_text(valor)).strip()


def _normal(valor: Any) -> str:
    from integraciones.reader import _normalizar_texto

    return _normalizar_texto(valor)


def _compacto(valor: Any) -> str:
    return re.sub(r'\s+', '', str(valor or '')).upper()


def _datos(registro) -> Dict[str, Any]:
    datos = getattr(registro, 'datos_procesados', None)
    return datos if isinstance(datos, dict) else {}


# ---------- Explicación de cada problema ----------

def _equipo(tipo: str, identificador: str) -> str:
    nombre = NOMBRE_EQUIPO.get(tipo)
    if not nombre:
        return 'El equipo'
    articulo = 'La' if tipo == 'SIM' else 'El'
    return ('%s %s %s' % (articulo, nombre, identificador)).strip()


def _explicar(bloqueo: Dict[str, Any]) -> Dict[str, Any]:
    """Un bloqueo técnico → clave (para no repetir), título, explicación, qué hacer y campos."""
    motivo = re.split(r'\s*\(contexto:', str(bloqueo.get('motivo') or ''), maxsplit=1)[0].strip()
    texto = _normal(motivo)
    tipo = str(bloqueo.get('tipo_equipo') or '').upper()
    ident = str(bloqueo.get('identificador') or '').strip()
    equipo = _equipo(tipo, ident)
    campos = CAMPOS_POR_EQUIPO.get(tipo, ())

    def salida(clave, titulo, explicacion, hacer, campos=campos, critica=False):
        return {
            'clave': clave, 'titulo': titulo, 'explicacion': explicacion, 'hacer': hacer,
            'campos': tuple(campos), 'critica': critica, 'tipo_equipo': tipo, 'identificador': ident,
            'inventario_url': bloqueo.get('inventario_url') or '', 'enlace_url': '', 'enlace_texto': '',
        }

    if 'doble trabajo' in texto or 'trabajo duplicado' in texto:
        cliente = re.search(r'Cliente:\s*([^|]+)', motivo)
        actividad = re.search(r'Actividad:\s*([^|]+)', motivo)
        fecha = re.search(r'\((\d{2}/\d{2}/\d{4} \d{2}:\d{2})\)', motivo)
        orden = re.search(r'Orden anterior:\s*#(\d+)', motivo)
        detalle = salida(
            'doble',
            'Puede ser un trabajo repetido',
            'Hay otro trabajo reciente del cliente %s%s.' % (
                cliente.group(1).strip() if cliente else 'de este informe',
                ' con la misma actividad (%s)' % actividad.group(1).strip() if actividad else '',
            ),
            'Compáralos. Si es el mismo trabajo enviado dos veces, descarta uno. '
            'Si fueron dos visitas distintas, valida normalmente.',
            campos=(),
        )
        detalle['doble_fecha'] = fecha.group(1) if fecha else ''
        detalle['orden_id'] = int(orden.group(1)) if orden else None
        return detalle
    if 'distinto al registrado en sistema' in texto:
        series = re.findall(r'\(([^)]*)\)', motivo)
        ficha = series[1] if len(series) > 1 else ''
        return salida(
            'medidor_distinto',
            'El medidor no es el de la ficha del cliente',
            'El informe dice %s y la ficha del cliente dice %s.' % (
                series[0] if series else ident or 'otro medidor', ficha or 'otro'),
            'Confirma con la foto cuál es el correcto. Si el informe está mal, corrige el número o el cliente.',
            campos=('serial_number', 'medidor_dejado_numero', 'cliente_codigo'),
        )
    if 'es mas reciente y ya actualizo' in texto:
        return salida(
            'visita_posterior', 'Hay una visita más nueva de este cliente',
            'La visita más nueva ya actualizó los equipos, así que este informe no los moverá.',
            'No necesitas corregir nada: revísalo y valídalo.', campos=(),
        )
    if 'sin trazabilidad' in texto or 'otro cliente' in texto or 'asignado en cliente' in texto \
            or 'ya instalado' in texto or 'sin reasignacion automatica' in texto:
        otro = re.search(r'en cliente ([^.]+)\.', motivo)
        return salida(
            'otro_cliente',
            '%s figura en otro cliente' % equipo,
            'En inventario aparece instalado %s. Por seguridad no se cambia solo.' % (
                'en el cliente %s' % otro.group(1).strip() if otro else 'en otro cliente'),
            'Si el informe tiene mal el número o el cliente, corrígelo aquí. '
            'Si el equipo de verdad se trasladó, arréglalo primero en inventario.',
            campos=campos + ('cliente_codigo',), critica=True,
        )
    if 'sin medidor asociado' in texto or 'medidor no instalado' in texto:
        return salida(
            'modem_sin_medidor',
            '%s no se puede instalar sin su medidor' % equipo,
            'El medidor de este trabajo no está instalado en el sistema.',
            'Revisa el número del medidor. Cuando el medidor quede instalado, el módem también podrá quedarlo.',
            campos=('medidor_dejado_numero', 'serial_number') + campos,
        )
    if 'cambio fisico de medidor dice no' in texto:
        return salida(
            'cambio_no',
            'El informe se contradice sobre el cambio de medidor',
            'Trae un medidor dejado (%s), pero dice que no hubo cambio de medidor.' % ident,
            'Mira las fotos. Si hubo cambio, marca «Si»; si no, borra el medidor dejado escribiendo «sin medidor».',
            campos=('cambio_medidor', 'medidor_dejado_numero'),
        )
    if 'sin numero de medidor dejado' in texto:
        return salida(
            'falta_dejado', 'Falta el número del medidor nuevo',
            'El informe dice que se cambió el medidor, pero no trae el número del que quedó instalado.',
            'Búscalo en las fotos y escríbelo en «Medidor dejado».', campos=('medidor_dejado_numero', 'cambio_medidor'),
        )
    if 'a cargo de otro tecnico' in texto:
        return salida(
            'otro_tecnico', '%s está a cargo de otro técnico' % equipo,
            'En inventario fue entregado a una persona distinta de la que hizo la visita, por eso no se instala solo.',
            'Corrige el técnico o el número si están mal. Si se lo traspasaron, cambia el responsable en inventario.',
            campos=campos + ('tecnico_responsable',),
        )
    if 'no se retiro' in texto:
        estado = re.search(r'figura "([^"]+)"', motivo)
        return salida(
            'no_retirado', '%s no figura instalado' % equipo,
            'El técnico lo encontró donde el cliente, pero en inventario está «%s».' % (
                estado.group(1) if estado else 'en otro estado'),
            'Revisa si el número está bien escrito o actualiza el equipo en inventario.',
        )
    if 'no esta registrado como usuario' in texto:
        return salida(
            'tecnico_sin_usuario', 'El técnico no tiene usuario en el sistema',
            '%s. ' % motivo.split(':')[0].strip().rstrip('.') + 'El equipo retirado quedará solo a su nombre.',
            'Elige el técnico correcto de la lista, o crea su usuario.', campos=('tecnico_responsable',),
        )
    if 'no existe en inventario' in texto or 'no encontrad' in texto:
        if tipo == 'SIM' and 'ip' in texto.split():
            equipo = 'La SIM con IP %s' % ident
        return salida(
            'no_existe', '%s no existe en inventario' % equipo,
            'Puede estar mal escrito en el informe o no haberse ingresado todavía.',
            'Compara el número con la foto y corrígelo. Si está bien, agrega el equipo en inventario.',
        )
    if texto.startswith('error'):
        return salida(
            'error', 'Hubo un error al procesar el informe', motivo[:200],
            'Pulsa «Reprocesar». Si se repite, avisa a soporte.', campos=(),
        )
    return salida(
        'otro:' + texto[:80], '%s necesita revisión' % equipo if tipo else 'El informe necesita revisión',
        motivo[:240], 'Revisa el dato antes de validar.',
    )


# descripcion_alerta junta mensajes con « | »: estos empiezan un problema nuevo.
_CORTE = re.compile(r'\s*\|\s*(?=Medidor en terreno|Sin movimientos de inventario|Posible (?:doble|trabajo))', re.I)


def _explicar_todos(bloqueos: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    vistos = set()
    resultado = []
    for bloqueo in bloqueos:
        partes = [bloqueo.get('motivo')]
        if not bloqueo.get('tipo_equipo'):
            partes = _CORTE.split(str(bloqueo.get('motivo') or ''))
        for parte in partes:
            problema = _explicar({**bloqueo, 'motivo': parte})
            clave = problema['clave']
            if clave not in ('doble', 'medidor_distinto', 'visita_posterior', 'tecnico_sin_usuario'):
                clave = (clave, problema['tipo_equipo'], _compacto(problema['identificador']))
            if clave in vistos:
                continue
            vistos.add(clave)
            resultado.append(problema)
    resultado.sort(key=lambda p: not p['critica'])
    return resultado


def _falta_cliente(registro) -> Optional[Dict[str, Any]]:
    """Solo en formularios que se hacen a un cliente; una charla diaria no lo lleva."""
    if _datos(registro).get('formulario_canonico') not in (MANTENIMIENTO, REGISTRO, 'LECTURA'):
        return None
    from integraciones.reader import cliente_visible_desde_informe

    codigo, _nombre = cliente_visible_desde_informe(registro)
    if codigo:
        return None
    return {
        'clave': 'sin_cliente', 'titulo': 'Falta el N° de cliente',
        'explicacion': 'El informe llegó sin número de cliente, así que no se puede vincular a su ficha.',
        'hacer': 'Escríbelo si lo conoces; la dirección y las fotos ayudan a identificarlo.',
        'campos': ('cliente_codigo',), 'critica': False, 'tipo_equipo': '', 'identificador': '',
        'inventario_url': '', 'enlace_url': '', 'enlace_texto': '',
    }


def problemas_guardados(registro) -> List[Dict[str, Any]]:
    """Problemas ya registrados en el informe. No consulta inventario: sirve para listas."""
    from web.views import _extraer_bloqueos_operativos_registro

    problemas = _explicar_todos(_extraer_bloqueos_operativos_registro(registro))
    falta = _falta_cliente(registro)
    return problemas + [falta] if falta else problemas


def texto_para_lista(registro) -> str:
    problemas = problemas_guardados(registro)
    if not problemas:
        return ''
    texto = problemas[0]['titulo']
    otros = len(problemas) - 1
    if otros:
        texto += ' (y %d problema%s más)' % (otros, '' if otros == 1 else 's')
    return texto


def _enlazar_doble(registro, problema: Dict[str, Any]) -> None:
    """Busca el otro trabajo: la alerta guardada no siempre dice cuál es."""
    if problema.get('orden_id'):
        problema['enlace_url'] = reverse('orden_detalle', args=[problema['orden_id']])
        problema['enlace_texto'] = 'Ver la orden #%s' % problema['orden_id']
        return
    from ordenes_trabajo.models import IntegracionMoreApp

    codigo = _texto(_datos(registro).get('cliente_codigo'))
    if not codigo or not registro.fecha_recepcion:
        return
    candidatos = list(
        IntegracionMoreApp.objects.filter(
            eliminado=False,
            datos_procesados__cliente_codigo=codigo,
            fecha_recepcion__gte=registro.fecha_recepcion - timedelta(days=15),
            fecha_recepcion__lte=registro.fecha_recepcion + timedelta(minutes=1),
        )
        .exclude(pk=registro.pk)
        .order_by('-fecha_recepcion')
        .only('id', 'numero_correlativo', 'fecha_recepcion', 'estado_revision')[:20]
    )
    if not candidatos:
        return
    buscada = problema.get('doble_fecha')
    otro = next((c for c in candidatos if c.fecha_recepcion.strftime('%d/%m/%Y %H:%M') == buscada), candidatos[0])
    problema['enlace_url'] = reverse('reportes_moreapp_detalle', args=[otro.pk])
    problema['enlace_texto'] = 'Abrir el otro informe (#%s, %s, %s)' % (
        otro.numero_correlativo or otro.pk,
        timezone.localtime(otro.fecha_recepcion).strftime('%d/%m/%Y'),
        otro.get_estado_revision_display().lower(),
    )


def _es_doble(texto: str) -> bool:
    normal = _normal(texto)
    return 'doble trabajo' in normal or 'trabajo duplicado' in normal


def _alerta_doble(descripcion: str) -> str:
    """El tramo de doble trabajo de descripcion_alerta, sin lo demás."""
    from web.views import _segmentar_descripcion_alerta

    for segmento in _segmentar_descripcion_alerta(descripcion or ''):
        for parte in _CORTE.split(segmento):
            if _es_doble(parte):
                return parte.strip().strip('|').strip()
    return ''


def _descripcion_revisada(registro, revision: Dict[str, Any]) -> str:
    """Alertas de hoy según la simulación, conservando el aviso de trabajo repetido."""
    partes = [_alerta_doble(registro.descripcion_alerta), str(revision.get('descripcion_alerta') or '').strip()]
    return ' | '.join(parte for parte in partes if parte)


def revisar_informe(registro, simular: bool = True) -> Dict[str, Any]:
    """Problemas del informe abierto y lo que pasará al validarlo.

    Compara con el inventario de hoy sin guardar nada: los informes que llegan por la API
    recién se cruzan al validar, y sin esto el problema aparecería demasiado tarde.
    """
    from integraciones.reader import revisar_sin_aplicar

    revision = None
    if simular and registro.estado_revision in ESTADOS_ABIERTOS:
        revision = revisar_sin_aplicar(registro)
    if revision:
        from types import SimpleNamespace

        problemas = problemas_guardados(SimpleNamespace(
            pk=registro.pk,
            datos_recibidos=registro.datos_recibidos,
            datos_procesados={**_datos(registro), 'resultado_operativo': revision['resumen']},
            descripcion_alerta=_descripcion_revisada(registro, revision),
        ))
    else:
        problemas = problemas_guardados(registro)
    for problema in problemas:
        if problema['clave'] == 'doble':
            _enlazar_doble(registro, problema)

    avisos = []
    if revision:
        resumen = revision['resumen']
        codigo = _texto(_datos(registro).get('cliente_codigo'))
        if codigo and not resumen.get('cliente_encontrado'):
            avisos.append('El cliente %s no está en la lista de clientes: su ficha no se actualizará.' % codigo)
        datos = _datos(registro)
        estado = _texto(datos.get('estado'))
        estado_guardado_vacio = not estado
        if not estado and isinstance(getattr(registro, 'datos_recibidos', None), dict):
            from integraciones.reader import _extraer_datos_normalizados, aplicar_correcciones

            estado = _texto(aplicar_correcciones(
                registro, _extraer_datos_normalizados(registro.datos_recibidos)).get('estado'))
        # #region agent log
        try:
            import json as _dbg_json, time as _dbg_time
            open(r'c:\Users\DelcoChile TI\Desktop\APPS PROG\DELCO_INVT\.cursor\debug-7618a8.log', 'a', encoding='utf-8').write(_dbg_json.dumps({'sessionId': '7618a8', 'hypothesisId': 'A', 'location': 'informe_revision.py:revisar_informe', 'message': 'estado guardado vs releido', 'data': {'pk': getattr(registro, 'pk', None), 'guardado_vacio': estado_guardado_vacio, 'releido_tiene_ejecut': 'ejecut' in estado.casefold(), 'releido_vacio': not bool(estado), 'formulario': datos.get('formulario_canonico')}, 'timestamp': int(_dbg_time.time() * 1000)}) + '\n')
        except Exception:
            pass
        # #endregion
        if datos.get('formulario_canonico') == MANTENIMIENTO and not estado:
            avisos.append('El informe no dice si el trabajo quedó ejecutado: al validar no se moverán equipos.')
    resueltos = []
    if revision and not problemas and registro.estado_revision == 'CON_ADVERTENCIA':
        resueltos = [p['titulo'] for p in problemas_guardados(registro)]
    return {
        'problemas': problemas,
        'resueltos': resueltos,
        'avisos': avisos,
        'revisado': bool(revision),
        'resumen': (revision or {}).get('resumen') or {},
    }


# ---------- Correcciones ----------

def campos_corregibles(registro, revision: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    from integraciones.reader import _extraer_datos_normalizados, correcciones_del_registro

    data = registro.datos_recibidos if isinstance(registro.datos_recibidos, dict) else {}
    originales = _extraer_datos_normalizados(data) or {}
    correcciones = correcciones_del_registro(registro)
    claves = list(CAMPOS_POR_FORMULARIO.get(originales.get('formulario_canonico'), CAMPOS_BASE))
    problemas = (revision or {}).get('problemas') or []
    # Los otros formularios solo muestran módem o IP cuando el informe los trae.
    cruce = ((revision or {}).get('resumen') or {}).get('identificadores_cruce') or {}
    if tuple(claves) == CAMPOS_BASE:
        for clave, valor in (('modem_dejado', cruce.get('modem_serie')), ('ip_dejada', cruce.get('sim_ip'))):
            if valor or clave in correcciones:
                claves.append(clave)
                originales.setdefault(clave, valor)

    senalados = set()
    for problema in problemas:
        presentes = [c for c in problema['campos'] if c in claves]
        ident = _compacto(problema['identificador'])
        if problema['clave'] in ('no_existe', 'no_retirado') and ident:
            exactos = [c for c in presentes if _compacto(
                (correcciones.get(c) or {}).get('valor') or originales.get(c)) == ident]
            presentes = exactos or presentes
        senalados.update(presentes)

    campos = []
    for clave in claves:
        original = _texto(originales.get(clave))
        corregido = _texto((correcciones.get(clave) or {}).get('valor'))
        opciones = list(OPCIONES.get(clave, ()))
        actual = corregido or original
        if opciones and actual and actual not in opciones:
            # «NO» y «No» son la misma respuesta: se deja como viene en el informe.
            opciones = [actual] + [o for o in opciones if o.casefold() != actual.casefold()]
        campos.append({
            'clave': clave, 'etiqueta': ETIQUETAS[clave], 'valor': actual, 'original': original,
            'corregido': bool(corregido), 'por': (correcciones.get(clave) or {}).get('por') or '',
            'opciones': opciones, 'senalado': clave in senalados,
        })
    return campos


def guardar_correcciones(registro, valores: Dict[str, Any], usuario_nombre: str) -> Dict[str, Any]:
    """Guarda lo corregido y vuelve a revisar. No mueve inventario. Llamar dentro de una transacción.

    Un campo vacío, o igual al del informe, vuelve al valor original.
    """
    from integraciones.reader import (
        _estado_revision_tras_llegada,
        _extraer_datos_normalizados,
        aplicar_correcciones,
        correcciones_del_registro,
        revisar_sin_aplicar,
    )

    antes = dict(correcciones_del_registro(registro))
    correcciones = dict(antes)
    ahora = timezone.localtime().strftime('%d/%m/%Y %H:%M')
    for campo in campos_corregibles(registro, revisar_informe(registro)):
        clave = campo['clave']
        if clave not in valores:
            continue
        nuevo = _texto(valores[clave])[:LARGO_MAXIMO]
        if not nuevo or nuevo == campo['original']:
            correcciones.pop(clave, None)
        elif nuevo != _texto((antes.get(clave) or {}).get('valor')):
            correcciones[clave] = {
                'valor': nuevo, 'original': campo['original'], 'por': usuario_nombre, 'fecha': ahora,
            }
    if correcciones == antes:
        return {'cambios': {}, 'problemas': None}

    datos = dict(_datos(registro))
    datos['correcciones'] = correcciones
    registro.datos_procesados = datos
    originales = _extraer_datos_normalizados(registro.datos_recibidos)
    corregidos = aplicar_correcciones(registro, originales)
    tocados = {c for c in set(antes) | set(correcciones) if antes.get(c) != correcciones.get(c)}
    if 'cliente_codigo' in tocados:
        tocados |= {'cliente_nombre', 'cliente_direccion', 'cliente_comuna', 'empresa', 'nro_cliente'}
    for clave in tocados:
        if clave in corregidos:
            datos[clave] = corregidos[clave]
        elif clave in datos:
            datos.pop(clave)
    if not correcciones:
        datos.pop('correcciones')

    revision = revisar_sin_aplicar(registro)
    if revision:
        previo = datos.get('resultado_operativo') if isinstance(datos.get('resultado_operativo'), dict) else {}
        pendientes = revision['resumen'].get('pendientes_revision') or []
        datos['resultado_operativo'] = {**previo, 'pendientes_revision': pendientes}
        registro.descripcion_alerta = _descripcion_revisada(registro, revision)
        _estado_revision_tras_llegada(registro, {'pendientes_revision': pendientes})
    registro.fecha_procesamiento = timezone.now()
    registro.save(update_fields=[
        'datos_procesados', 'descripcion_alerta', 'estado_revision', 'fecha_procesamiento'])
    return {
        'cambios': {
            clave: {
                'antes': (antes.get(clave) or {}).get('valor') or (correcciones.get(clave) or antes.get(clave) or {}).get('original', ''),
                'despues': (correcciones.get(clave) or {}).get('valor') or (antes.get(clave) or {}).get('original', ''),
            }
            for clave in set(antes) | set(correcciones) if antes.get(clave) != correcciones.get(clave)
        },
        'problemas': problemas_guardados(registro),
    }


# ---------- Datos ordenados del informe ----------

_GRUPOS = (
    ('Cliente', 'bi-person', (
        ('cliente_codigo', 'N° de cliente'), ('cliente_nombre', 'Nombre'), ('cliente_direccion', 'Dirección'),
        ('cliente_comuna', 'Comuna'), ('sector', 'Sector'), ('empresa', 'Empresa'),
        ('tipo_suministro', 'Tipo de suministro'),
    )),
    ('Medidor', 'bi-speedometer2', (
        ('serial_number', 'Medidor'), ('marca_medidor', 'Marca'), ('marca_aparato', 'Marca'),
        ('modelo_aparato', 'Modelo'), ('tipo_modelo', 'Modelo'),
        ('datos_medidor_correctos', '¿Datos del medidor correctos?'), ('cambio_medidor', '¿Se cambió el medidor?'),
        ('medidor_encontrado_numero', 'Medidor encontrado'), ('medidor_activo_numero', 'Medidor retirado'),
        ('medidor_activo_lectura', 'Lectura activo'), ('medidor_reactivo_numero', 'Medidor reactivo'),
        ('medidor_reactivo_lectura', 'Lectura reactivo'), ('demanda_hp', 'Demanda hora punta'),
        ('demanda_fp', 'Demanda fuera de punta'), ('multiplo_lectura', 'Múltiplo de lectura'),
        ('medidor_dejado_numero', 'Medidor dejado'), ('marca_medidor_dejado', 'Marca del medidor dejado'),
    )),
    ('Módem y SIM', 'bi-router', (
        ('modem_encontrado', 'Módem encontrado'), ('modem_dejado', 'Módem dejado'), ('modem_numero', 'Módem dejado'),
        ('marca_modem_dejado', 'Marca del módem dejado'), ('sim_accion', 'Qué se hizo con la SIM'),
        ('sim_retirada', 'SIM retirada'), ('ip_dejada', 'IP dejada'), ('puerto_dejado', 'Puerto dejado'),
        ('con_sim', 'Con o sin SIM'), ('tipo_telemetria', 'Tipo de telemetría'),
        ('proveedor_datos', 'Proveedor de datos'),
    )),
    ('Empalme', 'bi-plug', (
        ('amperes', 'Amperes'), ('proteccion_empalme', 'Protección'), ('potencia_contratada', 'Potencia contratada'),
        ('tipo_empalme', 'Tipo de empalme'), ('cod_tarifa', 'Tarifa'), ('proceso_lectura', 'Proceso de lectura'),
        ('nueva_ruta', 'Ruta'),
    )),
    ('Contacto y técnicos', 'bi-people', (
        ('contacto_nombre', 'Contacto'), ('contacto_telefono', 'Teléfono'), ('contacto_correo', 'Correo'),
        ('nombre_autoriza', 'Autoriza'), ('tecnico_asistente', 'Técnico asistente'),
        ('tecnico_certelec', 'Técnico Certelec'),
    )),
)


def grupos_de_datos(registro, resumen: Optional[List[Dict[str, str]]] = None) -> List[Dict[str, Any]]:
    """Datos con valor, agrupados. Omite vacíos y lo que ya se lee en «Qué se realizó»."""
    from integraciones.reader import correcciones_del_registro

    datos = _datos(registro)
    correcciones = correcciones_del_registro(registro)
    ya_visto = {_normal(item.get('value')) for item in resumen or []}
    grupos = []
    for titulo, icono, campos in _GRUPOS:
        filas = []
        for clave, etiqueta in campos:
            valor = _texto(datos.get(clave))
            corregido = clave in correcciones
            if not valor or valor in ('-', '—') or (_normal(valor) in ya_visto and not corregido):
                continue
            # Registro de Medidores repite el mismo módem como encontrado y dejado.
            if clave == 'modem_encontrado' and valor == _texto(datos.get('modem_numero')):
                continue
            filas.append({
                'etiqueta': etiqueta, 'valor': valor, 'corregido': corregido,
                'original': _texto((correcciones.get(clave) or {}).get('original')) if corregido else '',
            })
        if filas:
            grupos.append({'titulo': titulo, 'icono': icono, 'filas': filas})
    return grupos
