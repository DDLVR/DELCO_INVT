from django.urls import path

from . import views

app_name = 'prevencion'

urlpatterns = [
    path('', views.panel_view, name='panel'),
    path('vehiculos/', views.vehiculos_list_view, name='vehiculos'),
    path('vehiculos/nuevo/', views.vehiculo_crear_view, name='vehiculo_crear'),
    path('vehiculos/<int:pk>/', views.vehiculo_detalle_view, name='vehiculo_detalle'),
    path('vehiculos/<int:pk>/editar/', views.vehiculo_editar_view, name='vehiculo_editar'),
    path('vehiculos/<int:pk>/implementos/', views.vehiculo_implementos_view, name='vehiculo_implementos'),
    path('vehiculos/<int:pk>/historial/nuevo/', views.vehiculo_historial_nuevo_view, name='vehiculo_historial_nuevo'),
    path('vehiculos/<int:pk>/historial/<int:registro_id>/devolucion/', views.vehiculo_mantencion_devolver_view,
         name='vehiculo_mantencion_devolver'),
    path('vehiculos/<int:pk>/historial/<int:registro_id>/foto/<str:campo>/', views.vehiculo_historial_foto_view,
         name='vehiculo_historial_foto'),
    path('vehiculos/<int:pk>/foto/<str:campo>/', views.vehiculo_foto_view, name='vehiculo_foto'),
    path('personal/', views.personal_list_view, name='personal'),
    path('personal/<int:usuario_id>/', views.personal_editar_view, name='personal_editar'),
    path('epp/', views.epp_list_view, name='epp'),
    path('epp/nuevo/', views.epp_crear_view, name='epp_crear'),
    path('epp/importar/', views.epp_importar_view, name='epp_importar'),
    path('epp/plantilla/', views.epp_plantilla_view, name='epp_plantilla'),
    path('epp/<int:pk>/', views.epp_editar_view, name='epp_editar'),
    path('epp/movimiento/', views.epp_movimiento_view, name='epp_movimiento'),
    path('epp/movimientos/', views.epp_movimientos_view, name='epp_movimientos'),
]
