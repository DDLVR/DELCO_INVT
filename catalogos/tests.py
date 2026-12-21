from django.test import Client, TestCase
from django.urls import reverse

from catalogos.models import CatalogoDiagnostico
from usuarios.models import Usuario


class CatalogoDiagnosticoTests(TestCase):
    def setUp(self):
        self.password = 'admin1234'
        self.admin = Usuario.objects.create_user(
            rut='97979797-7',
            email='admin_cat@delco.cl',
            password=self.password,
            nombre='Admin',
            apellido='Cat',
            nombre_interno='admin_cat',
            rol='ADMIN',
            is_active=True,
            is_staff=True,
        )
        self.client = Client()
        self.client.login(rut=self.admin.rut, password=self.password)

    def test_catalogo_inicial_cargado(self):
        self.assertGreaterEqual(CatalogoDiagnostico.objects.filter(activo=True).count(), 20)
        self.assertTrue(
            CatalogoDiagnostico.objects.filter(
                activo=True, categoria='TAREAS', origen__icontains='formulario no aparece'
            ).exists()
        )

    def test_vista_catalogo_accesible(self):
        from django.test import RequestFactory
        from catalogos.views import catalogo_diagnostico_list_view

        request = RequestFactory().get('/catalogos/diagnostico/')
        request.user = self.admin
        response = catalogo_diagnostico_list_view(request)
        self.assertEqual(response.status_code, 200)
        body = response.content.decode()
        self.assertIn('Medidor en terreno distinto al sistema', body)
        self.assertIn('Tareas MoreApp', body)
        self.assertNotIn('StarBeat', body)

    def test_crud_crear_y_desactivar(self):
        resp = self.client.post(
            reverse('catalogo_diagnostico_crear'),
            {
                'categoria': 'SISTEMA',
                'origen': 'Prueba CRUD gap PDF',
                'solucion': 'Actualizar en plataforma',
                'orden': '99',
                'activo': '1',
            },
        )
        self.assertEqual(resp.status_code, 302)
        item = CatalogoDiagnostico.objects.get(origen='Prueba CRUD gap PDF')
        self.assertTrue(item.activo)
        resp2 = self.client.post(reverse('catalogo_diagnostico_desactivar', args=[item.pk]))
        self.assertEqual(resp2.status_code, 302)
        item.refresh_from_db()
        self.assertFalse(item.activo)
