from datetime import date
from io import BytesIO

import openpyxl
from django.test import TestCase

from clientes.models import Cliente
from importaciones.models import ImportacionExcel
from importaciones.utils import (
	HEADERS_PLANTILLA_INVENTARIO,
	generar_plantilla_inventario,
	importar_clientes_excel,
	importar_equipos_excel,
	tutorial_importacion_inventario,
	_TUTORIAL_INVENTARIO,
)
from inventario.models import Medidor, Modem, MovimientoInventario, SimCard, Ubicacion
from usuarios.models import Usuario


class ImportacionEquiposIncrementalTests(TestCase):
	def setUp(self):
		self.usuario = Usuario.objects.create_user(
			rut='23232323-3',
			email='import_equipos@delco.cl',
			password='admin1234',
			nombre='Import',
			apellido='Equipos',
			nombre_interno='import_equipos',
			rol='ADMIN',
			is_active=True,
			is_staff=True,
		)
		Cliente.objects.create(numero_cliente='5001', direccion='Calle 1', comuna='Santiago', activo=True)

	HEADERS = ['FECHA DE RECEPCION', 'SKU', 'MARCA', 'Serie', 'MODULO', 'CLIENTE', 'PROYECTO']

	def _excel(self, rows, headers=None, titulo='Medidores'):
		wb = openpyxl.Workbook()
		ws = wb.active
		ws.title = titulo
		ws.append(headers or self.HEADERS)
		for row in rows:
			ws.append(row)
		buffer = BytesIO()
		wb.save(buffer)
		buffer.seek(0)
		buffer.name = 'medidores.xlsx'
		return buffer

	def _importar(self, rows, **kwargs):
		return importar_equipos_excel(self._excel(rows), self.usuario, 'MEDIDORES', **kwargs)

	FILAS = [
		['2026-11-25', 'SKU-1', 'ELSTER', 'M-001', 'SI', '5001', 'PROY A'],
		['2026-11-25', 'SKU-1', 'ELSTER', 'M-002', 'NO', '', ''],
	]

	def test_resubir_mismo_archivo_no_cambia_nada_ni_duplica_movimientos(self):
		primera = self._importar(self.FILAS)
		self.assertEqual((primera.creadas, primera.actualizadas, primera.fallidas), (2, 0, 0))
		movimientos = MovimientoInventario.objects.count()

		segunda = self._importar(self.FILAS)
		self.assertEqual((segunda.creadas, segunda.actualizadas, segunda.sin_cambios), (0, 0, 2))
		self.assertEqual(MovimientoInventario.objects.count(), movimientos)
		self.assertEqual(Medidor.objects.count(), 2)

	def test_archivo_con_mas_filas_solo_agrega_las_nuevas(self):
		self._importar(self.FILAS[:1])
		resultado = self._importar(self.FILAS)
		self.assertEqual((resultado.creadas, resultado.sin_cambios), (1, 1))
		self.assertEqual(Medidor.objects.count(), 2)

	def test_fila_modificada_se_actualiza_y_reporta_el_campo(self):
		self._importar(self.FILAS)
		cambiadas = [list(self.FILAS[0]), list(self.FILAS[1])]
		cambiadas[0][2] = 'LANDIS'
		resultado = self._importar(cambiadas)
		self.assertEqual((resultado.actualizadas, resultado.sin_cambios), (1, 1))
		self.assertEqual(resultado.ejemplos['actualizar'][0]['campos'], ['marca'])
		self.assertEqual(Medidor.objects.get(serie='M-001').marca, 'LANDIS')

	def test_cliente_inexistente_se_guarda_como_texto_con_advertencia(self):
		clientes = Cliente.objects.count()
		resultado = self._importar([['2026-11-25', 'SKU-1', 'ELSTER', 'M-009', 'SI', '999999', '']])
		self.assertEqual((resultado.creadas, resultado.fallidas, resultado.con_advertencia), (1, 0, 1))
		self.assertIn('no existe', resultado.advertencias_detalle[0]['motivo'])
		self.assertEqual(Cliente.objects.count(), clientes)
		medidor = Medidor.objects.get(serie='M-009')
		self.assertEqual((medidor.cliente, medidor.cliente_otro), (None, '999999'))
		self.assertEqual(
			medidor.advertencia_importacion,
			'Cliente: el número 999999 no existe en Clientes. Elige el cliente correcto o créalo en Clientes.',
		)

	def test_sin_problemas_no_deja_advertencia(self):
		resultado = self._importar(self.FILAS)
		self.assertEqual(resultado.con_advertencia, 0)
		self.assertFalse(Medidor.objects.exclude(advertencia_importacion='').exists())

	def test_advertencia_aprobada_no_se_reabre_al_resubir(self):
		filas = [['2026-11-25', 'SKU-1', 'ELSTER', 'M-009', 'SI', '999999', '']]
		self._importar(filas)
		Medidor.objects.filter(serie='M-009').update(advertencia_importacion='')
		resultado = self._importar(filas)
		self.assertEqual((resultado.sin_cambios, resultado.con_advertencia), (1, 0))
		self.assertEqual(Medidor.objects.get(serie='M-009').advertencia_importacion, '')

	def test_advertencia_pendiente_se_refresca_al_resubir(self):
		filas = [['2026-11-25', 'SKU-1', 'ELSTER', 'M-014', 'SI', '999999', '']]
		self._importar(filas)
		Medidor.objects.filter(serie='M-014').update(advertencia_importacion='Cliente: texto antiguo')
		resultado = self._importar(filas)
		self.assertEqual(resultado.sin_cambios, 1)
		self.assertIn('el número 999999 no existe', Medidor.objects.get(serie='M-014').advertencia_importacion)

	def test_correcciones_de_la_vista_previa_se_aplican(self):
		filas = [['2026-11-25', '', 'ELSTER', 'M-012', 'QUIZAS', '', '']]
		previa = self._importar(filas, simular=True)
		campos = {c['columna']: c['col'] for c in previa.advertencias_detalle[0]['campos']}
		self.assertEqual(set(campos), {'SKU', 'Módulo'})
		resultado = self._importar(filas, correcciones={'2': {str(campos['SKU']): 'SKU-9', str(campos['Módulo']): 'NO'}})
		self.assertEqual((resultado.creadas, resultado.con_advertencia), (1, 0))
		medidor = Medidor.objects.get(serie='M-012')
		self.assertEqual((medidor.sku, medidor.modulo, medidor.advertencia_importacion), ('SKU-9', False, ''))

	def test_vista_previa_no_guarda_nada(self):
		resultado = self._importar(self.FILAS, simular=True)
		self.assertEqual(resultado.creadas, 2)
		self.assertEqual(Medidor.objects.count(), 0)
		self.assertEqual(ImportacionExcel.objects.count(), 0)
		self.assertEqual(MovimientoInventario.objects.count(), 0)

	def test_vista_previa_y_confirmacion_por_la_web(self):
		from django.urls import reverse

		self.client.force_login(self.usuario)
		url = reverse('inventario_importar')
		filas = self.FILAS + [['2026-11-25', 'SKU-1', 'ELSTER', '', 'SI', '', '']]
		contenido = self._excel(filas).getvalue()

		def archivo():
			buffer = BytesIO(contenido)
			buffer.name = 'medidores.xlsx'
			return buffer

		previa = self.client.post(url, {'tipo': 'medidor', 'modo': 'previsualizar', 'archivo': archivo()}).json()
		self.assertTrue(previa['preview'])
		self.assertEqual((previa['creadas'], previa['fallidas']), (2, 1))
		self.assertEqual(previa['errores'][0]['fila'], 4)
		self.assertEqual(previa['errores'][0]['campos'][0]['columna'], 'Serie')
		self.assertEqual(Medidor.objects.count(), 0)

		otro = self.client.post(url, {
			'tipo': 'medidor', 'modo': 'confirmar', 'firma': previa['firma'],
			'archivo': self._excel(self.FILAS[:1]),
		}).json()
		self.assertFalse(otro['success'])
		self.assertEqual(Medidor.objects.count(), 0)

		final = self.client.post(url, {
			'tipo': 'medidor', 'modo': 'confirmar', 'firma': previa['firma'], 'archivo': archivo(),
		}).json()
		self.assertTrue(final['success'])
		self.assertEqual((final['creadas'], final['fallidas']), (2, 1))
		self.assertEqual(Medidor.objects.count(), 2)

		excel = self.client.get(reverse('importacion_errores_excel', args=[final['importacion_id']]))
		self.assertEqual(excel.status_code, 200)
		hoja = openpyxl.load_workbook(BytesIO(excel.content)).active
		self.assertEqual([c.value for c in hoja[1]][:2], ['Fila', 'Motivo'])
		self.assertEqual(hoja.cell(row=2, column=1).value, 4)

	def test_por_verificar_se_filtra_corrige_y_aprueba(self):
		from django.contrib.messages.storage.fallback import FallbackStorage
		from django.contrib.sessions.backends.db import SessionStore
		from django.test import RequestFactory
		from django.urls import reverse
		from web.views import inventario_list_view

		self._importar([['2026-11-25', '', 'ELSTER', 'M-040', 'SI', '999999', ''], self.FILAS[0]])
		medidor = Medidor.objects.get(serie='M-040')
		self.client.force_login(self.usuario)

		# RequestFactory: el cliente de pruebas no puede copiar el contexto de plantilla en Python 3.14.
		peticion = RequestFactory().get(reverse('inventario_list'), {'tipo': 'medidor', 'por_verificar': '1'})
		peticion.user = self.usuario
		peticion.session = SessionStore()
		peticion._messages = FallbackStorage(peticion)
		html = inventario_list_view(peticion).content.decode()
		self.assertIn('Por verificar: 1', html)
		self.assertIn('Qué corregir:', html)
		self.assertIn('SKU: venía vacío en el Excel. Ingrésalo.<br>Cliente: el número 999999 no existe', html)
		self.assertIn('M-040', html)
		self.assertNotIn('M-001', html)

		url = reverse('inventario_modificar', args=[medidor.pk])
		datos = {'tipo': 'medidor', 'tipo_medidor': 'DIRECTO', 'cliente': 'OTRO', 'cliente_otro': '999999'}
		malo = self.client.post(url, {**datos, 'planilla_modulo': 'QUIZAS', 'aprobar_advertencia': '1'})
		self.assertEqual(malo.status_code, 400)
		self.assertNotEqual(Medidor.objects.get(pk=medidor.pk).advertencia_importacion, '')

		ok = self.client.post(url, {**datos, 'planilla_sku': 'SKU-40', 'planilla_modulo': 'NO', 'aprobar_advertencia': '1'}).json()
		self.assertTrue(ok['success'])
		medidor.refresh_from_db()
		self.assertEqual((medidor.sku, medidor.modulo, medidor.advertencia_importacion), ('SKU-40', False, ''))
		self.assertTrue(MovimientoInventario.objects.filter(observacion__icontains='aprobada').exists())

	def test_lista_carga_por_bloques_al_hacer_scroll(self):
		import json

		from django.contrib.messages.storage.fallback import FallbackStorage
		from django.contrib.sessions.backends.db import SessionStore
		from django.test import RequestFactory
		from web.views import inventario_list_view

		self._importar([['2026-11-25', 'SKU-1', 'ELSTER', f'M-{n:03d}', 'SI', '', ''] for n in range(100, 112)])

		def pedir(**params):
			peticion = RequestFactory().get('/inventario/', {'tipo': 'medidor', 'per_page': '10', **params})
			peticion.user = self.usuario
			peticion.session = SessionStore()
			peticion._messages = FallbackStorage(peticion)
			return inventario_list_view(peticion)

		html = pedir().content.decode()
		self.assertIn('id="inventarioSentinela"', html)
		self.assertIn('data-siguiente="2"', html)
		self.assertNotIn('Paginación inventario', html)

		bloque = json.loads(pedir(page='2', parcial='filas').content)
		self.assertEqual((bloque['has_next'], bloque['hasta']), (False, 12))
		self.assertIn('M-110', bloque['html'])
		self.assertIn('M-111', bloque['html'])
		self.assertNotIn('M-100', bloque['html'])
		self.assertNotIn('<html', bloque['html'])

		rapida = json.loads(pedir(buscar='m-10 elster', page='1', parcial='filas').content)
		self.assertEqual((rapida['total'], rapida['has_next']), (10, False))
		self.assertIn('M-109', rapida['html'])
		self.assertNotIn('M-110', rapida['html'])
		self.assertEqual(json.loads(pedir(buscar='m-10 otra', parcial='filas').content)['total'], 0)
		self.assertIn('value="m-111"', pedir(buscar='m-111').content.decode())

	def test_resubir_no_devuelve_a_bodega_un_equipo_movido(self):
		self._importar(self.FILAS)
		terreno = Ubicacion.objects.create(tipo='BODEGA_DELCO', nombre='Terreno Cliente')
		Medidor.objects.filter(serie='M-001').update(ubicacion_actual=terreno)
		resultado = self._importar(self.FILAS)
		self.assertEqual(resultado.sin_cambios, 2)
		self.assertEqual(Medidor.objects.get(serie='M-001').ubicacion_actual, terreno)

	def test_medidor_guarda_formato_y_tipo_directo_por_defecto(self):
		self._importar(self.FILAS)
		medidor = Medidor.objects.get(serie='M-001')
		self.assertEqual((medidor.sku, medidor.marca, medidor.modulo), ('SKU-1', 'ELSTER', True))
		self.assertEqual((medidor.proyecto, medidor.tipo_medidor), ('PROY A', 'DIRECTO'))
		self.assertIs(Medidor.objects.get(serie='M-002').modulo, False)

	def test_falta_dato_obligatorio_o_modulo_invalido_queda_con_advertencia(self):
		resultado = self._importar([
			['2026-11-25', '', 'ELSTER', 'M-010', 'SI', '', ''],
			['2026-11-25', 'SKU-1', 'ELSTER', 'M-011', 'QUIZAS', '', ''],
			['2026-11-25', 'SKU-1', 'ELSTER', '', 'SI', '', ''],
		])
		self.assertEqual((resultado.creadas, resultado.fallidas, resultado.con_advertencia), (2, 1, 2))
		self.assertEqual(resultado.advertencias_detalle[0]['motivo'], 'SKU: venía vacío en el Excel. Ingrésalo.')
		self.assertEqual(resultado.advertencias_detalle[1]['motivo'], 'Módulo: "QUIZAS" no es válido. Indica SI o NO.')
		self.assertIn('Falta Serie', resultado.errores_detalle[0]['motivo'])
		self.assertIsNone(Medidor.objects.get(serie='M-011').modulo)

	def test_varios_problemas_quedan_uno_por_linea(self):
		self._importar([['31-02-2026', '', 'ELSTER', 'M-013', 'SI', '999999', '']])
		lineas = Medidor.objects.get(serie='M-013').advertencia_importacion.split('\n')
		self.assertEqual([l.split(':')[0] for l in lineas], ['SKU', 'Fecha de recepción', 'Cliente'])
		self.assertIn('"31-02-2026" no es una fecha válida', lineas[1])

	def test_falta_columna_obligatoria_rechaza_el_archivo(self):
		archivo = self._excel(
			[['2026-11-25', 'ELSTER', 'M-020', 'SI']],
			headers=['FECHA DE RECEPCION', 'MARCA', 'Serie', 'MODULO'],
		)
		resultado = importar_equipos_excel(archivo, self.usuario, 'MEDIDORES')
		self.assertEqual(resultado.estado, 'ERROR')
		self.assertIn('SKU', resultado.observaciones)
		self.assertFalse(Medidor.objects.exists())

	def test_complementario_vacio_no_borra_lo_guardado(self):
		archivo = self._excel(
			[['SKU-1', 'ELSTER', 'M-030', 'SI', 'INDIRECTO', 'PROY A']],
			headers=['SKU', 'MARCA', 'Serie', 'MODULO', 'Tipo Medidor', 'PROYECTO'],
		)
		importar_equipos_excel(archivo, self.usuario, 'MEDIDORES')
		resultado = self._importar([['', 'SKU-1', 'ELSTER', 'M-030', 'SI', '', '']])
		self.assertEqual((resultado.actualizadas, resultado.sin_cambios), (0, 1))
		medidor = Medidor.objects.get(serie='M-030')
		self.assertEqual((medidor.proyecto, medidor.tipo_medidor), ('PROY A', 'INDIRECTO'))


