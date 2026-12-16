# coding: utf-8
from __future__ import unicode_literals

from unittest import mock

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from integraciones.models import MoreAppSyncControl
from ordenes_trabajo.models import IntegracionMoreApp


class SyncControlFasesTests(TestCase):
	def test_clasificar_estados_terminales_vs_activos(self):
		self.assertEqual(MoreAppSyncControl.clasificar_estado('en_cola'), 'espera')
		self.assertEqual(MoreAppSyncControl.clasificar_estado('corriendo'), 'curso')
		self.assertEqual(MoreAppSyncControl.clasificar_estado('ok'), 'exito')
		self.assertEqual(MoreAppSyncControl.clasificar_estado('error'), 'fallo')
		self.assertTrue(MoreAppSyncControl.es_activo('en_cola'))
		self.assertTrue(MoreAppSyncControl.es_activo('corriendo'))
		self.assertFalse(MoreAppSyncControl.es_activo('ok'))
		self.assertTrue(MoreAppSyncControl.es_terminal('ok'))
		self.assertTrue(MoreAppSyncControl.es_terminal('error'))
		self.assertFalse(MoreAppSyncControl.es_terminal('en_cola'))

	def test_ops_expone_fase_para_poll(self):
		from web.moreapp_ops import construir_ops_status_moreapp, marcar_sync_estado

		marcar_sync_estado('error', origen='test', error='boom')
		ops = construir_ops_status_moreapp()
		self.assertEqual(ops['sync_estado'], 'error')
		self.assertEqual(ops['sync_fase'], 'fallo')
		self.assertTrue(ops['sync_final'])
		self.assertFalse(ops['sync_activo'])
		self.assertIn('error', ops['sync_fase_texto'].lower())


@override_settings(MOREAPP_API_ENABLED=False)
class RevisadoAtomicoTests(TestCase):
	def setUp(self):
		Usuario = get_user_model()
		self.password = 'admin1234'
		self.admin = Usuario.objects.create_user(
			rut='73737373-3',
			email='admin_atom@delco.cl',
			password=self.password,
			nombre='Admin',
			apellido='Atom',
			nombre_interno='admin_atom',
			rol='ADMIN',
			is_active=True,
		)
		self.client = Client()
		self.assertTrue(self.client.login(rut=self.admin.rut, password=self.password))

	def _registro(self, sid):
		return IntegracionMoreApp.objects.create(
			moreapp_submission_id=sid,
			nombre_formulario='Form Atom',
			numero_correlativo=1,
			estado_revision='PENDIENTE',
			estado_sincronizacion='PROCESADO',
			datos_recibidos={'data': {'estado': 'EJECUTADO'}},
			datos_procesados={'cliente_nombre': 'X', 'cliente_codigo': '1'},
			eliminado=False,
		)

	def test_fatal_en_operativo_hace_rollback_de_revisado(self):
		from django.test import RequestFactory
		from web.views import moreapp_marcar_revision_view

		reg = self._registro('atom-fatal-1')
		req = RequestFactory().post(
			reverse('moreapp_marcar_revision', args=[reg.pk]),
			{'estado_revision': 'REVISADO'},
			HTTP_X_REQUESTED_WITH='XMLHttpRequest',
		)
		req.user = self.admin
		with mock.patch(
			'integraciones.reader.reprocesar_registro_moreapp',
			return_value={'success': False, 'fatal': True, 'message': 'sin ficha'},
		):
			resp = moreapp_marcar_revision_view(req, pk=reg.pk)
		import json

		self.assertEqual(resp.status_code, 422)
		payload = json.loads(resp.content.decode('utf-8'))
		self.assertFalse(payload.get('success'))
		reg.refresh_from_db()
		self.assertEqual(reg.estado_revision, 'PENDIENTE')

	def test_sin_movimientos_no_es_fatal_y_queda_revisado(self):
		reg = self._registro('atom-ok-1')
		with mock.patch(
			'integraciones.reader.reprocesar_registro_moreapp',
			return_value={
				'success': False,
				'fatal': False,
				'message': 'Sin movimientos nuevos',
			},
		):
			resp = self.client.post(
				reverse('moreapp_marcar_revision', args=[reg.pk]),
				{'estado_revision': 'REVISADO'},
				HTTP_X_REQUESTED_WITH='XMLHttpRequest',
			)
		self.assertEqual(resp.status_code, 200)
		self.assertTrue(resp.json().get('success'))
		reg.refresh_from_db()
		self.assertEqual(reg.estado_revision, 'REVISADO')
