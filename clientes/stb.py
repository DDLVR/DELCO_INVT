"""Utilidades de sincronización manual con StarBeat / STB (sin API externa)."""
from __future__ import annotations

from web.services.audit import AuditEvent, register_audit_event


def marcar_stb_pendiente(
    cliente,
    *,
    actor_id: int | None = None,
    reason: str = 'Pendiente de actualización en StarBeat (STB)',
) -> bool:
    """Marca estado_stb=PENDIENTE si aún no lo está."""
    anterior = cliente.estado_stb or 'SIN_REGISTRO'
    if anterior == 'PENDIENTE':
        return False

    cliente.estado_stb = 'PENDIENTE'
    cliente.save(update_fields=['estado_stb', 'fecha_actualizacion'])

    register_audit_event(
        AuditEvent(
            actor_id=actor_id,
            action='CLIENT_UPDATE',
            entity='Cliente',
            entity_id=str(cliente.id),
            field_name='estado_stb',
            old_value=anterior,
            new_value='PENDIENTE',
            reason=reason,
        )
    )
    return True


def marcar_stb_actualizado(
    cliente,
    *,
    actor_id: int | None = None,
    reason: str = 'Validación externa en StarBeat (STB) confirmada',
) -> bool:
    """Marca estado_stb=ACTUALIZADO tras revisión manual en STB."""
    anterior = cliente.estado_stb or 'SIN_REGISTRO'
    if anterior == 'ACTUALIZADO':
        return False

    cliente.estado_stb = 'ACTUALIZADO'
    cliente.save(update_fields=['estado_stb', 'fecha_actualizacion'])

    register_audit_event(
        AuditEvent(
            actor_id=actor_id,
            action='CLIENT_UPDATE',
            entity='Cliente',
            entity_id=str(cliente.id),
            field_name='estado_stb',
            old_value=anterior,
            new_value='ACTUALIZADO',
            reason=reason,
        )
    )
    return True
