# coding: utf-8
from __future__ import unicode_literals

import hashlib
import hmac
import json
import time
from unittest import mock

from django.test import TestCase, override_settings
from django.urls import reverse

from ordenes_trabajo.models import IntegracionMoreApp


def _firma(secret, body, ts=None):
	ts = str(ts or int(time.time()))
	digest = hmac.new(
		secret.encode('utf-8'),
		('{0}.{1}'.format(ts, body)).encode('utf-8'),
		hashlib.sha256,
	).hexdigest()
	return ts, digest


@override_settings(MOREAPP_WEBHOOK_SECRET='sec-test', MOREAPP_API_ENABLED=True)
class WebhookMoreAppRealtimeTests(TestCase):
	def test_evento_con_submission_anidada_crea_registro(self):
		submission = {
			'id': 'sub-wh-1',
			'info': {'formName': 'Form WH'},
			'meta': {},
			'data': {'NROCLIENTE': '99'},
		}
		body = json.dumps({'type': 'submission.created', 'data': submission})
		ts, digest = _firma('sec-test', body)
		resp = self.client.post(
			reverse('movimientos_webhook_moreapp'),
			data=body,
			content_type='application/json',
			HTTP_MOREAPP_SIGNATURE='t={0}, v1={1}'.format(ts, digest),
		)
		self.assertEqual(resp.status_code, 200)
		payload = resp.json()
		self.assertTrue(payload.get('success'))
		self.assertEqual(payload.get('resultado'), 'nuevo')
		self.assertTrue(
			IntegracionMoreApp.objects.filter(moreapp_submission_id='sub-wh-1', eliminado=False).exists()
		)

	def test_solo_id_consulta_api(self):
		submission = {
			'id': 'sub-api-1',
			'info': {'formName': 'Form API'},
			'meta': {},
			'data': {},
		}
		body = json.dumps({'type': 'submission.created', 'registrationId': 'sub-api-1'})
		ts, digest = _firma('sec-test', body)
		with mock.patch('integraciones.moreapp_api.get_submission', return_value=submission):
			resp = self.client.post(
				reverse('movimientos_webhook_moreapp'),
				data=body,
				content_type='application/json',
				HTTP_MOREAPP_SIGNATURE='t={0}, v1={1}'.format(ts, digest),
			)
		self.assertEqual(resp.status_code, 200)
		self.assertTrue(resp.json().get('success'))
		self.assertTrue(
			IntegracionMoreApp.objects.filter(moreapp_submission_id='sub-api-1').exists()
		)
