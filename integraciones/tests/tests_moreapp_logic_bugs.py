# coding: utf-8
"""Reproduce bugs de lógica SyncControl / receptor --once (debug 7618a8)."""
from __future__ import unicode_literals

import json
import time
from unittest import mock

from django.test import TestCase, override_settings

from integraciones.models import MoreAppSyncControl
from integraciones.moreapp_disparo import (
	CANAL_API,
	disparar_sync_urgente,
	ejecutar_canal_reclamado,
	reclamar_pedido_urgente,
)

_LOG = r'c:\Users\DelcoChile TI\Desktop\APPS PROG\DELCO_INVT\.cursor\debug-7618a8.log'


def _dbg(hypothesis_id, location, message, data, run_id='pre-fix'):
	with open(_LOG, 'a', encoding='utf-8') as f:
		f.write(
			json.dumps(
				{
					'sessionId': '7618a8',
					'hypothesisId': hypothesis_id,
					'location': location,
					'message': message,
					'data': data,
					'timestamp': int(time.time() * 1000),
					'runId': run_id,
				}
			)
			+ '\n'
		)


@override_settings(MOREAPP_RECEPTOR_ENABLED=True, INTERNAL_API_TOKEN='', MOREAPP_API_ENABLED=False)
class LogicBugsSyncControlTests(TestCase):
	def test_H1_api_sin_novedades_deja_corriendo(self):
		"""Tras reclamar + sync API vacío, el estado no debe quedar corriendo."""
		disparar_sync_urgente(CANAL_API, origen='test', force=True)
		pedido = reclamar_pedido_urgente(CANAL_API)
		self.assertIsNotNone(pedido)
		self.assertFalse(pedido.get('ya_corriendo'))
		ctrl = MoreAppSyncControl.objects.get(clave=MoreAppSyncControl.CLAVE_DEFAULT)
		self.assertEqual(ctrl.estado, 'corriendo')

		with mock.patch(
			'integraciones.moreapp_api_ingest.traer_informes_recientes',
			return_value={'nuevos': 0, 'omitidos': 3, 'errores': 0, 'formularios': 1},
		):
			ejecutar_canal_reclamado(pedido)

		ctrl.refresh_from_db()
		_dbg(
			'H1',
			'tests_moreapp_logic_bugs.H1',
			'estado final after empty API sync',
			{'estado': ctrl.estado, 'stuck_corriendo': ctrl.estado == 'corriendo'},
			run_id='post-fix',
		)
		self.assertIn(ctrl.estado, ('ok', 'error'), 'H1: sync vacío dejó estado=%s' % ctrl.estado)

	def test_H2_once_debe_honrar_en_cola(self):
		from integraciones import moreapp_receptor as receptor_mod

		disparar_sync_urgente(CANAL_API, origen='traer_ahora', force=True)
		ctrl = MoreAppSyncControl.objects.get(clave=MoreAppSyncControl.CLAVE_DEFAULT)
		self.assertEqual(ctrl.estado, 'en_cola')
		self.assertTrue((ctrl.detalle or {}).get('pedido_force'))

		seen = {'reclaimed_in_once': False}

		real_correr = receptor_mod.correr_receptor

		def _wrapped(**kwargs):
			# Spy: after once path, check if still en_cola (old bug) or processed
			once = bool(kwargs.get('once'))
			if once:
				with mock.patch.object(receptor_mod, '_ciclo_api_una_vez'):
					with mock.patch.object(receptor_mod, '_ciclo_ftps_una_vez'):
						real_correr(**kwargs)
				ctrl2 = MoreAppSyncControl.objects.get(clave=MoreAppSyncControl.CLAVE_DEFAULT)
				# Old bug: still en_cola because once never reclama
				seen['estado_after_once'] = ctrl2.estado
				seen['still_en_cola'] = ctrl2.estado == 'en_cola'
				seen['force_still'] = bool((ctrl2.detalle or {}).get('pedido_force'))
				_dbg(
					'H2',
					'tests_moreapp_logic_bugs.H2',
					'once path result',
					dict(seen),
					run_id='post-fix',
				)
				return
			return real_correr(**kwargs)

		_wrapped(once=True)
		self.assertFalse(
			seen.get('still_en_cola'),
			'H2: --once dejó en_cola sin reclamar (force perdido para cron)',
		)
		self.assertIn(seen.get('estado_after_once'), ('ok', 'error'))

	@override_settings(MOREAPP_RECEPTOR_ENABLED=False, INTERNAL_API_TOKEN='', MOREAPP_API_ENABLED=False)
	def test_H5_poll_drena_en_cola_sin_receptor(self):
		from integraciones.moreapp_disparo import drenar_en_cola_local_si_aplica

		ctrl, _ = MoreAppSyncControl.objects.get_or_create(
			clave=MoreAppSyncControl.CLAVE_DEFAULT,
			defaults={'estado': 'ok', 'detalle': {}},
		)
		ctrl.estado = 'en_cola'
		ctrl.detalle = {
			'pedido_canal': 'api',
			'pedido_force': True,
			'pedido_origen': 'manual_web',
			'canal_activo': 'api',
		}
		ctrl.save(update_fields=['estado', 'detalle', 'actualizado_en'])

		with mock.patch('integraciones.moreapp_disparo._ejecutar_local') as ejec:
			with mock.patch('web.perf_cache.en_segundo_plano', side_effect=lambda fn: fn()):
				ok = drenar_en_cola_local_si_aplica()
			self.assertTrue(ok)
			ejec.assert_called()
		_dbg(
			'H5',
			'tests_moreapp_logic_bugs.H5',
			'drain called bg',
			{'ok': ok},
			run_id='post-fix',
		)

	@override_settings(
		MOREAPP_RECEPTOR_ENABLED=False,
		INTERNAL_API_TOKEN='',
		MOREAPP_API_ENABLED=False,
		MOREAPP_SYNC_STALE_SECONDS=90,
	)
	def test_H6_poll_recupera_corriendo_stale_y_drena(self):
		from datetime import timedelta

		from django.utils import timezone

		from integraciones.moreapp_disparo import drenar_en_cola_local_si_aplica

		ctrl, _ = MoreAppSyncControl.objects.get_or_create(
			clave=MoreAppSyncControl.CLAVE_DEFAULT,
			defaults={'estado': 'ok', 'detalle': {}},
		)
		ctrl.estado = 'corriendo'
		ctrl.detalle = {
			'pedido_canal': 'api',
			'pedido_force': True,
			'pedido_origen': 'manual_web',
			'canal_activo': 'api',
		}
		ctrl.fecha_sync = timezone.now() - timedelta(seconds=120)
		ctrl.save(update_fields=['estado', 'detalle', 'fecha_sync'])
		# auto_now en actualizado_en: forzar marca vieja con UPDATE directo
		MoreAppSyncControl.objects.filter(pk=ctrl.pk).update(
			actualizado_en=timezone.now() - timedelta(seconds=120),
		)

		with mock.patch('integraciones.moreapp_disparo._ejecutar_local') as ejec:
			with mock.patch('web.perf_cache.en_segundo_plano', side_effect=lambda fn: fn()):
				ok = drenar_en_cola_local_si_aplica()
			self.assertTrue(ok)
			ejec.assert_called()
		ctrl.refresh_from_db()
		_dbg(
			'H6',
			'tests_moreapp_logic_bugs.H6',
			'stale corriendo recovered and drained',
			{'ok': ok, 'estado': ctrl.estado},
			run_id='post-fix',
		)

	def test_H4_force_libera_corriendo_trabado_corto(self):
		"""Traer ahora (force) no debe reutilizar un corriendo ya trabado >90s."""
		from django.utils import timezone
		from datetime import timedelta

		ctrl = MoreAppSyncControl.objects.create(
			clave=MoreAppSyncControl.CLAVE_DEFAULT,
			estado='corriendo',
			origen='old',
			fecha_sync=timezone.now() - timedelta(seconds=120),
			detalle={'pedido_canal': 'api', 'canal_activo': 'api'},
		)
		MoreAppSyncControl.objects.filter(pk=ctrl.pk).update(
			actualizado_en=timezone.now() - timedelta(seconds=120),
		)
		with mock.patch('integraciones.moreapp_disparo._intentar_http_receptor', return_value={'reached': False}):
			out = disparar_sync_urgente(CANAL_API, origen='manual_web', force=True)
		ctrl.refresh_from_db()
		_dbg(
			'H4',
			'tests_moreapp_logic_bugs.H4',
			'force after stuck corriendo',
			{'estado': ctrl.estado, 'reutilizado': out.get('reutilizado'), 'via': out.get('via')},
			run_id='post-fix',
		)
		# Puede reportar reutilizado=False (nuevo tras stale) o vía local/cola;
		# lo crítico: no quedar bloqueado en corriendo sin reintento.
		self.assertNotEqual(ctrl.estado, 'corriendo')
		self.assertIn(ctrl.estado, ('en_cola', 'ok', 'error'))
		self.assertNotEqual(out.get('via'), 'ya_activo')

	def test_H3_registrar_resultado_conserva_cola_pendiente(self):
		from integraciones.moreapp_disparo import CANAL_FTPS, _registrar_o_reutilizar_pedido
		from web.moreapp_ops import registrar_resultado_sync

		disparar_sync_urgente(CANAL_API, origen='a', force=False)
		pedido = reclamar_pedido_urgente(CANAL_API)
		self.assertIsNotNone(pedido)
		# Mientras API corre, encolar FTPS
		_registrar_o_reutilizar_pedido(CANAL_FTPS, origen='b', force=False)
		ctrl = MoreAppSyncControl.objects.get(clave=MoreAppSyncControl.CLAVE_DEFAULT)
		self.assertTrue(any(
			isinstance(p, dict) and p.get('canal') == CANAL_FTPS
			for p in (ctrl.detalle or {}).get('cola_pendiente') or []
		))
		registrar_resultado_sync(
			{'nuevos': 0, 'errores': 0, 'omitidos': 0, 'modo': 'api'},
			origen='api_ingest',
		)
		ctrl.refresh_from_db()
		pend = (ctrl.detalle or {}).get('cola_pendiente') or []
		_dbg(
			'H3',
			'tests_moreapp_logic_bugs.H3',
			'cola after registrar',
			{'pend': pend, 'estado': ctrl.estado},
			run_id='post-fix',
		)
		self.assertTrue(
			any(isinstance(p, dict) and p.get('canal') == CANAL_FTPS for p in pend),
			'H3: registrar_resultado_sync borró cola_pendiente',
		)
