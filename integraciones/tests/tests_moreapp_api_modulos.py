# coding: utf-8
import json
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from unittest import mock

Usuario = get_user_model()


class MoreAppApiModulosTests(TestCase):
    def setUp(self):
        self.password = 'Seguro1234'
        self.admin = Usuario.objects.create_user(
            rut='33333333-3',
            email='admin-api@delco.cl',
            password=self.password,
            nombre='Admin',
            apellido='Api',
            nombre_interno='admin_api',
            rol='ADMIN',
            is_active=True,
        )
        self.tecnico = Usuario.objects.create_user(
            rut='44444444-4',
            email='tec-api@delco.cl',
            password=self.password,
            nombre='Tec',
            apellido='Api',
            nombre_interno='tec_api',
            rol='TECNICO',
            is_active=True,
        )

    def test_catalogo_requiere_login(self):
        resp = self.client.get(reverse('moreapp_api_catalogo'))
        self.assertEqual(resp.status_code, 302)
        self.assertIn('/login', resp.url)

    def test_tecnico_no_accede_catalogo(self):
        self.client.login(username=self.tecnico.rut, password=self.password)
        resp = self.client.get(reverse('moreapp_api_catalogo'))
        self.assertEqual(resp.status_code, 403)

    def test_administrativo_no_accede_catalogo(self):
        adminis = Usuario.objects.create_user(
            rut='66666666-6',
            email='adm-api@delco.cl',
            password=self.password,
            nombre='Adm',
            apellido='Api',
            nombre_interno='adm_api',
            rol='ADMINISTRATIVO',
            is_active=True,
        )
        self.client.login(username=adminis.rut, password=self.password)
        resp = self.client.get(reverse('moreapp_api_catalogo'))
        self.assertEqual(resp.status_code, 403)
        dash = self.client.get(reverse('dashboard'))
        body = dash.content.decode('utf-8')
        self.assertNotIn('Catálogo MoreApp', body)
        self.assertIn('Formularios asignados', body)

    def test_admin_ve_catalogo_en_administracion(self):
        self.client.login(username=self.admin.rut, password=self.password)
        resp = self.client.get(reverse('dashboard'))
        body = resp.content.decode('utf-8')

        def grupo(nombre):
            return body.split('data-nav-group="%s"' % nombre, 1)[1].split('data-nav-group=', 1)[0]

        terreno = grupo('terreno')
        self.assertNotIn('Catálogo MoreApp', terreno)
        self.assertIn('Formularios asignados', terreno)
        self.assertIn('Tareas MoreApp', terreno)
        self.assertIn(reverse('moreapp_tareas_list'), terreno)
        self.assertIn('Catálogo MoreApp', grupo('configuracion'))

    @override_settings(MOREAPP_API_ENABLED=False)
    def test_json_forms_sin_api_enabled(self):
        self.client.login(username=self.admin.rut, password=self.password)
        resp = self.client.get(reverse('moreapp_v1_visualizacion_forms_list'))
        self.assertEqual(resp.status_code, 400)
        payload = resp.json()
        self.assertFalse(payload['success'])
        self.assertEqual(payload['module'], 'visualizacion')

    @override_settings(
        MOREAPP_API_ENABLED=True,
        MOREAPP_API_KEY='test-key',
        MOREAPP_CUSTOMER_ID='123',
    )
    @mock.patch('integraciones.moreapp_visualizacion_views.list_forms')
    def test_json_forms_ok_no_expone_api_key(self, mocked_list):
        mocked_list.return_value = [{'id': 'abc123abc123abc123abc123', 'name': 'OT Terreno'}]
        self.client.login(username=self.admin.rut, password=self.password)
        resp = self.client.get(reverse('moreapp_v1_visualizacion_forms_list'))
        self.assertEqual(resp.status_code, 200)
        body = resp.content.decode('utf-8')
        self.assertNotIn('test-key', body)
        payload = resp.json()
        self.assertTrue(payload['success'])
        self.assertEqual(payload['module'], 'visualizacion')

    @override_settings(
        MOREAPP_API_ENABLED=True,
        MOREAPP_API_KEY='test-key',
        MOREAPP_CUSTOMER_ID='123',
    )
    @mock.patch('integraciones.moreapp_visualizacion_views.list_users')
    def test_json_users_modulo_datos(self, mocked_users):
        mocked_users.return_value = [{'id': 'u1', 'emailAddress': 'tec@delco.cl'}]
        self.client.login(username=self.admin.rut, password=self.password)
        resp = self.client.get(reverse('moreapp_v1_datos_users_list'))
        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertEqual(payload['module'], 'datos')
        self.assertEqual(payload['operation'], 'users.list')

    def test_form_id_invalido_no_llama_moreapp(self):
        self.client.login(username=self.admin.rut, password=self.password)
        resp = self.client.get(
            reverse('moreapp_v1_visualizacion_form_detail', args=['invalido!formulario'])
        )
        self.assertEqual(resp.status_code, 400)

    def test_registros_requiere_login(self):
        resp = self.client.get(
            reverse('moreapp_api_form_registros', args=['abc123abc123abc123abc123'])
        )
        self.assertEqual(resp.status_code, 302)
        self.assertIn('/login', resp.url)

    def test_tecnico_no_accede_registros(self):
        self.client.login(username=self.tecnico.rut, password=self.password)
        resp = self.client.get(
            reverse('moreapp_api_form_registros', args=['abc123abc123abc123abc123'])
        )
        self.assertEqual(resp.status_code, 403)

    @override_settings(
        MOREAPP_API_ENABLED=True,
        MOREAPP_API_KEY='test-key',
        MOREAPP_CUSTOMER_ID='123',
    )
    @mock.patch('integraciones.moreapp_registros_views.get_form_version')
    @mock.patch('integraciones.moreapp_registros_views.list_submissions')
    @mock.patch('integraciones.moreapp_registros_views.get_form')
    def test_registros_lista_aplana_info(self, mocked_form, mocked_subs, mocked_version):
        mocked_form.return_value = {
            'id': 'abc123abc123abc123abc123',
            'name': 'Reposición de Suministro',
            'status': 'ACTIVE',
            'publishedVersion': {'formVersion': 'ver123ver123ver123ver123'},
        }
        mocked_version.return_value = {
            'id': 'ver123ver123ver123ver123',
            'fields': [
                {
                    'widget': 'com.moreapps:number:1',
                    'properties': {'label_text': 'Num Cliente', 'data_name': 'numCliente'},
                }
            ],
        }
        mocked_subs.return_value = [
            {
                'id': 'sub123sub123sub123sub123',
                'info': {'userName': 'tec@delco.cl', 'date': '2026-10-14T12:00:00Z'},
                'meta': {'lastUpdated': '2026-10-14T12:01:00Z'},
                'data': {
                    'numCliente': '9852366',
                    'tecnicoResponsable': {'NOMBRES': 'Pedro Jalvear'},
                },
            }
        ]
        self.client.login(username=self.admin.rut, password=self.password)
        resp = self.client.get(
            reverse('moreapp_api_form_registros', args=['abc123abc123abc123abc123'])
        )
        self.assertEqual(resp.status_code, 200)
        body = resp.content.decode('utf-8')
        self.assertNotIn('test-key', body)
        self.assertIn('9852366', body)
        self.assertIn('Pedro Jalvear', body)
        self.assertIn('Técnico responsable', body)
        self.assertIn('N° cliente', body)
        self.assertIn('14/10/2026', body)
        self.assertIn('Ver contenido', body)

    @override_settings(
        MOREAPP_API_ENABLED=True,
        MOREAPP_API_KEY='test-key',
        MOREAPP_CUSTOMER_ID='123',
    )
    @mock.patch('integraciones.moreapp_registros_views.get_form_version')
    @mock.patch('integraciones.moreapp_registros_views.get_submission')
    @mock.patch('integraciones.moreapp_registros_views.get_form')
    def test_registro_detalle_muestra_campos(self, mocked_form, mocked_sub, mocked_version):
        mocked_form.return_value = {
            'id': 'abc123abc123abc123abc123',
            'name': 'Reposición de Suministro',
            'status': 'ACTIVE',
            'publishedVersion': {'formVersion': 'ver123ver123ver123ver123'},
        }
        mocked_version.return_value = {
            'fields': [
                {
                    'widget': 'com.moreapps:number:1',
                    'properties': {'label_text': 'Num Cliente', 'data_name': 'numCliente'},
                }
            ]
        }
        mocked_sub.return_value = {
            'id': 'sub123sub123sub123sub123',
            'info': {'userName': 'tec@delco.cl'},
            'meta': {'created': '2026-10-14T12:00:00Z'},
            'data': {
                'numCliente': '9852366',
                'nota': 'Medidor ok',
                'fachada': 'gridfs://registrationFiles/7f555c8d-6a67-439c-ad41-da32206657b9',
            },
        }
        self.client.login(username=self.admin.rut, password=self.password)
        resp = self.client.get(
            reverse(
                'moreapp_api_registro',
                args=['abc123abc123abc123abc123', 'sub123sub123sub123sub123'],
            )
        )
        self.assertEqual(resp.status_code, 200)
        body = resp.content.decode('utf-8')
        self.assertIn('Num Cliente', body)
        self.assertIn('9852366', body)
        self.assertIn('Medidor ok', body)
        self.assertIn('7f555c8d-6a67-439c-ad41-da32206657b9', body)
        self.assertIn('Respuestas del formulario', body)
        self.assertNotIn('test-key', body)

    def test_respuestas_completas_conservan_grupos_y_fotos(self):
        from integraciones.moreapp_respuestas import respuestas_desde_data

        campos = respuestas_desde_data(
            {
                'Search': {'CUENTA': '1001', 'NOMBRE': 'Cliente Norte', 'DIRECCION': 'Calle 1'},
                'equipos': [{'serie': 'ABC-1', 'marca': 'Elster'}, {'serie': 'ABC-2', 'marca': 'Itron'}],
                'fachada': 'gridfs://registrationFiles/7f555c8d-6a67-439c-ad41-da32206657b9',
                'location': {'lat': -33.4, 'lng': -70.6, 'formattedValue': 'Santiago'},
            },
            labels={'Search': 'Cliente', 'equipos': 'Equipos', 'fachada': 'Foto fachada', 'location': 'Ubicación'},
        )
        by_key = {item['key']: item for item in campos}
        self.assertEqual(by_key['Search']['label'], 'Cliente')
        hijos = {item['key']: item['text'] for item in by_key['Search']['children']}
        self.assertEqual(hijos['CUENTA'], '1001')
        self.assertEqual(hijos['NOMBRE'], 'Cliente Norte')
        self.assertEqual(len(by_key['equipos']['rows']), 2)
        self.assertEqual(by_key['equipos']['rows'][0][0]['text'], 'ABC-1')
        self.assertTrue(by_key['fachada']['files'])
        self.assertIn('7f555c8d-6a67-439c-ad41-da32206657b9', by_key['fachada']['files'][0]['id'])
        self.assertTrue(by_key['fachada']['files'][0]['is_image'])
        self.assertIn('Santiago', by_key['location']['text'])

    def test_foto_sin_la_palabra_foto_en_el_nombre_se_ve_como_foto(self):
        from integraciones.moreapp_respuestas import respuestas_desde_data

        ref = 'gridfs://registrationFiles/7f555c8d-6a67-439c-ad41-da32206657b9'
        fotos = ('telemetriaEncontrada', 'numeroDeModemDejado', 'condicionDeTelemetriaDejado')
        campos = respuestas_desde_data({clave: ref for clave in fotos + ('file', 'displayOT1')})
        es_foto = {campo['key']: bool(campo['files'][0]['is_image']) for campo in campos}
        self.assertEqual(es_foto, dict({clave: True for clave in fotos}, file=False, displayOT1=False))

    def test_busqueda_de_registro_encuentra_un_dato_escrito(self):
        from integraciones.moreapp_registros_views import _item_matches_filtros

        item = {
            'id': 'abc',
            'info': {'userName': 'Juan Perez'},
            'data': {'lecturaMedidor': '228055', 'observacion': 'Sin novedad'},
        }
        self.assertTrue(_item_matches_filtros(item, '', '', busqueda='228055'))
        self.assertTrue(_item_matches_filtros(item, '', '', busqueda='juan'))
        self.assertFalse(_item_matches_filtros(item, '', '', busqueda='999999'))

    def test_lectura_txt_no_se_trata_como_foto(self):
        from integraciones.moreapp_respuestas import respuestas_desde_data, sniff_archivo

        campos = respuestas_desde_data(
            {
                'formatoCsv': 'gridfs://registrationFiles/aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee',
                'fachada': 'gridfs://registrationFiles/7f555c8d-6a67-439c-ad41-da32206657b9',
            },
            labels={'formatoCsv': 'Formato CSV', 'fachada': 'Foto fachada'},
        )
        by_key = {item['key']: item for item in campos}
        csv_file = by_key['formatoCsv']['files'][0]
        self.assertEqual(csv_file['kind'], 'text')
        self.assertTrue(csv_file['is_text'])
        self.assertFalse(csv_file['is_image'])
        self.assertIn('download=1', csv_file['download_url'])
        self.assertTrue(by_key['fachada']['files'][0]['is_image'])
        kind, ctype, nombre = sniff_archivo(b'MEDIDOR;KWH\n123;45.6\n', 'lectura.txt', 'application/octet-stream')
        self.assertEqual(kind, 'text')
        self.assertIn('text/', ctype)
        self.assertTrue(nombre.endswith('.txt') or nombre.endswith('.csv'))

    @override_settings(
        MOREAPP_API_ENABLED=True,
        MOREAPP_API_KEY='test-key',
        MOREAPP_CUSTOMER_ID='123',
    )
    @mock.patch('integraciones.moreapp_registros_views.download_registration_file')
    def test_archivo_txt_se_ve_y_se_descarga(self, mocked_download):
        mocked_download.return_value = {
            'content': b'fecha;lectura\n2026-11-02;1234\n',
            'content_type': 'application/octet-stream',
            'filename': 'formato.csv',
        }
        self.client.login(username=self.admin.rut, password=self.password)
        url = reverse('moreapp_api_registro_archivo', args=['aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee'])
        ver = self.client.get(url)
        self.assertEqual(ver.status_code, 200)
        self.assertIn('text/', ver['Content-Type'])
        self.assertIn('inline', ver['Content-Disposition'])
        desc = self.client.get(url + '?download=1')
        self.assertEqual(desc.status_code, 200)
        self.assertIn('attachment', desc['Content-Disposition'])
        self.assertIn(b'1234', desc.content)

    @override_settings(
        MOREAPP_API_ENABLED=True,
        MOREAPP_API_KEY='test-key',
        MOREAPP_CUSTOMER_ID='123',
    )
    @mock.patch('integraciones.moreapp_registros_views.download_registration_file')
    @mock.patch('integraciones.moreapp_registros_views.get_form_version')
    @mock.patch('integraciones.moreapp_registros_views.get_submission')
    @mock.patch('integraciones.moreapp_registros_views.get_form')
    def test_informe_pdf_incluye_txt(self, mocked_form, mocked_sub, mocked_version, mocked_download):
        mocked_form.return_value = {
            'id': 'abc123abc123abc123abc123',
            'name': 'Lectura',
            'status': 'ACTIVE',
            'publishedVersion': {'formVersion': 'ver123ver123ver123ver123'},
        }
        mocked_version.return_value = {
            'fields': [
                {
                    'widget': 'com.moreapps:file:1',
                    'properties': {'label_text': 'Formato CSV', 'data_name': 'formatoCsv'},
                }
            ]
        }
        mocked_sub.return_value = {
            'id': 'sub123sub123sub123sub123',
            'info': {'userName': 'tec@delco.cl'},
            'meta': {'created': '2026-10-14T12:00:00Z'},
            'data': {
                'formatoCsv': 'gridfs://registrationFiles/aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee',
            },
        }
        mocked_download.return_value = {
            'content': b'MEDIDOR;KWH\nABC-99;150.5\n',
            'content_type': 'text/plain',
            'filename': 'lectura.txt',
        }
        self.client.login(username=self.admin.rut, password=self.password)
        detalle = self.client.get(
            reverse(
                'moreapp_api_registro',
                args=['abc123abc123abc123abc123', 'sub123sub123sub123sub123'],
            )
        )
        self.assertEqual(detalle.status_code, 200)
        body = detalle.content.decode('utf-8')
        self.assertIn('Informe PDF', body)
        self.assertIn('Descargar', body)
        self.assertIn('Archivos de texto', body)
        self.assertNotIn('<img src="/integraciones/moreapp/api/archivos/aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"', body)
        pdf = self.client.get(
            reverse(
                'moreapp_api_registro_pdf',
                args=['abc123abc123abc123abc123', 'sub123sub123sub123sub123'],
            )
        )
        self.assertEqual(pdf.status_code, 200)
        self.assertEqual(pdf['Content-Type'], 'application/pdf')
        self.assertTrue(pdf.content.startswith(b'%PDF'))
        self.assertTrue(mocked_download.called)
        from integraciones.moreapp_registro_pdf import _pdf_minimo_registro
        from integraciones.moreapp_respuestas import respuestas_desde_data

        campos = respuestas_desde_data(
            {'formatoCsv': 'gridfs://registrationFiles/aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee'},
            labels={'formatoCsv': 'Formato CSV'},
        )
        mini = _pdf_minimo_registro(
            'Lectura',
            {'id': 'sub123sub123sub123sub123'},
            campos,
            fetch_file=lambda _fid: mocked_download.return_value,
        )
        self.assertIn(b'ABC-99', mini)
        self.assertIn(b'150.5', mini)

    @override_settings(
        MOREAPP_API_ENABLED=True,
        MOREAPP_API_KEY='test-key',
        MOREAPP_CUSTOMER_ID='123',
    )
    @mock.patch('integraciones.moreapp_registros_views.get_form_version')
    @mock.patch('integraciones.moreapp_registros_views.list_submissions')
    @mock.patch('integraciones.moreapp_registros_views.get_form')
    def test_lectura_muestra_boton_zip_txt(self, mocked_form, mocked_subs, mocked_version):
        mocked_form.return_value = {
            'id': 'abc123abc123abc123abc123',
            'name': 'Lectura',
            'status': 'ACTIVE',
            'publishedVersion': {'formVersion': 'ver123ver123ver123ver123'},
        }
        mocked_version.return_value = {
            'fields': [
                {
                    'widget': 'com.moreapps:text:1',
                    'properties': {'label_text': 'Estado', 'data_name': 'estado'},
                }
            ]
        }
        mocked_subs.return_value = {
            'totalSize': 1,
            'elements': [
                {
                    'id': 'sub-ejecutado-1234567890ab',
                    'info': {'userName': 'Sergio Reyes', 'date': '2026-11-02T16:00:00Z'},
                    'data': {'cliente': '623587', 'estado': 'EJECUTADO'},
                }
            ],
        }
        self.client.login(username=self.admin.rut, password=self.password)
        resp = self.client.get(reverse('moreapp_api_form_registros', args=['abc123abc123abc123abc123']))
        self.assertEqual(resp.status_code, 200)
        body = resp.content.decode('utf-8')
        self.assertIn('Descargar seleccionados', body)
        self.assertIn('name="registro_id"', body)
        self.assertIn('js-registros-scroll', body)
        self.assertIn(reverse('moreapp_api_form_registros_txt_zip', args=['abc123abc123abc123abc123']), body)
        ajax = self.client.get(
            reverse('moreapp_api_form_registros', args=['abc123abc123abc123abc123']),
            {'ajax': '1', 'page': '0'},
        )
        self.assertEqual(ajax.status_code, 200)
        payload = ajax.json()
        self.assertTrue(payload['ok'])
        self.assertTrue(payload['es_lectura'])
        self.assertEqual(payload['registros'][0]['id'], 'sub-ejecutado-1234567890ab')
        self.assertTrue(payload['registros'][0]['efectivo'])

    @override_settings(
        MOREAPP_API_ENABLED=True,
        MOREAPP_API_KEY='test-key',
        MOREAPP_CUSTOMER_ID='123',
    )
    @mock.patch('integraciones.moreapp_registros_views.get_form')
    def test_zip_txt_exige_fechas_y_formulario_lectura(self, mocked_form):
        mocked_form.return_value = {
            'id': 'abc123abc123abc123abc123',
            'name': 'Lectura',
            'status': 'ACTIVE',
        }
        self.client.login(username=self.admin.rut, password=self.password)
        sin_fechas = self.client.get(
            reverse('moreapp_api_form_registros_txt_zip', args=['abc123abc123abc123abc123'])
        )
        self.assertEqual(sin_fechas.status_code, 302)
        mocked_form.return_value = {
            'id': 'abc123abc123abc123abc123',
            'name': 'Telemetría',
            'status': 'ACTIVE',
        }
        otro = self.client.get(
            reverse('moreapp_api_form_registros_txt_zip', args=['abc123abc123abc123abc123']),
            {'fecha_desde': '2026-11-01', 'fecha_hasta': '2026-11-02'},
        )
        self.assertEqual(otro.status_code, 302)

    @override_settings(
        MOREAPP_API_ENABLED=True,
        MOREAPP_API_KEY='test-key',
        MOREAPP_CUSTOMER_ID='123',
    )
    @mock.patch('integraciones.moreapp_registros_views.download_registration_file')
    @mock.patch('integraciones.moreapp_registros_views.list_submissions')
    @mock.patch('integraciones.moreapp_registros_views.get_form')
    def test_zip_txt_solo_efectivos_en_rango(self, mocked_form, mocked_subs, mocked_download):
        import zipfile
        from io import BytesIO

        mocked_form.return_value = {
            'id': 'abc123abc123abc123abc123',
            'name': 'Lectura',
            'status': 'ACTIVE',
        }
        mocked_subs.return_value = {
            'totalSize': 2,
            'elements': [
                {
                    'id': 'sub-ejecutado-1234567890ab',
                    'info': {'date': '2026-11-02T16:00:00Z'},
                    'data': {
                        'cliente': '623587',
                        'estado': 'EJECUTADO',
                        'formatoCsv': 'gridfs://registrationFiles/aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee',
                    },
                },
                {
                    'id': 'sub-incidencia-1234567890ab',
                    'info': {'date': '2026-11-02T16:10:00Z'},
                    'data': {
                        'cliente': '111111',
                        'estado': 'INCIDENCIA',
                        'formatoCsv': 'gridfs://registrationFiles/bbbbbbbb-cccc-dddd-eeee-ffffffffffff',
                    },
                },
            ],
        }

        def _dl(file_id):
            if file_id.startswith('aaaa'):
                return {
                    'content': b'RA\nconfigure terminal\n',
                    'content_type': 'text/plain',
                    'filename': '623587_curva.txt',
                }
            return {
                'content': b'NO DEBE SALIR',
                'content_type': 'text/plain',
                'filename': 'incidencia.txt',
            }

        mocked_download.side_effect = _dl
        self.client.login(username=self.admin.rut, password=self.password)
        resp = self.client.get(
            reverse('moreapp_api_form_registros_txt_zip', args=['abc123abc123abc123abc123']),
            {'fecha_desde': '2026-11-01', 'fecha_hasta': '2026-11-02'},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp['Content-Type'], 'application/zip')
        self.assertIn('attachment', resp['Content-Disposition'])
        payload = mocked_subs.call_args.kwargs.get('payload') or mocked_subs.call_args[1]['payload']
        paths = [item['path'] for item in payload['query']]
        self.assertIn('info.date', paths)
        self.assertIn('data.estado', paths)
        self.assertEqual(
            [item['value'] for item in payload['query'] if item['path'] == 'data.estado'][0],
            'EJECUTADO',
        )
        zf = zipfile.ZipFile(BytesIO(resp.content))
        names = zf.namelist()
        self.assertTrue(any(name.endswith('.txt') and 'README' not in name for name in names))
        joined = b''.join(zf.read(name) for name in names)
        self.assertIn(b'configure terminal', joined)
        self.assertNotIn(b'NO DEBE SALIR', joined)
        downloaded_ids = [call.args[0] for call in mocked_download.call_args_list]
        self.assertTrue(any(item.startswith('aaaa') for item in downloaded_ids))
        self.assertFalse(any(item.startswith('bbbb') for item in downloaded_ids))

    @override_settings(
        MOREAPP_API_ENABLED=True,
        MOREAPP_API_KEY='test-key',
        MOREAPP_CUSTOMER_ID='123',
    )
    @mock.patch('integraciones.moreapp_registros_views.download_registration_file')
    @mock.patch('integraciones.moreapp_registros_views.get_submission')
    @mock.patch('integraciones.moreapp_registros_views.get_form')
    def test_zip_txt_por_seleccion(self, mocked_form, mocked_sub, mocked_download):
        import zipfile
        from io import BytesIO

        mocked_form.return_value = {'id': 'abc123abc123abc123abc123', 'name': 'Lectura', 'status': 'ACTIVE'}
        mocked_sub.side_effect = [
            {
                'id': 'sub-ejecutado-1234567890ab',
                'info': {'date': '2026-11-02T16:00:00Z'},
                'data': {
                    'cliente': '623587',
                    'estado': 'EJECUTADO',
                    'formatoCsv': 'gridfs://registrationFiles/aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee',
                },
            },
            {
                'id': 'sub-incidencia-1234567890ab',
                'info': {'date': '2026-11-02T16:10:00Z'},
                'data': {
                    'cliente': '111111',
                    'estado': 'INCIDENCIA',
                    'formatoCsv': 'gridfs://registrationFiles/bbbbbbbb-cccc-dddd-eeee-ffffffffffff',
                },
            },
        ]
        mocked_download.return_value = {
            'content': b'RA\nconfigure terminal\n',
            'content_type': 'text/plain',
            'filename': '623587_curva.txt',
        }
        self.client.login(username=self.admin.rut, password=self.password)
        resp = self.client.post(
            reverse('moreapp_api_form_registros_txt_zip', args=['abc123abc123abc123abc123']),
            {
                'registro_id': [
                    'sub-ejecutado-1234567890ab',
                    'sub-incidencia-1234567890ab',
                ]
            },
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp['Content-Type'], 'application/zip')
        zf = zipfile.ZipFile(BytesIO(resp.content))
        joined = b''.join(zf.read(name) for name in zf.namelist())
        self.assertIn(b'configure terminal', joined)
        self.assertEqual(mocked_sub.call_count, 2)
        self.assertEqual(mocked_download.call_count, 1)

    @override_settings(
        MOREAPP_API_ENABLED=True,
        MOREAPP_API_KEY='test-key',
        MOREAPP_CUSTOMER_ID='123',
    )
    @mock.patch('integraciones.moreapp_registros_views.get_latest_submission')
    def test_ultimo_registro_devuelve_fecha(self, mocked_latest):
        mocked_latest.return_value = {
            'totalSize': 1,
            'elements': [
                {
                    'id': 'sub123sub123sub123sub123',
                    'info': {'date': 1739452535990, 'userId': 'tec@delco.cl'},
                }
            ],
        }
        self.client.login(username=self.admin.rut, password=self.password)
        resp = self.client.get(
            reverse('moreapp_api_form_ultimo_registro', args=['abc123abc123abc123abc123'])
        )
        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertTrue(payload['ok'])
        self.assertEqual(payload['date'], '13/02/2025 10:15')
        self.assertEqual(payload['day'], '2025-02-13')
        self.assertNotIn('test-key', resp.content.decode('utf-8'))

    @override_settings(
        MOREAPP_API_ENABLED=True,
        MOREAPP_API_KEY='test-key',
        MOREAPP_CUSTOMER_ID='123',
    )
    @mock.patch('integraciones.moreapp_catalogo_views.list_all_forms')
    def test_catalogo_filtra_por_nombre(self, mocked_forms):
        mocked_forms.return_value = [
            {'id': 'abc123abc123abc123abc123', 'meta': {'name': 'Reposición de Suministro'}, 'status': 'ACTIVE'},
            {'id': 'def456def456def456def456', 'meta': {'name': 'Mantención medidor'}, 'status': 'ACTIVE'},
        ]
        self.client.login(username=self.admin.rut, password=self.password)
        resp = self.client.get(reverse('moreapp_api_catalogo'), {'query': 'reposicion'})
        self.assertEqual(resp.status_code, 200)
        body = resp.content.decode('utf-8')
        self.assertIn('Reposición de Suministro', body)
        self.assertIn('Mantención medidor', body)
        self.assertIn('js-catalogo-buscar', body)
        self.assertIn('value="reposicion"', body)
        self.assertIn('data-search=', body)
        self.assertIn('name="fecha_desde"', body)
        self.assertIn('name="fecha_hasta"', body)
        self.assertIn('name="estado"', body)
        self.assertIn('name="asignacion"', body)
        self.assertIn('Con asignados', body)
        self.assertIn('7 días', body)

    @override_settings(
        MOREAPP_API_ENABLED=True,
        MOREAPP_API_KEY='test-key',
        MOREAPP_CUSTOMER_ID='123',
    )
    @mock.patch('integraciones.moreapp_catalogo_views.list_all_forms')
    def test_catalogo_pasa_fechas_a_registros(self, mocked_forms):
        mocked_forms.return_value = [
            {'id': 'abc123abc123abc123abc123', 'meta': {'name': 'Reposición de Suministro'}, 'status': 'ACTIVE'},
        ]
        self.client.login(username=self.admin.rut, password=self.password)
        resp = self.client.get(
            reverse('moreapp_api_catalogo'),
            {'fecha_desde': '2025-02-01', 'fecha_hasta': '2025-02-28'},
        )
        self.assertEqual(resp.status_code, 200)
        body = resp.content.decode('utf-8')
        self.assertIn('fecha_desde=2025-02-01', body)
        self.assertIn('fecha_hasta=2025-02-28', body)
        self.assertIn('name="fecha_desde"', body)
        self.assertIn('js-form-card', body)

    @override_settings(
        MOREAPP_API_ENABLED=True,
        MOREAPP_API_KEY='test-key',
        MOREAPP_CUSTOMER_ID='123',
    )
    @mock.patch('integraciones.moreapp_catalogo_views.list_all_forms')
    def test_catalogo_ocultar_es_por_usuario(self, mocked_forms):
        from integraciones.models import MoreAppFormularioOculto

        form_id = 'abc123abc123abc123abc123'
        mocked_forms.return_value = [
            {'id': form_id, 'meta': {'name': 'Reposición de Suministro'}, 'status': 'ACTIVE'},
        ]
        otro = Usuario.objects.create_user(
            rut='55555555-5',
            email='admin2-api@delco.cl',
            password=self.password,
            nombre='Admin',
            apellido='Dos',
            nombre_interno='admin_api_2',
            rol='ADMIN',
            is_active=True,
        )
        self.client.login(username=self.admin.rut, password=self.password)
        hide = self.client.post(
            reverse('moreapp_api_form_ocultar', args=[form_id]),
            {'nombre': 'Reposición de Suministro'},
        )
        self.assertEqual(hide.status_code, 302)
        self.assertTrue(
            MoreAppFormularioOculto.objects.filter(usuario=self.admin, form_id=form_id).exists()
        )
        resp = self.client.get(reverse('moreapp_api_catalogo'))
        self.assertNotIn('Reposición de Suministro', resp.content.decode('utf-8'))
        shown = self.client.get(reverse('moreapp_api_catalogo'), {'mostrar_ocultos': '1'})
        self.assertIn('Reposición de Suministro', shown.content.decode('utf-8'))
        self.assertIn('Oculto en tu catálogo', shown.content.decode('utf-8'))
        self.client.logout()
        self.client.login(username=otro.rut, password=self.password)
        other = self.client.get(reverse('moreapp_api_catalogo'))
        self.assertIn('Reposición de Suministro', other.content.decode('utf-8'))
        restore = self.client.post(reverse('moreapp_api_form_mostrar', args=[form_id]))
        self.assertEqual(restore.status_code, 302)

    @override_settings(
        MOREAPP_API_ENABLED=True,
        MOREAPP_API_KEY='test-key',
        MOREAPP_CUSTOMER_ID='123',
    )
    def test_catalogo_mostrar_todos_restaura_ocultos(self):
        from integraciones.models import MoreAppFormularioOculto

        MoreAppFormularioOculto.objects.create(
            usuario=self.admin,
            form_id='abc123abc123abc123abc123',
            form_name='Reposicion',
        )
        MoreAppFormularioOculto.objects.create(
            usuario=self.admin,
            form_id='def123def123def123def123',
            form_name='Retiro',
        )
        self.client.login(username=self.admin.rut, password=self.password)
        resp = self.client.post(reverse('moreapp_api_catalogo_mostrar_todos'))
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp.url, reverse('moreapp_api_catalogo'))
        self.assertFalse(MoreAppFormularioOculto.objects.filter(usuario=self.admin).exists())

    @override_settings(
        MOREAPP_API_ENABLED=True,
        MOREAPP_API_KEY='test-key',
        MOREAPP_CUSTOMER_ID='123',
    )
    @mock.patch('integraciones.moreapp_registros_views.get_form_version')
    @mock.patch('integraciones.moreapp_registros_views.list_submissions')
    @mock.patch('integraciones.moreapp_registros_views.get_form')
    def test_registros_filtra_por_fecha_y_nombre(self, mocked_form, mocked_subs, mocked_version):
        mocked_form.return_value = {
            'id': 'abc123abc123abc123abc123',
            'name': 'Reposición de Suministro',
            'status': 'ACTIVE',
            'publishedVersion': {'formVersion': 'ver123ver123ver123ver123'},
        }
        mocked_version.return_value = {'fields': []}
        mocked_subs.return_value = {
            'totalSize': 1,
            'elements': [
                {
                    'id': 'sub123sub123sub123sub123',
                    'info': {'userName': 'Juan Perez', 'userId': 'juan@delco.cl', 'date': '2026-10-14T12:00:00Z'},
                    'data': {
                        'numCliente': 858678,
                        'tecnicoResponsable': {'NOMBRES': 'Juan Perez'},
                    },
                }
            ],
        }
        self.client.login(username=self.admin.rut, password=self.password)
        resp = self.client.get(
            reverse('moreapp_api_form_registros', args=['abc123abc123abc123abc123']),
            {
                'fecha_desde': '2026-10-01',
                'fecha_hasta': '2026-10-31',
                'tecnico': 'Juan',
                'num_cliente': '858678',
            },
        )
        self.assertEqual(resp.status_code, 200)
        body = resp.content.decode('utf-8')
        self.assertIn('Juan Perez', body)
        self.assertIn('858678', body)
        payload = mocked_subs.call_args.kwargs.get('payload') or mocked_subs.call_args[1].get('payload')
        query = payload['query']
        self.assertEqual(query[0]['path'], 'info.date')
        self.assertEqual(query[0]['type'], 'date')
        self.assertIn('start', query[0]['value'])
        self.assertIn('end', query[0]['value'])
        self.assertEqual(query[1]['path'], 'data.numCliente')
        self.assertEqual(query[1]['value'], 858678)
        self.assertIn('tecnico=Juan', body)
        self.assertIn('num_cliente=858678', body)
        self.assertIn('export=xlsx', body)

    @override_settings(
        MOREAPP_API_ENABLED=True,
        MOREAPP_API_KEY='test-key',
        MOREAPP_CUSTOMER_ID='123',
    )
    @mock.patch('integraciones.moreapp_api.list_forms')
    def test_catalogo_junta_varias_paginas(self, mocked_forms):
        mocked_forms.side_effect = [
            [{'id': 'aaa123abc123abc123abc123', 'meta': {'name': 'Formulario A'}, 'status': 'ACTIVE'}],
            [{'id': 'bbb456def456def456def456', 'meta': {'name': 'Formulario B'}, 'status': 'ACTIVE'}],
            [],
        ]
        self.client.login(username=self.admin.rut, password=self.password)
        resp = self.client.get(reverse('moreapp_api_catalogo'))
        self.assertEqual(resp.status_code, 200)
        body = resp.content.decode('utf-8')
        self.assertIn('Formulario A', body)
        self.assertIn('Formulario B', body)
        self.assertGreaterEqual(mocked_forms.call_count, 2)

    @override_settings(
        MOREAPP_API_ENABLED=True,
        MOREAPP_API_KEY='test-key',
        MOREAPP_CUSTOMER_ID='123',
    )
    @mock.patch('integraciones.moreapp_catalogo_views.get_form_version')
    @mock.patch('integraciones.moreapp_catalogo_views.list_form_versions')
    @mock.patch('integraciones.moreapp_catalogo_views.get_form')
    def test_formulario_version_fecha_ddmmaaaa(self, mocked_form, mocked_versions, mocked_version):
        mocked_form.return_value = {
            'id': 'abc123abc123abc123abc123',
            'name': 'Reposición de Suministro',
            'status': 'ACTIVE',
            'publishedVersion': {'formVersion': 'ver123ver123ver123ver123'},
        }
        mocked_versions.return_value = [
            {
                'id': 'ver123ver123ver123ver123',
                'status': 'PUBLISHED',
                'meta': {'lastUpdated': '2026-10-14T12:00:00Z', 'lastUpdatedBy': 'editor'},
            }
        ]
        mocked_version.return_value = {'fields': []}
        self.client.login(username=self.admin.rut, password=self.password)
        resp = self.client.get(reverse('moreapp_api_formulario', args=['abc123abc123abc123abc123']))
        self.assertEqual(resp.status_code, 200)
        body = resp.content.decode('utf-8')
        self.assertIn('14/10/2026', body)
        self.assertNotIn('2026-10-14T12:00:00Z', body)

    @override_settings(
        MOREAPP_API_ENABLED=True,
        MOREAPP_API_KEY='test-key',
        MOREAPP_CUSTOMER_ID='123',
    )
    @mock.patch('integraciones.moreapp_catalogo_views.list_datasources')
    def test_datasources_tabla_columnas_y_fecha(self, mocked_ds):
        mocked_ds.return_value = [
            {
                'id': '6491e945a2abd076df165abc',
                'name': 'comunas',
                'searchType': 'LOCAL_FALLBACK',
                'enabled': True,
                'lastUpdated': 1687290265881,
                'columnMapping': [{'id': 'id', 'label': 'Id'}, {'id': 'comuna', 'label': 'Comuna'}],
            }
        ]
        self.client.login(username=self.admin.rut, password=self.password)
        resp = self.client.get(reverse('moreapp_api_datasources'))
        self.assertEqual(resp.status_code, 200)
        body = resp.content.decode('utf-8')
        self.assertIn('comunas', body)
        self.assertIn('Comuna', body)
        self.assertIn('Última actualización', body)
        self.assertIn('20/06/2023', body)
        self.assertNotIn('1687290265881', body)
        self.assertIn('js-ds-buscar', body)
        self.assertIn('js-ds-card', body)

    @override_settings(
        MOREAPP_API_ENABLED=True,
        MOREAPP_API_KEY='test-key',
        MOREAPP_CUSTOMER_ID='123',
    )
    @mock.patch('integraciones.moreapp_catalogo_views.list_datasource_entry_rows')
    @mock.patch('integraciones.moreapp_catalogo_views.get_datasource')
    def test_datasource_muestra_contenido_de_filas(self, mocked_get, mocked_rows):
        mocked_get.return_value = {
            'id': '6491e945a2abd076df165abc',
            'name': 'comunas',
            'columnMapping': [{'id': 'id', 'label': 'Id'}, {'id': 'comuna', 'label': 'Comuna'}],
        }
        mocked_rows.return_value = {
            'total': 2,
            'columns': [{'id': 'id', 'label': 'Id'}, {'id': 'comuna', 'label': 'Comuna'}],
            'rows': [
                {'id': '1', 'comuna': 'CONCHALI'},
                {'id': '2', 'comuna': 'SANTIAGO'},
            ],
            'fetched': 2,
            'truncated': False,
            'limit': 250,
        }
        self.client.login(username=self.admin.rut, password=self.password)
        resp = self.client.get(reverse('moreapp_api_datasource', args=['6491e945a2abd076df165abc']))
        self.assertEqual(resp.status_code, 200)
        body = resp.content.decode('utf-8')
        self.assertIn('Contenido de la tabla', body)
        self.assertIn('CONCHALI', body)
        self.assertIn('SANTIAGO', body)
        self.assertIn('js-ds-filas-buscar', body)
        filtrado = self.client.get(
            reverse('moreapp_api_datasource', args=['6491e945a2abd076df165abc']),
            {'query': 'santiago'},
        )
        filtrado_body = filtrado.content.decode('utf-8')
        self.assertIn('SANTIAGO', filtrado_body)
        self.assertIn('CONCHALI', filtrado_body)
        self.assertIn('value="santiago"', filtrado_body)
        self.assertIn('js-ds-fila', filtrado_body)

    @override_settings(
        MOREAPP_API_ENABLED=True,
        MOREAPP_API_KEY='test-key',
        MOREAPP_CUSTOMER_ID='123',
    )
    @mock.patch('integraciones.moreapp_catalogo_views.list_users')
    def test_usuarios_moreapp_filtra_correo(self, mocked_users):
        mocked_users.return_value = [
            {
                'id': 'u1',
                'emailAddress': 'juan@delco.cl',
                'username': 'juan@delco.cl',
                'disabled': False,
                'emailValidated': True,
                'groups': ['g1'],
            },
            {
                'id': 'u2',
                'emailAddress': 'otro@moreapp.com',
                'username': 'otro@moreapp.com',
                'disabled': True,
                'emailValidated': False,
                'groups': [],
            },
        ]
        self.client.login(username=self.admin.rut, password=self.password)
        resp = self.client.get(reverse('usuarios_moreapp'), {'query': 'juan'})
        self.assertEqual(resp.status_code, 200)
        body = resp.content.decode('utf-8')
        self.assertIn('juan@delco.cl', body)
        self.assertNotIn('otro@moreapp.com', body)
        self.assertIn('Usuario MoreApp', body)
        self.assertIn('Usuario interno', body)
        self.assertIn('No se copian a la intranet', body)
        self.assertIn('Técnico MoreApp', body)
        self.assertIn('js-vincular-tecnico', body)
        self.assertIn('navGrupo-configuracion-', body)
        self.assertIn('Técnicos MoreApp', body)
        self.assertIn('Técnicos Certelec', body)

    @override_settings(
        MOREAPP_API_ENABLED=True,
        MOREAPP_API_KEY='test-key',
        MOREAPP_CUSTOMER_ID='123',
    )
    @mock.patch('integraciones.moreapp_catalogo_views.list_datasource_entry_rows')
    @mock.patch('integraciones.moreapp_catalogo_views.list_datasources')
    def test_usuarios_moreapp_muestra_tecnicos_y_certelec(self, mocked_ds, mocked_rows):
        mocked_ds.return_value = [
            {
                'id': '690cdeaea4d2441300ec961d',
                'name': 'Tecnicos',
                'columnMapping': [{'id': 'id', 'label': 'Id'}, {'id': 'NOMBRES', 'label': 'NOMBRES'}],
            },
            {
                'id': '68cab36aca9ce33084120ae2',
                'name': 'Certelec Técnicos',
                'columnMapping': [{'id': 'id', 'label': 'Id'}, {'id': 'nombres', 'label': 'Nombres'}],
            },
        ]
        mocked_rows.return_value = {
            'total': 2,
            'columns': [{'id': 'id', 'label': 'Id'}, {'id': 'NOMBRES', 'label': 'NOMBRES'}],
            'rows': [
                {'id': '1', 'NOMBRES': 'ALEXANDER ANDRES GONTHIER'},
                {'id': '2', 'NOMBRES': 'ASHLY LLANQUIMAN'},
            ],
            'fetched': 2,
            'truncated': False,
        }
        self.client.login(username=self.admin.rut, password=self.password)
        resp = self.client.get(reverse('usuarios_moreapp_tecnicos'))
        self.assertEqual(resp.status_code, 200)
        body = resp.content.decode('utf-8')
        self.assertIn('ALEXANDER ANDRES GONTHIER', body)
        self.assertIn('ASHLY LLANQUIMAN', body)
        self.assertNotIn('vincular técnico', body.lower())
        mocked_rows.return_value = {
            'total': 1,
            'columns': [{'id': 'id', 'label': 'Id'}, {'id': 'nombres', 'label': 'Nombres'}],
            'rows': [{'id': '1', 'nombres': 'Juan Andres Maldonado Perez'}],
            'fetched': 1,
            'truncated': False,
        }
        certelec = self.client.get(reverse('usuarios_moreapp_certelec'))
        self.assertEqual(certelec.status_code, 200)
        certelec_body = certelec.content.decode('utf-8')
        self.assertIn('Juan Andres Maldonado Perez', certelec_body)
        self.assertIn('Certelec Técnicos', certelec_body)

    @override_settings(
        MOREAPP_API_ENABLED=True,
        MOREAPP_API_KEY='test-key',
        MOREAPP_CUSTOMER_ID='123',
    )
    @mock.patch('integraciones.moreapp_registros_views.get_form_version')
    @mock.patch('integraciones.moreapp_registros_views.get_submission')
    @mock.patch('integraciones.moreapp_registros_views.get_form')
    def test_detalle_conserva_filtros_al_volver(self, mocked_form, mocked_sub, mocked_version):
        mocked_form.return_value = {
            'id': 'abc123abc123abc123abc123',
            'name': 'Reposición de Suministro',
            'status': 'ACTIVE',
            'publishedVersion': {'formVersion': 'ver123ver123ver123ver123'},
        }
        mocked_version.return_value = {'fields': []}
        mocked_sub.return_value = {
            'id': 'sub123sub123sub123sub123',
            'info': {'userName': 'Juan Perez', 'date': '2026-10-14T12:00:00Z'},
            'data': {'numCliente': '858678'},
        }
        self.client.login(username=self.admin.rut, password=self.password)
        resp = self.client.get(
            reverse(
                'moreapp_api_registro',
                args=['abc123abc123abc123abc123', 'sub123sub123sub123sub123'],
            ),
            {'tecnico': 'Juan', 'num_cliente': '858678', 'fecha_desde': '2026-10-01'},
        )
        self.assertEqual(resp.status_code, 200)
        body = resp.content.decode('utf-8')
        self.assertIn('tecnico=Juan', body)
        self.assertIn('num_cliente=858678', body)
        self.assertIn('fecha_desde=2026-10-01', body)

    @override_settings(
        MOREAPP_API_ENABLED=True,
        MOREAPP_API_KEY='test-key',
        MOREAPP_CUSTOMER_ID='123',
    )
    @mock.patch('integraciones.moreapp_registros_views.get_form_version')
    @mock.patch('integraciones.moreapp_registros_views.list_submissions')
    @mock.patch('integraciones.moreapp_registros_views.get_form')
    def test_registros_exporta_excel(self, mocked_form, mocked_subs, mocked_version):
        mocked_form.return_value = {
            'id': 'abc123abc123abc123abc123',
            'name': 'Reposición de Suministro',
            'status': 'ACTIVE',
            'publishedVersion': {'formVersion': 'ver123ver123ver123ver123'},
        }
        mocked_version.return_value = {'fields': []}
        mocked_subs.return_value = {
            'totalSize': 1,
            'elements': [
                {
                    'id': 'sub123sub123sub123sub123',
                    'info': {'userName': 'Juan Perez', 'date': '2026-10-14T12:00:00Z'},
                    'data': {'numCliente': 858678, 'tecnicoResponsable': {'NOMBRES': 'Juan Perez'}},
                }
            ],
        }
        self.client.login(username=self.admin.rut, password=self.password)
        resp = self.client.get(
            reverse('moreapp_api_form_registros', args=['abc123abc123abc123abc123']),
            {'tecnico': 'Juan', 'export': 'xlsx'},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertIn(
            'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
            resp['Content-Type'],
        )
        self.assertIn('attachment', resp['Content-Disposition'])
        self.assertGreater(len(resp.content), 100)

    @override_settings(
        MOREAPP_API_ENABLED=True,
        MOREAPP_API_KEY='test-key',
        MOREAPP_CUSTOMER_ID='123',
    )
    @mock.patch('integraciones.moreapp_registros_views.get_form_version')
    @mock.patch('integraciones.moreapp_registros_views.list_submissions')
    @mock.patch('integraciones.moreapp_registros_views.get_form')
    def test_registros_exporta_pdf(self, mocked_form, mocked_subs, mocked_version):
        mocked_form.return_value = {
            'id': 'abc123abc123abc123abc123',
            'name': 'Reposición de Suministro',
            'status': 'ACTIVE',
            'publishedVersion': {'formVersion': 'ver123ver123ver123ver123'},
        }
        mocked_version.return_value = {'fields': []}
        mocked_subs.return_value = {
            'totalSize': 1,
            'elements': [
                {
                    'id': 'sub123sub123sub123sub123',
                    'info': {'userName': 'Juan Perez', 'date': '2026-10-14T12:00:00Z'},
                    'data': {'numCliente': 858678, 'tecnicoResponsable': {'NOMBRES': 'Juan Perez'}},
                }
            ],
        }
        self.client.login(username=self.admin.rut, password=self.password)
        resp = self.client.get(
            reverse('moreapp_api_form_registros', args=['abc123abc123abc123abc123']),
            {'tecnico': 'Juan', 'export': 'pdf'},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp['Content-Type'], 'application/pdf')
        self.assertTrue(resp.content.startswith(b'%PDF'))

    @override_settings(
        MOREAPP_API_ENABLED=True,
        MOREAPP_API_KEY='test-key',
        MOREAPP_CUSTOMER_ID='123',
    )
    @mock.patch('integraciones.moreapp_registros_views.get_form_version')
    @mock.patch('integraciones.moreapp_registros_views.list_submissions')
    @mock.patch('integraciones.moreapp_registros_views.get_form')
    def test_registros_exporta_excel_completo_sobre_1000(self, mocked_form, mocked_subs, mocked_version):
        total = 1200

        def _pagina(form_id, page=0, payload=None):
            size = int((payload or {}).get('pageSize') or 500)
            start = page * size
            elements = []
            for n in range(start, min(total, start + size)):
                elements.append({
                    'id': 'sub%020d' % n,
                    'info': {'userName': 'Juan Perez', 'date': '2026-10-14T12:00:00Z'},
                    'data': {'numCliente': 858678},
                })
            return {'totalSize': total, 'elements': elements}

        mocked_form.return_value = {
            'id': 'abc123abc123abc123abc123',
            'name': 'Reposición de Suministro',
            'status': 'ACTIVE',
            'publishedVersion': {'formVersion': 'ver123ver123ver123ver123'},
        }
        mocked_version.return_value = {'fields': []}
        mocked_subs.side_effect = _pagina
        self.client.login(username=self.admin.rut, password=self.password)
        resp = self.client.get(
            reverse('moreapp_api_form_registros', args=['abc123abc123abc123abc123']),
            {'export': 'xlsx'},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(mocked_subs.call_count, 3)
        from io import BytesIO
        from openpyxl import load_workbook
        book = load_workbook(BytesIO(resp.content))
        sheet = book.active
        self.assertIn('1200 registro', str(sheet['A2'].value))
        self.assertEqual(sheet.max_row, 1204)

    def test_usuarios_internos_distinguen_moreapp(self):
        self.client.login(username=self.admin.rut, password=self.password)
        resp = self.client.get(reverse('usuarios_list'))
        self.assertEqual(resp.status_code, 200)
        body = resp.content.decode('utf-8')
        self.assertIn('data-delco-busqueda', body)
        filtrado = self.client.get(reverse('usuarios_list'), {'q': 'admin_api'})
        self.assertContains(filtrado, 'admin_api')
        self.assertNotContains(filtrado, 'tec_api')
        configuracion = body.split('data-nav-group="configuracion"', 1)[1]
        self.assertIn('Usuarios internos', configuracion)
        self.assertIn('Cuentas MoreApp', configuracion)
        self.assertIn('Interno', body)
        self.assertIn('/usuarios/moreapp/', body)
        self.assertIn('data-bs-toggle="collapse"', body)
        self.assertIn('navGrupo-configuracion-', body)
        self.assertIn('data-nav-group-activo="1"', configuracion)
        self.assertIn('Técnicos MoreApp', configuracion)
        self.assertIn('Técnicos Certelec', configuracion)
        self.assertIn('/usuarios/moreapp/tecnicos/', body)
        self.assertIn('/usuarios/moreapp/certelec/', body)

    @override_settings(
        MOREAPP_API_ENABLED=True,
        MOREAPP_API_KEY='test-key',
        MOREAPP_CUSTOMER_ID='123',
    )
    @mock.patch('integraciones.moreapp_catalogo_views.get_datasource_entries')
    @mock.patch('integraciones.moreapp_catalogo_views.get_datasource')
    @mock.patch('integraciones.moreapp_catalogo_views.list_datasources')
    def test_guardar_fuente_es_opt_in(self, mocked_list, mocked_get, mocked_entries):
        from integraciones.models import MoreAppFuenteInterna

        mocked_list.return_value = [
            {
                'id': '6491e945a2abd076df165abc',
                'name': 'comunas',
                'searchType': 'LOCAL_FALLBACK',
                'enabled': True,
                'columnMapping': [{'id': 'id', 'label': 'Id'}, {'id': 'comuna', 'label': 'Comuna'}],
            },
            {
                'id': '690cdeaea4d2441300ec961d',
                'name': 'Tecnicos',
                'searchType': 'LOCAL_FALLBACK',
                'enabled': True,
                'columnMapping': [{'id': 'id', 'label': 'Id'}, {'id': 'NOMBRES', 'label': 'NOMBRES'}],
            },
        ]
        mocked_get.return_value = mocked_list.return_value[0]
        mocked_entries.return_value = {'numberOfEntries': 33, 'dataKeyList': mocked_list.return_value[0]['columnMapping']}
        self.client.login(username=self.admin.rut, password=self.password)
        save = self.client.post(
            reverse('moreapp_api_datasource_guardar', args=['6491e945a2abd076df165abc'])
        )
        self.assertEqual(save.status_code, 302)
        self.assertTrue(
            MoreAppFuenteInterna.objects.filter(datasource_id='6491e945a2abd076df165abc').exists()
        )
        self.assertEqual(MoreAppFuenteInterna.objects.count(), 1)
        listing = self.client.get(reverse('moreapp_api_datasources'))
        body = listing.content.decode('utf-8')
        self.assertIn('Guardada', body)
        self.assertIn('No se guarda', body)
        self.assertIn('Guardar en intranet', body)
        only_local = self.client.get(reverse('moreapp_api_datasources'), {'solo_internas': '1'})
        only_body = only_local.content.decode('utf-8')
        self.assertIn('comunas', only_body)
        self.assertIn('Tecnicos', only_body)
        self.assertIn('data-intranet="1"', only_body)
        self.assertIn('js-ds-card', only_body)
        self.assertIn('data-ubicacion="intranet"', only_body)

    @override_settings(
        MOREAPP_API_ENABLED=True,
        MOREAPP_API_KEY='test-key',
        MOREAPP_CUSTOMER_ID='123',
    )
    @mock.patch('integraciones.moreapp_catalogo_views.get_datasource_entries')
    @mock.patch('integraciones.moreapp_catalogo_views.get_datasource')
    def test_importar_filas_solo_si_esta_guardada(self, mocked_get, mocked_entries):
        from integraciones.models import MoreAppFuenteFila, MoreAppFuenteInterna

        mocked_get.return_value = {
            'id': '6491e945a2abd076df165abc',
            'name': 'comunas',
            'columnMapping': [{'id': 'id', 'label': 'Id'}, {'id': 'comuna', 'label': 'Comuna'}],
        }
        mocked_entries.return_value = {'numberOfEntries': 2, 'dataKeyList': mocked_get.return_value['columnMapping']}
        self.client.login(username=self.admin.rut, password=self.password)
        archivo = SimpleUploadedFile(
            'comunas.json',
            json.dumps([{'id': 'stgo', 'comuna': 'Santiago'}, {'id': 'maipu', 'comuna': 'Maipu'}]).encode('utf-8'),
            content_type='application/json',
        )
        denied = self.client.post(
            reverse('moreapp_api_datasource_importar', args=['6491e945a2abd076df165abc']),
            {'archivo': archivo},
        )
        self.assertEqual(denied.status_code, 302)
        self.assertEqual(MoreAppFuenteFila.objects.count(), 0)
        self.client.post(reverse('moreapp_api_datasource_guardar', args=['6491e945a2abd076df165abc']))
        archivo2 = SimpleUploadedFile(
            'comunas.json',
            json.dumps([{'id': 'stgo', 'comuna': 'Santiago'}, {'id': 'maipu', 'comuna': 'Maipu'}]).encode('utf-8'),
            content_type='application/json',
        )
        imported = self.client.post(
            reverse('moreapp_api_datasource_importar', args=['6491e945a2abd076df165abc']),
            {'archivo': archivo2},
        )
        self.assertEqual(imported.status_code, 302)
        fuente = MoreAppFuenteInterna.objects.get(datasource_id='6491e945a2abd076df165abc')
        self.assertEqual(fuente.filas.count(), 2)
        self.assertEqual(MoreAppFuenteFila.objects.get(entry_id='stgo').valores.get('comuna'), 'Santiago')
        detail = self.client.get(reverse('moreapp_api_datasource', args=['6491e945a2abd076df165abc']))
        self.assertIn('Santiago', detail.content.decode('utf-8'))
        self.assertIn('Copia en la intranet', detail.content.decode('utf-8'))

    def test_listado_formularios_requiere_login(self):
        resp = self.client.get(reverse('moreapp_formularios_list'))
        self.assertEqual(resp.status_code, 302)
        self.assertIn('/login', resp.url)

    def test_tecnico_ve_formularios_en_sidebar(self):
        self.client.login(username=self.tecnico.rut, password=self.password)
        resp = self.client.get(reverse('dashboard'))
        body = resp.content.decode('utf-8')
        self.assertIn('Formularios asignados', body)
        self.assertNotIn('Pendientes MoreApp', body)
        self.assertNotIn('Catálogo MoreApp', body)
        self.assertNotIn('Tareas MoreApp', body)

    def test_tecnico_sin_asignacion_lista_vacia(self):
        self.client.login(username=self.tecnico.rut, password=self.password)
        resp = self.client.get(reverse('moreapp_formularios_list'))
        self.assertEqual(resp.status_code, 200)
        self.assertIn('No tienes formularios asignados', resp.content.decode('utf-8'))

    def test_tecnico_no_asigna_formularios(self):
        self.client.login(username=self.tecnico.rut, password=self.password)
        resp = self.client.get(
            reverse('moreapp_formulario_asignar', args=['abc123abc123abc123abc123'])
        )
        self.assertEqual(resp.status_code, 403)

    @override_settings(
        MOREAPP_API_ENABLED=True,
        MOREAPP_API_KEY='test-key',
        MOREAPP_CUSTOMER_ID='123',
    )
    @mock.patch('integraciones.moreapp_formularios_views.list_all_forms')
    @mock.patch('integraciones.moreapp_catalogo_views.list_all_forms')
    def test_admin_lista_y_asigna_formulario(self, mocked_catalogo_forms, mocked_list_forms):
        from integraciones.models import MoreAppFormularioAsignado

        form = {
            'id': 'abc123abc123abc123abc123',
            'name': 'Instalacion',
            'status': 'ACTIVE',
            'publishedVersion': {'formVersion': '1'},
        }
        extra = {
            'id': 'def456def456def456def456',
            'name': 'Retiro',
            'status': 'ACTIVE',
            'publishedVersion': {'formVersion': '1'},
        }
        mocked_catalogo_forms.return_value = [form, extra]
        mocked_list_forms.return_value = [form, extra]
        adminis = Usuario.objects.create_user(
            rut='66666666-6',
            email='adm-asig@delco.cl',
            password=self.password,
            nombre='Adm',
            apellido='Asig',
            nombre_interno='adm_api',
            rol='ADMINISTRATIVO',
            is_active=True,
        )
        self.client.login(username=self.admin.rut, password=self.password)
        vacio = self.client.get(reverse('moreapp_formularios_list'))
        self.assertEqual(vacio.status_code, 200)
        self.assertIn('Aún no hay formularios asignados', vacio.content.decode('utf-8'))
        catalogo = self.client.get(reverse('moreapp_api_catalogo'))
        self.assertEqual(catalogo.status_code, 200)
        body = catalogo.content.decode('utf-8')
        self.assertIn('Instalacion', body)
        self.assertIn('Asignar usuarios', body)
        self.assertIn('modalAsignarFormulario', body)
        self.assertIn('type="checkbox"', body)
        self.assertIn('adm_api', body)
        self.assertNotIn('tec_api', body)
        get_page = self.client.get(
            reverse('moreapp_formulario_asignar', args=['abc123abc123abc123abc123'])
        )
        self.assertEqual(get_page.status_code, 302)
        self.assertEqual(get_page.url, reverse('moreapp_api_catalogo'))
        denied = self.client.post(
            reverse('moreapp_formulario_asignar', args=['abc123abc123abc123abc123']),
            {'nombre': 'Instalacion', 'usuarios': [str(self.tecnico.pk)]},
        )
        self.assertEqual(denied.status_code, 302)
        self.assertFalse(
            MoreAppFormularioAsignado.objects.filter(
                usuario=self.tecnico,
                form_id='abc123abc123abc123abc123',
            ).exists()
        )
        MoreAppFormularioAsignado.objects.create(
            usuario=self.tecnico,
            form_id='abc123abc123abc123abc123',
            form_name='Instalacion',
            asignado_por=self.admin,
        )
        post = self.client.post(
            reverse('moreapp_formulario_asignar', args=['abc123abc123abc123abc123']),
            {'nombre': 'Instalacion', 'usuarios': [str(adminis.pk), str(self.admin.pk)]},
        )
        self.assertEqual(post.status_code, 302)
        self.assertEqual(
            MoreAppFormularioAsignado.objects.filter(
                form_id='abc123abc123abc123abc123',
            ).count(),
            3,
        )
        self.assertTrue(
            MoreAppFormularioAsignado.objects.filter(
                usuario=self.tecnico,
                form_id='abc123abc123abc123abc123',
            ).exists()
        )
        self.assertTrue(
            MoreAppFormularioAsignado.objects.filter(
                usuario=adminis,
                form_id='abc123abc123abc123abc123',
            ).exists()
        )
        listing = self.client.get(reverse('moreapp_formularios_list'))
        self.assertEqual(listing.status_code, 200)
        list_body = listing.content.decode('utf-8')
        self.assertIn('Instalacion', list_body)
        self.assertNotIn('Retiro', list_body)
        self.assertIn('adm_api', list_body)
        self.assertNotIn('Asignar usuarios', list_body)
        self.assertNotIn('Ir al catálogo', list_body)

    @override_settings(
        MOREAPP_API_ENABLED=True,
        MOREAPP_API_KEY='test-key',
        MOREAPP_CUSTOMER_ID='123',
    )
    @mock.patch('integraciones.moreapp_formularios_views.list_all_forms')
    def test_reportes_moreapp_lista_solo_formularios_en_registros(self, mocked_forms):
        from integraciones.models import MoreAppFormularioAsignado

        mocked_forms.return_value = [
            {
                'id': 'abc123abc123abc123abc123',
                'name': 'Instalacion',
                'status': 'ACTIVE',
                'publishedVersion': {'formVersion': '1'},
            },
            {
                'id': 'def456def456def456def456',
                'name': 'Retiro',
                'status': 'ACTIVE',
                'publishedVersion': {'formVersion': '1'},
            },
        ]
        MoreAppFormularioAsignado.objects.create(
            usuario=self.admin,
            form_id='abc123abc123abc123abc123',
            form_name='Instalacion',
        )
        self.client.login(username=self.admin.rut, password=self.password)
        vacio_sin = self.client.get(reverse('reportes_moreapp_list'))
        self.assertEqual(vacio_sin.status_code, 200)
        body = vacio_sin.content.decode('utf-8')
        self.assertIn('Instalacion', body)
        self.assertNotIn('Retiro', body)
        self.assertIn('Revisar registros', body)
        self.assertIn('origen=reportes', body)
        self.assertNotIn('Sincronizar', body)

        auditor = Usuario.objects.create_user(
            rut='12121212-1',
            email='auditor-rep@delco.cl',
            password=self.password,
            nombre='Auditor',
            apellido='Rep',
            nombre_interno='auditor_rep',
            rol='AUDITOR',
            is_active=True,
        )
        self.client.login(username=auditor.rut, password=self.password)
        listing = self.client.get(reverse('reportes_moreapp_list'))
        self.assertEqual(listing.status_code, 200)
        list_body = listing.content.decode('utf-8')
        self.assertIn('Instalacion', list_body)
        self.assertNotIn('Retiro', list_body)

    @override_settings(
        MOREAPP_API_ENABLED=True,
        MOREAPP_API_KEY='test-key',
        MOREAPP_CUSTOMER_ID='123',
    )
    @mock.patch('integraciones.moreapp_registros_views.get_form_version')
    @mock.patch('integraciones.moreapp_registros_views.list_submissions')
    @mock.patch('integraciones.moreapp_registros_views.get_form')
    def test_auditor_revisa_registros_de_formulario_asignado(self, mocked_form, mocked_subs, mocked_version):
        from integraciones.models import MoreAppFormularioAsignado

        mocked_form.return_value = {
            'id': 'abc123abc123abc123abc123',
            'name': 'Instalacion',
            'status': 'ACTIVE',
            'publishedVersion': {'formVersion': 'ver123ver123ver123ver123'},
        }
        mocked_version.return_value = {'id': 'ver123ver123ver123ver123', 'fields': []}
        mocked_subs.return_value = []
        MoreAppFormularioAsignado.objects.create(
            usuario=self.admin,
            form_id='abc123abc123abc123abc123',
            form_name='Instalacion',
        )
        auditor = Usuario.objects.create_user(
            rut='13131313-1',
            email='auditor-reg@delco.cl',
            password=self.password,
            nombre='Auditor',
            apellido='Reg',
            nombre_interno='auditor_reg',
            rol='AUDITOR',
            is_active=True,
        )
        self.client.login(username=auditor.rut, password=self.password)
        ok = self.client.get(
            reverse('moreapp_api_form_registros', args=['abc123abc123abc123abc123']) + '?origen=reportes'
        )
        self.assertEqual(ok.status_code, 200)
        denied = self.client.get(
            reverse('moreapp_api_form_registros', args=['def456def456def456def456'])
        )
        self.assertEqual(denied.status_code, 403)

    @override_settings(
        MOREAPP_API_ENABLED=True,
        MOREAPP_API_KEY='test-key',
        MOREAPP_CUSTOMER_ID='123',
    )
    @mock.patch('integraciones.moreapp_formularios_views.list_all_forms')
    def test_tecnico_solo_ve_formularios_asignados(self, mocked_forms):
        from integraciones.models import MoreAppFormularioAsignado

        mocked_forms.return_value = [
            {
                'id': 'abc123abc123abc123abc123',
                'name': 'Instalacion',
                'status': 'ACTIVE',
                'publishedVersion': {'formVersion': '1'},
            },
            {
                'id': 'def456def456def456def456',
                'name': 'Retiro',
                'status': 'ACTIVE',
                'publishedVersion': {'formVersion': '1'},
            },
        ]
        MoreAppFormularioAsignado.objects.create(
            usuario=self.tecnico,
            form_id='abc123abc123abc123abc123',
            form_name='Instalacion',
        )
        self.client.login(username=self.tecnico.rut, password=self.password)
        resp = self.client.get(reverse('moreapp_formularios_list'))
        self.assertEqual(resp.status_code, 200)
        body = resp.content.decode('utf-8')
        self.assertIn('Instalacion', body)
        self.assertNotIn('Retiro', body)
        self.assertNotIn('Asignar usuarios', body)

    @override_settings(
        MOREAPP_API_ENABLED=True,
        MOREAPP_API_KEY='test-key',
        MOREAPP_CUSTOMER_ID='123',
    )
    @mock.patch('integraciones.moreapp_registros_views.get_form_version')
    @mock.patch('integraciones.moreapp_registros_views.list_submissions')
    @mock.patch('integraciones.moreapp_registros_views.get_form')
    def test_tecnico_con_asignacion_accede_registros(self, mocked_form, mocked_subs, mocked_version):
        from integraciones.models import MoreAppFormularioAsignado

        MoreAppFormularioAsignado.objects.create(
            usuario=self.tecnico,
            form_id='abc123abc123abc123abc123',
            form_name='Instalacion',
        )
        mocked_form.return_value = {
            'id': 'abc123abc123abc123abc123',
            'name': 'Instalacion',
            'status': 'ACTIVE',
            'publishedVersion': {'formVersion': 'ver123ver123ver123ver123'},
        }
        mocked_version.return_value = {'id': 'ver123ver123ver123ver123', 'fields': []}
        mocked_subs.return_value = {'data': []}
        self.client.login(username=self.tecnico.rut, password=self.password)
        resp = self.client.get(
            reverse('moreapp_api_form_registros', args=['abc123abc123abc123abc123'])
        )
        self.assertEqual(resp.status_code, 200)
        self.assertIn('Instalacion', resp.content.decode('utf-8'))

    def test_tareas_requiere_login(self):
        resp = self.client.get(reverse('moreapp_tareas_list'))
        self.assertEqual(resp.status_code, 302)
        self.assertIn('/login', resp.url)

    def test_listado_tareas_ofrece_carga_masiva(self):
        self.client.login(username=self.admin.rut, password=self.password)
        resp = self.client.get(reverse('moreapp_tareas_list'))
        self.assertEqual(resp.status_code, 200)
        body = resp.content.decode('utf-8')
        self.assertIn('modalLoteCsv', body)
        self.assertIn('modalLoteClientes', body)
        self.assertIn('modalLoteListado', body)
        self.assertIn('data-bs-target="#modalLoteCsv"', body)
        self.assertIn('data-bs-target="#modalLoteClientes"', body)
        self.assertIn('data-bs-target="#modalLoteListado"', body)
        self.assertIn('data-bs-target="#modalNuevaTarea"', body)
        self.assertIn('modalNuevaTarea', body)
        self.assertIn(reverse('moreapp_tareas_lote_csv'), body)
        self.assertIn(reverse('moreapp_tareas_lote_clientes'), body)
        self.assertIn(reverse('moreapp_tareas_lote_listado'), body)
        self.assertIn(reverse('moreapp_tareas_exportar'), body)
        self.assertIn('delco-import-progress', body)
        self.assertIn('ejecutarImportacionExcel', body)
        self.assertIn('Exportar filtradas', body)
        self.assertIn('cola=en_campo', body)
        self.assertIn('Nueva tarea', body)
        self.assertIn(reverse('moreapp_tareas_estado'), body)
        self.assertIn('consultar({ force: true', body)
        self.assertIn('js-tarea-eliminar', body)
        self.assertIn('btnEliminarTareasSel', body)
        self.assertIn(reverse('moreapp_tareas_eliminar_masivo'), body)

    def test_tecnico_no_accede_tareas(self):
        self.client.login(username=self.tecnico.rut, password=self.password)
        self.assertEqual(self.client.get(reverse('moreapp_tareas_list')).status_code, 403)
        self.assertEqual(self.client.get(reverse('moreapp_tarea_crear')).status_code, 403)
        self.assertEqual(self.client.get(reverse('moreapp_tarea_detalle', args=[1])).status_code, 403)
        self.assertEqual(self.client.get(reverse('moreapp_tarea_pdf', args=[1])).status_code, 403)
        self.assertEqual(self.client.post(reverse('moreapp_tareas_sincronizar')).status_code, 403)
        self.assertEqual(self.client.post(reverse('moreapp_tarea_revisar', args=[1])).status_code, 403)
        self.assertEqual(self.client.get(reverse('moreapp_tareas_exportar')).status_code, 403)
        self.assertEqual(self.client.post(reverse('moreapp_tarea_observaciones', args=[1])).status_code, 403)
        self.assertEqual(self.client.post(reverse('moreapp_tarea_eliminar', args=[1])).status_code, 403)
        self.assertEqual(self.client.post(reverse('moreapp_tareas_eliminar_masivo')).status_code, 403)
        self.assertEqual(self.client.get(reverse('moreapp_tareas_estado')).status_code, 403)

    @override_settings(
        MOREAPP_API_ENABLED=True,
        MOREAPP_API_KEY='test-key',
        MOREAPP_CUSTOMER_ID='123',
    )
    @mock.patch('integraciones.moreapp_tareas_views.list_users')
    @mock.patch('integraciones.moreapp_tareas_views.list_all_forms')
    def test_admin_ve_formulario_de_tarea(self, mocked_forms, mocked_users):
        mocked_forms.return_value = [
            {
                'id': 'abc123abc123abc123abc123',
                'name': 'Instalacion',
                'status': 'ACTIVE',
                'publishedVersion': {'formVersion': 'ver123ver123ver123ver123'},
            }
        ]
        mocked_users.return_value = [
            {
                'id': 'u1',
                'emailAddress': 'campo@more.app',
                'disabled': False,
                'settings': {'displayName': 'Tecnico More'},
                'groups': [{'id': 'g1', 'name': 'Terreno'}],
            }
        ]
        self.client.login(username=self.admin.rut, password=self.password)
        resp = self.client.get(reverse('moreapp_tarea_crear'))
        self.assertEqual(resp.status_code, 200)
        body = resp.content.decode('utf-8')
        self.assertIn('Instalacion', body)
        self.assertIn('campo@more.app', body)
        self.assertIn('Terreno', body)
        self.assertIn('Al momento', body)
        self.assertIn('Fecha y hora programadas', body)
        self.assertIn('Pin, firma, catálogo, dibujo y archivo no se pueden precargar', body)
        self.assertNotIn('No se pudieron cargar grupos', body)
        self.assertIn('Datos del trabajo', body)
        self.assertIn('Tipo de trabajo', body)
        self.assertIn('Proyecto / Carga administrativa', body)

    @override_settings(
        MOREAPP_API_ENABLED=True,
        MOREAPP_API_KEY='test-key',
        MOREAPP_CUSTOMER_ID='123',
    )
    @mock.patch('integraciones.moreapp_tareas_views.list_users')
    @mock.patch('integraciones.moreapp_tareas_views.list_all_forms')
    def test_tarea_omite_formulario_sin_version_publicada(self, mocked_forms, mocked_users):
        mocked_forms.return_value = [
            {
                'id': '6a074c42668c2d11d36cfcf5',
                'name': 'Borrador sin publicar',
                'status': 'ACTIVE',
                'publishedVersion': {'formVersion': ''},
            },
            {
                'id': 'abc123abc123abc123abc123',
                'name': 'Instalacion',
                'status': 'ACTIVE',
                'publishedVersion': {'formVersion': 'ver123ver123ver123ver123'},
            },
        ]
        mocked_users.return_value = [
            {'id': 'u1', 'emailAddress': 'campo@more.app', 'disabled': False}
        ]
        self.client.login(username=self.admin.rut, password=self.password)
        resp = self.client.get(reverse('moreapp_tarea_crear'))
        self.assertEqual(resp.status_code, 200)
        body = resp.content.decode('utf-8')
        self.assertIn('Instalacion', body)
        self.assertNotIn('Borrador sin publicar', body)
        blocked = self.client.post(
            reverse('moreapp_tarea_crear'),
            {
                'form_id': '6a074c42668c2d11d36cfcf5',
                'mensaje': 'Ir a terreno',
                'envio': 'IMMEDIATE',
                'usuarios': ['campo@more.app'],
            },
        )
        self.assertEqual(blocked.status_code, 200)
        self.assertIn('versión publicada', blocked.content.decode('utf-8'))

    @override_settings(
        MOREAPP_API_ENABLED=True,
        MOREAPP_API_KEY='test-key',
        MOREAPP_CUSTOMER_ID='123',
    )
    @mock.patch('integraciones.moreapp_tareas_views.list_users')
    @mock.patch('integraciones.moreapp_tareas_views.list_all_forms')
    def test_administrativo_solo_asigna_formularios_propios(self, mocked_forms, mocked_users):
        from integraciones.models import MoreAppFormularioAsignado, MoreAppTareaEnviada

        mocked_forms.return_value = [
            {
                'id': 'abc123abc123abc123abc123',
                'name': 'Instalacion',
                'status': 'ACTIVE',
                'publishedVersion': {'formVersion': 'ver123ver123ver123ver123'},
            },
            {
                'id': 'def123def123def123def123',
                'name': 'Retiro',
                'status': 'ACTIVE',
                'publishedVersion': {'formVersion': 'ver456ver456ver456ver456'},
            },
        ]
        mocked_users.return_value = [
            {'id': 'u1', 'emailAddress': 'campo@more.app', 'disabled': False}
        ]
        adminis = Usuario.objects.create_user(
            rut='67676767-6',
            email='adm-tareas@delco.cl',
            password=self.password,
            nombre='Adm',
            apellido='Tareas',
            nombre_interno='adm_tareas',
            rol='ADMINISTRATIVO',
            is_active=True,
        )
        MoreAppFormularioAsignado.objects.create(
            usuario=adminis,
            form_id='abc123abc123abc123abc123',
            form_name='Instalacion',
        )
        self.client.login(username=adminis.rut, password=self.password)
        payload = self.client.get(reverse('moreapp_tareas_lote_clientes'), {'json': '1'}).json()
        nombres = [item['name'] for item in payload['formularios']]
        self.assertIn('Instalacion', nombres)
        self.assertNotIn('Retiro', nombres)

        blocked = self.client.post(
            reverse('moreapp_tarea_crear'),
            {
                'form_id': 'def123def123def123def123',
                'mensaje': 'No debe salir',
                'envio': 'IMMEDIATE',
                'usuarios': ['campo@more.app'],
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
            HTTP_ACCEPT='application/json',
        )
        self.assertEqual(blocked.status_code, 400)
        self.assertIn('asignado', blocked.json()['error'].lower())
        self.assertFalse(MoreAppTareaEnviada.objects.exists())

        campos = self.client.get(
            reverse('moreapp_tarea_campos', args=['def123def123def123def123'])
        )
        self.assertEqual(campos.status_code, 403)

    @override_settings(
        MOREAPP_API_ENABLED=True,
        MOREAPP_API_KEY='test-key',
        MOREAPP_CUSTOMER_ID='123',
    )
    @mock.patch('integraciones.moreapp_tareas_views.create_task')
    @mock.patch('integraciones.moreapp_tareas_views.get_form')
    @mock.patch('integraciones.moreapp_tareas_views.list_users')
    @mock.patch('integraciones.moreapp_tareas_views.list_all_forms')
    def test_administrativo_crea_tarea_en_formulario_asignado(
        self, mocked_forms, mocked_users, mocked_get_form, mocked_create
    ):
        from integraciones.models import MoreAppFormularioAsignado, MoreAppTareaEnviada

        form = {
            'id': 'abc123abc123abc123abc123',
            'name': 'Instalacion',
            'status': 'ACTIVE',
            'publishedVersion': {'formVersion': 'ver123ver123ver123ver123'},
        }
        mocked_forms.return_value = [
            form,
            {
                'id': 'def123def123def123def123',
                'name': 'Retiro',
                'status': 'ACTIVE',
                'publishedVersion': {'formVersion': 'ver456ver456ver456ver456'},
            },
        ]
        mocked_users.return_value = [
            {'id': 'u1', 'emailAddress': 'campo@more.app', 'disabled': False}
        ]
        mocked_get_form.return_value = form
        mocked_create.return_value = {'id': 'task-asig-1'}
        adminis = Usuario.objects.create_user(
            rut='68686868-6',
            email='adm-asig@delco.cl',
            password=self.password,
            nombre='Adm',
            apellido='Asig',
            nombre_interno='adm_asig',
            rol='ADMINISTRATIVO',
            is_active=True,
        )
        MoreAppFormularioAsignado.objects.create(
            usuario=adminis,
            form_id='abc123abc123abc123abc123',
            form_name='Instalacion',
        )
        self.client.login(username=adminis.rut, password=self.password)
        resp = self.client.post(
            reverse('moreapp_tarea_crear'),
            {
                'form_id': 'abc123abc123abc123abc123',
                'mensaje': 'Visita asignada',
                'envio': 'IMMEDIATE',
                'usuarios': ['campo@more.app'],
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
            HTTP_ACCEPT='application/json',
        )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertTrue(body.get('ok') or body.get('success'))
        mocked_create.assert_called_once()
        self.assertTrue(MoreAppTareaEnviada.objects.filter(mensaje='Visita asignada').exists())

    @override_settings(
        MOREAPP_API_ENABLED=True,
        MOREAPP_API_KEY='test-key',
        MOREAPP_CUSTOMER_ID='123',
    )
    @mock.patch('integraciones.moreapp_tareas_views.list_users')
    @mock.patch('integraciones.moreapp_tareas_views.list_all_forms')
    def test_admin_ve_todos_los_formularios_en_tareas(self, mocked_forms, mocked_users):
        mocked_forms.return_value = [
            {
                'id': 'abc123abc123abc123abc123',
                'name': 'Instalacion',
                'status': 'ACTIVE',
                'publishedVersion': {'formVersion': 'ver123ver123ver123ver123'},
            },
            {
                'id': 'def123def123def123def123',
                'name': 'Retiro',
                'status': 'ACTIVE',
                'publishedVersion': {'formVersion': 'ver456ver456ver456ver456'},
            },
        ]
        mocked_users.return_value = [
            {'id': 'u1', 'emailAddress': 'campo@more.app', 'disabled': False}
        ]
        self.client.login(username=self.admin.rut, password=self.password)
        payload = self.client.get(reverse('moreapp_tareas_lote_clientes'), {'json': '1'}).json()
        nombres = [item['name'] for item in payload['formularios']]
        self.assertEqual(nombres, ['Instalacion', 'Retiro'])

    @override_settings(
        MOREAPP_API_ENABLED=True,
        MOREAPP_API_KEY='test-key',
        MOREAPP_CUSTOMER_ID='123',
    )
    @mock.patch('integraciones.moreapp_tareas_views.group_names_by_id')
    @mock.patch('integraciones.moreapp_tareas_views.list_users')
    @mock.patch('integraciones.moreapp_tareas_views.list_all_forms')
    def test_grupos_muestran_nombre_oficial_moreapp(self, mocked_forms, mocked_users, mocked_names):
        mocked_forms.return_value = [
            {
                'id': 'abc123abc123abc123abc123',
                'name': 'Instalacion',
                'status': 'ACTIVE',
                'publishedVersion': {'formVersion': 'ver123ver123ver123ver123'},
            }
        ]
        mocked_users.return_value = [
            {
                'id': 'u1',
                'emailAddress': 'campo@more.app',
                'disabled': False,
                'groups': ['65f0a25a128983033c9fd314'],
            }
        ]
        mocked_names.return_value = {'65f0a25a128983033c9fd314': 'Cuadrilla Norte'}
        self.client.login(username=self.admin.rut, password=self.password)
        resp = self.client.get(reverse('moreapp_tarea_crear'))
        self.assertEqual(resp.status_code, 200)
        body = resp.content.decode('utf-8')
        self.assertIn('Cuadrilla Norte', body)
        self.assertNotIn('Grupo 9fd314', body)
        self.assertNotIn('Guardar nombres', body)

    @override_settings(
        MOREAPP_API_ENABLED=True,
        MOREAPP_API_KEY='test-key',
        MOREAPP_CUSTOMER_ID='123',
    )
    @mock.patch('integraciones.moreapp_api.list_users')
    def test_grupos_moreapp_salen_de_usuarios(self, mocked_users):
        from integraciones.moreapp_api import list_groups

        mocked_users.return_value = [
            {'id': 'u1', 'groups': [{'id': 'g1', 'name': 'Terreno'}]},
            {'id': 'u2', 'groups': [{'id': 'g1', 'name': 'Terreno'}, {'id': 'g2', 'name': 'Oficina'}]},
        ]
        groups = list_groups()
        self.assertEqual({item['id'] for item in groups}, {'g1', 'g2'})
        self.assertEqual({item['name'] for item in groups}, {'Terreno', 'Oficina'})

    @override_settings(
        MOREAPP_API_ENABLED=True,
        MOREAPP_API_KEY='test-key',
        MOREAPP_CUSTOMER_ID='123',
    )
    @mock.patch('integraciones.moreapp_tareas_views.create_task')
    @mock.patch('integraciones.moreapp_tareas_views._campos_desde_formulario')
    @mock.patch('integraciones.moreapp_tareas_views.get_form')
    @mock.patch('integraciones.moreapp_tareas_views.list_users')
    @mock.patch('integraciones.moreapp_tareas_views.list_all_forms')
    def test_admin_crea_tarea_inmediata(
        self,
        mocked_forms,
        mocked_users,
        mocked_get_form,
        mocked_campos,
        mocked_create,
    ):
        from integraciones.models import MoreAppTareaEnviada

        form = {
            'id': 'abc123abc123abc123abc123',
            'name': 'Instalacion',
            'status': 'ACTIVE',
            'publishedVersion': {'formVersion': 'ver123ver123ver123ver123'},
        }
        mocked_forms.return_value = [form]
        mocked_users.return_value = [
            {'id': 'u1', 'emailAddress': 'campo@more.app', 'disabled': False}
        ]
        mocked_get_form.return_value = form
        mocked_campos.return_value = [
            {'widget': 'text', 'data_name': 'cliente', 'label': 'Cliente'},
            {'widget': 'signature', 'data_name': 'firma', 'label': 'Firma'},
            {'widget': 'file', 'data_name': 'archivo', 'label': 'Archivo'},
        ]
        mocked_create.return_value = {'id': 'task-99'}
        self.client.login(username=self.admin.rut, password=self.password)
        sin_dest = self.client.post(
            reverse('moreapp_tarea_crear'),
            {
                'form_id': 'abc123abc123abc123abc123',
                'mensaje': 'Ir a terreno',
                'envio': 'IMMEDIATE',
            },
        )
        self.assertEqual(sin_dest.status_code, 200)
        self.assertFalse(MoreAppTareaEnviada.objects.exists())
        programada_sin_fecha = self.client.post(
            reverse('moreapp_tarea_crear'),
            {
                'form_id': 'abc123abc123abc123abc123',
                'mensaje': 'Ir a terreno',
                'envio': 'SCHEDULED',
                'usuarios': ['campo@more.app'],
            },
        )
        self.assertEqual(programada_sin_fecha.status_code, 200)
        self.assertFalse(MoreAppTareaEnviada.objects.exists())
        resp = self.client.post(
            reverse('moreapp_tarea_crear'),
            {
                'form_id': 'abc123abc123abc123abc123',
                'mensaje': 'Instalar medidor',
                'envio': 'IMMEDIATE',
                'usuarios': ['campo@more.app'],
                'ubicacion': 'Av. Principal 100',
                'latitud': '-33.45',
                'longitud': '-70.66',
                'prefill__cliente': 'ACME',
                'prefill__firma': 'no-debe-irse',
                'prefill__archivo': 'tampoco',
            },
        )
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp.url, reverse('moreapp_tareas_list'))
        mocked_create.assert_called_once()
        form_id, payload = mocked_create.call_args[0]
        self.assertEqual(form_id, 'abc123abc123abc123abc123')
        self.assertEqual(payload['recipients'], ['campo@more.app'])
        self.assertEqual(payload['message'], 'Instalar medidor')
        self.assertEqual(payload['publishInfo']['type'], 'IMMEDIATE')
        self.assertEqual(payload['data'], {'cliente': 'ACME'})
        self.assertEqual(payload['location']['formattedValue'], 'Av. Principal 100')
        self.assertEqual(payload['location']['coordinates']['latitude'], -33.45)
        self.assertEqual(payload['location']['coordinates']['longitude'], -70.66)
        tarea = MoreAppTareaEnviada.objects.get()
        self.assertEqual(tarea.task_id, 'task-99')
        self.assertEqual(tarea.mensaje, 'Instalar medidor')
        self.assertEqual(tarea.datos_precarga, {'cliente': 'ACME'})
        self.assertEqual(tarea.estado, 'ASIGNADA')
        self.assertEqual(tarea.cuenta, 'ACME')
        self.assertTrue(tarea.eventos.filter(tipo='CREADA').exists())
        self.assertTrue(tarea.eventos.filter(tipo='ASIGNADA').exists())
        self.assertTrue(tarea.alertas.filter(tipo='CREACION', usuario=self.admin, broadcast=False).exists())
        self.assertFalse(tarea.alertas.filter(tipo='CREACION', broadcast=True).exists())
        listing = self.client.get(reverse('moreapp_tareas_list'))
        self.assertEqual(listing.status_code, 200)
        list_body = listing.content.decode('utf-8')
        self.assertIn('Instalar medidor', list_body)
        self.assertIn('aviso llega en MoreApp, no por correo', list_body)

        ajax_fail = self.client.post(
            reverse('moreapp_tarea_crear'),
            {
                'form_id': 'abc123abc123abc123abc123',
                'mensaje': 'Ir a terreno',
                'envio': 'IMMEDIATE',
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
            HTTP_ACCEPT='application/json',
        )
        self.assertEqual(ajax_fail.status_code, 400)
        self.assertFalse(ajax_fail.json()['success'])

        mocked_create.reset_mock()
        mocked_create.return_value = {'id': 'task-ajax'}
        ajax_ok = self.client.post(
            reverse('moreapp_tarea_crear'),
            {
                'form_id': 'abc123abc123abc123abc123',
                'mensaje': 'Instalar ajax',
                'envio': 'IMMEDIATE',
                'usuarios': ['campo@more.app'],
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
            HTTP_ACCEPT='application/json',
        )
        self.assertEqual(ajax_ok.status_code, 200)
        ajax_payload = ajax_ok.json()
        self.assertTrue(ajax_payload['success'])
        self.assertIn('Tarea creada', ajax_payload['message'])

    @override_settings(
        MOREAPP_API_ENABLED=True,
        MOREAPP_API_KEY='test-key',
        MOREAPP_CUSTOMER_ID='123',
    )
    @mock.patch('integraciones.moreapp_tareas_views.create_task')
    @mock.patch('integraciones.moreapp_tareas_views._campos_desde_formulario')
    @mock.patch('integraciones.moreapp_tareas_views.get_form')
    @mock.patch('integraciones.moreapp_tareas_views.list_users')
    @mock.patch('integraciones.moreapp_tareas_views.list_all_forms')
    def test_tarea_a_grupo_expande_correos_y_no_manda_ids(
        self,
        mocked_forms,
        mocked_users,
        mocked_get_form,
        mocked_campos,
        mocked_create,
    ):
        form = {
            'id': 'abc123abc123abc123abc123',
            'name': 'Instalacion',
            'status': 'ACTIVE',
            'publishedVersion': {'formVersion': 'ver123ver123ver123ver123'},
        }
        mocked_forms.return_value = [form]
        mocked_users.return_value = [
            {
                'id': 'u1',
                'emailAddress': 'campo@more.app',
                'disabled': False,
                'groups': ['g1'],
            },
            {
                'id': 'u2',
                'emailAddress': 'oficina@more.app',
                'disabled': False,
                'groups': ['g1', 'g2'],
            },
            {
                'id': 'u3',
                'emailAddress': 'otro@more.app',
                'disabled': False,
                'groups': ['g2'],
            },
        ]
        mocked_get_form.return_value = form
        mocked_campos.return_value = []
        mocked_create.return_value = {'id': 'task-group-1'}
        self.client.login(username=self.admin.rut, password=self.password)
        crear = self.client.get(reverse('moreapp_tarea_crear'))
        self.assertEqual(crear.status_code, 200)
        crear_body = crear.content.decode('utf-8')
        self.assertIn('2 personas', crear_body)
        self.assertIn('campo@more.app', crear_body)
        self.assertNotIn('Grupo g1', crear_body)
        self.assertNotIn('Grupo 9fd314', crear_body)
        resp = self.client.post(
            reverse('moreapp_tarea_crear'),
            {
                'form_id': 'abc123abc123abc123abc123',
                'mensaje': 'Ir a terreno',
                'envio': 'IMMEDIATE',
                'grupos': ['g1'],
            },
        )
        self.assertEqual(resp.status_code, 302)
        mocked_create.assert_called_once()
        _form_id, payload = mocked_create.call_args[0]
        self.assertEqual(sorted(payload['recipients']), ['campo@more.app', 'oficina@more.app'])
        self.assertNotIn('g1', payload['recipients'])
        self.assertNotIn('groups', payload)
        self.assertEqual(payload['data'], {})
        self.assertNotIn('location', payload)

    @override_settings(
        MOREAPP_API_ENABLED=True,
        MOREAPP_API_KEY='test-key',
        MOREAPP_CUSTOMER_ID='123',
    )
    @mock.patch('integraciones.moreapp_tareas_views._campos_desde_formulario')
    @mock.patch('integraciones.moreapp_tareas_views.get_form')
    def test_campos_precarga_omite_firma_y_archivo(self, mocked_get_form, mocked_campos):
        mocked_get_form.return_value = {'id': 'abc123abc123abc123abc123'}
        mocked_campos.return_value = [
            {'widget': 'text', 'data_name': 'cliente', 'label': 'Cliente'},
            {'widget': 'pin', 'data_name': 'pin', 'label': 'Pin'},
            {'widget': 'signature', 'data_name': 'firma', 'label': 'Firma'},
            {'widget': 'catalog', 'data_name': 'catalogo', 'label': 'Catalogo'},
            {'widget': 'drawing', 'data_name': 'dibujo', 'label': 'Dibujo'},
            {'widget': 'file', 'data_name': 'archivo', 'label': 'Archivo'},
        ]
        self.client.login(username=self.admin.rut, password=self.password)
        resp = self.client.get(
            reverse('moreapp_tarea_campos', args=['abc123abc123abc123abc123'])
        )
        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertTrue(payload['ok'])
        keys = [item['key'] for item in payload['campos']]
        self.assertEqual(keys, ['cliente'])

    def test_tecnico_no_accede_lote_tareas(self):
        self.client.login(username=self.tecnico.rut, password=self.password)
        self.assertEqual(self.client.get(reverse('moreapp_tareas_lote_csv')).status_code, 403)
        self.assertEqual(self.client.get(reverse('moreapp_tareas_lote_clientes')).status_code, 403)
        self.assertEqual(self.client.get(reverse('moreapp_tareas_lote_listado')).status_code, 403)
        self.assertEqual(self.client.get(reverse('moreapp_tareas_lote_plantilla')).status_code, 403)

    @override_settings(
        MOREAPP_API_ENABLED=True,
        MOREAPP_API_KEY='test-key',
        MOREAPP_CUSTOMER_ID='123',
    )
    def test_plantilla_csv_tareas(self):
        import io
        from openpyxl import load_workbook

        self.client.login(username=self.admin.rut, password=self.password)
        resp = self.client.get(reverse('moreapp_tareas_lote_plantilla'))
        self.assertEqual(resp.status_code, 200)
        self.assertIn('attachment; filename="tareas_moreapp.xlsx"', resp['Content-Disposition'])
        wb = load_workbook(io.BytesIO(resp.content))
        ws = wb.active
        self.assertEqual(
            [ws.cell(1, col).value for col in range(1, 5)],
            ['Mensaje', 'Formulario', 'Destinatario', 'Cliente'],
        )
        self.assertIsNone(ws.cell(1, 5).value)
        self.assertIsNone(ws.cell(2, 1).value)
        self.assertNotEqual(ws.cell(1, 1).value, ws.cell(1, 2).value)

    def test_lote_csv_abre_popup_del_listado(self):
        self.client.login(username=self.admin.rut, password=self.password)
        resp = self.client.get(reverse('moreapp_tareas_lote_csv'))
        self.assertEqual(resp.status_code, 302)
        self.assertIn(reverse('moreapp_tareas_list'), resp.url)
        self.assertIn('lote=csv', resp.url)

    @override_settings(
        MOREAPP_API_ENABLED=True,
        MOREAPP_API_KEY='test-key',
        MOREAPP_CUSTOMER_ID='123',
    )
    @mock.patch('integraciones.moreapp_tareas_views.list_datasource_entry_rows')
    @mock.patch('integraciones.moreapp_tareas_views._campos_desde_formulario')
    @mock.patch('integraciones.moreapp_tareas_views.get_form')
    @mock.patch('integraciones.moreapp_tareas_views.create_task')
    @mock.patch('integraciones.moreapp_tareas_views.list_users')
    @mock.patch('integraciones.moreapp_tareas_views.list_all_forms')
    def test_lote_csv_valida_y_crea_tareas(
        self,
        mocked_forms,
        mocked_users,
        mocked_create,
        mocked_get_form,
        mocked_campos,
        mocked_rows,
    ):
        from integraciones.models import MoreAppTareaEnviada

        form = {
            'id': 'abc123abc123abc123abc123',
            'name': 'Instalacion',
            'status': 'ACTIVE',
            'publishedVersion': {'formVersion': 'ver123ver123ver123ver123'},
        }
        mocked_forms.return_value = [form]
        mocked_users.return_value = [
            {
                'id': 'u1',
                'emailAddress': 'campo@more.app',
                'disabled': False,
                'settings': {'displayName': 'Tecnico More'},
                'groups': [{'id': 'g1', 'name': 'Terreno'}],
            }
        ]
        mocked_get_form.return_value = form
        mocked_campos.return_value = [
            {
                'widget': 'search',
                'data_name': 'cliente1',
                'label': 'Cliente',
                'datasource_id': 'dscliente1dscliente1ds01',
            }
        ]
        mocked_rows.return_value = {
            'rows': [{'CUENTA': '1001', 'DIRECCION': 'Calle Uno', 'id': 'row-1'}]
        }
        mocked_create.side_effect = [{'id': 'task-csv-1'}, {'id': 'task-csv-2'}]
        csv_body = (
            'Mensaje,Formulario,Destinatario\n'
            'Visita,Instalacion,campo@more.app\n'
            'Visita grupo,Instalacion,Terreno\n'
            'Mal,No existe,campo@more.app\n'
        )
        self.client.login(username=self.admin.rut, password=self.password)
        resp = self.client.post(
            reverse('moreapp_tareas_lote_csv'),
            {
                'archivo': SimpleUploadedFile(
                    'lote.csv',
                    csv_body.encode('utf-8'),
                    content_type='text/csv',
                )
            },
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(mocked_create.call_count, 2)
        primera = mocked_create.call_args_list[0][0][1]
        self.assertEqual(primera['recipients'], ['campo@more.app'])
        self.assertEqual(primera['message'], 'Visita')
        self.assertEqual(primera['data'], {})
        segunda = mocked_create.call_args_list[1][0][1]
        self.assertEqual(segunda['recipients'], ['campo@more.app'])
        self.assertEqual(segunda['data'], {})
        self.assertEqual(MoreAppTareaEnviada.objects.filter(error='').count(), 2)
        body = resp.content.decode('utf-8')
        self.assertIn('Formulario no encontrado', body)
        self.assertIn('modalLoteCsv', body)
        self.assertIn("var open = 'csv'", body)

        mocked_create.side_effect = [{'id': 'task-csv-3'}, {'id': 'task-csv-4'}]
        ajax = self.client.post(
            reverse('moreapp_tareas_lote_csv'),
            {
                'archivo': SimpleUploadedFile(
                    'lote.csv',
                    csv_body.encode('utf-8'),
                    content_type='text/csv',
                )
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
            HTTP_ACCEPT='application/json',
        )
        self.assertEqual(ajax.status_code, 200)
        payload = ajax.json()
        self.assertFalse(payload['success'])
        self.assertEqual(payload['exitosas'], 2)
        self.assertEqual(payload['fallidas'], 1)
        self.assertEqual(len(payload['resultados']), 3)
        self.assertIn('Formulario no encontrado', payload['resultados'][2]['error'])

    @override_settings(
        MOREAPP_API_ENABLED=True,
        MOREAPP_API_KEY='test-key',
        MOREAPP_CUSTOMER_ID='123',
    )
    @mock.patch('integraciones.moreapp_tareas_views.list_datasource_entry_rows')
    @mock.patch('integraciones.moreapp_tareas_views._campos_desde_formulario')
    @mock.patch('integraciones.moreapp_tareas_views.get_form')
    @mock.patch('integraciones.moreapp_tareas_views.create_task')
    @mock.patch('integraciones.moreapp_tareas_views.list_users')
    @mock.patch('integraciones.moreapp_tareas_views.list_all_forms')
    def test_lote_csv_con_cliente_precarga_la_busqueda(
        self,
        mocked_forms,
        mocked_users,
        mocked_create,
        mocked_get_form,
        mocked_campos,
        mocked_rows,
    ):
        from integraciones.models import MoreAppTareaEnviada

        form = {
            'id': 'abc123abc123abc123abc123',
            'name': 'Instalacion',
            'status': 'ACTIVE',
            'publishedVersion': {'formVersion': 'ver123ver123ver123ver123'},
        }
        mocked_forms.return_value = [form]
        mocked_users.return_value = [
            {'id': 'u1', 'emailAddress': 'campo@more.app', 'disabled': False, 'settings': {}, 'groups': []}
        ]
        mocked_get_form.return_value = form
        mocked_campos.return_value = [
            {'widget': 'text', 'data_name': 'cliente', 'label': 'Cliente'},
            {'widget': 'text', 'data_name': 'nombreDelContacto', 'label': 'Nombre del contacto'},
            {'widget': 'search', 'data_name': 'Buscar_cliente', 'label': 'Buscar cliente',
             'datasource_id': 'dscliente1dscliente1ds01'},
        ]
        mocked_rows.return_value = {'rows': [{'NROCLIENTE': '1001', 'NOMBRE': 'Cliente Uno'}]}
        mocked_create.side_effect = [{'id': 'task-cli-1'}, {'id': 'task-cli-2'}]
        csv_body = (
            'Mensaje,Formulario,Destinatario,Cliente\n'
            'Visita,Instalacion,campo@more.app,1001\n'
            'Visita,Instalacion,campo@more.app,9999\n'
        )
        self.client.login(username=self.admin.rut, password=self.password)
        resp = self.client.post(
            reverse('moreapp_tareas_lote_csv'),
            {'archivo': SimpleUploadedFile('lote.csv', csv_body.encode('utf-8'), content_type='text/csv')},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
            HTTP_ACCEPT='application/json',
        )
        payload = resp.json()
        self.assertEqual(payload['exitosas'], 2)
        primera = mocked_create.call_args_list[0][0][1]
        self.assertEqual(
            primera['data'],
            {'cliente': '1001', 'Buscar_cliente': {'NROCLIENTE': '1001', 'NOMBRE': 'Cliente Uno'}},
        )
        self.assertEqual(mocked_create.call_args_list[1][0][1]['data'], {'cliente': '9999'})
        self.assertEqual([r['precarga'] for r in payload['resultados']], [True, False])
        self.assertEqual(mocked_rows.call_count, 1)
        self.assertEqual(
            set(MoreAppTareaEnviada.objects.values_list('cuenta', flat=True)), {'1001', '9999'}
        )

    @override_settings(
        MOREAPP_API_ENABLED=True,
        MOREAPP_API_KEY='test-key',
        MOREAPP_CUSTOMER_ID='123',
    )
    @mock.patch('integraciones.moreapp_tareas_views.create_task')
    @mock.patch('integraciones.moreapp_tareas_views.get_form')
    @mock.patch('integraciones.moreapp_tareas_views.list_users')
    @mock.patch('integraciones.moreapp_tareas_views.list_all_forms')
    def test_lote_csv_asigna_tecnico_sin_formulario(
        self,
        mocked_forms,
        mocked_users,
        mocked_get_form,
        mocked_create,
    ):
        form = {
            'id': 'abc123abc123abc123abc123',
            'name': 'Instalacion',
            'status': 'ACTIVE',
            'publishedVersion': {'formVersion': 'ver123ver123ver123ver123'},
        }
        mocked_forms.return_value = [form]
        mocked_get_form.return_value = form
        mocked_users.return_value = [
            {
                'id': 'u1',
                'emailAddress': 'campo@more.app',
                'disabled': False,
                'grants': [{'resourceType': 'FORM', 'resourceId': 'abc123abc123abc123abc123'}],
            },
            {
                'id': 'u2',
                'emailAddress': 'otro@more.app',
                'disabled': False,
                'settings': {'displayName': 'Tecnico Sin Formulario'},
                'grants': [{'resourceType': 'FORM', 'resourceId': 'zzzzzzzzzzzzzzzzzzzzzzzz'}],
            },
        ]
        mocked_create.return_value = {'id': 'task-csv-tecnico'}
        oficina = Usuario.objects.create_user(
            rut='55555555-5',
            email='oficina-api@delco.cl',
            password=self.password,
            nombre='Oficina',
            apellido='Api',
            nombre_interno='oficina_api',
            rol='ADMINISTRATIVO',
            is_active=True,
        )
        csv_body = 'Mensaje,Formulario,Destinatario\nVisita,Instalacion,Tecnico Sin Formulario\n'
        self.client.login(username=oficina.rut, password=self.password)
        resp = self.client.post(
            reverse('moreapp_tareas_lote_csv'),
            {
                'archivo': SimpleUploadedFile(
                    'lote.csv',
                    csv_body.encode('utf-8'),
                    content_type='text/csv',
                )
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
            HTTP_ACCEPT='application/json',
        )
        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertTrue(payload['success'])
        self.assertEqual(payload['exitosas'], 1)
        mocked_create.assert_called_once()
        self.assertEqual(mocked_create.call_args[0][1]['recipients'], ['otro@more.app'])

    @override_settings(
        MOREAPP_API_ENABLED=True,
        MOREAPP_API_KEY='test-key',
        MOREAPP_CUSTOMER_ID='123',
    )
    @mock.patch('integraciones.moreapp_tareas_views.list_datasource_entry_rows')
    @mock.patch('integraciones.moreapp_tareas_views._campos_desde_formulario')
    @mock.patch('integraciones.moreapp_tareas_views.get_form')
    @mock.patch('integraciones.moreapp_tareas_views.create_task')
    @mock.patch('integraciones.moreapp_tareas_views.list_users')
    @mock.patch('integraciones.moreapp_tareas_views.list_all_forms')
    def test_lote_desde_clientes_una_tarea_por_cliente(
        self,
        mocked_forms,
        mocked_users,
        mocked_create,
        mocked_get_form,
        mocked_campos,
        mocked_rows,
    ):
        from clientes.models import Cliente
        from integraciones.models import MoreAppTareaEnviada

        form = {
            'id': 'abc123abc123abc123abc123',
            'name': 'Instalacion',
            'status': 'ACTIVE',
            'publishedVersion': {'formVersion': 'ver123ver123ver123ver123'},
        }
        mocked_forms.return_value = [form]
        mocked_users.return_value = [
            {
                'id': 'u1',
                'emailAddress': 'campo@more.app',
                'disabled': False,
                'settings': {'displayName': 'Tecnico More'},
                'groups': [{'id': 'g1', 'name': 'Terreno'}],
            },
            {
                'id': 'u2',
                'emailAddress': 'oficina@more.app',
                'disabled': False,
                'groups': ['g1'],
            },
        ]
        mocked_get_form.return_value = form
        mocked_campos.return_value = [
            {
                'widget': 'search',
                'data_name': 'cliente1',
                'label': 'Cliente',
                'datasource_id': 'dscliente1dscliente1ds01',
            }
        ]
        mocked_rows.return_value = {
            'rows': [{'CUENTA': '1001', 'DIRECCION': 'Calle Uno', 'COMUNA': 'Santiago', 'id': 'row-1'}]
        }
        mocked_create.side_effect = [{'id': 'task-cli-1'}, {'id': 'task-cli-2'}]
        coincidente = Cliente.objects.create(
            numero_cliente='1001',
            direccion='Calle Uno',
            comuna='Santiago',
        )
        sin_match = Cliente.objects.create(
            numero_cliente='2002',
            direccion='Calle Dos',
            comuna='Providencia',
        )
        self.client.login(username=self.admin.rut, password=self.password)
        resp = self.client.post(
            reverse('moreapp_tareas_lote_clientes'),
            {
                'form_id': 'abc123abc123abc123abc123',
                'mensaje': 'Visita masiva',
                'grupos': ['g1'],
                'clientes': [str(coincidente.pk), str(sin_match.pk)],
            },
        )
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(mocked_create.call_count, 2)
        payloads = [call[0][1] for call in mocked_create.call_args_list]
        self.assertCountEqual(payloads[0]['recipients'], ['campo@more.app', 'oficina@more.app'])
        self.assertCountEqual(payloads[1]['recipients'], ['campo@more.app', 'oficina@more.app'])
        cuentas = [
            (item['data'] or {}).get('cliente1', {}).get('CUENTA')
            for item in payloads
        ]
        self.assertEqual(sorted([item for item in cuentas if item]), ['1001'])
        self.assertEqual(MoreAppTareaEnviada.objects.filter(error='').count(), 2)
        mensajes = list(
            MoreAppTareaEnviada.objects.values_list('mensaje', flat=True)
        )
        self.assertTrue(any('1001' in item for item in mensajes))
        self.assertTrue(any('2002' in item for item in mensajes))

    @override_settings(
        MOREAPP_API_ENABLED=True,
        MOREAPP_API_KEY='test-key',
        MOREAPP_CUSTOMER_ID='123',
    )
    @mock.patch('integraciones.moreapp_tareas_views.list_users')
    @mock.patch('integraciones.moreapp_tareas_views.list_all_forms')
    def test_lote_clientes_json_para_popup(self, mocked_forms, mocked_users):
        from clientes.models import Cliente

        mocked_forms.return_value = [
            {
                'id': 'abc123abc123abc123abc123',
                'name': 'Instalacion',
                'status': 'ACTIVE',
                'publishedVersion': {'formVersion': 'ver123ver123ver123ver123'},
            }
        ]
        mocked_users.return_value = [
            {
                'id': 'u1',
                'emailAddress': 'campo@more.app',
                'disabled': False,
                'settings': {'displayName': 'Tecnico More'},
                'groups': [{'id': 'g1', 'name': 'Terreno'}],
            }
        ]
        Cliente.objects.create(numero_cliente='1001', direccion='Calle Uno', comuna='Santiago')
        self.client.login(username=self.admin.rut, password=self.password)
        redir = self.client.get(reverse('moreapp_tareas_lote_clientes'))
        self.assertEqual(redir.status_code, 302)
        self.assertIn('lote=clientes', redir.url)
        resp = self.client.get(reverse('moreapp_tareas_lote_clientes'), {'json': '1'})
        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertTrue(payload['ok'])
        self.assertEqual(payload['formularios'][0]['name'], 'Instalacion')
        self.assertEqual(payload['usuarios'][0]['email'], 'campo@more.app')
        self.assertEqual(payload['clientes'][0]['numero_cliente'], '1001')

    @override_settings(
        MOREAPP_API_ENABLED=True,
        MOREAPP_API_KEY='test-key',
        MOREAPP_CUSTOMER_ID='123',
    )
    @mock.patch('integraciones.moreapp_tareas_views.create_task')
    @mock.patch('integraciones.moreapp_tareas_views.list_users')
    @mock.patch('integraciones.moreapp_tareas_views.list_all_forms')
    def test_lote_listado_crea_cantidad_por_fila(self, mocked_forms, mocked_users, mocked_create):
        from integraciones.models import MoreAppTareaEnviada

        form = {
            'id': 'abc123abc123abc123abc123',
            'name': 'Instalacion',
            'status': 'ACTIVE',
            'publishedVersion': {'formVersion': 'ver123ver123ver123ver123'},
        }
        mocked_forms.return_value = [form]
        mocked_users.return_value = [
            {
                'id': 'u1',
                'emailAddress': 'campo@more.app',
                'disabled': False,
                'settings': {'displayName': 'Tecnico More'},
                'groups': [{'id': 'g1', 'name': 'Terreno'}],
            },
            {
                'id': 'u2',
                'emailAddress': 'oficina@more.app',
                'disabled': False,
                'groups': ['g1'],
            },
        ]
        mocked_create.side_effect = [{'id': 't1'}, {'id': 't2'}, {'id': 't3'}]
        self.client.login(username=self.admin.rut, password=self.password)
        json_resp = self.client.get(reverse('moreapp_tareas_lote_listado'), {'json': '1'})
        self.assertEqual(json_resp.status_code, 200)
        self.assertTrue(json_resp.json()['ok'])
        resp = self.client.post(
            reverse('moreapp_tareas_lote_listado'),
            {
                'mensaje': 'Ronda de terreno',
                'form_id': ['abc123abc123abc123abc123', 'abc123abc123abc123abc123'],
                'destinatario': ['user:campo@more.app', 'group:g1'],
                'cantidad': ['2', '1'],
            },
        )
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(mocked_create.call_count, 3)
        self.assertEqual(MoreAppTareaEnviada.objects.filter(error='').count(), 3)
        mensajes = list(MoreAppTareaEnviada.objects.values_list('mensaje', flat=True))
        self.assertTrue(any('1/2' in item for item in mensajes))
        self.assertTrue(any('2/2' in item for item in mensajes))
        payloads = [call[0][1] for call in mocked_create.call_args_list]
        self.assertEqual(payloads[0]['recipients'], ['campo@more.app'])
        self.assertEqual(sorted(payloads[2]['recipients']), ['campo@more.app', 'oficina@more.app'])

    def test_lote_listado_ignora_filas_vacias_extra(self):
        from integraciones.moreapp_tareas_lote import parse_filas_listado

        class Post(dict):
            def getlist(self, key):
                return list(self.get(key) or [])

        filas, err = parse_filas_listado(
            Post(
                {
                    'form_id': ['abc123abc123abc123abc123', '', ''],
                    'destinatario': ['user:campo@more.app', '', ''],
                    'cantidad': ['2', '1', '1'],
                }
            )
        )
        self.assertEqual(err, '')
        self.assertEqual(len(filas), 1)
        self.assertEqual(filas[0]['cantidad'], 2)
        self.assertEqual(filas[0]['notas'], ['', ''])

    def test_lote_listado_notas_por_tarea_y_filas_vacias(self):
        from integraciones.moreapp_tareas_lote import mensaje_tarea_listado, parse_filas_listado

        class Post(dict):
            def getlist(self, key):
                return list(self.get(key) or [])

        filas, err = parse_filas_listado(
            Post(
                {
                    'form_id': ['abc123abc123abc123abc123', ''],
                    'destinatario': ['user:campo@more.app', ''],
                    'cantidad': ['7', '1'],
                    'mensaje_item': [
                        '',
                        '',
                        'cliente 858678',
                        '',
                        '',
                        '',
                        '',
                        'nota de fila vacia',
                    ],
                }
            )
        )
        self.assertEqual(err, '')
        self.assertEqual(len(filas), 1)
        self.assertEqual(filas[0]['cantidad'], 7)
        self.assertEqual(filas[0]['notas'][2], 'cliente 858678')
        self.assertEqual(filas[0]['notas'].count(''), 6)
        self.assertEqual(mensaje_tarea_listado('Ronda de terreno', '', 1, 7), 'Ronda de terreno · 1/7')
        self.assertEqual(
            mensaje_tarea_listado('Ronda de terreno', 'cliente 858678', 3, 7),
            'Ronda de terreno · cliente 858678',
        )
        self.assertEqual(mensaje_tarea_listado('Ronda de terreno', '', 1, 1), 'Ronda de terreno')

    @override_settings(
        MOREAPP_API_ENABLED=True,
        MOREAPP_API_KEY='test-key',
        MOREAPP_CUSTOMER_ID='123',
    )
    @mock.patch('integraciones.moreapp_tareas_views.create_task')
    @mock.patch('integraciones.moreapp_tareas_views.list_users')
    @mock.patch('integraciones.moreapp_tareas_views.list_all_forms')
    def test_lote_listado_usa_nota_en_una_tarea(self, mocked_forms, mocked_users, mocked_create):
        from integraciones.models import MoreAppTareaEnviada

        form = {
            'id': 'abc123abc123abc123abc123',
            'name': 'Instalacion',
            'status': 'ACTIVE',
            'publishedVersion': {'formVersion': 'ver123ver123ver123ver123'},
        }
        mocked_forms.return_value = [form]
        mocked_users.return_value = [
            {
                'id': 'u1',
                'emailAddress': 'campo@more.app',
                'disabled': False,
                'settings': {'displayName': 'Tecnico More'},
                'groups': [{'id': 'g1', 'name': 'Terreno'}],
            }
        ]
        mocked_create.side_effect = [{'id': 't1'}, {'id': 't2'}, {'id': 't3'}]
        self.client.login(username=self.admin.rut, password=self.password)
        resp = self.client.post(
            reverse('moreapp_tareas_lote_listado'),
            {
                'mensaje': 'Ronda de terreno',
                'form_id': ['abc123abc123abc123abc123'],
                'destinatario': ['user:campo@more.app'],
                'cantidad': ['3'],
                'mensaje_item': ['', 'cliente 858678', ''],
            },
        )
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(mocked_create.call_count, 3)
        mensajes = list(MoreAppTareaEnviada.objects.values_list('mensaje', flat=True))
        self.assertIn('Ronda de terreno · 1/3', mensajes)
        self.assertIn('Ronda de terreno · cliente 858678', mensajes)
        self.assertIn('Ronda de terreno · 3/3', mensajes)

    def test_lote_csv_cuenta_filas_sobre_el_maximo(self):
        from integraciones.moreapp_tareas_lote import MAX_LOTE, parse_lote_csv

        body = 'Mensaje,Formulario,Destinatario\n'
        body += ''.join('m,F%s,a@b.c\n' % idx for idx in range(MAX_LOTE + 1))
        rows, total = parse_lote_csv(body.encode('utf-8'))
        self.assertEqual(total, MAX_LOTE + 1)
        self.assertEqual(len(rows), MAX_LOTE)
        self.assertEqual(rows[-1]['formulario'], 'F%s' % (MAX_LOTE - 1))

    def test_lote_xlsx_usa_hoja_tareas_si_instrucciones_activa(self):
        from io import BytesIO

        from openpyxl import load_workbook

        from integraciones.moreapp_tareas_lote import parse_lote_xlsx, plantilla_xlsx

        wb = load_workbook(BytesIO(plantilla_xlsx()))
        wb['Tareas']['A2'] = 'Visita'
        wb['Tareas']['B2'] = 'Instalacion'
        wb['Tareas']['C2'] = 'campo@more.app'
        wb.active = wb['Instrucciones']
        buf = BytesIO()
        wb.save(buf)
        rows, total = parse_lote_xlsx(buf.getvalue())
        self.assertEqual(total, 1)
        self.assertEqual(rows[0]['formulario'], 'Instalacion')
        self.assertEqual(rows[0]['destinatario'], 'campo@more.app')

    @override_settings(
        MOREAPP_API_ENABLED=True,
        MOREAPP_API_KEY='test-key',
        MOREAPP_CUSTOMER_ID='123',
    )
    @mock.patch(
        'integraciones.moreapp_cuentas.listar_tecnicos_moreapp',
        return_value=[{'id': '1', 'nombre': 'ALEXANDER ANDRES GONTHIER'}],
    )
    def test_vincular_cuenta_moreapp_con_tecnico(self, _mocked_tecnicos):
        from integraciones.models import MoreAppCuentaTecnico

        self.client.login(username=self.admin.rut, password=self.password)
        resp = self.client.post(
            reverse('usuarios_moreapp_vincular'),
            {
                'email': 'campo@more.app',
                'tecnico_id': '1',
                'tecnico_nombre': 'ALEXANDER ANDRES GONTHIER',
                'moreapp_user_id': 'u1',
                'moreapp_nombre': 'Tecnico More',
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
            HTTP_ACCEPT='application/json',
        )
        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertTrue(payload['ok'])
        self.assertEqual(payload['tecnico_id'], '1')
        self.assertEqual(payload['tecnico_nombre'], 'ALEXANDER ANDRES GONTHIER')
        vinculo = MoreAppCuentaTecnico.objects.get(email='campo@more.app')
        self.assertEqual(vinculo.tecnico_entry_id, '1')
        self.assertEqual(vinculo.tecnico_nombre, 'ALEXANDER ANDRES GONTHIER')
        self.assertEqual(vinculo.moreapp_user_id, 'u1')

    def test_tecnico_no_vincula_cuenta_moreapp(self):
        self.client.login(username=self.tecnico.rut, password=self.password)
        resp = self.client.post(
            reverse('usuarios_moreapp_vincular'),
            {'email': 'campo@more.app', 'tecnico_id': str(self.tecnico.pk)},
        )
        self.assertEqual(resp.status_code, 403)

    def test_resolver_destinatario_por_nombre_tecnico(self):
        from integraciones.models import MoreAppCuentaTecnico
        from integraciones.moreapp_tareas_lote import resolver_destinatario

        MoreAppCuentaTecnico.objects.create(
            email='campo@more.app',
            tecnico_entry_id='1',
            tecnico_nombre='ALEXANDER ANDRES GONTHIER',
            moreapp_nombre='Tecnico More',
        )
        usuarios = [{'email': 'campo@more.app', 'nombre': 'Tecnico More', 'username': 'campo'}]
        emails, grupos, error = resolver_destinatario('ALEXANDER ANDRES GONTHIER', usuarios, [])
        self.assertEqual(emails, ['campo@more.app'])
        self.assertEqual(grupos, [])
        self.assertEqual(error, '')

    @override_settings(
        MOREAPP_API_ENABLED=True,
        MOREAPP_API_KEY='test-key',
        MOREAPP_CUSTOMER_ID='123',
    )
    @mock.patch('integraciones.moreapp_tareas_views.list_users')
    @mock.patch('integraciones.moreapp_tareas_views.list_all_forms')
    def test_lote_json_muestra_nombre_tecnico_enlazado(self, mocked_forms, mocked_users):
        from integraciones.models import MoreAppCuentaTecnico

        mocked_forms.return_value = [
            {
                'id': 'abc123abc123abc123abc123',
                'name': 'Instalacion',
                'status': 'ACTIVE',
                'publishedVersion': {'formVersion': 'ver123ver123ver123ver123'},
            }
        ]
        mocked_users.return_value = [
            {
                'id': 'u1',
                'emailAddress': 'campo@more.app',
                'disabled': False,
                'settings': {'displayName': 'Tecnico More'},
                'groups': [],
            }
        ]
        MoreAppCuentaTecnico.objects.create(
            email='campo@more.app',
            tecnico_entry_id='1',
            tecnico_nombre='ALEXANDER ANDRES GONTHIER',
        )
        self.client.login(username=self.admin.rut, password=self.password)
        resp = self.client.get(reverse('moreapp_tareas_lote_clientes'), {'json': '1'})
        self.assertEqual(resp.status_code, 200)
        usuario = resp.json()['usuarios'][0]
        self.assertEqual(usuario['email'], 'campo@more.app')
        self.assertEqual(usuario['nombre'], 'ALEXANDER ANDRES GONTHIER')
        self.assertEqual(usuario['tecnico_nombre'], 'ALEXANDER ANDRES GONTHIER')
        self.assertTrue(usuario['enlazado'])

    def test_listado_tareas_muestra_nombre_tecnico(self):
        from integraciones.models import MoreAppCuentaTecnico, MoreAppTareaEnviada
        from integraciones.moreapp_cuentas import anotar_destinatarios_visibles, etiquetas_destinatarios

        MoreAppCuentaTecnico.objects.create(
            email='campo@more.app',
            tecnico_entry_id='1',
            tecnico_nombre='ALEXANDER ANDRES GONTHIER',
        )
        tarea = MoreAppTareaEnviada.objects.create(
            form_id='abc123abc123abc123abc123',
            form_name='Instalacion',
            mensaje='Visita',
            destinatarios=['campo@more.app'],
            creado_por=self.admin,
        )
        self.assertEqual(etiquetas_destinatarios(tarea.destinatarios), ['ALEXANDER ANDRES GONTHIER'])
        anotar_destinatarios_visibles([tarea])
        self.assertEqual(tarea.destinatarios_visibles, ['ALEXANDER ANDRES GONTHIER'])


class MoreAppTareaCicloTests(TestCase):
    def setUp(self):
        self.password = 'Seguro1234'
        self.admin = Usuario.objects.create_user(
            rut='55555555-5',
            email='admin-ciclo@delco.cl',
            password=self.password,
            nombre='Admin',
            apellido='Ciclo',
            nombre_interno='admin_ciclo',
            rol='ADMIN',
            is_active=True,
        )
        self.administrativo = Usuario.objects.create_user(
            rut='56565656-5',
            email='adm-ciclo@delco.cl',
            password=self.password,
            nombre='Adm',
            apellido='Ciclo',
            nombre_interno='adm_ciclo',
            rol='ADMINISTRATIVO',
            is_active=True,
        )
        self.tecnico = Usuario.objects.create_user(
            rut='57575757-5',
            email='tec-ciclo@delco.cl',
            password=self.password,
            nombre='Tec',
            apellido='Ciclo',
            nombre_interno='tec_ciclo',
            rol='TECNICO',
            is_active=True,
        )

    def _tarea(self, **kwargs):
        from integraciones.models import MoreAppTareaEnviada
        from integraciones.moreapp_tareas_ciclo import registrar_ciclo_envio

        defaults = {
            'form_id': 'abc123abc123abc123abc123',
            'form_name': 'Instalacion',
            'task_id': 'task-ciclo-1',
            'mensaje': 'Visita',
            'destinatarios': ['campo@more.app'],
            'creado_por': self.admin,
            'cuenta': '1001',
        }
        defaults.update(kwargs)
        tarea = MoreAppTareaEnviada.objects.create(**defaults)
        registrar_ciclo_envio(tarea)
        return tarea

    def test_informe_con_cuenta_cierra_una_tarea(self):
        from ordenes_trabajo.models import IntegracionMoreApp
        from integraciones.models import MoreAppTareaAlerta, MoreAppTareaEnviada
        from integraciones.moreapp_tareas_ciclo import intentar_completar_por_informe

        tarea = self._tarea()
        otra = self._tarea(task_id='task-ciclo-2', cuenta='2002', mensaje='Otra')
        registro = IntegracionMoreApp.objects.create(
            moreapp_submission_id='sub-ciclo-1',
            nombre_formulario='Instalacion',
            estado_sincronizacion='PROCESADO',
            datos_recibidos={'id': 'sub-ciclo-1', 'info': {'formId': 'abc123abc123abc123abc123', 'formName': 'Instalacion'}},
            datos_procesados={'cliente_codigo': '1001', 'form_name': 'Instalacion'},
        )
        cerrada = intentar_completar_por_informe(registro)
        self.assertEqual(cerrada.pk, tarea.pk)
        tarea.refresh_from_db()
        otra.refresh_from_db()
        self.assertEqual(tarea.estado, MoreAppTareaEnviada.ESTADO_COMPLETADA)
        self.assertEqual(otra.estado, MoreAppTareaEnviada.ESTADO_ASIGNADA)
        self.assertEqual(tarea.integracion_id, registro.pk)
        self.assertTrue(tarea.eventos.filter(tipo='COMPLETADA').exists())
        self.assertTrue(
            tarea.alertas.filter(
                tipo=MoreAppTareaAlerta.TIPO_COMPLETADO,
                usuario=self.admin,
                broadcast=False,
            ).exists()
        )
        self.assertFalse(tarea.alertas.filter(tipo=MoreAppTareaAlerta.TIPO_COMPLETADO, broadcast=True).exists())
        self.assertIsNone(intentar_completar_por_informe(registro))

    def test_informe_sin_match_no_altera_tareas(self):
        from ordenes_trabajo.models import IntegracionMoreApp
        from integraciones.models import MoreAppTareaEnviada
        from integraciones.moreapp_tareas_ciclo import intentar_completar_por_informe

        tarea = self._tarea()
        registro = IntegracionMoreApp.objects.create(
            moreapp_submission_id='sub-ciclo-2',
            nombre_formulario='Otro form',
            estado_sincronizacion='PROCESADO',
            datos_recibidos={'info': {'formId': 'zzzzzzzzzzzzzzzzzzzzzzzz', 'formName': 'Otro form'}},
            datos_procesados={'cliente_codigo': '9999', 'form_name': 'Otro form'},
        )
        self.assertIsNone(intentar_completar_por_informe(registro))
        tarea.refresh_from_db()
        self.assertEqual(tarea.estado, MoreAppTareaEnviada.ESTADO_ASIGNADA)

    def test_sync_api_marca_completada(self):
        from integraciones.models import MoreAppTareaEnviada
        from integraciones.moreapp_tareas_ciclo import sincronizar_tareas_desde_api

        tarea = self._tarea()
        with mock.patch(
            'integraciones.moreapp_api.list_form_tasks',
            return_value=[{'id': 'task-ciclo-1', 'status': 'COMPLETED'}],
        ):
            stats = sincronizar_tareas_desde_api()
        tarea.refresh_from_db()
        self.assertEqual(stats['completadas'], 1)
        self.assertEqual(tarea.estado, MoreAppTareaEnviada.ESTADO_COMPLETADA)

    def test_revisar_api_completa_si_moreapp_dice_completed(self):
        from integraciones.models import MoreAppTareaEnviada
        from integraciones.moreapp_tareas_ciclo import revisar_tarea_desde_api

        tarea = self._tarea()
        with mock.patch(
            'integraciones.moreapp_api.list_form_tasks',
            return_value=[{'id': 'task-ciclo-1', 'status': 'COMPLETED'}],
        ):
            result = revisar_tarea_desde_api(tarea)
        tarea.refresh_from_db()
        self.assertTrue(result['found'])
        self.assertTrue(result['completada'])
        self.assertEqual(tarea.estado, MoreAppTareaEnviada.ESTADO_COMPLETADA)

    def test_revisar_api_deja_asignada_si_sigue_en_curso(self):
        from integraciones.models import MoreAppTareaEnviada
        from integraciones.moreapp_tareas_ciclo import revisar_tarea_desde_api

        tarea = self._tarea()
        with mock.patch(
            'integraciones.moreapp_api.list_form_tasks',
            return_value=[{'id': 'task-ciclo-1', 'status': 'IN_PROGRESS'}],
        ):
            result = revisar_tarea_desde_api(tarea)
        tarea.refresh_from_db()
        self.assertTrue(result['found'])
        self.assertFalse(result['completada'])
        self.assertEqual(tarea.estado, MoreAppTareaEnviada.ESTADO_ASIGNADA)

    def test_listado_actualiza_estado_sin_boton(self):
        from django.core.cache import cache
        from integraciones.models import MoreAppTareaEnviada
        from integraciones.moreapp_tareas_ciclo import _CACHE_TAREAS_AUTO_SYNC

        tarea = self._tarea()
        cache.delete(_CACHE_TAREAS_AUTO_SYNC)
        self.client.login(username=self.admin.rut, password=self.password)
        with override_settings(MOREAPP_API_ENABLED=True, MOREAPP_API_KEY='test-key', MOREAPP_CUSTOMER_ID='123'):
            with mock.patch(
                'integraciones.moreapp_api.list_form_tasks',
                return_value=[{'id': 'task-ciclo-1', 'status': 'COMPLETED'}],
            ):
                # El HTML del listado ya no sincroniza con MoreApp (evita timeout/500).
                resp = self.client.get(reverse('moreapp_tareas_list'))
                self.assertEqual(resp.status_code, 200)
                tarea.refresh_from_db()
                self.assertEqual(tarea.estado, MoreAppTareaEnviada.ESTADO_ASIGNADA)
                # El sondeo AJAX sí actualiza el estado.
                estado = self.client.get(reverse('moreapp_tareas_estado') + '?ids=%s' % tarea.pk)
        self.assertEqual(estado.status_code, 200)
        tarea.refresh_from_db()
        self.assertEqual(tarea.estado, MoreAppTareaEnviada.ESTADO_COMPLETADA)
        self.assertEqual(estado.json()['tareas'][0]['estado'], MoreAppTareaEnviada.ESTADO_COMPLETADA)

    def test_detalle_actualiza_estado_al_abrir(self):
        from django.core.cache import cache
        from integraciones.models import MoreAppTareaEnviada
        from integraciones.moreapp_tareas_ciclo import _CACHE_TAREAS_AUTO_SYNC

        tarea = self._tarea()
        cache.delete(_CACHE_TAREAS_AUTO_SYNC)
        self.client.login(username=self.admin.rut, password=self.password)
        with override_settings(MOREAPP_API_ENABLED=True, MOREAPP_API_KEY='test-key', MOREAPP_CUSTOMER_ID='123'):
            with mock.patch(
                'integraciones.moreapp_api.list_form_tasks',
                return_value=[{'id': 'task-ciclo-1', 'status': 'COMPLETED'}],
            ):
                resp = self.client.get(reverse('moreapp_tarea_detalle', args=[tarea.pk]))
                self.assertEqual(resp.status_code, 200)
                tarea.refresh_from_db()
                self.assertEqual(tarea.estado, MoreAppTareaEnviada.ESTADO_ASIGNADA)
                self.assertIn(reverse('moreapp_tareas_estado'), resp.content.decode('utf-8'))
                estado = self.client.get(reverse('moreapp_tareas_estado') + '?pk=%s' % tarea.pk)
        self.assertEqual(estado.status_code, 200)
        tarea.refresh_from_db()
        self.assertEqual(tarea.estado, MoreAppTareaEnviada.ESTADO_COMPLETADA)

    def test_listado_y_detalle_ofrecen_revisar_estado(self):
        tarea = self._tarea()
        self.client.login(username=self.admin.rut, password=self.password)
        listing = self.client.get(reverse('moreapp_tareas_list'))
        self.assertEqual(listing.status_code, 200)
        self.assertIn(reverse('moreapp_tareas_sincronizar'), listing.content.decode('utf-8'))
        detalle = self.client.get(reverse('moreapp_tarea_detalle', args=[tarea.pk]))
        self.assertEqual(detalle.status_code, 200)
        self.assertIn(reverse('moreapp_tarea_revisar', args=[tarea.pk]), detalle.content.decode('utf-8'))

    def test_post_revisar_marca_completada(self):
        from integraciones.models import MoreAppTareaEnviada

        tarea = self._tarea()
        self.client.login(username=self.admin.rut, password=self.password)
        with mock.patch(
            'integraciones.moreapp_api.list_form_tasks',
            return_value=[{'id': 'task-ciclo-1', 'status': 'COMPLETED'}],
        ):
            resp = self.client.post(reverse('moreapp_tarea_revisar', args=[tarea.pk]))
        self.assertEqual(resp.status_code, 302)
        tarea.refresh_from_db()
        self.assertEqual(tarea.estado, MoreAppTareaEnviada.ESTADO_COMPLETADA)

    def test_navbar_alerta_personal_del_creador(self):
        from web.moreapp_avisos import construir_aviso_moreapp
        from django.test import RequestFactory
        from django.contrib.sessions.middleware import SessionMiddleware

        self._tarea(creado_por=self.administrativo)
        factory = RequestFactory()

        def _aviso(user):
            request = factory.get('/')
            request.user = user
            SessionMiddleware(lambda req: None).process_request(request)
            request.session.save()
            return construir_aviso_moreapp(request)

        aviso_creador = _aviso(self.administrativo)
        aviso_admin = _aviso(self.admin)
        aviso_tec = _aviso(self.tecnico)
        self.assertGreaterEqual(aviso_creador['tareas_creacion'], 1)
        self.assertGreaterEqual(aviso_creador['tareas_alertas'], 1)
        self.assertEqual(aviso_admin['tareas_creacion'], 0)
        self.assertEqual(aviso_admin['tareas_alertas'], 0)
        self.assertEqual(aviso_tec['tareas_alertas'], 0)

    def test_abrir_listado_no_marca_alertas_leidas(self):
        from integraciones.models import MoreAppTareaAlerta

        self._tarea()
        self.assertTrue(MoreAppTareaAlerta.objects.filter(leida_en__isnull=True).exists())
        self.client.login(username=self.admin.rut, password=self.password)
        resp = self.client.get(reverse('moreapp_notificaciones'))
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data.get('ok'))
        self.assertGreaterEqual(data.get('tareas_alertas') or 0, 1)
        self.assertTrue(MoreAppTareaAlerta.objects.filter(leida_en__isnull=True).exists())

    def test_completado_notifica_al_administrativo_asignador(self):
        from integraciones.models import MoreAppTareaAlerta, MoreAppTareaEvento
        from integraciones.moreapp_tareas_ciclo import completar_tarea

        tarea = self._tarea(creado_por=self.administrativo, task_id='task-adm-1')
        completar_tarea(tarea, origen=MoreAppTareaEvento.ORIGEN_INTRANET)
        self.assertTrue(
            tarea.alertas.filter(
                tipo=MoreAppTareaAlerta.TIPO_COMPLETADO,
                usuario=self.administrativo,
                broadcast=False,
                leida_en__isnull=True,
            ).exists()
        )
        self.assertFalse(
            tarea.alertas.filter(tipo=MoreAppTareaAlerta.TIPO_COMPLETADO, usuario=self.admin).exists()
        )

    def test_inbox_json_listar_y_marcar(self):
        from integraciones.models import MoreAppTareaAlerta, MoreAppTareaEvento
        from integraciones.moreapp_tareas_ciclo import completar_tarea

        tarea = self._tarea(creado_por=self.administrativo)
        completar_tarea(tarea, origen=MoreAppTareaEvento.ORIGEN_INTRANET)
        alerta = MoreAppTareaAlerta.objects.get(
            tarea=tarea,
            tipo=MoreAppTareaAlerta.TIPO_COMPLETADO,
            usuario=self.administrativo,
        )
        self.client.login(username=self.administrativo.rut, password=self.password)
        listing = self.client.get(reverse('moreapp_notificaciones'))
        self.assertEqual(listing.status_code, 200)
        data = listing.json()
        self.assertTrue(data.get('ok'))
        self.assertGreaterEqual(data.get('tareas_completado') or 0, 1)
        ids = [item['id'] for item in data.get('items') or []]
        self.assertIn(alerta.pk, ids)
        leer = self.client.post(
            reverse('moreapp_notificaciones_leer'),
            data={'id': alerta.pk},
            content_type='application/json',
        )
        self.assertEqual(leer.status_code, 200)
        alerta.refresh_from_db()
        self.assertIsNotNone(alerta.leida_en)
        self.assertGreaterEqual(len(leer.json().get('items') or []), 1)
        todas = self.client.post(
            reverse('moreapp_notificaciones_leer'),
            data={'todas': 1},
            content_type='application/json',
        )
        self.assertEqual(todas.status_code, 200)
        self.assertEqual(todas.json().get('tareas_alertas'), 0)

    def test_inbox_no_duplica_personal_y_broadcast(self):
        from integraciones.models import MoreAppTareaAlerta

        tarea = self._tarea()
        MoreAppTareaAlerta.objects.create(
            tarea=tarea,
            tipo=MoreAppTareaAlerta.TIPO_CREACION,
            broadcast=True,
        )
        self.client.login(username=self.admin.rut, password=self.password)
        data = self.client.get(reverse('moreapp_notificaciones')).json()
        mismas = [
            item
            for item in data.get('items') or []
            if item.get('tarea_id') == tarea.pk and item.get('tipo') == 'CREACION'
        ]
        self.assertEqual(len(mismas), 1)

    def test_listado_tiene_formato_terminados_y_acciones(self):
        tarea = self._tarea()
        self.client.login(username=self.admin.rut, password=self.password)
        resp = self.client.get(reverse('moreapp_tareas_list'))
        self.assertEqual(resp.status_code, 200)
        body = resp.content.decode('utf-8')
        self.assertIn('Listado', body)
        self.assertIn('Agregar filtro', body)
        self.assertIn(reverse('moreapp_tarea_detalle', args=[tarea.pk]), body)
        self.assertIn('Ver</span></a>', body)

    @mock.patch('integraciones.moreapp_api.download_registration_file')
    def test_detalle_muestra_contenido_rellenado_y_pdf(self, mocked_download):
        from ordenes_trabajo.models import IntegracionMoreApp
        from integraciones.models import MoreAppTareaEvento
        from integraciones.moreapp_tareas_ciclo import completar_tarea

        mocked_download.return_value = {
            'content': b'%PDF-1.4 informe moreapp',
            'content_type': 'application/pdf',
            'filename': 'Informe%20MoreApp.pdf',
        }
        tarea = self._tarea()
        registro = IntegracionMoreApp.objects.create(
            moreapp_submission_id='sub-detalle-1',
            nombre_formulario='Instalacion',
            estado_sincronizacion='PROCESADO',
            datos_recibidos={
                'mailStatuses': [{'pdfFileId': '7f555c8d-6a67-439c-ad41-da32206657b9'}],
                'data': {
                    'lectura': '1234',
                    'Search': {'CUENTA': '1001', 'NOMBRE': 'Cliente Norte'},
                    'fachada': 'gridfs://registrationFiles/7f555c8d-6a67-439c-ad41-da32206657b9',
                },
            },
            datos_procesados={'cliente_codigo': '1001', 'actividad': 'Cambio medidor'},
        )
        completar_tarea(tarea, origen=MoreAppTareaEvento.ORIGEN_INFORME, integracion=registro)
        self.client.login(username=self.admin.rut, password=self.password)
        detalle = self.client.get(reverse('moreapp_tarea_detalle', args=[tarea.pk]))
        self.assertEqual(detalle.status_code, 200)
        body = detalle.content.decode('utf-8')
        self.assertIn('Contenido rellenado', body)
        self.assertIn('1001', body)
        self.assertIn('Cambio medidor', body)
        self.assertIn('Cliente Norte', body)
        self.assertIn('7f555c8d-6a67-439c-ad41-da32206657b9', body)
        self.assertIn(reverse('moreapp_tarea_pdf', args=[tarea.pk]), body)
        pdf = self.client.get(reverse('moreapp_tarea_pdf', args=[tarea.pk]))
        self.assertEqual(pdf.status_code, 200)
        self.assertEqual(pdf['Content-Type'], 'application/pdf')
        self.assertEqual(pdf.content, b'%PDF-1.4 informe moreapp')
        self.assertIn('Informe MoreApp.pdf', pdf['Content-Disposition'])
        mocked_download.assert_called_once()

    def test_pdf_solo_si_completada(self):
        tarea = self._tarea()
        self.client.login(username=self.admin.rut, password=self.password)
        resp = self.client.get(reverse('moreapp_tarea_pdf', args=[tarea.pk]))
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp.url, reverse('moreapp_tarea_detalle', args=[tarea.pk]))

    @mock.patch('integraciones.moreapp_api.list_submissions', return_value={'elements': []})
    def test_pdf_sin_informe_moreapp_no_arma_uno_interno(self, _mocked_list):
        from integraciones.models import MoreAppTareaEvento
        from integraciones.moreapp_tareas_ciclo import completar_tarea

        tarea = self._tarea()
        completar_tarea(tarea, origen=MoreAppTareaEvento.ORIGEN_API)
        self.client.login(username=self.admin.rut, password=self.password)
        resp = self.client.get(reverse('moreapp_tarea_pdf', args=[tarea.pk]), follow=True)
        self.assertEqual(resp.status_code, 200)
        self.assertNotIn('application/pdf', resp['Content-Type'])
        self.assertContains(resp, 'MoreApp todavía no entrega el informe')

    def test_listado_y_detalle_operativos_tipo_ot(self):
        from clientes.models import Cliente
        from integraciones.models import MoreAppTareaEnviada

        cliente = Cliente.objects.create(
            numero_cliente='CLI-TAREA-001',
            direccion='Calle Tarea 1',
            comuna='Santiago',
            tipo_suministro='ELECTRICO',
            sector='CENTRO',
            customer_name='Cliente Tarea',
            installation_address='Inst Tarea 1',
            meter_manufacturer_id='TEST',
            meter_serial_n_1='SER-TAREA-001',
            activo=True,
        )
        tarea = self._tarea(
            titulo='Instalación medidor',
            tipo_trabajo='INSTALACION',
            cliente=cliente,
            proyecto_carga_administrativa='Carga Norte',
            observaciones='Llevar llave',
            cuenta=cliente.numero_cliente,
        )
        self.client.login(username=self.admin.rut, password=self.password)
        listing = self.client.get(reverse('moreapp_tareas_list') + '?cola=en_campo')
        self.assertEqual(listing.status_code, 200)
        list_body = listing.content.decode('utf-8')
        self.assertIn('Instalación medidor', list_body)
        self.assertIn('Carga Norte', list_body)
        self.assertIn(reverse('moreapp_tareas_exportar'), list_body)
        detalle = self.client.get(reverse('moreapp_tarea_detalle', args=[tarea.pk]))
        self.assertEqual(detalle.status_code, 200)
        detalle_body = detalle.content.decode('utf-8')
        self.assertIn('Instalación', detalle_body)
        self.assertIn('CLI-TAREA-001', detalle_body)
        self.assertIn('Carga Norte', detalle_body)
        self.assertIn('Llevar llave', detalle_body)
        self.assertIn(reverse('moreapp_tarea_observaciones', args=[tarea.pk]), detalle_body)
        self.assertIn(reverse('moreapp_tarea_eliminar', args=[tarea.pk]), detalle_body)
        saved = self.client.post(
            reverse('moreapp_tarea_observaciones', args=[tarea.pk]),
            {'observaciones': 'Ya avisaron al cliente'},
        )
        self.assertEqual(saved.status_code, 302)
        tarea.refresh_from_db()
        self.assertEqual(tarea.observaciones, 'Ya avisaron al cliente')
        export = self.client.get(reverse('moreapp_tareas_exportar') + '?filtrar=1&cola=en_campo')
        self.assertEqual(export.status_code, 200)
        self.assertIn(
            'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
            export['Content-Type'],
        )
        self.assertTrue(export.content[:2] == b'PK')
        deleted = self.client.post(reverse('moreapp_tarea_eliminar', args=[tarea.pk]))
        self.assertEqual(deleted.status_code, 302)
        self.assertFalse(MoreAppTareaEnviada.objects.filter(pk=tarea.pk).exists())

        extra = self._tarea(titulo='Otra para borrar', cuenta=cliente.numero_cliente)
        extra2 = self._tarea(titulo='Tercera para borrar', cuenta=cliente.numero_cliente)
        ajax_one = self.client.post(
            reverse('moreapp_tarea_eliminar', args=[extra.pk]),
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
            HTTP_ACCEPT='application/json',
        )
        self.assertEqual(ajax_one.status_code, 200)
        self.assertTrue(ajax_one.json()['success'])
        self.assertFalse(MoreAppTareaEnviada.objects.filter(pk=extra.pk).exists())
        masivo = self.client.post(
            reverse('moreapp_tareas_eliminar_masivo'),
            {'ids': [extra2.pk]},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
            HTTP_ACCEPT='application/json',
        )
        self.assertEqual(masivo.status_code, 200)
        self.assertTrue(masivo.json()['success'])
        self.assertFalse(MoreAppTareaEnviada.objects.filter(pk=extra2.pk).exists())

    def test_pendientes_moreapp_lista_tareas_sin_completar(self):
        from integraciones.models import MoreAppTareaEnviada

        abierta = self._tarea(titulo='Visita pendiente', mensaje='Sigue en campo')
        cerrada = self._tarea(task_id='task-cerrada', titulo='Visita terminada', mensaje='Ya cerrada', cuenta='9999')
        cerrada.estado = MoreAppTareaEnviada.ESTADO_COMPLETADA
        cerrada.save(update_fields=['estado'])
        self.client.login(username=self.admin.rut, password=self.password)
        resp = self.client.get(reverse('pendientes_operativos'))
        self.assertEqual(resp.status_code, 200)
        body = resp.content.decode('utf-8')
        self.assertIn('Pendientes MoreApp', body)
        self.assertIn('Visita pendiente', body)
        self.assertNotIn('Visita terminada', body)
        self.assertNotIn('Revisión pendiente', body)
        self.assertIn(reverse('moreapp_tarea_detalle', args=[abierta.pk]), body)
        filtrado = self.client.get(reverse('pendientes_operativos') + '?cola=completadas')
        self.assertEqual(filtrado.status_code, 200)
        filtrado_body = filtrado.content.decode('utf-8')
        self.assertNotIn('Visita terminada', filtrado_body)
        self.assertIn('Visita pendiente', filtrado_body)

    def test_estado_json_actualiza_sin_recargar(self):
        from django.core.cache import cache
        from integraciones.models import MoreAppTareaEnviada
        from integraciones.moreapp_tareas_ciclo import _CACHE_TAREAS_AUTO_SYNC

        tarea = self._tarea()
        cache.delete(_CACHE_TAREAS_AUTO_SYNC)
        self.client.login(username=self.admin.rut, password=self.password)
        listing = self.client.get(reverse('moreapp_tareas_list'))
        self.assertEqual(listing.status_code, 200)
        list_body = listing.content.decode('utf-8')
        self.assertIn(reverse('moreapp_tareas_estado'), list_body)
        self.assertIn('setInterval', list_body)
        self.assertIn('consultar()', list_body)
        detalle_abierta = self.client.get(reverse('moreapp_tarea_detalle', args=[tarea.pk]))
        self.assertEqual(detalle_abierta.status_code, 200)
        detalle_abierta_body = detalle_abierta.content.decode('utf-8')
        self.assertIn(reverse('moreapp_tareas_estado'), detalle_abierta_body)
        cache.delete(_CACHE_TAREAS_AUTO_SYNC)
        with override_settings(MOREAPP_API_ENABLED=True, MOREAPP_API_KEY='test-key', MOREAPP_CUSTOMER_ID='123'):
            with mock.patch(
                'integraciones.moreapp_api.list_form_tasks',
                return_value=[{'id': 'task-ciclo-1', 'status': 'COMPLETED'}],
            ):
                resp = self.client.get(
                    reverse('moreapp_tareas_estado') + '?ids=%s' % tarea.pk
                )
        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertTrue(payload['ok'])
        self.assertEqual(payload['tareas'][0]['id'], tarea.pk)
        self.assertEqual(payload['tareas'][0]['estado'], MoreAppTareaEnviada.ESTADO_COMPLETADA)
        tarea.refresh_from_db()
        self.assertEqual(tarea.estado, MoreAppTareaEnviada.ESTADO_COMPLETADA)
        detalle = self.client.get(reverse('moreapp_tarea_detalle', args=[tarea.pk]))
        self.assertEqual(detalle.status_code, 200)
        self.assertIn('Completada', detalle.content.decode('utf-8'))

    def test_boton_revisar_usa_json_sin_recargar(self):
        from django.core.cache import cache
        from integraciones.models import MoreAppTareaEnviada
        from integraciones.moreapp_tareas_ciclo import _CACHE_TAREAS_AUTO_SYNC

        tarea = self._tarea()
        cache.delete(_CACHE_TAREAS_AUTO_SYNC)
        self.client.login(username=self.admin.rut, password=self.password)
        with override_settings(MOREAPP_API_ENABLED=True, MOREAPP_API_KEY='test-key', MOREAPP_CUSTOMER_ID='123'):
            with mock.patch(
                'integraciones.moreapp_api.list_form_tasks',
                return_value=[{'id': 'task-ciclo-1', 'status': 'COMPLETED'}],
            ):
                resp = self.client.get(
                    reverse('moreapp_tareas_estado') + '?force=1&ids=%s' % tarea.pk
                )
        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertTrue(payload['ok'])
        self.assertEqual(payload['aviso']['tipo'], 'success')
        self.assertIn('completada', payload['aviso']['mensaje'].lower())
        self.assertEqual(payload['tareas'][0]['estado'], MoreAppTareaEnviada.ESTADO_COMPLETADA)
        tarea.refresh_from_db()
        self.assertEqual(tarea.estado, MoreAppTareaEnviada.ESTADO_COMPLETADA)

    def test_auditoria_tarea_un_solo_registro_actualizado(self):
        from web.models import AuditLog
        from integraciones.moreapp_tareas_ciclo import registrar_auditoria_tarea

        tarea = self._tarea()
        self.assertEqual(
            AuditLog.objects.filter(entity='MoreAppTarea', entity_id=str(tarea.pk)).count(),
            1,
        )
        log = AuditLog.objects.get(entity='MoreAppTarea', entity_id=str(tarea.pk))
        self.assertEqual(log.action, 'TAREA_CREADA')
        registrar_auditoria_tarea(tarea, 'MODIFICADA', actor_id=self.admin.id, extra={'campo': 'observaciones'})
        self.assertEqual(
            AuditLog.objects.filter(entity='MoreAppTarea', entity_id=str(tarea.pk)).count(),
            1,
        )
        log.refresh_from_db()
        self.assertEqual(log.action, 'TAREA_MODIFICADA')
        self.assertIn('Creada', log.reason)
        self.assertIn('Modificada', log.reason)
        registrar_auditoria_tarea(tarea, 'ELIMINADA', actor_id=self.admin.id)
        self.assertEqual(
            AuditLog.objects.filter(entity='MoreAppTarea', entity_id=str(tarea.pk)).count(),
            1,
        )
        log.refresh_from_db()
        self.assertEqual(log.action, 'TAREA_ELIMINADA')

    def test_registro_errores_incluye_tareas_moreapp(self):
        self._tarea(
            error='Could not find published version for this form',
            task_id='',
            mensaje='Listado · 2930789',
        )
        ok = self._tarea(mensaje='Asignada ok')
        self.client.login(username=self.admin.rut, password=self.password)
        resp = self.client.get(reverse('registro_errores'))
        self.assertEqual(resp.status_code, 200)
        body = resp.content.decode('utf-8')
        self.assertIn('Tareas MoreApp', body)
        self.assertIn('Listado · 2930789', body)
        self.assertIn('Could not find published version for this form', body)
        self.assertNotIn(ok.mensaje, body)
        only_moreapp = self.client.get(reverse('registro_errores') + '?seccion=moreapp')
        self.assertEqual(only_moreapp.status_code, 200)
        self.assertIn('error de envío', only_moreapp.content.decode('utf-8'))


class MoreAppPermisosFormularioTests(TestCase):
    def setUp(self):
        self.password = 'Seguro1234'
        self.admin = Usuario.objects.create_user(
            rut='11111111-1',
            email='admin-perm@delco.cl',
            password=self.password,
            nombre='Admin',
            apellido='Perm',
            nombre_interno='admin_perm',
            rol='ADMIN',
            is_active=True,
        )

    def test_parsea_grants_y_filtra_correos_sin_acceso(self):
        from integraciones.moreapp_permisos import (
            accesos_de_formulario,
            filtrar_destinatarios_por_formulario,
            ids_formulario_de_usuario,
        )

        ids, seen = ids_formulario_de_usuario(
            {
                'emailAddress': 'campo@more.app',
                'grants': [
                    {'resourceType': 'FORM', 'resourceId': 'form-ok'},
                    {'type': 'DATASOURCE', 'resourceId': 'ds-1'},
                ],
            }
        )
        self.assertTrue(seen)
        self.assertEqual(ids, ['form-ok'])
        usuarios = [
            {
                'email': 'campo@more.app',
                'nombre': 'Campo',
                'form_ids': ['form-ok'],
                'conoce_permisos': True,
            },
            {
                'email': 'otro@more.app',
                'nombre': 'Otro',
                'form_ids': ['otro-form'],
                'conoce_permisos': True,
            },
        ]
        ok, error = filtrar_destinatarios_por_formulario(
            ['campo@more.app', 'otro@more.app'], usuarios, 'form-ok'
        )
        self.assertEqual(ok, ['campo@more.app'])
        self.assertEqual(error, '')
        vacio, error_vacio = filtrar_destinatarios_por_formulario(
            ['otro@more.app'], usuarios, 'form-ok'
        )
        self.assertEqual(vacio, [])
        self.assertIn('Ningún destinatario', error_vacio)
        accesos = accesos_de_formulario('form-ok', usuarios)
        self.assertEqual([item['email'] for item in accesos], ['campo@more.app'])

    @override_settings(
        MOREAPP_API_ENABLED=True,
        MOREAPP_API_KEY='test-key',
        MOREAPP_CUSTOMER_ID='123',
    )
    @mock.patch('integraciones.moreapp_tareas_views.create_task')
    @mock.patch('integraciones.moreapp_tareas_views._campos_desde_formulario')
    @mock.patch('integraciones.moreapp_tareas_views.get_form')
    @mock.patch('integraciones.moreapp_tareas_views.list_users')
    @mock.patch('integraciones.moreapp_tareas_views.list_all_forms')
    def test_crear_tarea_asigna_tecnico_aunque_no_tenga_el_formulario(
        self,
        mocked_forms,
        mocked_users,
        mocked_get_form,
        mocked_campos,
        mocked_create,
    ):
        form = {
            'id': 'abc123abc123abc123abc123',
            'name': 'Instalacion',
            'status': 'ACTIVE',
            'publishedVersion': {'formVersion': 'ver123ver123ver123ver123'},
        }
        mocked_forms.return_value = [form]
        mocked_get_form.return_value = form
        mocked_campos.return_value = []
        mocked_users.return_value = [
            {
                'id': 'u1',
                'emailAddress': 'campo@more.app',
                'disabled': False,
                'grants': [{'resourceType': 'FORM', 'resourceId': 'abc123abc123abc123abc123'}],
            },
            {
                'id': 'u2',
                'emailAddress': 'otro@more.app',
                'disabled': False,
                'grants': [{'resourceType': 'FORM', 'resourceId': 'zzzzzzzzzzzzzzzzzzzzzzzz'}],
            },
        ]
        self.client.login(username=self.admin.rut, password=self.password)
        mocked_create.return_value = {'id': 'task-ok'}
        ok = self.client.post(
            reverse('moreapp_tarea_crear'),
            {
                'form_id': 'abc123abc123abc123abc123',
                'mensaje': 'Instalar',
                'envio': 'IMMEDIATE',
                'usuarios': ['otro@more.app'],
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
            HTTP_ACCEPT='application/json',
        )
        self.assertEqual(ok.status_code, 200)
        self.assertTrue(ok.json()['success'])
        mocked_create.assert_called_once()
        recipients = mocked_create.call_args[0][1]['recipients']
        self.assertEqual(recipients, ['otro@more.app'])

    @override_settings(
        MOREAPP_API_ENABLED=True,
        MOREAPP_API_KEY='test-key',
        MOREAPP_CUSTOMER_ID='123',
    )
    @mock.patch('integraciones.moreapp_tareas_views.list_users')
    @mock.patch('integraciones.moreapp_tareas_views.list_all_forms')
    def test_json_lote_incluye_permisos_por_formulario(self, mocked_forms, mocked_users):
        mocked_forms.return_value = [
            {
                'id': 'abc123abc123abc123abc123',
                'name': 'Instalacion',
                'status': 'ACTIVE',
                'publishedVersion': {'formVersion': 'ver123ver123ver123ver123'},
            }
        ]
        mocked_users.return_value = [
            {
                'id': 'u1',
                'emailAddress': 'campo@more.app',
                'disabled': False,
                'grants': [{'resourceType': 'FORM', 'resourceId': 'abc123abc123abc123abc123'}],
                'groups': [{'id': 'g1', 'name': 'Terreno'}],
            },
            {
                'id': 'u2',
                'emailAddress': 'otro@more.app',
                'disabled': False,
                'grants': [],
                'groups': [{'id': 'g1', 'name': 'Terreno'}],
            },
        ]
        self.client.login(username=self.admin.rut, password=self.password)
        resp = self.client.get(reverse('moreapp_tareas_lote_clientes') + '?json=1')
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data['conoce_permisos'])
        by_email = {item['email']: item for item in data['usuarios']}
        self.assertEqual(by_email['campo@more.app']['form_ids'], ['abc123abc123abc123abc123'])
        self.assertEqual(by_email['otro@more.app']['form_ids'], [])
        self.assertEqual(data['grupos'][0]['form_ids'], ['abc123abc123abc123abc123'])
