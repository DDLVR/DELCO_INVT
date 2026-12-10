"""Listado de formularios asignados y guardado de asignaciones desde el popup del catálogo."""

from __future__ import annotations

from django.contrib import messages
from django.db import transaction
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_http_methods

from web.decorators import admin_only, any_intranet_user

from .models import MoreAppFormularioAsignado
from .moreapp_api import MoreAppApiConfigError, MoreAppApiError, list_all_forms
from .moreapp_asignaciones import (
    asignaciones_por_form,
    enriquecer_fila,
    fila_asignada,
    ids_formularios_en_registros,
    usuarios_asignables,
)
from .moreapp_permisos import anotar_accesos_en_formularios, cargar_usuarios_moreapp_con_permisos
from .moreapp_catalogo_views import _catalogo_return_url, _fold_text, _form_row
from .moreapp_api import assert_safe_id


def _nombres_formularios(rows):
    return sorted({
        (row.get("name") or "").strip()
        for row in rows
        if (row.get("name") or "").strip()
    })


def _nombres_asignados(rows):
    nombres = set()
    for row in rows:
        for nombre in row.get("asignados") or []:
            texto = (nombre or "").strip()
            if texto:
                nombres.add(texto)
    return sorted(nombres)


def contexto_formularios_asignados(request, *, todos: bool = False):
    query = (request.GET.get("query") or "").strip()
    rol = getattr(request.user, "rol", "")
    es_admin = rol == "ADMIN"
    context = {
        "conexion": None,
        "formularios": [],
        "error": "",
        "query": query,
        "es_admin": es_admin,
        "puede_ver_accesos_moreapp": rol in ("ADMIN", "ADMINISTRATIVO"),
        "tiene_filtros": bool(query),
    }
    if todos or es_admin:
        asignados_ids = ids_formularios_en_registros(todos=True)
    else:
        asignados_ids = ids_formularios_en_registros(usuario=request.user)
    if not asignados_ids:
        return context

    por_form = asignaciones_por_form()
    usuarios_ma, conoce_permisos = cargar_usuarios_moreapp_con_permisos()
    try:
        raw = list_all_forms()
        rows = [_form_row(item) for item in raw if isinstance(item, dict)]
        seen = set()
        visibles = []
        for row in rows:
            form_id = str(row.get("id") or "")
            seen.add(form_id)
            if form_id not in asignados_ids:
                continue
            visibles.append(enriquecer_fila(row, por_form.get(form_id, [])))
        for form_id in asignados_ids:
            if form_id in seen:
                continue
            asignados = por_form.get(form_id, [])
            nombre = asignados[0].form_name if asignados else form_id
            visibles.append(fila_asignada(form_id, nombre, asignados))
        context["nombres_formularios"] = _nombres_formularios(visibles)
        context["nombres_asignados"] = _nombres_asignados(visibles)
        if query:
            needle = _fold_text(query)
            visibles = [row for row in visibles if needle in _fold_text(row.get("name"))]
        anotar_accesos_en_formularios(visibles, usuarios_ma, conoce_permisos=conoce_permisos)
        context["conexion"] = {"ok": True, "forms_detected_in_first_call": len(visibles)}
        context["formularios"] = visibles
    except (MoreAppApiConfigError, MoreAppApiError) as exc:
        rows = []
        for form_id in asignados_ids:
            asignados = por_form.get(form_id, [])
            nombre = asignados[0].form_name if asignados else form_id
            rows.append(fila_asignada(form_id, nombre, asignados))
        context["nombres_formularios"] = _nombres_formularios(rows)
        context["nombres_asignados"] = _nombres_asignados(rows)
        if query:
            needle = _fold_text(query)
            rows = [row for row in rows if needle in _fold_text(row.get("name"))]
        anotar_accesos_en_formularios(rows, usuarios_ma, conoce_permisos=conoce_permisos)
        context["formularios"] = rows
        context["error"] = str(exc)
    return context


def _contexto_validacion_formularios():
    from web.validacion_asignacion import (
        ROLES_VALIDAN_OPCIONES,
        catalogo_formularios_validacion,
        configuracion_validacion_activa,
    )

    return {
        "formularios_validacion": catalogo_formularios_validacion(),
        "roles_validacion": ROLES_VALIDAN_OPCIONES,
        "configurada": configuracion_validacion_activa(),
        "funcion_validacion": True,
        "puede_configurar_validacion": True,
        "es_admin": True,
    }


@any_intranet_user
def formularios_list_view(request):
    es_admin = getattr(request.user, "rol", "") == "ADMIN"
    if request.method == "POST":
        if not es_admin or request.POST.get("accion") != "validacion":
            messages.error(request, "Solo un administrador puede elegir qué formularios se validan.")
            return redirect("moreapp_formularios_list")
        from web.moreapp_avisos import invalidar_caches_aviso_moreapp
        from web.validacion_asignacion import guardar_formularios_validacion

        guardar_formularios_validacion(request)
        invalidar_caches_aviso_moreapp()
        messages.success(request, "Quedó guardado qué formularios se validan y qué rol los revisa.")
        return redirect(reverse("moreapp_formularios_list") + "?funcion=validacion")

    if es_admin and (request.GET.get("funcion") or "").strip() == "validacion":
        return render(request, "integraciones/moreapp_formularios.html", _contexto_validacion_formularios())

    context = contexto_formularios_asignados(request, todos=es_admin)
    context["funcion_validacion"] = False
    context["puede_configurar_validacion"] = es_admin
    return render(request, "integraciones/moreapp_formularios.html", context)


@require_http_methods(["GET", "POST"])
@admin_only
def formulario_asignar_view(request, form_id: str):
    try:
        form_id = assert_safe_id(form_id, "formId")
    except MoreAppApiConfigError as exc:
        messages.error(request, str(exc))
        return redirect(_catalogo_return_url(request))

    if request.method != "POST":
        return redirect(_catalogo_return_url(request))

    nombre = (request.POST.get("nombre") or "").strip()[:255]
    if not nombre:
        prev = MoreAppFormularioAsignado.objects.filter(form_id=form_id).first()
        nombre = (prev.form_name if prev else "") or form_id

    usuarios = list(usuarios_asignables())
    ids_raw = request.POST.getlist("usuarios")
    ids = []
    for value in ids_raw:
        try:
            ids.append(int(value))
        except (TypeError, ValueError):
            continue
    permitidos = {user.pk: user for user in usuarios}
    with transaction.atomic():
        keep = set()
        for uid in ids:
            user = permitidos.get(uid)
            if user is None:
                continue
            obj, _created = MoreAppFormularioAsignado.objects.update_or_create(
                usuario=user,
                form_id=form_id,
                defaults={"form_name": nombre, "asignado_por": request.user},
            )
            keep.add(obj.pk)
        MoreAppFormularioAsignado.objects.filter(
            form_id=form_id,
            usuario_id__in=list(permitidos.keys()),
        ).exclude(pk__in=keep).delete()
    count = len(keep)
    if count:
        messages.success(
            request,
            "Formulario asignado a %s usuario%s. Queda disponible en Reportes MoreApp." % (count, "" if count == 1 else "s"),
        )
    else:
        messages.success(request, "Se quitaron las asignaciones de este formulario.")
    return redirect(_catalogo_return_url(request))
