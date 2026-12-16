# coding: utf-8
from __future__ import unicode_literals

from datetime import timedelta

from django.test import TestCase, override_settings
from django.utils import timezone


@override_settings(MOREAPP_RECEPTOR_ENABLED=True, INTERNAL_API_TOKEN='')
class MoreAppDisparoColaTests(TestCase):
	def test_segundo_clic_mismo_canal_reutiliza(self):
		from integraciones.moreapp_disparo import CANAL_API, disparar_sync_urgente
		from integraciones.models import MoreAppSyncControl

		r1 = disparar_sync_urgente(CANAL_API, origen='manual_web', force=True)
		self.assertTrue(r1.get('accepted'))
		self.assertFalse(r1.get('reutilizado'))
		ctrl = MoreAppSyncControl.objects.get(clave=MoreAppSyncControl.CLAVE_DEFAULT)
		self.assertEqual(ctrl.estado, 'en_cola')

		r2 = disparar_sync_urgente(CANAL_API, origen='manual_web', force=True)
		# Mismo pedido en_cola: no crea otra fila; puede reavisar al receptor/local.
		self.assertTrue(r2.get('accepted'))
		self.assertEqual(MoreAppSyncControl.objects.filter(clave='moreapp').count(), 1)
		ctrl.refresh_from_db()
		self.assertEqual(ctrl.estado, 'en_cola')

	def test_reclamar_pasa_a_corriendo_una_vez(self):
		from integraciones.moreapp_disparo import (
			CANAL_API,
			disparar_sync_urgente,
			reclamar_pedido_urgente,
		)

		disparar_sync_urgente(CANAL_API, origen='t', force=False)
		p1 = reclamar_pedido_urgente(CANAL_API)
		self.assertIsNotNone(p1)
		self.assertFalse(p1.get('ya_corriendo'))
		p2 = reclamar_pedido_urgente(CANAL_API)
		self.assertTrue(p2 is None or p2.get('ya_corriendo'))

	def test_corriendo_trabado_se_reencola(self):
		from integraciones.models import MoreAppSyncControl
		from integraciones.moreapp_disparo import recuperar_corriendo_trabados

		ctrl = MoreAppSyncControl.objects.create(
			clave=MoreAppSyncControl.CLAVE_DEFAULT,
			estado=MoreAppSyncControl.ESTADO_CORRIENDO,
			detalle={'pedido_canal': 'api', 'canal_activo': 'api'},
			fecha_sync=timezone.now() - timedelta(hours=2),
		)
		MoreAppSyncControl.objects.filter(pk=ctrl.pk).update(
			actualizado_en=timezone.now() - timedelta(hours=2),
		)
		out = recuperar_corriendo_trabados()
		self.assertIsNotNone(out)
		ctrl.refresh_from_db()
		self.assertEqual(ctrl.estado, 'en_cola')
		self.assertIn('interrumpida', (ctrl.ultimo_error or '').lower())
