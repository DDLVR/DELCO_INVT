from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from web.decorators import role_required

from .models import CatalogoDiagnostico


@login_required
@role_required(['ADMIN', 'ADMINISTRATIVO', 'SUPERVISOR', 'AUDITOR', 'GERENCIA', 'SOLO_LECTURA'])
def catalogo_diagnostico_list_view(request):
    categoria = (request.GET.get('categoria') or '').strip()
    q = (request.GET.get('q') or '').strip()
    incluir_inactivos = (request.GET.get('inactivos') or '').strip() == '1'
    qs = CatalogoDiagnostico.objects.all()
    if not incluir_inactivos:
        qs = qs.filter(activo=True)
    if categoria:
        qs = qs.filter(categoria=categoria)
    if q:
        qs = qs.filter(Q(origen__icontains=q) | Q(solucion__icontains=q))

    puede_gestionar = request.user.rol in ('ADMIN', 'ADMINISTRATIVO', 'SUPERVISOR')
    return render(request, 'catalogos/list.html', {
        'items': qs.order_by('orden', 'categoria', 'origen'),
        'categorias': sorted(CatalogoDiagnostico.CATEGORIA_CHOICES, key=lambda item: item[1].casefold()),
        'categoria_actual': categoria,
        'q': q,
        'incluir_inactivos': incluir_inactivos,
        'total': qs.count(),
        'puede_gestionar': puede_gestionar,
    })


def _leer_form_diagnostico(request, instance=None):
    categoria = (request.POST.get('categoria') or '').strip().upper()
    origen = (request.POST.get('origen') or '').strip()
    solucion = (request.POST.get('solucion') or '').strip()
    orden_raw = (request.POST.get('orden') or '0').strip()
    activo = (request.POST.get('activo') or '1').strip() != '0'
    validas = {c[0] for c in CatalogoDiagnostico.CATEGORIA_CHOICES}
    errores = []
    if categoria not in validas:
        errores.append('Categoría inválida.')
    if not origen:
        errores.append('Origen / causa es obligatorio.')
    if not solucion:
        errores.append('Solución es obligatoria.')
    try:
        orden = max(0, int(orden_raw or 0))
    except (TypeError, ValueError):
        orden = 0
        errores.append('Orden debe ser un número.')
    data = {
        'categoria': categoria,
        'origen': origen,
        'solucion': solucion,
        'orden': orden,
        'activo': activo,
    }
    return data, errores


@login_required
@role_required(['ADMIN', 'ADMINISTRATIVO', 'SUPERVISOR'])
def catalogo_diagnostico_crear_view(request):
    if request.method == 'POST':
        data, errores = _leer_form_diagnostico(request)
        if errores:
            for err in errores:
                messages.error(request, err)
        else:
            CatalogoDiagnostico.objects.create(**data)
            messages.success(request, 'Diagnóstico agregado al catálogo.')
            return redirect('catalogo_diagnostico_list')
    return render(request, 'catalogos/form.html', {
        'titulo': 'Nuevo diagnóstico',
        'categorias': CatalogoDiagnostico.CATEGORIA_CHOICES,
        'item': None,
    })


@login_required
@role_required(['ADMIN', 'ADMINISTRATIVO', 'SUPERVISOR'])
def catalogo_diagnostico_editar_view(request, pk):
    item = get_object_or_404(CatalogoDiagnostico, pk=pk)
    if request.method == 'POST':
        data, errores = _leer_form_diagnostico(request, item)
        if errores:
            for err in errores:
                messages.error(request, err)
        else:
            for key, value in data.items():
                setattr(item, key, value)
            item.save()
            messages.success(request, 'Diagnóstico actualizado.')
            return redirect('catalogo_diagnostico_list')
    return render(request, 'catalogos/form.html', {
        'titulo': 'Editar diagnóstico',
        'categorias': CatalogoDiagnostico.CATEGORIA_CHOICES,
        'item': item,
    })


@login_required
@role_required(['ADMIN', 'ADMINISTRATIVO', 'SUPERVISOR'])
@require_POST
def catalogo_diagnostico_desactivar_view(request, pk):
    item = get_object_or_404(CatalogoDiagnostico, pk=pk)
    item.activo = False
    item.save(update_fields=['activo', 'fecha_actualizacion'])
    messages.info(request, f'Diagnóstico «{item.origen}» desactivado.')
    return redirect('catalogo_diagnostico_list')
