# coding: utf-8
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from ordenes_trabajo.models import IntegracionMoreApp

Usuario = get_user_model()


class MoreAppUpdatesPollTests(TestCase):
	def setUp(self):
		self.password = 'Seguro1234'
		self.admin = Usuario.objects.create_user(
			rut='11111111-1',
			email='admin-updates@delco.cl',
			password=self.password,
			nombre='Admin',
			apellido='Updates',
			nombre_interno='admin_updates',
			rol='ADMIN',
			is_active=True,
		)
		self.client = Client()
		self.client.login(username=self.admin.rut, password=self.password)

	def test_updates_devuelve_nuevos_desde_since(self):
		viejo = IntegracionMoreApp.objects.create(
			moreapp_submission_id='upd-old-1',
			estado_sincronizacion='PROCESADO',
			estado_revision='PENDIENTE',
			nombre_formulario='Informe viejo',
			datos_recibidos={'info': {'date': 1000, 'formName': 'Informe viejo'}},
		)
		IntegracionMoreApp.objects.filter(pk=viejo.pk).update(
			fecha_recepcion=timezone.now() - timedelta(hours=2),
		)
		nuevo = IntegracionMoreApp.objects.create(
			moreapp_submission_id='upd-new-1',
			estado_sincronizacion='PROCESADO',
			estado_revision='PENDIENTE',
			nombre_formulario='Informe nuevo',
			datos_recibidos={
				'info': {
					'date': int(timezone.now().timestamp() * 1000),
					'formName': 'Informe nuevo',
				}
			},
		)
		since = (timezone.now() - timedelta(minutes=5)).isoformat()
		resp = self.client.get(
			reverse('api_moreapp_updates'),
			{'since': since},
		)
		self.assertEqual(resp.status_code, 200)
		data = resp.json()
		self.assertTrue(data.get('ok'))
		ids = {item['id'] for item in data.get('nuevos') or []}
		self.assertIn(nuevo.pk, ids)
		self.assertNotIn(viejo.pk, ids)
		self.assertIn('por_validar', data.get('contadores') or {})

	def test_updates_requiere_login(self):
		anon = Client()
		resp = anon.get(reverse('validacion_moreapp_updates'))
		self.assertEqual(resp.status_code, 302)
