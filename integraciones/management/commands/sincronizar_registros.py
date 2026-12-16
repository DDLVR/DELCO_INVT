"""
Management command para sincronizar registros MoreApp desde carpetas locales.

Uso:
    python manage.py sincronizar_registros
    python manage.py sincronizar_registros --dry-run
    python manage.py sincronizar_registros --base-dir /ruta/alternativa
    python manage.py sincronizar_registros --limite-web
"""

from django.conf import settings
from django.core.management.base import BaseCommand

from integraciones.moreapp_canales import sincronizar_ftps_carpetas


class Command(BaseCommand):
    help = 'Sincroniza registros MoreApp desde la carpeta FTPS (misma lógica que el botón web)'

    def add_arguments(self, parser):
        parser.add_argument(
            '--dry-run',
            action='store_true',
            help='Detecta carpetas sin guardar en BD',
        )
        parser.add_argument(
            '--base-dir',
            type=str,
            default=None,
            help='Ruta raíz de los registros (sobreescribe MOREAPP_REGISTROS_DIR de settings)',
        )
        parser.add_argument(
            '--limite-web',
            action='store_true',
            help='Aplica los mismos topes de tiempo/archivos que el sync web',
        )

    def handle(self, *args, **options):
        dry_run = options['dry_run']
        base_dir = options['base_dir']
        limite_web = options['limite_web']

        if dry_run:
            self.stdout.write(self.style.WARNING('Modo DRY-RUN — no se guardará nada'))

        self.stdout.write(f'Leyendo registros desde: {base_dir or "settings.MOREAPP_REGISTROS_DIR"}')

        kwargs = {
            'origen': 'cron' if limite_web else 'comando',
            'base_dir': base_dir,
            'dry_run': dry_run,
            'registrar_ops': not dry_run,
        }
        if limite_web:
            kwargs['max_segundos'] = getattr(settings, 'MOREAPP_WEB_SYNC_MAX_SEGUNDOS', 30)
            kwargs['max_archivos'] = getattr(settings, 'MOREAPP_WEB_SYNC_MAX_ARCHIVOS', 40)
            kwargs['reprocesar_duplicados'] = not getattr(
                settings, 'MOREAPP_WEB_SKIP_DUPLICATE_REPROCESS', True
            )
            self.stdout.write(
                f'Límites web: max_segundos={kwargs["max_segundos"]} '
                f'max_archivos={kwargs["max_archivos"]}'
            )
        else:
            # Sin tope: corrida batch completa
            kwargs['max_segundos'] = None
            kwargs['max_archivos'] = None
            kwargs['reprocesar_duplicados'] = True

        stats = sincronizar_ftps_carpetas(**kwargs)

        self.stdout.write('')
        self.stdout.write(self.style.SUCCESS(f'  Nuevos:      {stats["nuevos"]}'))
        self.stdout.write(f'  Duplicados:  {stats["duplicados"]}')
        self.stdout.write(f'  Alertas:     {stats["alertas"]}')
        if stats['errores']:
            self.stdout.write(self.style.ERROR(f'  Errores:     {stats["errores"]}'))
        else:
            self.stdout.write(f'  Errores:     {stats["errores"]}')
        self.stdout.write(f'  Omitidos:    {stats["omitidos"]}')
        if stats.get('incompleto'):
            self.stdout.write(self.style.WARNING(
                f'  Incompleto:  sí ({stats.get("motivo_corte") or "límite"})'
            ))
        self.stdout.write(f'  Revisadas:   {stats.get("carpetas_revisadas", 0)}')
        self.stdout.write(f'  Modo:        {stats.get("modo", "")}')
