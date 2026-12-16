# coding: utf-8
from __future__ import unicode_literals

from django.test import TestCase, override_settings
from django.urls import reverse


@override_settings(INTERNAL_API_TOKEN='tok-interno-test')
class InternalMoreappEndpointsTests(TestCase):
	def test_sin_token_rechaza(self):
		resp = self.client.get(reverse('internal_moreapp_health'))
		self.assertEqual(resp.status_code, 401)

	def test_token_invalido_rechaza(self):
		resp = self.client.get(
			reverse('internal_moreapp_health'),
			HTTP_X_INTERNAL_TOKEN='malo',
		)
		self.assertEqual(resp.status_code, 401)

	def test_health_con_token(self):
		resp = self.client.get(
			reverse('internal_moreapp_health'),
			HTTP_X_INTERNAL_TOKEN='tok-interno-test',
		)
		self.assertEqual(resp.status_code, 200)
		data = resp.json()
		self.assertIn('storage', data)
		self.assertIn('evidencias_root', data)
		# ok refleja permisos de MEDIA/Evidencias compartidos
		self.assertEqual(data.get('ok'), data['storage'].get('ok'))

	def test_sync_api_exige_post_y_token(self):
		url = reverse('internal_moreapp_sync_api')
		self.assertEqual(self.client.get(url, HTTP_X_INTERNAL_TOKEN='tok-interno-test').status_code, 405)
		with self.settings(MOREAPP_API_ENABLED=False):
			resp = self.client.post(url, HTTP_X_INTERNAL_TOKEN='tok-interno-test')
		self.assertEqual(resp.status_code, 200)
		self.assertTrue(resp.json().get('success'))


@override_settings(INTERNAL_API_TOKEN='')
class InternalMoreappSinTokenConfigTests(TestCase):
	def test_sin_config_devuelve_503(self):
		# RequestFactory evita el logger 5xx del Client (incompatible con Py3.14+Django).
		from django.test import RequestFactory
		from integraciones.moreapp_receptor_views import internal_moreapp_health

		req = RequestFactory().get('/api/internal/moreapp/health/')
		resp = internal_moreapp_health(req)
		self.assertEqual(resp.status_code, 503)
