from types import SimpleNamespace
from unittest import mock

from django.test import RequestFactory, SimpleTestCase, override_settings

from web.navegacion import construir_menu

BASE = {'Dashboard', 'Clientes', 'Inventario', 'Formularios asignados'}
GESTION = BASE | {
	'Movimientos', 'Reportes MoreApp', 'Reportes operativos', 'Auditoría', 'Catálogo diagnóstico',
}
OFICINA = GESTION | {
	'Tareas MoreApp', 'Pendientes MoreApp', 'Validar informes', 'Cargas administrativas', 'Registro de errores',
}
PREVENCION = {'Panel prevención', 'Vehículos', 'Personal', 'EPP', 'Movimientos EPP'}
ADMIN = OFICINA | PREVENCION | {
	'Usuarios internos', 'Cuentas MoreApp', 'Técnicos MoreApp', 'Técnicos Certelec', 'Catálogo MoreApp',
	'Soporte / Tickets',
}


def _request(rol, url_name='dashboard', app_name='', **get):
	request = RequestFactory().get('/', get)
	request.user = SimpleNamespace(is_authenticated=True, rol=rol)
	request.resolver_match = SimpleNamespace(url_name=url_name, app_name=app_name)
	return request


def _labels(menu):
	return {enlace['label'] for grupo in menu for enlace in grupo['enlaces']}


def _activos(menu):
	return [e['label'] for g in menu for e in g['enlaces'] if e['activo']]


@override_settings(ORDENES_TRABAJO_HABILITADAS=False)
@mock.patch('prevencion.services.contador_alertas', return_value=4)
class SidebarMenuRolesTests(SimpleTestCase):
	"""Cada rol ve en el menú exactamente las áreas que ya tenía permitidas."""

	def test_enlaces_por_rol(self, _contador):
		esperado = {
			'TECNICO': BASE,
			'AUDITOR': GESTION,
			'GERENCIA': GESTION,
			'ADMINISTRATIVO': OFICINA,
			'ADMIN': ADMIN,
			'PREVENCIONISTA': PREVENCION,
		}
		for rol, labels in esperado.items():
			with self.subTest(rol=rol):
				self.assertEqual(_labels(construir_menu(_request(rol))), labels)

	def test_sin_sesion_no_hay_menu(self, _contador):
		request = RequestFactory().get('/')
		request.user = SimpleNamespace(is_authenticated=False)
		self.assertEqual(construir_menu(request), [])

	@override_settings(ORDENES_TRABAJO_HABILITADAS=True)
	def test_ordenes_aparecen_solo_si_estan_habilitadas(self, _contador):
		labels = _labels(construir_menu(_request('TECNICO')))
		self.assertIn('Trabajos terminados', labels)
		self.assertNotIn('Comprobantes cambio', labels)

	def test_grupo_de_la_pagina_actual_queda_abierto(self, _contador):
		menu = construir_menu(_request('ADMIN', 'moreapp_tarea_detalle'))
		abiertos = [grupo['id'] for grupo in menu if grupo['activo']]
		self.assertEqual(abiertos, ['terreno'])
		self.assertEqual(_activos(menu), ['Tareas MoreApp'])

	def test_origen_de_reportes_marca_un_solo_enlace(self, _contador):
		menu = construir_menu(_request('ADMIN', 'reportes_moreapp_list', origen='operativos'))
		self.assertEqual(_activos(menu), ['Reportes operativos'])

	def test_contadores_suman_en_el_grupo(self, _contador):
		aviso = {'tareas_alertas': 2, 'tareas_abiertas': 3, 'por_revisar': 5}
		terreno = next(g for g in construir_menu(_request('ADMIN'), aviso) if g['id'] == 'terreno')
		self.assertEqual(terreno['badge'], 10)

	def test_prevencion_marca_su_enlace_y_muestra_alertas(self, _contador):
		menu = construir_menu(_request('PREVENCIONISTA', 'personal_editar', 'prevencion'))
		self.assertEqual(_activos(menu), ['Personal'])
		prevencion = next(g for g in menu if g['id'] == 'prevencion')
		self.assertEqual(prevencion['badge'], 4)

	def test_nombre_igual_en_otra_app_no_activa_prevencion(self, _contador):
		menu = construir_menu(_request('ADMIN', 'panel', 'otra_app'))
		self.assertEqual(_activos(menu), [])
