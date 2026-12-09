"""Menú lateral: grupos, enlaces, roles y contadores en un solo lugar.

Para agregar un área nueva basta sumar un enlace (o un grupo) en MENU.
"""

from typing import Any, Callable, Dict, List, Optional

from django.conf import settings
from django.urls import NoReverseMatch, reverse

TODOS = ('ADMIN', 'GERENCIA', 'ADMINISTRATIVO', 'TECNICO', 'AUDITOR')
GESTION = ('ADMIN', 'ADMINISTRATIVO', 'GERENCIA', 'AUDITOR')
OFICINA = ('ADMIN', 'ADMINISTRATIVO')
SOLO_ADMIN = ('ADMIN',)
PREVENCION = ('ADMIN', 'PREVENCIONISTA')

_URLS_TAREAS = (
    'moreapp_tareas_list', 'moreapp_tarea_crear', 'moreapp_tarea_detalle', 'moreapp_tarea_pdf',
    'moreapp_tareas_sincronizar', 'moreapp_tarea_revisar', 'moreapp_tareas_lote_csv',
    'moreapp_tareas_lote_clientes', 'moreapp_tareas_lote_listado', 'moreapp_tareas_lote_plantilla',
    'moreapp_tareas_exportar', 'moreapp_tarea_observaciones', 'moreapp_tarea_eliminar',
)


def _badge_tareas(aviso):
    return aviso.get('tareas_alertas'), 'success' if aviso.get('tareas_completado') else 'primary'


def _activo_reportes_moreapp(nombre, request):
    origen = request.GET.get('origen')
    if origen in ('reportes', 'operativos'):
        return origen == 'reportes'
    return 'reportes_moreapp' in nombre


def _activo_reportes_operativos(nombre, request):
    origen = request.GET.get('origen')
    if origen in ('reportes', 'operativos'):
        return origen == 'operativos'
    return nombre == 'reportes_hub'


def _activo_catalogo_moreapp(nombre, request):
    return nombre.startswith('moreapp_api_') and nombre != 'moreapp_api_usuarios'


def _en_prevencion(*nombres):
    def regla(nombre, request):
        match = getattr(request, 'resolver_match', None)
        return getattr(match, 'app_name', '') == 'prevencion' and nombre in nombres
    return regla


def _badge_prevencion(aviso):
    from prevencion.services import contador_alertas
    return contador_alertas(), 'danger'


def _en_prevencion(*nombres):
    def regla(nombre, request):
        match = getattr(request, 'resolver_match', None)
        return getattr(match, 'app_name', '') == 'prevencion' and nombre in nombres
    return regla


def _badge_prevencion(aviso):
    from prevencion.services import contador_alertas
    return contador_alertas(), 'danger'


def _enlace(label, icon, url, roles, activo=(), badge=None, fallback=''):
    return {
        'label': label, 'icon': icon, 'url': url, 'roles': roles,
        'activo': activo, 'badge': badge, 'fallback': fallback,
    }


