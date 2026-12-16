"""
WSGI del módulo receptor MoreApp (proceso aparte del Passenger web).

Misma carpeta, mismo .env → misma MySQL y MEDIA_ROOT.
En Hostingplus: segunda Python App apuntando aquí, o
`python manage.py correr_receptor_moreapp --http`.
"""
import logging
import os
import sys

current_dir = os.path.dirname(os.path.abspath(__file__))
logfile = os.environ.get('RECEPTOR_WSGI_LOGFILE', os.path.join(current_dir, 'receptor_wsgi.log'))
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s %(levelname)s %(message)s',
    handlers=[logging.FileHandler(logfile, encoding='utf-8'), logging.StreamHandler()],
)

try:
    import pymysql

    pymysql.install_as_MySQLdb()
except Exception as exc:
    logging.warning('PyMySQL no disponible: %s', exc)

sys.path.insert(0, current_dir)

try:
    from dotenv import load_dotenv

    load_dotenv(os.path.join(current_dir, '.env'))
except Exception as exc:
    logging.info('Sin dotenv (%s)', exc)

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings_production')
os.environ['MOREAPP_RECEPTOR_PROCESS'] = '1'
os.environ.setdefault('MOREAPP_RECEPTOR_ENABLED', 'true')

from django.core.wsgi import get_wsgi_application  # noqa: E402

application = get_wsgi_application()
