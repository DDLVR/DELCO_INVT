# DELCO_INVT

Plataforma web de **inventario operativo, clientes y órdenes de trabajo** para DELCO Chile.  
Producción: [inventario.delcochile.cl](https://inventario.delcochile.cl)

Integra formularios de terreno vía **MoreApp**, controla equipos (medidores, SIM, módems), gestiona OT y da seguimiento administrativo (SCi4, comunicación, cargas, comprobantes).

---

## 1. Qué es y para qué sirve

| Área | Permite |
|------|---------|
| **Inventario** | Controlar medidores, SIM y módems: estados, custodia, movimientos auditables |
| **Clientes** | Ficha del punto, historial, alarmas STB/SCi4, vínculo con equipos y OT |
| **Órdenes de trabajo** | Ciclo completo: asignación → ejecución → validación → cierre |
| **MoreApp** | Recibir informes de terreno, revisar, reprocesar y vincular a OT/cliente |
| **Administración** | Cargas de oficina, validación de comunicación, comprobantes PDF, reportes |

---

## 2. Stack técnico

| Ítem | Detalle |
|------|---------|
| Framework | Django 4.2 (compatible Python **3.8**) |
| API | Django REST Framework |
| Base de datos | MySQL en producción (PyMySQL); SQLite en desarrollo local |
| Hosting | Passenger / cPanel (Hostingplus) — `passenger_wsgi.py` |
| Dependencias | `requirements.txt` |
| Entorno local recomendado | `venv38` (misma versión de Python que el hosting) |

Apps Django instaladas:

`usuarios` · `ordenes_trabajo` · `web` · `clientes` · `inventario` · `importaciones` · `integraciones` · `catalogos` · `reportes` · `soporte` · `cargas`

---

## 3. Roles de usuario

| Rol | Uso típico |
|-----|------------|
| **ADMIN** | Acceso total: usuarios, inventario, OT, clientes, configuración |
| **ADMINISTRATIVO** | Validación de OT, SCi4, cargas, comunicación, comprobantes |
| **TECNICO** | Sus OT: ejecución, equipos, solicitud de comunicación, adjuntos |
| **GERENCIA** | Consulta / reportes / seguimiento |
| **AUDITOR** | Observación de OT, auditoría, sin validar cierre administrativo |

---

## 4. Módulos y qué incluyen

### 4.1 Inventario (`inventario`, vistas en `web`)
- Alta, edición, importación/exportación y modificación masiva de equipos
- Custodia por técnico, estados y ubicación
- Kardex de **movimientos** (origen/destino/responsable, tipo MoreApp)

### 4.2 Clientes (`clientes`)
- CRUD, historial, importación/exportación
- **SCi4 (base comercial externa, sin API):**
  - Estados: sin registro / pendiente / actualizado
  - Alerta al cambiar datos críticos (serie, módem, IP, puerto, SIM, etc.)
  - OT de tipo **CAMBIO / INSTALACIÓN / RETIRO** marca pendiente **solo si la ficha del cliente cambió**
  - Botón “Marcar actualizado en SCi4” en historial del cliente
- Alarmas operativas (STB / SCi4) en listado y dashboard
- **Historial del cliente** (`/clientes/<id>/historial/`):
  - **Ficha del cliente** (datos principales y operativos actuales)
  - **Cambios de la ficha** (auditoría: usuario, campo, valor anterior/nuevo)
  - OT, MoreApp, **cargas administrativas** (observaciones + miniaturas de adjuntos)
  - Abrir carga solo roles admin/administrativo

### 4.3 Órdenes de trabajo (`ordenes_trabajo`)
- Creación, listado con colas, asignación masiva, detalle completo
- Estados: asignada, en ejecución, pendiente validación, realizada, validada, observada, finalizada, cancelada, reasignada, etc.
- Validación administrativa y OT derivada al observar/rechazar
- Equipos en OT, adjuntos, informes PDF
- **Respaldo PDF MoreApp** cuando no llega por sincronización
- **Trabajos terminados:** `/ordenes/terminadas/` (Volver conserva `?desde=terminadas`)
- **Validación de comunicación:** técnico solicita prueba; admin registra Exitosa/Fallida
- **Comprobante de cambio de medidor:** solo **subida de PDF** existente (no genera acta ni firma en pantalla)
  - Listado: `/ordenes/comprobantes-cambio/`

### 4.4 Cargas administrativas (`cargas`)
- Hub y listado de tareas de oficina
- Tipos: validación OT, verificación SCi4, MoreApp, comunicación, etc.
- “Generar desde pendientes” (OT por validar, clientes SCi4, comunicación pendiente)
- Completar una carga SCi4 marca el cliente como actualizado (y viceversa)
- Orden de prioridad real: **ALTA → MEDIA → BAJA**
- **Adjuntos en la carga** (mientras esté abierta):
  - Fotos / capturas del sistema (vista previa en galería)
  - PDF u archivo MoreApp subido a mano (vincular informe ya sincronizado: pendiente a futuro)
  - Tipos: FOTO, PDF, MOREAPP, OTRO — archivos en `Registros/Evidencias/adjuntos_cargas/`
  - Tras completar/cancelar **sigue editable**: observaciones, subir/reemplazar adjuntos y papelera
  - Botón **Reabrir en progreso** si necesitas dejarla abierta otra vez
  - **Reemplazar** un adjunto subido por error; **papelera** (recuperar) o **borrado definitivo** (solo ADMIN)
  - Observaciones y adjuntos activos se reflejan en el **historial del cliente** asociado

### 4.5 MoreApp e integraciones (`integraciones`, `reportes`)
- Webhook: `/api/moreapp-webhook/`
- Listado/detalle/sincronizar/reprocesar informes
- Estados de revisión: `PENDIENTE`, `CON_ADVERTENCIA`, `REVISADO`, `DESCARTADO`
- Cola operativa: `/operacional/pendientes/`

### 4.6 Otros
- **Reportes** hub y exportaciones
- **Auditoría** de eventos
- **Catálogos** (diagnóstico, etc.)
- **Soporte** (tickets / ayuda interna, si está habilitado)
- **Importaciones** con registro de errores y corrección de filas

---

## 5. Rutas funcionales clave

| Ruta | Descripción |
|------|-------------|
| `/dashboard/` | Indicadores y excepciones |
| `/inventario/` | Equipos |
| `/movimientos/` | Kardex |
| `/clientes/` | Clientes y alarmas |
| `/ordenes/` | Órdenes activas / colas |
| `/ordenes/terminadas/` | Trabajos cerrados |
| `/ordenes/comprobantes-cambio/` | Comprobantes PDF de cambio de medidor |
| `/cargas/` | Hub de cargas administrativas |
| `/cargas/<id>/` | Detalle de carga (observaciones + adjuntos) |
| `/clientes/<id>/historial/` | Ficha e historial (OT, MoreApp, cargas, auditoría) |
| `/reportes/moreapp/` | Informes MoreApp |
| `/operacional/pendientes/` | Cola de revisión operativa |
| `/auditoria/` | Eventos de auditoría |
| `/api/moreapp-webhook/` | Entrada de formularios MoreApp |

---

## 6. Flujo operativo recomendado

1. Revisar **dashboard** y alarmas (SCi4 / STB / envejecimiento).
2. Sincronizar o revisar **MoreApp** → cola `/operacional/pendientes/`.
3. Trabajar **OT** (técnico en terreno → validación administrativa → finalizada).
4. Si aplica cambio de medidor: **subir PDF** del comprobante en la OT.
5. Si el técnico pide prueba de red: **validación de comunicación** en el detalle.
6. Usar **cargas** (`/cargas/`) para repartir trabajo de oficina; “Generar desde pendientes”.
   - Adjuntar capturas o PDF MoreApp y dejar observaciones; se verán en el historial del cliente.
7. Tras actualizar la base comercial externa: marcar cliente **SCi4 actualizado**.
8. Ejecutar `verificar_calidad` en cierre diario/semanal.

---

## 7. Desarrollo local

### Requisitos
- Python **3.8** (recomendado: carpeta `venv38`, alineada al hosting)
- Dependencias de `requirements.txt`

### Arranque típico (Windows)

```powershell
cd DELCO_INVT
.\venv38\Scripts\Activate.ps1
python manage.py migrate
python manage.py runserver
```

### Comandos útiles

```bash
python manage.py check
python manage.py migrate
python manage.py inicializar_estados
python manage.py verificar_calidad --solo-reporte
python manage.py verificar_calidad
python manage.py test ordenes_trabajo.tests cargas.tests
python manage.py probar_moreapp_api
python manage.py probar_moreapp_api --listar-formularios --page 0
```

Catálogo MoreApp API (módulo nuevo, no reemplaza reportes actuales):

- UI catálogo: `/integraciones/moreapp/api/catalogo/`
- UI registros: `/integraciones/moreapp/api/catalogo/forms/<formId>/registros/`
- JSON Fase 1: `/integraciones/api/moreapp/v1/visualizacion/forms/`
- JSON Fase 2: `/integraciones/api/moreapp/v1/datos/forms/<formId>/submissions/`

La API key vive solo en `.env` (`MOREAPP_API_KEY`); nunca en Git.

Settings:
- Desarrollo: `config.settings` (vía `manage.py`)
- Producción (Passenger): `config.settings_production`

---

## 8. Despliegue en producción

1. `git pull` en la rama `Principal`
2. Instalar/actualizar dependencias si cambió `requirements.txt`
3. **Migrar siempre** tras pull:

```bash
python manage.py migrate
```

Migraciones recientes a tener en cuenta (si el servidor aún no las tiene):

- `clientes` — campos/estado SCi4  
- `ordenes_trabajo.0017+` — comunicación, etc.  
- `ordenes_trabajo.0018` — comprobante cambio medidor  
- `ordenes_trabajo.0019` — serie instalada del comprobante puede ir en blanco  
- `cargas.0001` — cargas administrativas  
- `cargas.0002` — adjuntos de carga (fotos / PDF MoreApp)  
- `cargas.0003` — papelera / soft-delete de adjuntos  

4. **Actualizar estáticos** (WhiteNoise sirve `staticfiles/`, no `static/`):

```bash
python manage.py collectstatic --noinput
```

Si se omite, el HTML nuevo (git pull) se ve con CSS viejo: el modal «Importar clientes» muestra el botón nativo «Elegir archivo» en vez del dropzone.

5. Reiniciar la app Passenger / Python App (`touch tmp/restart.txt` o Restart en el panel). El arranque copia `static/css` → `staticfiles/css` por si faltó collectstatic. En el navegador: recarga forzada (Ctrl+F5).
6. Verificar login y rutas nuevas (`/cargas/`, `/ordenes/terminadas/`, comprobantes, adjuntos en carga, historial cliente)

> La app `cargas` se importa en `web/urls.py` de forma fija: el deploy debe incluir la app y su migración o el sitio no arranca.

---

## 9. Seguridad y trazabilidad

- Acciones relevantes quedan con **usuario responsable** (movimientos, validaciones, SCi4, cargas, comunicación, comprobantes, adjuntos de carga)
- MoreApp se traza por `submission_id` / sincronización
- Roles limitan vistas y acciones sensibles (exportación de clientes: ADMIN / ADMINISTRATIVO / GERENCIA / AUDITOR)
- Sesión con timeout absoluto (`AbsoluteSessionTimeoutMiddleware`)
- Auditoría consultable en `/auditoria/`
- **Secretos solo en el servidor** (Passenger o archivo `.env`; nunca en Git): `SECRET_KEY`, `DB_*`, `MOREAPP_WEBHOOK_SECRET`, `INTERNAL_API_TOKEN` — ver `.env.example`
- Webhook `/api/moreapp-webhook/` valida `MoreApp-Signature` (oficial) o legado `X-MoreApp-Secret` / `Authorization: Bearer …`; sin auth válida → 403
- Endpoints internos `/api/internal/moreapp/*` exigen header `X-Internal-Token` (= `INTERNAL_API_TOKEN`)
- `/media/` y `/registros/evidencias/` requieren sesión autenticada
- En producción la app **no arranca** si faltan esas variables (evita quedar expuesto sin querer)

### Receptor MoreApp (proceso aparte de Passenger)

Para que el ciclo API (~25s) y la revisión FTPS no ralenticen la web:

1. En `.env` (web y servicio): `MOREAPP_RECEPTOR_ENABLED=true` + `INTERNAL_API_TOKEN=…`
2. Arrancar el servicio continuo (Terminal / Always-On del hosting), misma carpeta y venv:

```bash
python manage.py correr_receptor_moreapp
# opcional: también HTTP webhook+internos en ese proceso
python manage.py correr_receptor_moreapp --http --host 0.0.0.0 --port 8765
```

3. Alternativa WSGI dedicada: `receptor_wsgi.py` (segunda Python App) con `MOREAPP_RECEPTOR_PROCESS=1`.
4. Disparo manual máquina-a-máquina: `POST /api/internal/moreapp/sync-api/` o `…/sync-ftps/` con `X-Internal-Token`.

### Cómo configurar secretos en Hostingplus

**Opción A — archivo `.env` (más simple)**  
1. cPanel → Administrador de archivos → carpeta del proyecto (junto a `passenger_wsgi.py`)  
2. Crear archivo `.env` (copiar desde `.env.example`)  
3. Completar `SECRET_KEY`, `DB_PASSWORD`, `MOREAPP_WEBHOOK_SECRET`, etc.  
4. Setup Python App → **Restart**

**Opción B — variables en Setup Python App**  
Las mismas claves (`SECRET_KEY`, `DB_NAME`, `DB_USER`, `DB_PASSWORD`, `MOREAPP_WEBHOOK_SECRET`, `DEBUG=False`) en Environment variables → Restart.

| Variable | Notas |
|----------|--------|
| `SECRET_KEY` | Única; generar con `python -c "import secrets; print(secrets.token_urlsafe(50))"` |
| `DB_NAME`, `DB_USER`, `DB_PASSWORD` | Las de cPanel → MySQL |
| `MOREAPP_WEBHOOK_SECRET` | Mismo valor en MoreApp |
| `INTERNAL_API_TOKEN` | Header `X-Internal-Token` en `/api/internal/moreapp/*` |
| `MOREAPP_RECEPTOR_ENABLED` | `true` si el ciclo corre en proceso aparte |
| `ALLOWED_HOSTS` / `CSRF_TRUSTED_ORIGINS` | Dominio de producción |
| `DEBUG` | `False` |

Tras rotar `DB_PASSWORD` o el secreto MoreApp, actualizar `.env`/Passenger y reiniciar.

---

## 10. Feedback de producción (implementado)

Resumen de lo incorporado a partir del feedback operativo:

| ID | Entrega |
|----|---------|
| 1.1 | Respaldo PDF MoreApp en OT |
| 1.2 | Vista trabajos terminados + navegación Volver |
| 1.3 | Cargas administrativas |
| 1.3b | Adjuntos en carga (fotos / PDF MoreApp) + visibilidad en historial del cliente |
| 2.1 / 2.1b | SCi4 visible + pendiente por cambios críticos / OT de equipo |
| 2.2 | Comprobante cambio medidor (solo upload PDF) |
| 3 | Validación de comunicación técnico ↔ administración |

Correcciones asociadas: sin serie falsa `VER_PDF`, cierre correcto de solicitudes de comunicación, prioridad de cargas, SCi4 solo con cambio real de ficha, sync carga↔SCi4, preservar `desde=terminadas` tras acciones en el detalle, adjuntos solo en carga abierta, preview por extensión de archivo.

Pendiente a futuro: vincular un informe MoreApp ya sincronizado desde la carga (hoy se sube el archivo a mano).

---

## 11. Estructura del repositorio (alto nivel)

```
DELCO_INVT/
├── config/              # settings, urls raíz, storage, wsgi
├── web/                 # vistas principales, urls, middleware, dashboards
├── usuarios/            # autenticación y roles
├── inventario/          # medidores, SIM, módems, movimientos
├── clientes/            # ficha cliente + lógica SCi4
├── ordenes_trabajo/     # OT, comunicación, comprobantes, sync inventario
├── cargas/              # tareas administrativas + AdjuntoCarga
├── integraciones/       # MoreApp y afines
├── reportes/            # hub reportes / MoreApp
├── importaciones/       # import Excel y errores
├── catalogos/           # catálogos auxiliares
├── soporte/             # soporte interno
├── templates/           # plantillas HTML
├── static/              # estáticos
├── media/               # archivos subidos (local)
├── requirements.txt
├── passenger_wsgi.py    # entrada Passenger producción
├── manage.py
└── README.md
```

---

## 12. Estado actual

- Base funcional activa en producción.
- Feedback operativo (SCi4, cargas + adjuntos, comunicación, comprobantes, terminadas, respaldo MoreApp) **implementado** en rama `Principal`.
- Tras cada deploy: **pull + migrate + reinicio** (incluir `cargas.0002`).

**Localhost vs hosting:** son entornos y bases de datos **distintos**. Lo que creas o editas en `localhost` (SQLite/local) no aparece en inventario.delcochile.cl hasta que el código esté desplegado **y** los datos existan en la BD MySQL del servidor. La ficha, auditoría y cargas se ven en el historial de **cada** ambiente con sus propios datos.

Para dudas de negocio o de despliegue, revisar este README y el historial de commits en `Principal`.
