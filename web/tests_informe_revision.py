# coding: utf-8
"""Validar informes: lista con búsqueda y scroll, problemas claros y correcciones."""
import json
from datetime import timedelta

from django.contrib.messages.storage.fallback import FallbackStorage
from django.contrib.sessions.backends.db import SessionStore
from django.test import RequestFactory, TestCase
from django.utils import timezone

from clientes.models import Cliente
from integraciones.reader import (
    cliente_codigo_desde_informe,
    cliente_visible_desde_informe,
    procesar_payload_moreapp,
    reprocesar_registro_moreapp,
    revisar_sin_aplicar,
)
from inventario.models import EstadoInventario, Modem, MovimientoInventario
from ordenes_trabajo.models import IntegracionMoreApp
from usuarios.models import Usuario
from web import views
from web.informe_revision import (
    campos_corregibles,
    grupos_de_datos,
    problemas_guardados,
    revisar_informe,
    texto_para_lista,
)
from web.informe_secciones import informe_por_secciones
from web.models import AuditLog


class InformeRevisionTests(TestCase):
    def setUp(self):
        self.admin = Usuario.objects.create_user(
            rut='71717171-7', email='rev@delco.cl', password='admin1234', nombre='Ana', apellido='Revisa',
            nombre_interno='ana_revisa', rol='ADMINISTRATIVO', is_active=True,
        )
        self.tecnico = Usuario.objects.create_user(
            rut='72727272-2', email='tec@delco.cl', password='admin1234', nombre='Tito', apellido='Campo',
            nombre_interno='tito_campo', rol='TECNICO', is_active=True,
        )
        for nombre in ('En bodega', 'Instalado', 'Retirado'):
            EstadoInventario.objects.get_or_create(nombre=nombre)
        self.bodega = EstadoInventario.objects.get(nombre='En bodega')
        self.cliente = Cliente.objects.create(
            numero_cliente='9001', direccion='Calle Correcta 1', comuna='Maipu', customer_name='Cliente Correcto')
        self.modem = Modem.objects.create(serie='6004674751', estado_inventario=self.bodega)

    def _payload(self, sid, **data):
        base = {
            'clienteParaMantenimiento': {'NROCLIENTE': '9001', 'NOMBRE': 'Cliente Correcto', 'DIRECCION': 'Otra 5'},
            'estado': 'EJECUTADO', 'numeroModemDejado': '6004674751',
            'tecnicoResponsable': {'NOMBRES': 'tito_campo'},
        }
        base.update(data)
        return {'id': sid, 'info': {'formName': 'Mantenimiento Telemetria V3', 'date': 1797000000000},
                'meta': {}, 'data': base}

    def _llega(self, sid, **data):
        procesar_payload_moreapp(self._payload(sid, **data), aplicar_operativo=False)
        return IntegracionMoreApp.objects.get(moreapp_submission_id=sid)

    def _request(self, metodo='get', url='/operacional/validacion-moreapp/', datos=None, usuario=None):
        request = getattr(RequestFactory(), metodo)(url, datos or {})
        request.user = usuario or self.admin
        request.session = SessionStore()
        request._messages = FallbackStorage(request)
        return request

    def _filas(self, **params):
        resp = views.validacion_moreapp_view(self._request(datos={'parcial': 'filas', **params}))
        self.assertEqual(resp.status_code, 200)
        return json.loads(resp.content)

    def _corregir(self, registro, usuario=None, **valores):
        resp = views.moreapp_corregir_view(
            self._request('post', '/x/', valores, usuario), pk=registro.pk)
        registro.refresh_from_db()
        return resp

    # ---- lista ----

    def test_filas_por_bloques_sin_repetir(self):
        for i in range(60):
            self._llega('lote-%02d' % i, clienteParaMantenimiento={'NROCLIENTE': 'N%02d' % i})
        uno, dos = self._filas(page=1), self._filas(page=2)
        self.assertTrue(uno['has_next'])
        self.assertFalse(dos['has_next'])
        self.assertEqual((uno['hasta'], dos['hasta'], dos['total']), (50, 60, 60))
        self.assertEqual(uno['html'].count('data-moreapp-id'), 50)
        self.assertEqual(dos['html'].count('data-moreapp-id'), 10)

    def test_busqueda_exige_todas_las_palabras(self):
        self._llega('bus-1')
        self._llega('bus-2', tecnicoResponsable={'NOMBRES': 'Rosa Diaz'})
        self.assertEqual(self._filas(q='correcto')['total'], 2)
        self.assertEqual(self._filas(q='correcto rosa')['total'], 1)
        self.assertEqual(self._filas(q='DÍAZ')['total'], 1)
        nada = self._filas(q='correcto nadie')
        self.assertEqual(nada['total'], 0)
        self.assertIn('Ningún informe coincide con «correcto nadie»', nada['html'])

    def test_cliente_con_otra_clave_se_muestra_y_se_busca(self):
        registro = IntegracionMoreApp.objects.create(
            moreapp_submission_id='alt-1', nombre_formulario='Otro', estado_sincronizacion='PROCESADO',
            datos_recibidos={'data': {'cliente1': {'CUENTA': '555777', 'NOMBRECLIENTE': 'Panaderia Sur'}}},
            datos_procesados={'formulario_canonico': 'OTRO', 'cliente_codigo': ''},
        )
        self.assertEqual(cliente_visible_desde_informe(registro), ('555777', 'Panaderia Sur'))
        self.assertEqual(cliente_codigo_desde_informe(registro), '')
        self.assertIn('Panaderia Sur', self._filas(q='panaderia')['html'])

    # ---- qué está mal ----

    def test_alertas_repetidas_se_explican_una_vez(self):
        registro = IntegracionMoreApp(
            pk=1, datos_recibidos={},
            datos_procesados={'cliente_codigo': '9001', 'resultado_operativo': {'pendientes_revision': [
                {'tipo_equipo': 'MODEM', 'identificador': '77', 'motivo': 'Serie de módem encontrado no existe en inventario'},
                {'tipo_equipo': 'MODEM', 'identificador': '77', 'motivo': 'Módem dejado no existe en inventario'},
            ]}},
            descripcion_alerta=(
                'BLOQUEO_OPERATIVO | MODEM 77: Módem no puede quedar instalado con medidor no instalado. '
                '| CONTEXTO: Actualización MoreApp | submission: abc'
            ),
        )
        problemas = problemas_guardados(registro)
        self.assertEqual([p['clave'] for p in problemas], ['no_existe', 'modem_sin_medidor'])
        self.assertNotIn('submission', json.dumps(problemas))
        self.assertEqual(texto_para_lista(registro), 'El módem 77 no existe en inventario (y 1 problema más)')

    def test_trabajo_repetido_enlaza_el_otro_informe(self):
        primero = self._llega('rep-1', tipoDeIncidencia='Sin comunicacion')
        IntegracionMoreApp.objects.filter(pk=primero.pk).update(fecha_recepcion=timezone.now() - timedelta(days=2))
        segundo = self._llega('rep-2', tipoDeIncidencia='Sin comunicacion')
        self.assertTrue(segundo.alerta_doble_trabajo)
        self.assertNotIn('#None', segundo.descripcion_alerta)
        doble = [p for p in revisar_informe(segundo)['problemas'] if p['clave'] == 'doble']
        self.assertEqual(len(doble), 1)
        self.assertIn('/reportes/moreapp/%d/' % primero.pk, doble[0]['enlace_url'])

    def test_revisar_no_guarda_nada(self):
        registro = self._llega('sim-1')
        revision = revisar_sin_aplicar(registro)
        self.assertGreater(revision['resumen']['movimientos_generados'], 0)
        self.modem.refresh_from_db()
        self.cliente.refresh_from_db()
        self.assertEqual(self.modem.estado_inventario, self.bodega)
        self.assertEqual(self.cliente.direccion, 'Calle Correcta 1')
        self.assertEqual(MovimientoInventario.objects.count(), 0)
        registro.refresh_from_db()
        self.assertFalse(registro.actualizo_equipos)

    # ---- corregir ----

    def test_corregir_y_validar_aplica_el_dato_correcto(self):
        registro = self._llega('cor-1', numeroModemDejado='6004674750')
        self.assertEqual(texto_para_lista(registro), '')
        revision = revisar_informe(registro)
        self.assertEqual([p['clave'] for p in revision['problemas']], ['no_existe'])
        senalados = [c['clave'] for c in campos_corregibles(registro, revision) if c['senalado']]
        self.assertEqual(senalados, ['modem_dejado'])

        self._corregir(registro, modem_dejado=' 6004674751 ')
        self.assertEqual(registro.datos_procesados['modem_dejado'], '6004674751')
        self.assertEqual(registro.datos_recibidos['data']['numeroModemDejado'], '6004674750')
        self.assertEqual(registro.datos_procesados['correcciones']['modem_dejado']['por'], 'Ana Revisa')
        self.assertEqual(registro.estado_revision, 'PENDIENTE')
        self.assertEqual(MovimientoInventario.objects.count(), 0)
        self.assertEqual(AuditLog.objects.filter(action='MOREAPP_CORRECCION').count(), 1)

        views.moreapp_marcar_revision_view(
            self._request('post', '/x/', {'estado_revision': 'REVISADO'}), pk=registro.pk)
        self.modem.refresh_from_db()
        registro.refresh_from_db()
        self.assertEqual(self.modem.estado_inventario.nombre, 'Instalado')
        self.assertEqual(self.modem.cliente, self.cliente)
        self.assertIn('modem_dejado', registro.datos_procesados['correcciones'])

    def test_correccion_incompleta_queda_con_advertencia(self):
        registro = self._llega('cor-2', numeroModemDejado='111222')
        self._corregir(registro, modem_dejado='333444')
        self.assertEqual(registro.estado_revision, 'CON_ADVERTENCIA')
        self.assertIn('333444', texto_para_lista(registro))

    def test_corregir_no_borra_el_aviso_de_trabajo_repetido(self):
        self._llega('dob-1', tipoDeIncidencia='Falla')
        registro = self._llega('dob-2', tipoDeIncidencia='Falla', numeroModemDejado='1')
        self._corregir(registro, modem_dejado='6004674751')
        self.assertIn('doble trabajo', registro.descripcion_alerta)
        self.assertEqual(registro.estado_revision, 'CON_ADVERTENCIA')

    def test_correccion_sobrevive_si_el_informe_llega_de_nuevo(self):
        registro = self._llega('reing-1', numeroModemDejado='999')
        self._corregir(registro, modem_dejado='6004674751')
        registro = self._llega('reing-1', numeroModemDejado='999')
        self.assertEqual(registro.datos_procesados['modem_dejado'], '6004674751')

    def test_vacio_vuelve_al_dato_del_informe(self):
        registro = self._llega('vac-1', numeroModemDejado='999')
        self._corregir(registro, modem_dejado='6004674751')
        self._corregir(registro, modem_dejado='')
        self.assertEqual(registro.datos_procesados['modem_dejado'], '999')
        self.assertNotIn('correcciones', registro.datos_procesados)

    def test_corregir_cliente_no_le_pone_la_direccion_del_otro(self):
        registro = self._llega('cli-1', clienteParaMantenimiento={
            'NROCLIENTE': '1234', 'NOMBRE': 'Equivocado', 'DIRECCION': 'Calle Equivocada 9', 'COMUNA': 'Lampa'})
        self._corregir(registro, cliente_codigo='9001')
        self.assertEqual(cliente_codigo_desde_informe(registro), '9001')
        self.assertEqual(registro.datos_procesados['cliente_nombre'], 'Cliente Correcto')
        reprocesar_registro_moreapp(registro)
        self.cliente.refresh_from_db()
        self.assertEqual(self.cliente.direccion, 'Calle Correcta 1')
        self.assertEqual(self.cliente.comuna, 'Maipu')

    def test_no_se_corrige_un_informe_validado_ni_lo_hace_un_tecnico(self):
        registro = self._llega('val-1', numeroModemDejado='999')
        self._corregir(registro, usuario=self.tecnico, modem_dejado='6004674751')
        self.assertNotIn('correcciones', registro.datos_procesados)
        IntegracionMoreApp.objects.filter(pk=registro.pk).update(estado_revision='REVISADO')
        self._corregir(registro, modem_dejado='6004674751')
        self.assertNotIn('correcciones', registro.datos_procesados)

    # ---- detalle ----

    def test_detalle_muestra_problema_formulario_y_datos_sin_vacios(self):
        registro = self._llega('det-1', numeroModemDejado='999')
        resp = views.reportes_moreapp_detalle(self._request(url='/reportes/moreapp/'), pk=registro.pk)
        html = resp.content.decode()
        self.assertIn('El módem 999 no existe en inventario', html)
        self.assertIn('name="modem_dejado"', html)
        self.assertLess(html.find('id="que-revisar"'), html.find('id="que-se-realizo"'))
        self.assertLess(html.find('id="que-se-realizo"'), html.find('id="datos-informe"'))
        self.assertIn('id="informe-completo"', html)
        self.assertIn('Ver toda la información', html)
        self.assertNotIn('solo administrador', html)
        for grupo in grupos_de_datos(registro):
            self.assertTrue(all(fila['valor'] for fila in grupo['filas']))

    # ---- fotos con su dato ----

    def _telemetria(self, sid='tel-1', **data):
        base = {
            'cliente': '9001', 'Fecha': '2026-12-03',
            'Buscar_cliente': {'nUnico': '900199', 'NROCLIENTE': '9001', 'NROAPARATO': '108582', 'NOMBRE': 'Cliente Correcto',
                               'AMPERES': '25'},
            'Técnico_Responsable': {'nombre': 'tito_campo', 'id': '1'},
            'foto111': ['gridfs://registrationFiles/aaaaaaaa-0000-0000-0000-000000000001'],
            'numeroDeMedidorEncontradoActivo': '108582', 'marcaDeMedidorDejado': 'ABB',
            'lecturaMedidorActivo': '228055',
            'foto1111': ['gridfs://registrationFiles/aaaaaaaa-0000-0000-0000-000000000002'],
            'lecturaDeMedidorReactivo': '136275',
            'foto11111': ['gridfs://registrationFiles/aaaaaaaa-0000-0000-0000-000000000003'],
            'correo': 'N/A', 'telefono': None, 'cableadoDejado': None,
            'fotoRara': 'gridfs://registrationFiles/aaaaaaaa-0000-0000-0000-000000000004',
        }
        base.update(data)
        procesar_payload_moreapp({
            'id': sid, 'info': {'formName': 'Informe de telemetría Delco', 'date': 1797000000000}, 'meta': {},
            'data': base}, aplicar_operativo=False)
        return IntegracionMoreApp.objects.get(moreapp_submission_id=sid)

    def test_cada_foto_va_con_su_lectura(self):
        secciones = informe_por_secciones(self._telemetria())
        datos = {foto['titulo']: foto['dato'] for s in secciones for b in s['bloques'] for foto in b['fotos']}
        self.assertEqual(datos['Lectura del medidor activo'], 'Lectura activo: 228055')
        self.assertEqual(datos['Lectura del medidor reactivo'], 'Lectura reactivo: 136275')
        self.assertIn('Marca del medidor encontrado: ABB', datos['Carátula del medidor encontrado'])
        self.assertEqual(len(datos), 4)  # la foto que no está en la lista también aparece

    def test_sin_repetidos_ni_vacios(self):
        secciones = informe_por_secciones(self._telemetria(), ['Cliente Correcto'])
        filas = [f for s in secciones for f in s['filas'] + [x for b in s['bloques'] for x in b['filas']]]
        valores = [f['valor'] for f in filas]
        self.assertEqual(valores.count('9001'), 1)
        self.assertEqual(valores.count('108582'), 1)
        self.assertNotIn('Cliente Correcto', valores)
        self.assertTrue(all(valores))
        self.assertFalse({'N/A', '900199'} & set(valores))

    def test_correccion_se_ve_junto_a_la_foto(self):
        registro = self._telemetria()
        registro.datos_procesados = {**registro.datos_procesados, 'correcciones': {
            'medidor_encontrado_numero': {'valor': '777', 'original': '108582', 'por': 'Ana'},
            'estado': {'valor': 'EJECUTADO', 'original': ''}}}
        filas = [f for s in informe_por_secciones(registro)
                 for f in s['filas'] + [x for b in s['bloques'] for x in b['filas']] if f['corregido']]
        self.assertEqual({f['valor'] for f in filas}, {'777', 'EJECUTADO'})

    def test_formulario_desconocido_empareja_por_nombre(self):
        registro = self._llega('nuevo-1')
        registro.nombre_formulario = 'Formulario nuevo'
        registro.datos_recibidos = {'data': {
            'lecturaAgua': '55', 'fotoLecturaAgua': 'gridfs://registrationFiles/aaaaaaaa-0000-0000-0000-000000000009',
            'comentario': 'todo bien', 'filas': [{'pregunta': 'SI'}]}}
        secciones = informe_por_secciones(registro)
        self.assertEqual(secciones[0]['bloques'][0]['filas'][0]['valor'], '55')
        self.assertEqual([f['valor'] for f in secciones[0]['filas']], ['todo bien'])
        self.assertEqual(secciones[1]['filas'][0]['valor'], 'SI')

    def test_todos_ven_toda_la_informacion_en_pestana_colapsable(self):
        registro = self._telemetria()
        for rol in ('ADMINISTRATIVO', 'AUDITOR', 'GERENCIA', 'ADMIN'):
            self.admin.rol = rol
            html = views.reportes_moreapp_detalle(self._request(url='/x/'), pk=registro.pk).content.decode()
            self.assertIn('id="informe-completo"', html, rol)
            self.assertIn('<details class="card shadow-sm mb-4 delco-panel-card" id="informe-completo">', html, rol)
            self.assertIn('Ver toda la información', html, rol)
            self.assertNotIn('solo administrador', html, rol)
            self.assertIn('Preguntas sin rellenar', html, rol)
            self.assertIn('900199', html, rol)
            self.assertIn('data-dato="Lectura activo: 228055"', html, rol)

    def test_estado_con_mayuscula_del_informe_delco_cuenta_como_ejecutado(self):
        procesar_payload_moreapp({
            'id': 'delco-estado',
            'info': {'formName': 'Informe de telemetría Delco', 'date': 1797000000000},
            'meta': {},
            'data': {
                'cliente': '9001',
                'Estado': 'EJECUTADO',
                'Buscar_cliente': {'NROCLIENTE': '9001', 'NOMBRE': 'Cliente Correcto', 'NROAPARATO': '108582'},
                'Diagnostico_Mantenimiento': ['MODEM - DESPROGRAMADO'],
                'Trabajo_Realizado_Mantenimiento': ['Reprogramación Modem'],
                'Fecha': '2026-12-21',
                'numeroDeModemEncontrado': '6004674751',
                'numeroModemDejado': '6004674751',
                'Técnico_Responsable': {'nombre': 'tito_campo'},
            },
        }, aplicar_operativo=False)
        registro = IntegracionMoreApp.objects.get(moreapp_submission_id='delco-estado')
        self.assertEqual(registro.datos_procesados.get('estado'), 'EJECUTADO')
        self.assertEqual(registro.datos_procesados.get('trabajo_principal'), 'Reprogramación Modem')
        # Informes que ya llegaron guardaron el estado vacío: la revisión lee el formulario original.
        IntegracionMoreApp.objects.filter(pk=registro.pk).update(
            datos_procesados={**registro.datos_procesados, 'estado': ''})
        registro.refresh_from_db()
        avisos = revisar_informe(registro)['avisos']
        self.assertFalse(any('no dice si el trabajo quedó ejecutado' in aviso for aviso in avisos))
