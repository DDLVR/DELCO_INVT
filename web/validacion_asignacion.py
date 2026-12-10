"""Formularios que se validan y roles a cargo de esa validación."""

from __future__ import annotations

from typing import Optional, Set

from django.db.models import Q


ROLES_VALIDAN = ("ADMIN", "ADMINISTRATIVO")
ROLES_VALIDAN_OPCIONES = (
    {"codigo": "ADMIN", "nombre": "Administrador"},
    {"codigo": "ADMINISTRATIVO", "nombre": "Administrativo"},
)


def configuracion_validacion_activa() -> bool:
    from integraciones.models import MoreAppFormularioValidacion

    return MoreAppFormularioValidacion.objects.exists()


def form_id_de_informe(registro) -> str:
    payload = registro.datos_recibidos if isinstance(getattr(registro, "datos_recibidos", None), dict) else {}
    info = payload.get("info") if isinstance(payload.get("info"), dict) else {}
    return str(info.get("formId") or "").strip()


def _nombre_base_formulario(nombre: str) -> str:
    texto = (nombre or "").strip()
    if " - " in texto:
        return texto.split(" - ", 1)[0].strip() or texto
    return texto


def roles_de_formulario(valor) -> list:
    vistos = []
    for parte in str(valor or "").split(","):
        rol = parte.strip().upper()
        if rol in ROLES_VALIDAN and rol not in vistos:
            vistos.append(rol)
    return vistos


def ids_formularios_visibles(usuario) -> Optional[Set[str]]:
    """None si todavía no hay selección. Si ya se guardó, los form_id que valida ese rol."""
    from integraciones.models import MoreAppFormularioValidacion

    if not configuracion_validacion_activa():
        return None
    rol = getattr(usuario, "rol", "")
    visibles = set()
    for form_id, roles in MoreAppFormularioValidacion.objects.filter(activo=True).values_list(
        "form_id", "roles_validan"
    ):
        asignados = roles_de_formulario(roles)
        if rol in asignados or (rol == "ADMIN" and not asignados):
            visibles.add(form_id)
    return visibles


def filtrar_informes_por_validacion(qs, usuario):
    """Deja solo los informes de formularios que el rol de este usuario debe validar."""
    ids = ids_formularios_visibles(usuario)
    if ids is None:
        return qs
    if not ids:
        return qs.none()
    from integraciones.models import MoreAppFormularioValidacion

    nombres = [
        nombre
        for nombre in MoreAppFormularioValidacion.objects.filter(
            activo=True, form_id__in=ids
        ).values_list("form_name", flat=True)
        if nombre
    ]
    consulta = Q(datos_recibidos__info__formId__in=list(ids))
    for nombre in nombres:
        consulta |= Q(datos_recibidos__info__formId__isnull=True) & (
            Q(nombre_formulario__iexact=nombre)
            | Q(nombre_formulario__istartswith=nombre + " -")
            | Q(nombre_formulario__istartswith=nombre + " ")
        )
        consulta |= Q(datos_recibidos__info__formId="") & (
            Q(nombre_formulario__iexact=nombre)
            | Q(nombre_formulario__istartswith=nombre + " -")
            | Q(nombre_formulario__istartswith=nombre + " ")
        )
    return qs.filter(consulta)


def usuario_puede_validar_informe(usuario, registro) -> bool:
    if getattr(usuario, "rol", "") not in ROLES_VALIDAN:
        return False
    ids = ids_formularios_visibles(usuario)
    if ids is None:
        return True
    form_id = form_id_de_informe(registro)
    if form_id:
        return form_id in ids
    nombre = (getattr(registro, "nombre_formulario", "") or "").strip()
    from integraciones.models import MoreAppFormularioValidacion

    for form_name in MoreAppFormularioValidacion.objects.filter(
        activo=True, form_id__in=ids
    ).values_list("form_name", flat=True):
        base = (form_name or "").strip()
        if not base:
            continue
        if nombre.lower() == base.lower() or nombre.lower().startswith(base.lower() + " -") or nombre.lower().startswith(base.lower() + " "):
            return True
    return False


def catalogo_formularios_validacion():
    """Formularios que el administrador puede marcar para validación."""
    from ordenes_trabajo.models import IntegracionMoreApp
    from integraciones.models import MoreAppFormularioAsignado, MoreAppFormularioValidacion

    formularios = {}

    def agregar(form_id, nombre):
        form_id = str(form_id or "").strip()[:80]
        nombre = (nombre or "").strip()[:255]
        if not form_id:
            return
        actual = formularios.get(form_id)
        if actual is None:
            formularios[form_id] = {"form_id": form_id, "form_name": nombre or form_id, "informes": 0}
        elif nombre and (not actual["form_name"] or actual["form_name"] == form_id):
            actual["form_name"] = nombre

    try:
        from integraciones.moreapp_api import list_all_forms

        for item in list_all_forms():
            if not isinstance(item, dict):
                continue
            meta = item.get("meta") if isinstance(item.get("meta"), dict) else {}
            estado = str(item.get("status") or meta.get("status") or "")
            if estado == "TRASH":
                continue
            agregar(item.get("id"), item.get("name") or meta.get("name"))
    except Exception:
        pass

    for form_id, nombre in MoreAppFormularioAsignado.objects.values_list("form_id", "form_name"):
        agregar(form_id, nombre)

    for reg in IntegracionMoreApp.objects.filter(eliminado=False).only(
        "nombre_formulario", "datos_recibidos"
    ).iterator(chunk_size=300):
        form_id = form_id_de_informe(reg)
        nombre = _nombre_base_formulario(reg.nombre_formulario or "")
        if not form_id:
            if not nombre:
                continue
            form_id = ("nombre:" + nombre)[:80]
        agregar(form_id, nombre)
        formularios[form_id]["informes"] += 1

    guardados = {
        item.form_id: item
        for item in MoreAppFormularioValidacion.objects.all()
    }
    filas = []
    for form_id, fila in formularios.items():
        guardado = guardados.get(form_id)
        fila["activo"] = bool(guardado and guardado.activo)
        fila["roles"] = roles_de_formulario(guardado.roles_validan) if guardado else []
        if guardado and guardado.form_name:
            fila["form_name"] = guardado.form_name
        filas.append(fila)
    filas.sort(key=lambda item: (0 if item["informes"] else 1, (item["form_name"] or "").casefold()))
    return filas


def guardar_formularios_validacion(request) -> int:
    from django.db import transaction
    from integraciones.models import MoreAppFormularioValidacion

    seleccionados = set(request.POST.getlist("formularios"))
    guardados = 0
    with transaction.atomic():
        for form_id in request.POST.getlist("form_ids"):
            form_id = str(form_id or "").strip()[:80]
            if not form_id:
                continue
            nombre = (request.POST.get("nombre_" + form_id) or form_id).strip()[:255]
            roles = []
            for raw in request.POST.getlist("roles_" + form_id):
                rol = str(raw or "").strip().upper()
                if rol in ROLES_VALIDAN and rol not in roles:
                    roles.append(rol)
            MoreAppFormularioValidacion.objects.update_or_create(
                form_id=form_id,
                defaults={
                    "form_name": nombre or form_id,
                    "activo": form_id in seleccionados,
                    "roles_validan": ",".join(roles),
                    "actualizado_por": request.user,
                },
            )
            guardados += 1
    return guardados
