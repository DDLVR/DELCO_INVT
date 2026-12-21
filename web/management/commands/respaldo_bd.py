"""
Respaldo automático de la base de datos (PDF §14).

Ejemplos:
  python manage.py respaldo_bd
  python manage.py respaldo_bd --destino backups/

En producción: programar con cron/Task Scheduler diariamente.
"""
from __future__ import annotations

import os
import subprocess
from datetime import datetime
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = 'Genera un dump SQL (MySQL/MariaDB) o sqlite de la base configurada.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--destino',
            default='backups',
            help='Carpeta relativa al BASE_DIR o ruta absoluta (default: backups/)',
        )

    def handle(self, *args, **options):
        destino = Path(options['destino'])
        if not destino.is_absolute():
            destino = Path(settings.BASE_DIR) / destino
        destino.mkdir(parents=True, exist_ok=True)

        db = settings.DATABASES['default']
        engine = (db.get('ENGINE') or '').lower()
        stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
        nombre = db.get('NAME') or 'delco'

        if 'sqlite' in engine:
            src = Path(nombre)
            if not src.is_absolute():
                src = Path(settings.BASE_DIR) / src
            out = destino / f'respaldo_sqlite_{stamp}.db'
            import shutil
            shutil.copy2(src, out)
            self.stdout.write(self.style.SUCCESS(f'Respaldo SQLite: {out}'))
            return

        if 'mysql' in engine or 'mariadb' in engine:
            out = destino / f'respaldo_mysql_{stamp}.sql'
            host = db.get('HOST') or '127.0.0.1'
            port = str(db.get('PORT') or '3306')
            user = db.get('USER') or ''
            password = db.get('PASSWORD') or ''
            env = os.environ.copy()
            if password:
                env['MYSQL_PWD'] = password
            cmd = [
                'mysqldump',
                f'--host={host}',
                f'--port={port}',
                f'--user={user}',
                '--single-transaction',
                '--routines',
                '--triggers',
                str(nombre),
            ]
            try:
                with open(out, 'wb') as fh:
                    proc = subprocess.run(cmd, env=env, stdout=fh, stderr=subprocess.PIPE, check=False)
            except FileNotFoundError as exc:
                raise CommandError(
                    'mysqldump no está en el PATH. Instálalo o usa un dump del hosting.'
                ) from exc
            if proc.returncode != 0:
                err = (proc.stderr or b'').decode('utf-8', errors='replace')
                raise CommandError(f'mysqldump falló: {err}')
            self.stdout.write(self.style.SUCCESS(f'Respaldo MySQL: {out}'))
            return

        raise CommandError(f'Motor no soportado para respaldo automático: {engine}')
