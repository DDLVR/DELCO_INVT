import io
import os
import shutil
import tempfile
from datetime import date, timedelta

from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from usuarios.models import Usuario

from .forms import ArticuloEppForm, ImplementosVehiculoForm, VehiculoForm
from .models import ArticuloEpp, FichaPersonal, HistorialVehiculo, MovimientoEpp, StockEpp, Vehiculo
from .services import (
    alertas_documentos,
    contador_alertas,
    registrar_movimiento_epp,
    reposiciones_pendientes,
    stock_bajo,
    sumar_meses,
)

PASSWORD = 'Clave-Prueba-123'


def crear_usuario(rol, n):
    return Usuario.objects.create_user(
        rut='%s-%s' % (10000000 + n, n % 10),
        email='prev%s@delco.cl' % n,
        password=PASSWORD,
        nombre='Persona%s' % n,
        apellido='Prueba',
        nombre_interno='persona_%s' % n,
        rol=rol,
        is_active=True,
    )


class PrevencionAccesoTests(TestCase):
    def setUp(self):
        cache.clear()
        self.usuarios = {
            rol: crear_usuario(rol, i)
            for i, rol in enumerate(['ADMIN', 'PREVENCIONISTA', 'GERENCIA', 'AUDITOR', 'ADMINISTRATIVO', 'TECNICO'], 1)
        }

    def _entrar(self, rol):
        self.client.force_login(self.usuarios[rol])

    def test_admin_y_prevencionista_entran_a_todas_las_pantallas(self):
        urls = [
            reverse('prevencion:panel'), reverse('prevencion:vehiculos'), reverse('prevencion:vehiculo_crear'),
            reverse('prevencion:personal'),
            reverse('prevencion:personal_editar', args=[self.usuarios['TECNICO'].pk]),
            reverse('prevencion:epp'), reverse('prevencion:epp_crear'),
            reverse('prevencion:epp_importar'), reverse('prevencion:epp_plantilla'),
            reverse('prevencion:epp_movimiento'), reverse('prevencion:epp_movimientos'),
        ]
        for rol in ('ADMIN', 'PREVENCIONISTA'):
            self._entrar(rol)
            for url in urls:
                with self.subTest(rol=rol, url=url):
                    self.assertEqual(self.client.get(url).status_code, 200)

    def test_otros_roles_no_entran_a_prevencion(self):
        for rol in ('GERENCIA', 'AUDITOR', 'ADMINISTRATIVO', 'TECNICO'):
            self._entrar(rol)
            with self.subTest(rol=rol):
                respuesta = self.client.get(reverse('prevencion:panel'))
                self.assertNotEqual(respuesta.status_code, 200)

    def test_sin_sesion_va_al_login(self):
        respuesta = self.client.get(reverse('prevencion:panel'))
        self.assertEqual(respuesta.status_code, 302)
        self.assertIn(reverse('login'), respuesta['Location'])

    def test_prevencionista_queda_limitado_a_su_area(self):
        self._entrar('PREVENCIONISTA')
        respuesta = self.client.get(reverse('inventario_list'))
        self.assertRedirects(respuesta, reverse('prevencion:panel'), fetch_redirect_response=False)
        xhr = self.client.get(reverse('inventario_list'), HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(xhr.status_code, 403)
        self.assertFalse(xhr.json()['success'])

    def test_dashboard_del_prevencionista_es_el_panel(self):
        self._entrar('PREVENCIONISTA')
        respuesta = self.client.get(reverse('dashboard'))
        self.assertRedirects(respuesta, reverse('prevencion:panel'), fetch_redirect_response=False)

    def test_perfil_sigue_disponible_para_el_prevencionista(self):
        self._entrar('PREVENCIONISTA')
        self.assertEqual(self.client.get(reverse('profile')).status_code, 200)

    def test_menu_del_prevencionista_solo_muestra_prevencion(self):
        self._entrar('PREVENCIONISTA')
        html = self.client.get(reverse('prevencion:panel')).content.decode()
        self.assertIn('data-nav-group="prevencion"', html)
        self.assertNotIn('data-nav-group="inventario"', html)

    def test_admin_ve_el_grupo_prevencion_en_el_menu(self):
        self._entrar('ADMIN')
        html = self.client.get(reverse('prevencion:panel')).content.decode()
        self.assertIn('data-nav-group="prevencion"', html)
        self.assertIn('data-nav-group="inventario"', html)


class StockEppTests(TestCase):
    def setUp(self):
        cache.clear()
        self.prevencionista = crear_usuario('PREVENCIONISTA', 1)
        self.trabajador = crear_usuario('TECNICO', 2)
        self.guantes = ArticuloEpp.objects.create(
            nombre='Guantes dieléctricos', categoria='MANOS', tallas='m, l', vida_util_meses=6, stock_minimo=2,
        )

    def test_ingreso_y_entrega_actualizan_stock_y_reposicion(self):
        registrar_movimiento_epp(articulo=self.guantes, tipo=MovimientoEpp.INGRESO, cantidad=5, talla='M')
        entrega = registrar_movimiento_epp(
            articulo=self.guantes, tipo=MovimientoEpp.ENTREGA, cantidad=2, talla='m',
            trabajador=self.trabajador, fecha=date(2026, 8, 31),
        )
        self.assertEqual(StockEpp.objects.get(articulo=self.guantes, talla='M').cantidad, 3)
        self.assertEqual(entrega.stock_resultante, 3)
        self.assertEqual(entrega.fecha_reposicion, date(2027, 2, 28))

    def test_no_permite_entregar_mas_de_lo_que_hay(self):
        registrar_movimiento_epp(articulo=self.guantes, tipo=MovimientoEpp.INGRESO, cantidad=1, talla='L')
        with self.assertRaisesMessage(ValidationError, 'No hay stock suficiente'):
            registrar_movimiento_epp(
                articulo=self.guantes, tipo=MovimientoEpp.ENTREGA, cantidad=2, talla='L', trabajador=self.trabajador,
            )
        self.assertEqual(StockEpp.objects.get(articulo=self.guantes, talla='L').cantidad, 1)
        self.assertEqual(MovimientoEpp.objects.count(), 1)

    def test_valida_talla_y_trabajador(self):
        with self.assertRaisesMessage(ValidationError, 'no corresponde'):
            registrar_movimiento_epp(articulo=self.guantes, tipo=MovimientoEpp.INGRESO, cantidad=1, talla='XL')
        with self.assertRaisesMessage(ValidationError, 'trabajador'):
            registrar_movimiento_epp(articulo=self.guantes, tipo=MovimientoEpp.ENTREGA, cantidad=1, talla='M')

    def test_devolucion_suma_y_baja_resta(self):
        registrar_movimiento_epp(articulo=self.guantes, tipo=MovimientoEpp.INGRESO, cantidad=3, talla='M')
        registrar_movimiento_epp(
            articulo=self.guantes, tipo=MovimientoEpp.DEVOLUCION, cantidad=1, talla='M', trabajador=self.trabajador,
        )
        registrar_movimiento_epp(articulo=self.guantes, tipo=MovimientoEpp.BAJA, cantidad=2, talla='M')
        self.assertEqual(StockEpp.objects.get(articulo=self.guantes, talla='M').cantidad, 2)

    def test_formulario_web_registra_la_entrega(self):
        registrar_movimiento_epp(articulo=self.guantes, tipo=MovimientoEpp.INGRESO, cantidad=4, talla='L')
        self.client.force_login(self.prevencionista)
        respuesta = self.client.post(reverse('prevencion:epp_movimiento'), {
            'tipo': MovimientoEpp.ENTREGA, 'articulo': self.guantes.pk, 'talla': 'L', 'cantidad': 1,
            'trabajador': self.trabajador.pk, 'fecha': '2026-11-26', 'motivo': 'Inicio de faena',
        })
        self.assertRedirects(respuesta, reverse('prevencion:epp_movimientos'), fetch_redirect_response=False)
        entrega = MovimientoEpp.objects.get(tipo=MovimientoEpp.ENTREGA)
        self.assertEqual(entrega.registrado_por, self.prevencionista)
        self.assertEqual(entrega.stock_resultante, 3)

    def test_formulario_web_muestra_error_sin_stock(self):
        self.client.force_login(self.prevencionista)
        respuesta = self.client.post(reverse('prevencion:epp_movimiento'), {
            'tipo': MovimientoEpp.ENTREGA, 'articulo': self.guantes.pk, 'talla': 'M', 'cantidad': 1,
            'trabajador': self.trabajador.pk, 'fecha': '2026-11-26',
        })
        self.assertEqual(respuesta.status_code, 200)
        self.assertContains(respuesta, 'No hay stock suficiente')
        self.assertFalse(MovimientoEpp.objects.exists())

    def test_no_se_quita_una_talla_con_stock(self):
        registrar_movimiento_epp(articulo=self.guantes, tipo=MovimientoEpp.INGRESO, cantidad=1, talla='L')
        form = ArticuloEppForm(instance=self.guantes, data={
            'nombre': self.guantes.nombre, 'categoria': 'MANOS', 'tallas': 'M', 'vida_util_meses': 6,
            'stock_minimo': 2, 'activo': True, 'unidad': 'par',
        })
        self.assertFalse(form.is_valid())
        self.assertIn('tallas', form.errors)

    def test_articulo_guarda_caracteristicas_del_listado(self):
        self.client.force_login(self.prevencionista)
        respuesta = self.client.post(reverse('prevencion:epp_crear'), {
            'nombre': 'Casco dieléctrico', 'categoria': 'CABEZA', 'unidad': 'unidad',
            'marca_modelo': '3M H-700', 'tallas': '', 'lote_codigo': 'Lote-45',
            'fecha_compra': '2026-01-10', 'cantidad_comprada': 20, 'proveedor': 'Seguridad Sur',
            'certificacion': 'NCh 461', 'fecha_certificacion': '2025-12-01',
            'fecha_vencimiento': '2026-12-01', 'observaciones': 'Factura 123',
            'fuente_listado': 'Planilla EPP 2026', 'stock_minimo': 2, 'activo': True,
        })
        self.assertRedirects(respuesta, reverse('prevencion:epp'), fetch_redirect_response=False)
        casco = ArticuloEpp.objects.get(nombre='Casco dieléctrico')
        self.assertEqual(casco.unidad, 'unidad')
        self.assertEqual(casco.lote_codigo, 'Lote-45')
        self.assertEqual(casco.proveedor, 'Seguridad Sur')
        self.assertEqual(casco.estado_vencimiento(hoy=date(2026, 11, 27))['codigo'], 'POR_VENCER')
        html = self.client.get(reverse('prevencion:epp')).content.decode()
        self.assertIn('Por vencer', html)
        self.assertIn('Seguridad Sur', html)

    def test_plantilla_e_importacion_por_planilla(self):
        from openpyxl import Workbook, load_workbook
        self.client.force_login(self.prevencionista)
        plantilla = self.client.get(reverse('prevencion:epp_plantilla'))
        self.assertEqual(plantilla.status_code, 200)
        self.assertIn('spreadsheetml', plantilla['Content-Type'])
        wb = load_workbook(io.BytesIO(plantilla.content))
        headers = [c.value for c in wb.active[1]]
        self.assertIn('EPP / accesorio de protección', headers)
        self.assertIn('Categoría', headers)

        libro = Workbook()
        hoja = libro.active
        hoja.append(headers)
        hoja.append([
            'Manos', 'Guantes nitrilo', 'par', 'Ansell', 'L-9',
            '10-01-2026', 12, 'Proveedor X', 'EN 374', '01-12-2025',
            '01-12-2027', '', 'OC 55', 'Planilla prueba',
        ])
        hoja.append(['Categoria inventada', 'Sin categoria valida', '', '', '', '', '', '', '', '', '', '', '', ''])
        buffer = io.BytesIO()
        libro.save(buffer)
        buffer.seek(0)
        respuesta = self.client.post(reverse('prevencion:epp_importar'), {
            'archivo': SimpleUploadedFile(
                'epp.xlsx', buffer.getvalue(),
                content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
            ),
            'fuente_listado': 'Respaldo',
        })
        self.assertEqual(respuesta.status_code, 200)
        articulo = ArticuloEpp.objects.get(nombre='Guantes nitrilo')
        self.assertEqual(articulo.categoria, 'MANOS')
        self.assertEqual(articulo.proveedor, 'Proveedor X')
        self.assertEqual(StockEpp.objects.get(articulo=articulo, talla='').cantidad, 12)
        self.assertEqual(MovimientoEpp.objects.filter(articulo=articulo, tipo='INGRESO').count(), 1)
        self.assertContains(respuesta, '1 creados')
        self.assertContains(respuesta, 'con error')

    def test_sumar_meses_respeta_fin_de_mes(self):
        self.assertEqual(sumar_meses(date(2026, 1, 31), 1), date(2026, 2, 28))
        self.assertEqual(sumar_meses(date(2026, 11, 15), 14), date(2028, 1, 15))

    def test_inventario_se_agrupa_por_categoria(self):
        ArticuloEpp.objects.create(nombre='Casco', categoria='CABEZA')
        ArticuloEpp.objects.create(nombre='Guantes', categoria='MANOS')
        ArticuloEpp.objects.create(nombre='Arnés', categoria='CAIDAS')
        self.client.force_login(self.prevencionista)
        html = self.client.get(reverse('prevencion:epp')).content.decode()
        for nombre in ('Cabeza', 'Calzado', 'Manos', 'Protección contra caídas',
                       'Protección solar', 'Protección visual', 'Vestuario de protección'):
            self.assertIn(nombre, html)
        self.assertLess(html.index('Cabeza'), html.index('Manos'))
        self.assertLess(html.index('Casco'), html.index('Guantes'))
        filtrado = self.client.get(reverse('prevencion:epp'), {'categoria': 'MANOS'}).content.decode()
        self.assertIn('Guantes', filtrado)
        self.assertNotIn('Casco', filtrado)
        self.assertIn('id="cat-MANOS"', filtrado)
        self.assertNotIn('id="cat-CABEZA"', filtrado)
        self.assertNotIn('id="cat-SOLAR"', filtrado)


class AlertasPrevencionTests(TestCase):
    def setUp(self):
        cache.clear()
        self.hoy = timezone.localdate()
        self.trabajador = crear_usuario('TECNICO', 3)

    def test_documentos_vencidos_y_por_vencer(self):
        Vehiculo.objects.create(
            patente='AB-CD 12', marca='Toyota', modelo='Hilux',
            revision_tecnica_vence=self.hoy - timedelta(days=1),
            soap_vence=self.hoy + timedelta(days=10),
            seguro_vence=self.hoy + timedelta(days=90),
        )
        Vehiculo.objects.create(patente='ZZZZ99', estado='DADO_DE_BAJA', soap_vence=self.hoy - timedelta(days=5))
        FichaPersonal.objects.create(usuario=self.trabajador, licencia_vence=self.hoy + timedelta(days=3))
        alertas = alertas_documentos()
        self.assertEqual(len(alertas), 3)
        self.assertTrue(alertas[0]['vencido'])
        self.assertEqual({a['tipo'] for a in alertas}, {'Vehículo', 'Personal'})

    def test_stock_bajo_incluye_tallas_sin_registro(self):
        articulo = ArticuloEpp.objects.create(nombre='Zapato de seguridad', tallas='40, 41', stock_minimo=1)
        registrar_movimiento_epp(articulo=articulo, tipo=MovimientoEpp.INGRESO, cantidad=5, talla='40')
        self.assertEqual([(f['talla'], f['cantidad']) for f in stock_bajo()], [('41', 0)])

    def test_reposicion_usa_la_ultima_entrega(self):
        casco = ArticuloEpp.objects.create(nombre='Casco', vida_util_meses=1)
        registrar_movimiento_epp(articulo=casco, tipo=MovimientoEpp.INGRESO, cantidad=2)
        registrar_movimiento_epp(
            articulo=casco, tipo=MovimientoEpp.ENTREGA, cantidad=1, trabajador=self.trabajador,
            fecha=self.hoy - timedelta(days=60),
        )
        self.assertEqual(len(reposiciones_pendientes()), 1)
        registrar_movimiento_epp(
            articulo=casco, tipo=MovimientoEpp.ENTREGA, cantidad=1, trabajador=self.trabajador, fecha=self.hoy,
        )
        self.assertEqual(reposiciones_pendientes(), [])

    def test_contador_del_menu(self):
        Vehiculo.objects.create(patente='BBBB22', soap_vence=self.hoy - timedelta(days=1))
        ArticuloEpp.objects.create(nombre='Lentes', categoria='VISUAL', stock_minimo=1)
        self.assertEqual(contador_alertas(), 2)


def imagen_png(nombre='frente.png'):
    from PIL import Image
    contenido = io.BytesIO()
    Image.new('RGB', (8, 6), (200, 30, 30)).save(contenido, format='PNG')
    return SimpleUploadedFile(nombre, contenido.getvalue(), content_type='image/png')


class VehiculoHomologacionTests(TestCase):
    def setUp(self):
        cache.clear()
        self.hoy = timezone.localdate()

    def _form(self, **extra):
        datos = {'patente': 'HHJJ11', 'tipo': 'CAMIONETA', 'estado': 'OPERATIVO'}
        datos.update(extra)
        return VehiculoForm(data=datos)

    def test_sin_homologar_exige_revision_tecnica(self):
        form = self._form()
        self.assertFalse(form.is_valid())
        self.assertIn('revision_tecnica_vence', form.errors)
        self.assertTrue(self._form(revision_tecnica_vence='2027-03-01').is_valid())

    def test_homologado_exige_vencimiento_de_homologacion(self):
        form = self._form(homologado='on')
        self.assertFalse(form.is_valid())
        self.assertIn('homologacion_vence', form.errors)
        self.assertNotIn('revision_tecnica_vence', form.errors)
        self.assertTrue(self._form(homologado='on', homologacion_vence='2028-01-01').is_valid())

    def test_alertas_distinguen_homologacion_revision_y_gases(self):
        Vehiculo.objects.create(
            patente='NUEV01', homologado=True,
            homologacion_vence=self.hoy + timedelta(days=5),
            revision_tecnica_vence=self.hoy - timedelta(days=100),
            gases_vence=self.hoy + timedelta(days=7),
        )
        Vehiculo.objects.create(patente='USAD01', revision_tecnica_vence=self.hoy + timedelta(days=2))
        documentos = sorted((a['objeto'][:6], a['documento']) for a in alertas_documentos())
        self.assertEqual(documentos, [
            ('NUEV01', 'Emisión de gases'), ('NUEV01', 'Homologación'), ('USAD01', 'Revisión técnica'),
        ])


class VehiculoImplementosTests(TestCase):
    def setUp(self):
        cache.clear()
        self.hoy = timezone.localdate()

    def _datos(self, **extra):
        datos = {clave: 1 for clave, _ in Vehiculo.IMPLEMENTOS}
        datos.update(extra)
        return datos

    def test_crear_vehiculo_lleva_al_paso_de_implementos(self):
        self.client.force_login(crear_usuario('PREVENCIONISTA', 8))
        respuesta = self.client.post(reverse('prevencion:vehiculo_crear'), {
            'patente': 'PASO22', 'tipo': 'CAMIONETA', 'estado': 'OPERATIVO', 'revision_tecnica_vence': '2027-05-01',
        })
        vehiculo = Vehiculo.objects.get(patente='PASO22')
        self.assertEqual(vehiculo.implementos, {})
        url = reverse('prevencion:vehiculo_implementos', args=[vehiculo.pk])
        self.assertRedirects(respuesta, url, fetch_redirect_response=False)
        self.assertNotContains(self.client.get(reverse('prevencion:vehiculo_crear')), 'name="conos"')

        respuesta = self.client.post(url, self._datos(conos=4, neumatico_repuesto=0, extintor_vence='2027-02-10'))
        self.assertRedirects(respuesta, reverse('prevencion:vehiculo_detalle', args=[vehiculo.pk]),
                             fetch_redirect_response=False)
        vehiculo.refresh_from_db()
        self.assertEqual(vehiculo.cantidad_implemento('conos'), 4)
        self.assertEqual(vehiculo.implementos_faltantes(), ['Neumático de repuesto'])
        self.assertEqual(vehiculo.extintor_vence(), date(2027, 2, 10))
        self.assertEqual(ImplementosVehiculoForm(vehiculo=vehiculo)['conos'].value(), 4)

    def test_editar_datos_no_borra_los_implementos(self):
        vehiculo = Vehiculo.objects.create(patente='KEEP22', revision_tecnica_vence=date(2027, 5, 1),
                                           implementos={'conos': 3})
        form = VehiculoForm(instance=vehiculo, data={
            'patente': 'KEEP22', 'tipo': 'CAMIONETA', 'estado': 'OPERATIVO', 'revision_tecnica_vence': '2027-06-01',
        })
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.save().implementos, {'conos': 3})

    def test_extintor_exige_fecha_y_sin_extintor_no_la_guarda(self):
        vehiculo = Vehiculo.objects.create(patente='EXTF22')
        form = ImplementosVehiculoForm(self._datos(), vehiculo=vehiculo)
        self.assertFalse(form.is_valid())
        self.assertIn('extintor_vence', form.errors)
        form = ImplementosVehiculoForm(self._datos(extintor=0, extintor_vence='2027-02-10'), vehiculo=vehiculo)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertNotIn('extintor_vence', form.save().implementos)

    def test_extintor_por_vencer_genera_alerta(self):
        Vehiculo.objects.create(
            patente='EXTI11', revision_tecnica_vence=self.hoy + timedelta(days=200),
            implementos={'extintor': 1, 'extintor_vence': (self.hoy + timedelta(days=4)).isoformat()},
        )
        self.assertEqual([a['documento'] for a in alertas_documentos()], ['Extintor'])

    def test_listado_muestra_faltantes(self):
        Vehiculo.objects.create(patente='LIST11', implementos={'conos': 2})
        self.client.force_login(crear_usuario('PREVENCIONISTA', 7))
        respuesta = self.client.get(reverse('prevencion:vehiculos'))
        self.assertContains(respuesta, 'Faltan 10')


