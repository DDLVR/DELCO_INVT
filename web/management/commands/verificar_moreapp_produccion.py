"""
Checklist de despliegue MoreApp live en producción (poll /updates/, receptor).

  python manage.py verificar_moreapp_produccion
"""
from __future__ import annotations

from django.conf import settings
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = 'Verifica variables y rutas críticas para MoreApp en producción.'

    def handle(self, *args, **options):
        checks = []

        def ok(label, value, detail=''):
            checks.append((True, label, value, detail))

        def bad(label, value, detail=''):
            checks.append((False, label, value, detail))

        receptor = bool(getattr(settings, 'MOREAPP_RECEPTOR_ENABLED', False))
        api = bool(getattr(settings, 'MOREAPP_API_ENABLED', False))
        debug = bool(getattr(settings, 'DEBUG', False))
        secret = bool(getattr(settings, 'MOREAPP_WEBHOOK_SECRET', None) or getattr(settings, 'MOREAPP_API_TOKEN', None))

        if debug:
            bad('DEBUG', 'True', 'En producción debe ser False')
        else:
            ok('DEBUG', 'False')

        if receptor:
            ok('MOREAPP_RECEPTOR_ENABLED', 'True', 'Proceso receptor/cron debe estar corriendo')
        else:
            bad(
                'MOREAPP_RECEPTOR_ENABLED',
                'False',
                'Sin receptor, la web solo trae con «Traer ahora» / sync manual',
            )

        if api:
            ok('MOREAPP_API_ENABLED', 'True')
        else:
            bad('MOREAPP_API_ENABLED', 'False', 'Habilitar API MoreApp para ingest')

        if secret:
            ok('Credenciales MoreApp', 'configuradas')
        else:
            bad('Credenciales MoreApp', 'faltan', 'Webhook secret / API token')

        # Rutas críticas
        from django.urls import reverse, NoReverseMatch
        for name, hint in (
            ('validacion_moreapp', 'Cola Validación'),
            ('validacion_moreapp_updates', 'Poll incremental /updates/'),
            ('validacion_moreapp_sync', 'Sync / Traer ahora'),
            ('api_moreapp_updates', 'Updates dashboard'),
        ):
            try:
                url = reverse(name)
                ok(f'URL {name}', url, hint)
            except NoReverseMatch:
                bad(f'URL {name}', 'no registrada', hint)

        static_live = (settings.BASE_DIR / 'static' / 'js' / 'delco_moreapp_live.js')
        if static_live.exists():
            ok('static/js/delco_moreapp_live.js', 'presente')
        else:
            bad('static/js/delco_moreapp_live.js', 'ausente', 'Collectstatic / deploy de estáticos')

        self.stdout.write('')
        self.stdout.write('Checklist MoreApp producción')
        self.stdout.write('-' * 48)
        fallos = 0
        for fine, label, value, detail in checks:
            mark = 'OK ' if fine else '!! '
            line = f'{mark}{label}: {value}'
            if detail:
                line += f' — {detail}'
            self.stdout.write(self.style.SUCCESS(line) if fine else self.style.ERROR(line))
            if not fine:
                fallos += 1

        self.stdout.write('-' * 48)
        if fallos:
            self.stdout.write(self.style.WARNING(
                f'{fallos} punto(s) a corregir antes de dar por cerrado el deploy live.'
            ))
        else:
            self.stdout.write(self.style.SUCCESS('Listo para operación MoreApp live.'))