class ImportacionFormatosSimModemTests(TestCase):
	def setUp(self):
		self.usuario = Usuario.objects.create_user(
			rut='24242424-4',
			email='import_formatos@delco.cl',
			password='admin1234',
			nombre='Import',
			apellido='Formatos',
			nombre_interno='import_formatos',
			rol='ADMIN',
			is_active=True,
			is_staff=True,
		)

	def _importar(self, tipo, rows):
		wb = openpyxl.Workbook()
		ws = wb.active
		ws.append(HEADERS_PLANTILLA_INVENTARIO[tipo])
		for row in rows:
			ws.append(row)
		buffer = BytesIO()
		wb.save(buffer)
		buffer.seek(0)
		buffer.name = f'{tipo}.xlsx'
		return importar_equipos_excel(buffer, self.usuario, tipo)

	def test_sim_obligatorios_y_campos_nuevos(self):
		resultado = self._importar('SIM', [
			['8956001', 'ENTEL', '569111', '10.118.1.2', 'm2m.entel.cl', '25-11-2026', '', '', '01-12-2026', '', '', '', 'Gemalto', ''],
			['8956002', 'ENTEL', '569222', '10.118.1.3', '', '', '', '', '', '', '', '', '', ''],
		])
		self.assertEqual((resultado.creadas, resultado.fallidas, resultado.con_advertencia), (2, 0, 1))
		self.assertIn('APN', SimCard.objects.get(imei='8956002').advertencia_importacion)
		sim = SimCard.objects.get(imei='8956001')
		self.assertEqual((sim.marca, sim.fecha_instalacion), ('Gemalto', date(2026, 12, 1)))
		self.assertEqual(sim.direccion_ip, '10.118.1.2')

	def test_modem_obligatorios_marca_secundaria_y_status(self):
		def fila(marca, imei, serie, status=''):
			return [marca, 'RUT241', imei, serie, '', '', '', '', '', '', 'Huawei', '', '', '', status, '', '', '', '']

		resultado = self._importar('MODEMS', [
			fila('Teltonika', '861001', 'SN-1', 'Instalado'),
			fila('Teltonika', '', 'SN-2'),
			fila('Teltonika', '861001', 'SN-3'),
			fila('Teltonika', '861009', ''),
		])
		self.assertEqual((resultado.creadas, resultado.fallidas, resultado.con_advertencia), (3, 1, 2))
		self.assertIn('IMEI', Modem.objects.get(serie='SN-2').advertencia_importacion)
		sn3 = Modem.objects.get(serie='SN-3')
		self.assertIn('IMEI: 861001 también viene en la serie SN-1', sn3.advertencia_importacion)
		self.assertIsNone(sn3.imei)
		self.assertIn('SERIE', resultado.errores_detalle[0]['motivo'])
		modem = Modem.objects.get(serie='SN-1')
		self.assertEqual((modem.marca, modem.marca_secundaria), ('Teltonika', 'Huawei'))
		self.assertEqual(modem.estado_inventario.nombre, 'Instalado')

	def test_ejemplo_del_tutorial_se_puede_importar(self):
		Cliente.objects.create(numero_cliente='100234', direccion='Calle 1', comuna='Santiago', activo=True)
		for tipo, titulos in HEADERS_PLANTILLA_INVENTARIO.items():
			with self.subTest(tipo=tipo):
				self.assertEqual(len(_TUTORIAL_INVENTARIO[tipo]), len(titulos))
				columnas = tutorial_importacion_inventario(tipo)['columnas']
				resultado = self._importar(tipo, [[c['ejemplo'] for c in columnas]])
				self.assertEqual(
					(resultado.creadas, resultado.fallidas, resultado.con_advertencia), (1, 0, 0),
					(resultado.errores_detalle, resultado.advertencias_detalle),
				)

	def test_plantilla_marca_obligatorias_en_verde(self):
		hoja = generar_plantilla_inventario('MEDIDORES').active
		titulos = [c.value for c in hoja[1]]
		self.assertEqual(titulos, HEADERS_PLANTILLA_INVENTARIO['MEDIDORES'])
		verdes = [c.value for c in hoja[1] if c.fill.fgColor.rgb.endswith('70AD47')]
		self.assertEqual(verdes, ['SKU', 'MARCA', 'Serie', 'MODULO'])