class HistorialVehiculoTests(TestCase):
    def setUp(self):
        cache.clear()
        self.prevencionista = crear_usuario('PREVENCIONISTA', 11)
        self.conductor = crear_usuario('TECNICO', 12)
        self.vehiculo = Vehiculo.objects.create(patente='HIST11', kilometraje=1000,
                                                revision_tecnica_vence=date(2026, 12, 1))
        self.client.force_login(self.prevencionista)

    def _registrar(self, **datos):
        return self.client.post(reverse('prevencion:vehiculo_historial_nuevo', args=[self.vehiculo.pk]), datos)

    def test_mantencion_envio_y_devolucion(self):
        respuesta = self._registrar(tipo='MANTENCION', fecha='2026-11-20', kilometraje=1500,
                                    detalle='Ruido en frenos, taller Pérez')
        self.assertRedirects(respuesta, reverse('prevencion:vehiculo_detalle', args=[self.vehiculo.pk]),
                             fetch_redirect_response=False)
        self.vehiculo.refresh_from_db()
        self.assertEqual(self.vehiculo.estado, 'EN_MANTENCION')
        self.assertEqual(self.vehiculo.kilometraje, 1500)
        registro = HistorialVehiculo.objects.get(tipo='MANTENCION')
        self.assertTrue(registro.mantencion_abierta)

        otra = self._registrar(tipo='MANTENCION', fecha='2026-11-21', detalle='Otra')
        self.assertContains(otra, 'ya está en mantención')

        url = reverse('prevencion:vehiculo_mantencion_devolver', args=[self.vehiculo.pk, registro.pk])
        self.assertContains(self.client.post(url, {'fecha': '2026-11-19'}), 'no puede ser anterior')
        self.client.post(url, {'fecha': '2026-11-25', 'nota': 'Cambio de pastillas'})
        registro.refresh_from_db()
        self.vehiculo.refresh_from_db()
        self.assertEqual(registro.fecha_termino, date(2026, 11, 25))
        self.assertEqual(registro.dias_mantencion, 5)
        self.assertEqual(self.vehiculo.estado, 'OPERATIVO')

    def test_revision_exige_resultado_y_la_aprobada_actualiza_vencimiento(self):
        self.assertContains(self._registrar(tipo='REVISION', fecha='2026-11-26'), 'aprobada o rechazada')
        self._registrar(tipo='REVISION', fecha='2026-11-26', resultado='RECHAZADA', detalle='Luces')
        self.vehiculo.refresh_from_db()
        self.assertEqual(self.vehiculo.revision_tecnica_vence, date(2026, 12, 1))
        self._registrar(tipo='REVISION', fecha='2026-11-28', resultado='APROBADA', revision_vence='2027-11-28')
        self.vehiculo.refresh_from_db()
        self.assertEqual(self.vehiculo.revision_tecnica_vence, date(2027, 11, 28))
        self.assertEqual(
            list(self.vehiculo.historial.values_list('resultado', flat=True)), ['APROBADA', 'RECHAZADA'],
        )

    def test_asignacion_cambia_conductor_y_editar_tambien_queda_en_historial(self):
        self._registrar(tipo='ASIGNACION', fecha='2026-11-26', conductor=self.conductor.pk)
        self.vehiculo.refresh_from_db()
        self.assertEqual(self.vehiculo.conductor, self.conductor)
        self.client.post(reverse('prevencion:vehiculo_editar', args=[self.vehiculo.pk]), {
            'patente': 'HIST11', 'tipo': 'CAMIONETA', 'estado': 'OPERATIVO', 'revision_tecnica_vence': '2026-12-01',
        })
        asignaciones = list(self.vehiculo.historial.filter(tipo='ASIGNACION').values_list('conductor', flat=True))
        self.assertEqual(asignaciones, [None, self.conductor.pk])

    def test_incidencia_exige_responsable_detalle_y_permite_fotos(self):
        self.assertContains(self._registrar(tipo='INCIDENCIA', fecha='2026-11-26', conductor=self.conductor.pk),
                            'Describe lo ocurrido')
        self.assertContains(self._registrar(tipo='INCIDENCIA', fecha='2026-11-26', detalle='Sin responsable'),
                            'responsable')
        respuesta = self.client.post(
            reverse('prevencion:vehiculo_historial_nuevo', args=[self.vehiculo.pk]),
            {
                'tipo': 'INCIDENCIA', 'fecha': '2026-11-26', 'conductor': self.conductor.pk,
                'detalle': 'Golpe en puerta trasera', 'foto_1': imagen_png('golpe.png'),
            },
        )
        self.assertRedirects(respuesta, reverse('prevencion:vehiculo_detalle', args=[self.vehiculo.pk]),
                             fetch_redirect_response=False)
        registro = HistorialVehiculo.objects.get(tipo='INCIDENCIA')
        self.assertEqual(registro.conductor, self.conductor)
        self.assertTrue(registro.foto_1)
        html = self.client.get(reverse('prevencion:vehiculo_detalle', args=[self.vehiculo.pk])).content.decode()
        self.assertIn('Golpe en puerta trasera', html)
        self.assertIn('Responsable: persona_12', html)
        foto_url = reverse('prevencion:vehiculo_historial_foto', args=[self.vehiculo.pk, registro.pk, 'foto_1'])
        self.assertIn(foto_url, html)
        foto = self.client.get(foto_url)
        self.assertEqual(foto.status_code, 200)
        foto.close()


