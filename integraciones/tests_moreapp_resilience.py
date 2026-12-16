# coding: utf-8
from __future__ import unicode_literals

import os
import tempfile
from unittest import mock

from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from integraciones.moreapp_resilience import (
	con_reintentos,
	escribir_atomico,
	verificar_storage_compartido,
)


class ConReintentosTests(SimpleTestCase):
	@override_settings(MOREAPP_API_RETRIES=2)
	def test_reintenta_y_luego_ok(self):
		calls = {'n': 0}

		def _op():
			calls['n'] += 1
			if calls['n'] < 3:
				raise RuntimeError('transitorio')
			return 'ok'

		self.assertEqual(con_reintentos(_op, etiqueta='test'), 'ok')
		self.assertEqual(calls['n'], 3)

	@override_settings(MOREAPP_API_RETRIES=1)
	def test_no_reintenta_si_filtro_rechaza(self):
		calls = {'n': 0}

		def _op():
			calls['n'] += 1
			raise ValueError('permanente')

		with self.assertRaises(ValueError):
			con_reintentos(_op, reintentar_si=lambda exc: False, etiqueta='test')
		self.assertEqual(calls['n'], 1)


class EscrituraAtomicaTests(SimpleTestCase):
	def test_escribe_y_limpia_parcial_ante_error(self):
		with tempfile.TemporaryDirectory() as tmp:
			destino = os.path.join(tmp, 'foto.jpg')
			escribir_atomico(destino, b'abc')
			self.assertTrue(os.path.isfile(destino))
			self.assertFalse(os.path.isfile(destino + '.partial'))
			self.assertEqual(open(destino, 'rb').read(), b'abc')

			with mock.patch('builtins.open', side_effect=OSError('disco lleno')):
				with self.assertRaises(OSError):
					escribir_atomico(destino + '.otra', b'x')
			self.assertFalse(os.path.isfile(destino + '.otra'))
			self.assertFalse(os.path.isfile(destino + '.otra.partial'))


class StorageCompartidoTests(SimpleTestCase):
	def test_storage_escribible_en_tmp(self):
		with tempfile.TemporaryDirectory() as media:
			with tempfile.TemporaryDirectory() as evid:
				with self.settings(
					MEDIA_ROOT=media,
					EVIDENCIAS_ROOT=evid,
					MOREAPP_REGISTROS_DIR='',
				):
					out = verificar_storage_compartido()
		self.assertTrue(out['ok'])
		self.assertTrue(out['media_writable'])
		self.assertTrue(out['evidencias_writable'])


@override_settings(INTERNAL_API_TOKEN='tok-resilience')
class HealthStorageTests(TestCase):
	def test_health_incluye_storage(self):
		resp = self.client.get(
			reverse('internal_moreapp_health'),
			HTTP_X_INTERNAL_TOKEN='tok-resilience',
		)
		self.assertEqual(resp.status_code, 200)
		data = resp.json()
		self.assertIn('storage', data)
		self.assertIn('media_writable', data['storage'])
		self.assertIn('evidencias_root', data)