class ImportacionClientesModoTests(TestCase):
	def setUp(self):
		self.usuario = Usuario.objects.create_user(
			rut='22222222-2',
			email='import_test@delco.cl',
			password='admin1234',
			nombre='Import',
			apellido='Tester',
			nombre_interno='import_tester',
			rol='ADMIN',
			is_active=True,
			is_staff=True,
		)

	def _build_excel(self, rows):
		wb = openpyxl.Workbook()
		ws = wb.active
		ws.title = 'CLIENTES'
		ws.append([
			'Sector',
			'Tipo Suministro',
			'Numero Cliente',
			'Comuna',
			'Nombre Cliente',
			'Direccion de Instalacion',
			'Marca Medidor',
			'Proyecto',
			'Serie Medidor',
			'IP',
		])
		for row in rows:
			ws.append(row)

		buffer = BytesIO()
		wb.save(buffer)
		buffer.seek(0)
		buffer.name = 'clientes_test.xlsx'
		return buffer

	def test_importacion_incremental_conserva_clientes_no_presentes(self):
		Cliente.objects.create(
			numero_cliente='CLI-OLD-1',
			direccion='Dir old 1',
			comuna='Santiago',
			tipo_suministro='ELECTRICO',
			sector='NORTE',
			customer_name='Cliente Old',
			installation_address='Inst old',
			meter_manufacturer_id='TEST',
			meter_serial_n_1='SER-OLD-1',
			activo=True,
		)

		archivo = self._build_excel([
			['CENTRO', 'ELECTRICO', 'CLI-NEW-1', 'Santiago', 'Cliente Nuevo', 'Inst New', 'SCHNEIDER', 'PROY A', 'SER-NEW-1', '10.0.0.10'],
		])
		importacion = importar_clientes_excel(archivo, self.usuario, sincronizar_completo=False)

		self.assertEqual(importacion.estado, 'COMPLETADO')
		self.assertTrue(Cliente.objects.filter(numero_cliente='CLI-NEW-1', activo=True).exists())
		self.assertTrue(Cliente.objects.filter(numero_cliente='CLI-OLD-1', activo=True).exists())

	def test_importacion_sync_desactiva_clientes_no_presentes(self):
		Cliente.objects.create(
			numero_cliente='CLI-KEEP-1',
			direccion='Dir keep',
			comuna='Santiago',
			tipo_suministro='ELECTRICO',
			sector='NORTE',
			customer_name='Cliente Keep',
			installation_address='Inst keep',
			meter_manufacturer_id='TEST',
			meter_serial_n_1='SER-KEEP-1',
			activo=True,
		)
		Cliente.objects.create(
			numero_cliente='CLI-DROP-1',
			direccion='Dir drop',
			comuna='Santiago',
			tipo_suministro='ELECTRICO',
			sector='SUR',
			customer_name='Cliente Drop',
			installation_address='Inst drop',
			meter_manufacturer_id='TEST',
			meter_serial_n_1='SER-DROP-1',
			activo=True,
		)

		archivo = self._build_excel([
			['NORTE', 'ELECTRICO', 'CLI-KEEP-1', 'Santiago', 'Cliente Keep Updated', 'Inst keep 2', 'TEST', 'PROY B', 'SER-KEEP-1', '10.0.0.20'],
		])
		importacion = importar_clientes_excel(archivo, self.usuario, sincronizar_completo=True)

		self.assertEqual(importacion.estado, 'COMPLETADO')
		self.assertTrue(Cliente.objects.filter(numero_cliente='CLI-KEEP-1', activo=True).exists())
		self.assertFalse(Cliente.objects.filter(numero_cliente='CLI-DROP-1', activo=True).exists())

	def test_importacion_normaliza_ip_excel_sin_puntos(self):
		from web.services.validators import normalize_ip_value

		self.assertEqual(normalize_ip_value(10117122165), '10.117.122.165')
		self.assertEqual(normalize_ip_value('10.117.22.31'), '10.117.22.31')

		archivo = self._build_excel([
			['CENTRO', 'ELECTRICO', 'CLI-IP-1', 'Santiago', 'Cliente IP', 'Inst IP', 'SCHNEIDER', 'PROY A', 'SER-IP-1', 10117122165],
		])
		importacion = importar_clientes_excel(archivo, self.usuario, sincronizar_completo=False)
		self.assertEqual(importacion.estado, 'COMPLETADO')
		self.assertEqual(importacion.exitosas, 1)
		self.assertEqual(importacion.fallidas, 0)
		cliente = Cliente.objects.get(numero_cliente='CLI-IP-1', activo=True)
		self.assertEqual(cliente.ip, '10.117.122.165')

	def test_reactiva_cliente_inactivo_en_import(self):
		Cliente.objects.create(
			numero_cliente='CLI-REV-1',
			direccion='Dir old',
			comuna='Santiago',
			tipo_suministro='ELECTRICO',
			sector='NORTE',
			customer_name='Inactivo',
			installation_address='Inst',
			meter_manufacturer_id='TEST',
			meter_serial_n_1='SER-REV-1',
			activo=False,
		)
		archivo = self._build_excel([
			['NORTE', 'ELECTRICO', 'CLI-REV-1', 'Santiago', 'Reactivado', 'Inst 2', 'TEST', 'PROY', 'SER-REV-1', '10.0.0.9'],
		])
		importacion = importar_clientes_excel(archivo, self.usuario, sincronizar_completo=False)
		self.assertEqual(importacion.estado, 'COMPLETADO')
		self.assertEqual(importacion.exitosas, 1)
		cliente = Cliente.objects.get(numero_cliente='CLI-REV-1', meter_serial_n_1='SER-REV-1')
		self.assertTrue(cliente.activo)
		self.assertTrue(any('reactivado' in w.lower() for w in getattr(importacion, 'warnings', [])))

	def test_actualiza_unica_ficha_sin_crear_duplicado_por_serie(self):
		"""Si la ficha no tiene serie, el Excel la completa sin crear otra."""
		Cliente.objects.create(
			numero_cliente='CLI-UPD-1',
			direccion='Dir 1',
			comuna='Santiago',
			tipo_suministro='ELECTRICO',
			sector='NORTE',
			customer_name='Viejo',
			installation_address='Inst 1',
			meter_manufacturer_id='TEST',
			meter_serial_n_1='',
			activo=True,
		)
		archivo = self._build_excel([
			['CENTRO', 'ELECTRICO', 'CLI-UPD-1', 'Santiago', 'Nuevo Nombre', 'Inst 2', 'TEST', 'PROY', 'SER-NEW', '10.0.0.55'],
		])
		importacion = importar_clientes_excel(archivo, self.usuario, sincronizar_completo=False)
		self.assertEqual(importacion.estado, 'COMPLETADO')
		self.assertEqual(Cliente.objects.filter(numero_cliente='CLI-UPD-1').count(), 1)
		cliente = Cliente.objects.get(numero_cliente='CLI-UPD-1', activo=True)
		self.assertEqual(cliente.meter_serial_n_1, 'SER-NEW')
		self.assertEqual(cliente.customer_name, 'Nuevo Nombre')
		self.assertEqual(cliente.ip, '10.0.0.55')

	def test_reimport_mismo_numero_serie_actualiza_no_duplica(self):
		Cliente.objects.create(
			numero_cliente='CLI-SAME',
			direccion='Dir 1',
			comuna='Santiago',
			tipo_suministro='ELECTRICO',
			sector='NORTE',
			customer_name='Viejo',
			installation_address='Inst 1',
			meter_manufacturer_id='TEST',
			meter_serial_n_1='SER-1',
			ip='10.0.0.1',
			activo=True,
		)
		archivo = self._build_excel([
			['CENTRO', 'ELECTRICO', 'CLI-SAME', 'Maipú', 'Actualizado', 'Inst 2', 'TEST', 'PROY', 'SER-1', '10.0.0.2'],
		])
		importacion = importar_clientes_excel(archivo, self.usuario, sincronizar_completo=False)
		self.assertEqual(importacion.estado, 'COMPLETADO')
		self.assertEqual(Cliente.objects.filter(numero_cliente='CLI-SAME').count(), 1)
		cliente = Cliente.objects.get(numero_cliente='CLI-SAME', activo=True)
		self.assertEqual(cliente.comuna, 'Maipú')
		self.assertEqual(cliente.customer_name, 'Actualizado')
		self.assertEqual(cliente.ip, '10.0.0.2')

	def test_crea_segunda_ficha_si_ya_hay_otra_serie_activa(self):
		Cliente.objects.create(
			numero_cliente='CLI-MULTI',
			direccion='Dir 1',
			comuna='Santiago',
			tipo_suministro='ELECTRICO',
			sector='NORTE',
			customer_name='Ficha A',
			installation_address='Inst 1',
			meter_manufacturer_id='TEST',
			meter_serial_n_1='SER-A',
			activo=True,
		)
		archivo = self._build_excel([
			['CENTRO', 'ELECTRICO', 'CLI-MULTI', 'Santiago', 'Ficha B', 'Inst 2', 'TEST', 'PROY', 'SER-B', '10.0.0.66'],
		])
		importacion = importar_clientes_excel(archivo, self.usuario, sincronizar_completo=False)
		self.assertEqual(importacion.estado, 'COMPLETADO')
		self.assertEqual(Cliente.objects.filter(numero_cliente='CLI-MULTI', activo=True).count(), 2)
		self.assertTrue(Cliente.objects.filter(numero_cliente='CLI-MULTI', meter_serial_n_1='SER-A', activo=True).exists())
		self.assertTrue(Cliente.objects.filter(numero_cliente='CLI-MULTI', meter_serial_n_1='SER-B', activo=True).exists())

	def test_sync_completo_no_desactiva_si_excel_trae_serie_vacia(self):
		"""Si el Excel trae el Nº sin serie pero la ficha ya tiene serie, no desactivar en sync."""
		Cliente.objects.create(
			numero_cliente='CLI-KEEP-SERIE',
			direccion='Dir keep',
			comuna='Santiago',
			tipo_suministro='ELECTRICO',
			sector='NORTE',
			customer_name='Con Serie',
			installation_address='Inst keep',
			meter_manufacturer_id='TEST',
			meter_serial_n_1='SER-REAL-1',
			activo=True,
		)
		Cliente.objects.create(
			numero_cliente='CLI-DROP-OTHER',
			direccion='Dir drop',
			comuna='Santiago',
			tipo_suministro='ELECTRICO',
			sector='SUR',
			customer_name='Otro',
			installation_address='Inst drop',
			meter_manufacturer_id='TEST',
			meter_serial_n_1='SER-DROP',
			activo=True,
		)
		# Misma ficha: Nº coincidente, serie vacía en Excel (no debe borrar la serie ni desactivar).
		archivo = self._build_excel([
			['CENTRO', 'ELECTRICO', 'CLI-KEEP-SERIE', 'Santiago', 'Actualizado', 'Inst 2', 'TEST', 'PROY', '', '10.0.0.77'],
		])
		importacion = importar_clientes_excel(archivo, self.usuario, sincronizar_completo=True)
		self.assertEqual(importacion.estado, 'COMPLETADO')
		keep = Cliente.objects.get(numero_cliente='CLI-KEEP-SERIE', meter_serial_n_1='SER-REAL-1')
		self.assertTrue(keep.activo)
		self.assertEqual(keep.customer_name, 'Actualizado')
		self.assertFalse(Cliente.objects.filter(numero_cliente='CLI-DROP-OTHER', activo=True).exists())

	def test_sync_completo_normaliza_serie_casefold(self):
		Cliente.objects.create(
			numero_cliente='CLI-CASE',
			direccion='Dir',
			comuna='Santiago',
			tipo_suministro='ELECTRICO',
			sector='NORTE',
			customer_name='Case',
			installation_address='Inst',
			meter_manufacturer_id='TEST',
			meter_serial_n_1='ser-abc',
			activo=True,
		)
		archivo = self._build_excel([
			['NORTE', 'ELECTRICO', 'CLI-CASE', 'Santiago', 'Case Up', 'Inst 2', 'TEST', 'PROY', 'SER-ABC', '10.0.0.88'],
		])
		importacion = importar_clientes_excel(archivo, self.usuario, sincronizar_completo=True)
		self.assertEqual(importacion.estado, 'COMPLETADO')
		self.assertTrue(Cliente.objects.filter(numero_cliente='CLI-CASE', activo=True).exists())