class VehiculoFotosTests(TestCase):
    def setUp(self):
        cache.clear()
        self.media = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.media, ignore_errors=True)
        ajuste = override_settings(MEDIA_ROOT=self.media)
        ajuste.enable()
        self.addCleanup(ajuste.disable)
        self.prevencionista = crear_usuario('PREVENCIONISTA', 1)
        self.tecnico = crear_usuario('TECNICO', 2)
        self.vehiculo = Vehiculo.objects.create(patente='FOTO11', revision_tecnica_vence=date(2027, 5, 1))

    def _editar(self, **archivos):
        datos = {
            'patente': 'FOTO11', 'tipo': 'CAMIONETA', 'estado': 'OPERATIVO',
            'revision_tecnica_vence': '2027-05-01',
        }
        datos.update(archivos)
        return self.client.post(reverse('prevencion:vehiculo_editar', args=[self.vehiculo.pk]), datos)

    def test_sube_reemplaza_y_quita_fotos(self):
        self.client.force_login(self.prevencionista)
        self.assertEqual(self._editar(foto_frente=imagen_png(), foto_trasera=imagen_png('atras.png')).status_code, 302)
        self.vehiculo.refresh_from_db()
        primera = self.vehiculo.foto_frente.name
        self.assertTrue(primera.startswith('prevencion/vehiculos/FOTO11/'))
        self.assertTrue(os.path.exists(os.path.join(self.media, primera)))

        self._editar(foto_frente=imagen_png('otra.png'))
        self.vehiculo.refresh_from_db()
        self.assertNotEqual(self.vehiculo.foto_frente.name, primera)
        self.assertFalse(os.path.exists(os.path.join(self.media, primera)))
        self.assertTrue(self.vehiculo.foto_trasera)

        self._editar(**{'foto_trasera-clear': 'on'})
        self.vehiculo.refresh_from_db()
        self.assertFalse(self.vehiculo.foto_trasera)

    def test_rechaza_archivos_que_no_son_imagen(self):
        self.client.force_login(self.prevencionista)
        falso = SimpleUploadedFile('frente.jpg', b'no soy una imagen', content_type='image/jpeg')
        respuesta = self._editar(foto_frente=falso)
        self.assertEqual(respuesta.status_code, 200)
        self.assertContains(respuesta, 'no es una imagen válida')
        pdf = SimpleUploadedFile('frente.pdf', b'%PDF-1.4', content_type='application/pdf')
        self.assertContains(self._editar(foto_frente=pdf), 'JPG, PNG o WEBP')
        self.vehiculo.refresh_from_db()
        self.assertFalse(self.vehiculo.foto_frente)

    def test_ficha_muestra_datos_documentos_fotos_e_implementos(self):
        self.client.force_login(self.prevencionista)
        self._editar(foto_frente=imagen_png())
        self.vehiculo.refresh_from_db()
        self.vehiculo.implementos = {'conos': 3, 'extintor': 1, 'extintor_vence': '2027-01-15'}
        self.vehiculo.save(update_fields=['implementos'])
        respuesta = self.client.get(reverse('prevencion:vehiculo_detalle', args=[self.vehiculo.pk]))
        self.assertEqual(respuesta.status_code, 200)
        html = respuesta.content.decode()
        self.assertIn(reverse('prevencion:vehiculo_foto', args=[self.vehiculo.pk, 'foto_frente']), html)
        self.assertEqual(html.count('Sin foto'), 3)
        self.assertIn('Revisión técnica', html)
        self.assertIn('15-01-2027', html)
        self.assertIn('2 de 11', html)
        self.assertEqual(html.count('>Falta<'), 9)

    def test_foto_solo_la_ven_roles_de_prevencion(self):
        self.client.force_login(self.prevencionista)
        self._editar(foto_frente=imagen_png())
        url = reverse('prevencion:vehiculo_foto', args=[self.vehiculo.pk, 'foto_frente'])
        respuesta = self.client.get(url)
        self.assertEqual(respuesta.status_code, 200)
        self.assertEqual(respuesta['Content-Type'], 'image/png')
        respuesta.close()
        self.assertEqual(
            self.client.get(reverse('prevencion:vehiculo_foto', args=[self.vehiculo.pk, 'patente'])).status_code, 404,
        )
        self.client.force_login(self.tecnico)
        self.assertNotEqual(self.client.get(url).status_code, 200)


class VehiculoTests(TestCase):
    def test_patente_se_normaliza_y_no_se_repite(self):
        Vehiculo.objects.create(patente='ab-cd 12')
        self.assertTrue(Vehiculo.objects.filter(patente='ABCD12').exists())
        form = VehiculoForm(data={'patente': 'ABCD-12', 'tipo': 'CAMIONETA', 'estado': 'OPERATIVO'})
        self.assertFalse(form.is_valid())
        self.assertIn('patente', form.errors)

    def test_patente_incompleta(self):
        form = VehiculoForm(data={'patente': 'AB1', 'tipo': 'CAMIONETA', 'estado': 'OPERATIVO'})
        self.assertFalse(form.is_valid())
        self.assertIn('Escribe la patente completa', form.errors['patente'][0])