MENU: List[Dict[str, Any]] = [
    {
        'id': 'inicio', 'label': '', 'icon': '',
        'enlaces': [
            _enlace('Dashboard', 'bi-house', 'dashboard', TODOS, ('dashboard',)),
        ],
    },
    {
        'id': 'inventario', 'label': 'Clientes e inventario', 'icon': 'bi-box-seam',
        'enlaces': [
            _enlace('Clientes', 'bi-building', 'clientes_list', TODOS,
                    ('clientes_list', 'cliente_crear', 'cliente_editar')),
            _enlace('Inventario', 'bi-box', 'inventario_list', TODOS, ('inventario_list',)),
            _enlace('Movimientos', 'bi-arrow-left-right', 'movimientos_list', GESTION,
                    ('movimientos_list', 'movimientos_detalle', 'movimientos_historial_equipo')),
        ],
    },
    {
        'id': 'terreno', 'label': 'Terreno MoreApp', 'icon': 'bi-phone',
        'enlaces': [
            _enlace('Tareas MoreApp', 'bi-send-check', 'moreapp_tareas_list', OFICINA, _URLS_TAREAS,
                    badge=_badge_tareas),
            _enlace('Pendientes MoreApp', 'bi-list-check', 'pendientes_operativos', OFICINA,
                    ('pendientes_operativos',), badge=lambda a: (a.get('tareas_abiertas'), 'warning')),
            _enlace('Validar informes', 'bi-clipboard-check', 'validacion_moreapp', OFICINA,
                    ('validacion_moreapp',), badge=lambda a: (a.get('por_revisar'), 'primary'),
                    fallback='/operacional/validacion-moreapp/'),
            _enlace('Formularios asignados', 'bi-ui-checks', 'moreapp_formularios_list', TODOS,
                    ('moreapp_formularios_list',)),
        ],
    },
    {
        'id': 'ordenes', 'label': 'Órdenes de trabajo', 'icon': 'bi-clipboard-check',
        'flag': 'ORDENES_TRABAJO_HABILITADAS',
        'enlaces': [
            _enlace('Órdenes', 'bi-clipboard-check', 'ordenes_list', TODOS,
                    ('ordenes_list', 'orden_crear', 'orden_detalle', 'cambiar_estado_orden')),
            _enlace('Trabajos terminados', 'bi-check2-circle', 'ordenes_terminadas', TODOS,
                    ('ordenes_terminadas',)),
            _enlace('Comprobantes cambio', 'bi-file-earmark-medical', 'comprobantes_cambio_list', GESTION,
                    ('comprobantes_cambio_list',)),
        ],
    },
    {
        'id': 'gestion', 'label': 'Gestión y reportes', 'icon': 'bi-bar-chart-line',
        'enlaces': [
            _enlace('Cargas administrativas', 'bi-kanban', 'cargas_hub', OFICINA,
                    ('cargas_hub', 'cargas_list', 'cargas_crear', 'cargas_detalle')),
            _enlace('Reportes MoreApp', 'bi-clipboard-data', 'reportes_moreapp_list', GESTION,
                    _activo_reportes_moreapp),
            _enlace('Reportes operativos', 'bi-file-earmark-bar-graph', 'reportes_hub', GESTION,
                    _activo_reportes_operativos),
        ],
    },
    {
        'id': 'prevencion', 'label': 'Prevención', 'icon': 'bi-cone-striped',
        'enlaces': [
            _enlace('Panel prevención', 'bi-speedometer2', 'prevencion:panel', PREVENCION,
                    _en_prevencion('panel'), badge=_badge_prevencion),
            _enlace('Vehículos', 'bi-truck', 'prevencion:vehiculos', PREVENCION,
                    _en_prevencion('vehiculos', 'vehiculo_crear', 'vehiculo_detalle', 'vehiculo_editar',
                                   'vehiculo_implementos', 'vehiculo_historial_nuevo',
                                   'vehiculo_mantencion_devolver', 'vehiculo_historial_foto')),
            _enlace('Personal', 'bi-person-vcard', 'prevencion:personal', PREVENCION,
                    _en_prevencion('personal', 'personal_editar')),
            _enlace('EPP', 'bi-cone-striped', 'prevencion:epp', PREVENCION,
                    _en_prevencion('epp', 'epp_crear', 'epp_editar', 'epp_importar', 'epp_plantilla')),
            _enlace('Movimientos EPP', 'bi-arrow-left-right', 'prevencion:epp_movimientos', PREVENCION,
                    _en_prevencion('epp_movimientos', 'epp_movimiento')),
        ],
    },
    {
        'id': 'control', 'label': 'Control y calidad', 'icon': 'bi-shield-check',
        'enlaces': [
            _enlace('Auditoría', 'bi-shield-check', 'auditoria_list', GESTION, ('auditoria_list',)),
            _enlace('Catálogo diagnóstico', 'bi-journal-medical', 'catalogo_diagnostico_list', GESTION,
                    ('catalogo_diagnostico_list',)),
            _enlace('Registro de errores', 'bi-exclamation-octagon', 'registro_errores', OFICINA,
                    ('registro_errores', 'importacion_errores')),
        ],
    },
    {
        'id': 'configuracion', 'label': 'Configuración', 'icon': 'bi-gear',
        'enlaces': [
            _enlace('Usuarios internos', 'bi-people', 'usuarios_list', SOLO_ADMIN,
                    ('usuarios_list', 'usuario_crear', 'usuario_editar')),
            _enlace('Cuentas MoreApp', 'bi-person-badge', 'usuarios_moreapp', SOLO_ADMIN,
                    ('usuarios_moreapp', 'moreapp_api_usuarios')),
            _enlace('Técnicos MoreApp', 'bi-person-gear', 'usuarios_moreapp_tecnicos', SOLO_ADMIN,
                    ('usuarios_moreapp_tecnicos',)),
            _enlace('Técnicos Certelec', 'bi-person-vcard', 'usuarios_moreapp_certelec', SOLO_ADMIN,
                    ('usuarios_moreapp_certelec',)),
            _enlace('Catálogo MoreApp', 'bi-diagram-3', 'moreapp_api_catalogo', SOLO_ADMIN,
                    _activo_catalogo_moreapp),
            _enlace('Soporte / Tickets', 'bi-life-preserver', 'soporte_hub', SOLO_ADMIN,
                    ('soporte_hub', 'soporte_list', 'soporte_crear', 'soporte_detalle')),
        ],
    },
]


def _href(enlace) -> str:
    try:
        return reverse(enlace['url'])
    except NoReverseMatch:
        return enlace['fallback']


def _es_activo(regla, nombre: str, request) -> bool:
    if callable(regla):
        return bool(regla(nombre, request))
    return nombre in regla


def construir_menu(request, aviso: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    user = getattr(request, 'user', None)
    if user is None or not user.is_authenticated:
        return []
    rol = getattr(user, 'rol', '')
    match = getattr(request, 'resolver_match', None)
    nombre = (getattr(match, 'url_name', '') or '') if match else ''
    aviso = aviso or {}
    grupos = []
    for grupo in MENU:
        if grupo.get('flag') and not getattr(settings, grupo['flag'], False):
            continue
        enlaces = []
        for enlace in grupo['enlaces']:
            if rol not in enlace['roles']:
                continue
            href = _href(enlace)
            if not href:
                continue
            contador, color = (0, '')
            badge: Optional[Callable] = enlace['badge']
            if badge is not None:
                contador, color = badge(aviso)
            enlaces.append({
                'label': enlace['label'],
                'icon': enlace['icon'],
                'href': href,
                'activo': bool(nombre) and _es_activo(enlace['activo'], nombre, request),
                'badge': int(contador or 0),
                'badge_color': color,
            })
        if not enlaces:
            continue
        grupos.append({
            'id': grupo['id'],
            'label': grupo['label'],
            'icon': grupo['icon'],
            'enlaces': enlaces,
            'activo': any(item['activo'] for item in enlaces),
            'badge': sum(item['badge'] for item in enlaces),
        })
    return grupos
