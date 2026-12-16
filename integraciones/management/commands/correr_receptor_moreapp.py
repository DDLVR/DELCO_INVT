"""
Proceso continuo del receptor MoreApp (independiente de Passenger).

Uso en hosting (misma MySQL / Media):
    python manage.py correr_receptor_moreapp
    python manage.py correr_receptor_moreapp --http
    python manage.py correr_receptor_moreapp --http --host 0.0.0.0 --port 8765
    python manage.py correr_receptor_moreapp --once

Con --http sirve el webhook y /api/internal/moreapp/* en ese puerto.
Sin --http solo corre los ciclos API (~25s) y FTPS; el webhook puede seguir en Passenger.
"""

from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = 'Receptor MoreApp continuo: ciclo API + FTPS (+ HTTP opcional)'

    def add_arguments(self, parser):
        parser.add_argument(
            '--http',
            action='store_true',
            help='Levanta WSGI local con webhook + endpoints internos',
        )
        parser.add_argument('--host', type=str, default=None, help='Host HTTP (default settings)')
        parser.add_argument('--port', type=int, default=None, help='Puerto HTTP (default settings)')
        parser.add_argument(
            '--once',
            action='store_true',
            help='Una pasada API+FTPS y salir (útil para cron / prueba)',
        )

    def handle(self, *args, **options):
        from integraciones.moreapp_receptor import correr_receptor

        self.stdout.write(self.style.SUCCESS('Iniciando receptor MoreApp…'))
        correr_receptor(
            with_http=bool(options.get('http')),
            http_host=options.get('host'),
            http_port=options.get('port'),
            once=bool(options.get('once')),
        )
        self.stdout.write(self.style.WARNING('Receptor finalizado'))
