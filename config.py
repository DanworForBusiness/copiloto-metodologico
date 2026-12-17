from pathlib import Path
import os
import re

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass


def _env(name: str, default: str) -> str:
    return os.getenv(name, default).strip() or default

# App identity
APP_TITLE    = _env("DANWOR_APP_TITLE", "Copiloto Metodológico | Arquitecto Danwor")
APP_SUBTITLE = _env("DANWOR_APP_SUBTITLE", "SAP Datasphere · BDC-Ready · Inteligencia metodológica")
LOGO_URL     = _env("DANWOR_LOGO_URL", "https://certificaciones.greatplacetowork.com.ar/hubfs/Danwor%20LOGO.png")

# App identity — workspace Operaciones (mismo patrón que APP_TITLE/APP_SUBTITLE
# arriba; NO se reutilizan esas mismas variables porque un solo proceso sirve
# ambos workspaces — no hay "config activo" que mutar por request, ver
# webapp/workspaces.py y platform_topbar.html).
OPERATIONS_APP_TITLE    = _env("DANWOR_OPERATIONS_APP_TITLE", "Gestión Inteligente · Operaciones")
OPERATIONS_APP_SUBTITLE = _env("DANWOR_OPERATIONS_APP_SUBTITLE", "Analítica y gestión operativa | Danwor Transversal")

# App identity — workspace Comercial (mismo patrón que OPERATIONS_APP_TITLE/
# SUBTITLE arriba; Commercial Hub Workspace Foundation, ver HANDOFF).
COMMERCIAL_APP_TITLE    = _env("DANWOR_COMMERCIAL_APP_TITLE", "Gestión Comercial · CRM Danwor")
COMMERCIAL_APP_SUBTITLE = _env("DANWOR_COMMERCIAL_APP_SUBTITLE", "Gestión y analítica comercial | Danwor Transversal")

# App identity — workspace Capital Humano: MISMO componente de banner que Operaciones/Comercial. El título es solo la vertical («Capital Humano»):
# la vertical agrupa dos áreas (STAFFING y CARTELERA VIRTUAL, grupos del nav izquierdo), así que el banner ya no nombra una de ellas. El subtítulo
# corporativo se conserva. A diferencia de aquéllos NO se lee del entorno: es una constante del código (el cambio no exige tocar el despliegue).
HUMAN_CAPITAL_APP_TITLE    = "Capital Humano"
HUMAN_CAPITAL_APP_SUBTITLE = "Talento en acción | Danwor Transversal"

# Paths
BASE_DIR          = Path(__file__).parent
CONTENT_PACKS_DIR = BASE_DIR / "content_packs"
CONTENT_PACK      = _env("DANWOR_CONTENT_PACK", "datasphere_core")
# La resolución de content/trees/assets/templates vive en core.content_registry
# (basada en content_packs/, con cadena de herencia). Las viejas vars
# CONTENT_DIR/TREES_DIR/ASSETS_DIR/TEMPLATES_DIR/LOGO_* se retiraron: no las
# importaba nadie (la webapp resuelve por pack; las tools offline usan sus rutas).
CASE_LIBRARY_DIR  = BASE_DIR / "case_library"
FEEDBACK_LOG_DIR  = BASE_DIR / "feedback_log"
ACTIVITY_LOG_DIR  = BASE_DIR / "activity_log"
# Registro DURABLE de notificaciones automáticas por correo (intención + resultado por evento de negocio; ver webapp/services/notifications.py).
# Persistido con el MISMO mecanismo genérico (`remote_store.write_through`): figura en PERSIST_PATHS abajo. Sin secretos ni tokens.
NOTIFICATIONS_DIR = BASE_DIR / "notifications"
# Copia RUNTIME MUTABLE del documento de Estrategia Comercial (Commercial
# Strategy edit persistence) — el YAML seedeado y committed (webapp/services/
# commercial_strategy_data/) es SOLO el bootstrap inicial; una vez que existe
# una edición guardada acá, esta ruta es la ÚNICA fuente de verdad en runtime
# (ver webapp/services/commercial_strategy_repository.py). Registrada en
# PERSIST_PATHS abajo para que `core/remote_store.py` la respalde/restaure
# como CUALQUIER otro directorio persistido — mismo mecanismo genérico,
# ningún código de sync propio.
COMMERCIAL_STRATEGY_RUNTIME_DIR = BASE_DIR / "commercial_strategy_runtime"
# Caché OPERATIVA del Assessment AD-HOC (resultados efímeros con TTL; ver
# webapp/services/datasphere_assessment_service.py, subdirectorio `adhoc`). NO es un
# artefacto gobernado y se puede perder en un deploy/reinicio. Por eso NUNCA debe
# figurar en PERSIST_PATHS ni colgar de `catalog_local`: `core.remote_store.mirror_up()`
# sube recursivamente todo lo persistido. El servicio rechaza (fail-closed) escribir bajo
# un directorio persistido, aunque el entorno cambie SPACES_PERSIST_PATHS.
ASSESSMENT_CACHE_DIR = Path(_env("DANWOR_ASSESSMENT_CACHE_DIR", "") or str(BASE_DIR / "assessment_cache"))

# Assessment GOBERNADO del Catálogo (el sobre canónico validado + metadatos de vigencia que produce
# `assessment_service.generate`: Publicar → Assessment y "Generar informe"): DURABLE. Vive bajo este directorio, registrado en
# PERSIST_PATHS, así que `core/remote_store.py` lo respalda (write-through vía `push_path` + `mirror_up`) y lo restaura al arrancar —
# ningún código de sync propio. DEPLOYMENT: si el entorno YA define `SPACES_PERSIST_PATHS` explícito, hay que sumar
# "governed-assessments" a ese valor real (este default de código no alcanza solo si la env var está seteada); sin eso el assessment
# queda local (no durable en el bucket) y el servicio lo informa. El directorio se resuelve en cada llamada (como `remote_store`):
# DANWOR_GOVERNED_ASSESSMENTS_DIR si está definido, si no BASE_DIR/governed-assessments.
GOVERNED_ASSESSMENTS_NAME = "governed-assessments"


def governed_assessments_dir() -> Path:
    override = _env("DANWOR_GOVERNED_ASSESSMENTS_DIR", "").strip()
    return Path(override) if override else Path(BASE_DIR) / GOVERNED_ASSESSMENTS_NAME


GOVERNED_UPDATE_REQUESTS_NAME = "governed-update-requests"
# Referencias de la Instalación desde el Catálogo (refs/ y connections/): directorio persistido (ver PERSIST_PATHS).
CATALOG_INSTALLATION_NAME = "catalog-installation"


def governed_update_requests_dir() -> Path:
    """Registro de solicitudes de actualización del Assessment gobernado. Override (dev/tests): DANWOR_GOVERNED_UPDATE_REQUESTS_DIR."""
    override = _env("DANWOR_GOVERNED_UPDATE_REQUESTS_DIR", "").strip()
    return Path(override) if override else Path(BASE_DIR) / GOVERNED_UPDATE_REQUESTS_NAME


# Registro de DECISIONES gobernadas (governed-decision/v1: ratificaciones CDS y resoluciones de revisión REVIEW_RESOLUTION).
# En producción (DANWOR_PERSISTENCE=remote) viven SOLO en el namespace Spaces `governed-decisions/` (fuera de PERSIST_PATHS).
# En dev local (DANWOR_PERSISTENCE=local, sin Spaces) `core.remote_store` usa ESTE directorio como backend local del MISMO store
# (no es persistencia paralela: es el equivalente local, como `governed_assessments_dir`). Override: DANWOR_GOVERNED_DECISIONS_DIR.
GOVERNED_DECISIONS_NAME = "governed-decisions-local"


def governed_decisions_dir() -> Path:
    override = _env("DANWOR_GOVERNED_DECISIONS_DIR", "").strip()
    return Path(override) if override else Path(BASE_DIR) / GOVERNED_DECISIONS_NAME


def governed_decisions_local_enabled() -> bool:
    """Backend LOCAL de decisiones gobernadas: OPT-IN explícito (``DANWOR_GOVERNED_DECISIONS_LOCAL``), SOLO en modo ``local``.
    Por defecto está APAGADO: en modo ``local`` sin opt-in, escribir una decisión gobernada sigue fallando-cerrado (nunca se
    persiste en silencio). Lo activan el harness de validación y la config de arranque de revisión; producción usa ``remote``."""
    if PERSISTENCE_MODE != "local":
        return False
    return _env("DANWOR_GOVERNED_DECISIONS_LOCAL", "").strip().lower() in ("1", "true", "yes", "on")


# ── Persistencia en DO Spaces ────────────────────────────────────────────────
# App Platform corre sobre un FS efímero: en cada deploy/reciclado se borra todo
# lo que el copiloto genera (catálogo, casos, feedback, adopción, analítica). Este
# bloque configura el respaldo/restore contra un bucket S3-compatible (DO Spaces).
# Si faltan credenciales, TODO queda deshabilitado (no-op) → dev local sin cambios.
# Las CLAVES son secretas: definir SPACES_KEY/SPACES_SECRET por entorno, nunca acá.
SPACES_ENDPOINT   = _env("SPACES_ENDPOINT", "")          # https://atl1.digitaloceanspaces.com (sin el bucket)
SPACES_REGION     = _env("SPACES_REGION", "atl1")
SPACES_BUCKET     = _env("SPACES_BUCKET", "")            # danwor-copiloto-memory
SPACES_KEY        = _env("SPACES_KEY", "")
SPACES_SECRET     = _env("SPACES_SECRET", "")
SPACES_PREFIX     = _env("SPACES_PREFIX", "").strip("/")  # opcional, p.ej. "prod" para separar ambientes
SPACES_SYNC_INTERVAL = int(_env("SPACES_SYNC_INTERVAL", "120"))  # segundos entre mirror periódico
# Dirs runtime a persistir (relativas a BASE_DIR). El catálogo puede vivir en otra
# ruta vía DANWOR_CATALOG_DIR; el remote_store lo resuelve en runtime. (Se parsea
# inline porque _csv_env se define más abajo en este módulo.)
# `reporting_cache` (Integral Cold Start Fase 1, ver HANDOFF): estado durable
# versionado de Time Logs históricos — MISMO mecanismo genérico de
# remote_store (ningún cambio a ese módulo más allá del tracking de estado
# de `restore()`), nunca un directorio con lógica de sync propia. SOLO
# históricos en esta fase (ver reporting_time_logs_durable.py) — Delta de
# Proyectos/Cliente/Horas/Client Partner, el archivo Time Logs actual y
# Facturadas quedan explícitamente fuera de alcance.
# "human-capital" (Capital Humano Phase 3 — Profile metadata slice, ver
# webapp/services/profile_repository.py): a diferencia de reporting_cache
# (cache re-descargable, tolera el ciclo periódico de mirror_up), acá vive
# DATO DE NEGOCIO real (Banco de Perfiles) — por eso cada `create()` además
# hace write-through inmediato vía `remote_store.push_path()`, sin esperar
# el próximo ciclo. Este registro en PERSIST_PATHS sigue siendo necesario
# igual: es lo que hace que `restore()` sepa bajarlo al arrancar un
# container con filesystem efímero vacío.
#
# IMPORTANTE (deployment): si el entorno YA define `SPACES_PERSIST_PATHS`
# explícito (override de este default), hay que sumar "human-capital" a
# ese valor real en el entorno también — este default de código NO alcanza
# solo si la env var está seteada.
# "commercial-licensing-priority" (Commercial Licensing, Director Requests
# §5-§8: main/secondary account classification, ver
# webapp/services/commercial_licensing_priority_repository.py) — MISMO
# criterio que "human-capital" arriba: es DATO DE NEGOCIO real (decisión de
# estrategia comercial del Director), no cache — write-through inmediato en
# cada defer()/restore(), este registro es lo que permite que `restore()`
# (el de remote_store, no confundir con la función homónima del repo) lo
# baje al arrancar un container con filesystem efímero vacío. IMPORTANTE
# (deployment): si el entorno YA define SPACES_PERSIST_PATHS explícito, hay
# que sumar "commercial-licensing-priority" ahí también.
PERSIST_PATHS     = [p.strip() for p in _env(
    "SPACES_PERSIST_PATHS",
    "catalog_local,case_library,feedback_log,activity_log,reports,reporting_cache,human-capital,"
    "commercial_strategy_runtime,commercial-licensing-priority,governed-assessments,notifications,"
    # Carga de Horas (Operaciones → Asignaciones): excepciones permanentes + auditoría de recordatorios
    # (`operations/timenotes/`). DEPLOYMENT: si el entorno YA define `SPACES_PERSIST_PATHS` explícito (override
    # de este default), hay que SUMAR "operations/timenotes" a esa variable en DO, o el FS efímero perdería las
    # excepciones y la auditoría en cada redeploy. Mismo criterio que "notifications"/"human-capital" arriba.
    "operations/timenotes,"
    # Solicitudes de actualización del Assessment gobernado (governed-update-request/v1): registro AUTORITATIVO de solicitudes y revisiones
    # (no es telemetría). DEPLOYMENT: si DO define `SPACES_PERSIST_PATHS` explícito, SUMAR "governed-update-requests".
    "governed-update-requests,"
    # Instalación desde el Catálogo (sección 06): referencias NO secretas que deben sobrevivir al redeploy (qué iid abrió el Hub para cada
    # modelo y con qué perfil/host se leyó el destino). Nunca secretos ni tokens. DEPLOYMENT: si DO define `SPACES_PERSIST_PATHS` explícito,
    # SUMAR "catalog-installation"; sin eso el catálogo recurre al listado del servicio y la conexión se vuelve a elegir.
    "catalog-installation,"
    # Ejecuciones gobernadas de VanHaus en curso (identidad de solicitud/ejecución para recuperar sin duplicar). DEPLOYMENT: si DO define
    # `SPACES_PERSIST_PATHS` explícito, SUMAR "vanhaus-governed".
    "vanhaus-governed"
).split(",") if p.strip()]
# ── Modo de persistencia (DANWOR_PERSISTENCE) ────────────────────────────────────────────────────────────────────────────
# Las credenciales SPACES_* dicen qué está DISPONIBLE, no qué está AUTORIZADO: tenerlas en un `.env` local NO debe habilitar restore/sync/escrituras contra el
# bucket productivo. El modo es explícito y NUNCA se infiere de credenciales, hostname ni puerto:
#   local     (default)  sin acceso remoto automático (no-op total, sin cliente S3), aunque haya credenciales.
#   read-only            solo LECTURA remota explícita (restore manual, read_object_bytes); jamás escribe/borra en el bucket.
#   remote               producción: restore en el arranque + sincronización periódica + write-through.
# Un valor inválido FALLA al importar la config (jamás activa persistencia remota por accidente).
# GATE OBLIGATORIO DE DESPLIEGUE: DigitalOcean App Platform debe tener `DANWOR_PERSISTENCE=remote` definido ANTES de desplegar una versión con este contrato;
# sin esa variable producción arrancaría en `local` y dejaría de persistir (el arranque lo advierte en el log si hay credenciales).
PERSISTENCE_MODES = ("local", "read-only", "remote")


def parse_persistence_mode(raw: str | None) -> str:
    value = (raw or "").strip().lower()
    if not value:
        return "local"
    if value not in PERSISTENCE_MODES:
        raise ValueError(f"DANWOR_PERSISTENCE inválido: {raw!r}. Valores permitidos: {', '.join(PERSISTENCE_MODES)}.")
    return value


PERSISTENCE_MODE  = parse_persistence_mode(_env("DANWOR_PERSISTENCE", "local"))
SPACES_CONFIGURED = bool(SPACES_ENDPOINT and SPACES_BUCKET and SPACES_KEY and SPACES_SECRET)   # credenciales DISPONIBLES (≠ autorización)
PERSIST_ENABLED   = SPACES_CONFIGURED and PERSISTENCE_MODE == "remote"                         # persistencia remota COMPLETA autorizada (compat de consumidores)
PERSIST_READ_ONLY = SPACES_CONFIGURED and PERSISTENCE_MODE == "read-only"                      # solo lectura remota explícita

# ── Notificaciones automáticas por correo (Microsoft Graph, identidad de APLICACIÓN `Hub-Danwor-Notifications`) ─────────────────────────────────
# Apagadas por defecto: sin NOTIFICATIONS_ENABLED=true el Hub funciona igual y no envía nada. Encendidas, la configuración obligatoria es TENANT_ID,
# CLIENT_ID, CLIENT_SECRET (el Secret VALUE, no el Secret ID) y SENDER; si falta alguna, no se envía y se registra un error de configuración (sin valores).
# El remitente y los destinatarios vienen SOLO de acá (nunca del frontend, de ALLOWED_USERS, APP_OWNER ni de los usuarios conectados).
NOTIFICATIONS_ENABLED       = _env("NOTIFICATIONS_ENABLED", "false").lower() in {"1", "true", "yes", "on"}
NOTIFICATIONS_TENANT_ID     = os.getenv("NOTIFICATIONS_TENANT_ID", "").strip()
NOTIFICATIONS_CLIENT_ID     = os.getenv("NOTIFICATIONS_CLIENT_ID", "").strip()
NOTIFICATIONS_CLIENT_SECRET = os.getenv("NOTIFICATIONS_CLIENT_SECRET", "").strip()
NOTIFICATIONS_SENDER        = os.getenv("NOTIFICATIONS_SENDER", "").strip()
# Destinatarios por ÁREA (separados por coma o punto y coma). Cada evento declara en su política qué área va en To (quien debe actuar) y cuál en
# Cc (quien originó o devolvió), ver EVENTS en webapp/services/notifications.py.
NOTIFICATIONS_OPERATIONS_RECIPIENTS = os.getenv("NOTIFICATIONS_OPERATIONS_RECIPIENTS", "").strip()
NOTIFICATIONS_ARQ_RECIPIENTS        = os.getenv("NOTIFICATIONS_ARQ_RECIPIENTS", "").strip()     # Arquitectura e Innovación
NOTIFICATIONS_HC_RECIPIENTS         = os.getenv("NOTIFICATIONS_HC_RECIPIENTS", "").strip()      # Capital Humano: reservado, ningún evento todavía
# Cartelera Virtual: ÚNICA fuente de destinatarios del correo «Danwor | Novedades de Cartelera Virtual» (To; sin Cc ni Bcc). Es configuración
# de DESTINATARIOS del correo, no de autorización. Vacío = el evento queda registrado como «sin destinatarios» y no se envía nada.
NOTIFICATIONS_HC_CARTELERA_RECIPIENTS = os.getenv("NOTIFICATIONS_HC_CARTELERA_RECIPIENTS", "").strip()
# URL pública del Hub para los enlaces de los correos (p. ej. https://hub.danwor.com). Opcional: sin ella se usa el origen YA validado (mismo origen)
# del POST que originó el evento. Recomendada en producción.
NOTIFICATIONS_HUB_BASE_URL  = os.getenv("NOTIFICATIONS_HUB_BASE_URL", "").strip().rstrip("/")

# ── Servicio metodológico externo (VanHaus Methodological Engine) — CIS-01 ─────────────────────────────────────────────────────────────────────────
# ÚNICA configuración de integración (resuelta en webapp/services/vanhaus_adoption.py) y ÚNICA credencial para Assessment, Catalog e Installation:
# la API Key de APLICACIÓN ``vhk_…`` (Bearer) de la organización, emitida por el Control Plane con los alcances de los tres servicios.
#   * ambas ausentes  ⇒ motor LOCAL (institucional) para Assessment y Catálogo, sin contacto con el servicio; Installation no configurado;
#   * ambas presentes y válidas ⇒ motor REMOTE por la modalidad GOBERNADA (``/api/v1/governed/…``): autorización, reserva, ejecución,
#     seguimiento y resultado; cada servicio consume los créditos de la organización según las reglas del Control Plane. Sin fallback a Basic;
#   * parcial o inválida ⇒ error explícito (nunca LOCAL ni REMOTE implícito).
# Transporte: gzip (lo admite la modalidad gobernada). Los límites no se anuncian a esta credencial: los aplica el servicio (413 antes de autorizar).
VANHAUS_API_BASE_URL     = os.getenv("VANHAUS_API_BASE_URL", "").strip()
VANHAUS_API_KEY          = os.getenv("VANHAUS_API_KEY", "").strip()
# SOLO DESARROLLO (Hub local → servicio local): admite ADEMÁS http(s)://<loopback>:<puerto> como VANHAUS_API_BASE_URL. Se IGNORA salvo con
# DANWOR_PERSISTENCE=local (protección contra loopback productivo). No es configuración productiva.
VANHAUS_DEV_LOOPBACK_HTTP = os.getenv("VANHAUS_DEV_LOOPBACK_HTTP", "").strip()
# Ejecuciones gobernadas en curso (Assessment/Catalog): identidad de solicitud y ejecución para RECUPERAR sin reenviar una ejecución nueva
# (``vanhaus-governed/``, sin secretos) y, hasta confirmar el Catálogo, el resultado ya consumido de cada cliente. Persistido: ver PERSIST_PATHS.
VANHAUS_GOVERNED_NAME = "vanhaus-governed"

# LLM
MODEL        = _env("OPENAI_MODEL", "gpt-4o-mini")
DEFAULT_EXECUTION_MODE = _env("DANWOR_EXECUTION_MODE", "API Real")

# Feature flags
# DEV/PRD controla la visibilidad operativa; la ejecucion conversacional se
# define por DANWOR_EXECUTION_MODE (API Real por defecto).
STATUS       = _env("DANWOR_STATUS", "DEV").upper()

# Usuario(s) dueños de la plataforma: ven y usan las herramientas de gestión (sin modo adicional que activar).
# Acepta alias sin dominio ("joconnor") o mails completos separados por coma.
APP_OWNER    = _env("APP_OWNER", "joconnor")

# Presentation
# Cantidad mínima de dígitos para la numeración global de secciones.
# 2 => [01], [02]. 3 => [001], [002].
SECTION_NUMBER_WIDTH = int(_env("DANWOR_SECTION_NUMBER_WIDTH", "2"))

# Largo máximo del texto visible en botones {{support}}.
# El texto completo se conserva como tooltip para no perder contexto.
SUPPORT_LINK_LENGTH = int(_env("SUPPORT_LINK_LENGTH", "15"))

# IA completa por identidad lógica de contenido.
# Acepta:
# - "*" para habilitar todos los módulos/apéndices del pack activo
# - IDs lógicos ("01", "02", "A05") independientes del nombre físico
# - stems exactos para compatibilidad hacia atrás
def _csv_env(name: str, default: str) -> list[str]:
    raw = _env(name, default)
    return [part.strip() for part in raw.split(",") if part.strip()]


_IA_ENABLED_ENV = os.getenv("DANWOR_IA_ENABLED_MODULES", "").strip()
IA_ENABLED_MODULES: list[str] = _csv_env(
    "DANWOR_IA_ENABLED_MODULES",
    "01,02,03,04,05,A01,A02,A03,A04,A05,A06",
)
IA_DISABLED_MODULES: list[str] = _csv_env("DANWOR_IA_DISABLED_MODULES", "00")


def _module_identity(stem: str) -> str:
    """Extrae la identidad lógica del módulo/apéndice: 01, 02, A05, etc."""
    match = re.match(r"^(A\d+|\d+)(?:_|$)", (stem or "").strip(), flags=re.I)
    return match.group(1).upper() if match else ""


def ia_enabled_for(stem: str) -> bool:
    """Devuelve si un módulo/apéndice tiene IA habilitada para el pack activo."""
    clean_stem = (stem or "").strip()
    module_id = _module_identity(clean_stem)
    if _IA_ENABLED_ENV:
        enabled = {item.strip().upper() for item in IA_ENABLED_MODULES}
    else:
        # El pack puede cambiar durante la sesion sin recargar config.py.
        from core.content_registry import active_content_pack
        enabled = {"*"} if active_content_pack() == "bdc_next" else {
            "01", "02", "03", "04", "05", "A01", "A02", "A03", "A04", "A05", "A06"
        }
    disabled = {item.strip().upper() for item in IA_DISABLED_MODULES}

    if clean_stem.upper() in disabled or module_id in disabled:
        return False
    if "*" in enabled:
        return True
    return clean_stem.upper() in enabled or module_id in enabled

# Roadmap items
ROADMAP_ITEMS = [
    ("Prueba de Concepto",   True,  "🚀", "Modo upskill con IA: decidir mejor, aprender más rápido y evitar errores comunes."),
    ("Herramienta interna",  True,  "🧰", "Extensión a todos los módulos metodológicos para uso interno de consultores."),
    ("Comercial & pre-venta",False, "💼", "Discovery de retroalimentación técnica y acelerador de propuestas."),
    ("Certificaciones SAP",  False, "🎓", "Plataforma de entrenamiento y evaluación técnica."),
    ("Módulo RDS",           False, "📦", "Framework para industrialización de Rapid Deployment Solutions."),
]

# Azure AD — OAuth corporativo (Microsoft Entra ID)
# NOTA: client_id y tenant_id NO son secretos — son identificadores públicos del
# flujo OAuth public-client (viajan al browser igual). No se usa client_secret
# (token delegado del usuario). Por eso es seguro dejar defaults; overridear por
# entorno solo para apuntar a otro tenant/app.
AZURE_CLIENT_ID  = _env("AZURE_CLIENT_ID", "Ad98b5cd-71d0-451f-8d70-e8581a4788fa")
AZURE_TENANT_ID  = _env("AZURE_TENANT_ID", "f287b953-5428-4a5e-ae17-bd9c4cfaedbe")
TITLE_CONTEXT    = _env("DANWOR_TITLE_CONTEXT", "ON").upper() # ON vs OFF → el asistente usa el jobTitle como contexto

# Control de acceso adicional a la autenticación corporativa.
# "ALL" permite cualquier usuario autenticado del tenant configurado.
# En otro caso, usar mails separados por coma:
# ALLOWED_USERS="usuario1,usuario2" asume @danwor.com.
# También acepta mails completos si algún caso lo requiere.
ALLOWED_USERS    = _env("ALLOWED_USERS", "ALL")
# Perfil de SOLO LECTURA (trainees/juniors que entran por Danwor Academy y
# profundizan en el contenido técnico, pero SIN interacción IA hasta que los
# seniors validen el copiloto). Estos usuarios navegan y leen todo el contenido,
# pero tienen la IA apagada (sin asistente ni análisis de sección → sin consumo
# de tokens). Mismo formato que ALLOWED_USERS: "" = nadie es solo-lectura;
# "ALL" = cualquier autenticado que NO esté en ALLOWED_USERS es solo-lectura;
# o CSV de mails/alias. ALLOWED_USERS (perfil full) SIEMPRE gana si el usuario
# está en ambas listas. Para el lanzamiento masivo: vaciar ACADEMY_USERS y/o
# pasar los usuarios a ALLOWED_USERS.
ACADEMY_USERS    = _env("ACADEMY_USERS", "")
# Allowlist EXPLÍCITA y PROVISORIA del workspace Operaciones (Operations
# Workspace Access Gate) — ortogonal al tier de Copiloto (full/academy):
# admisión base a la app (ALLOWED_USERS/ACADEMY_USERS) y autorización de
# Operaciones son dos chequeos independientes, ambos requeridos. MISMA
# normalización de usernames que ALLOWED_USERS (compactos →
# @AUTH_DEFAULT_DOMAIN, CSV, case-insensitive — ver auth_service._csv_users)
# pero A DIFERENCIA de ALLOWED_USERS/ACADEMY_USERS: el default es "" (nunca
# "ALL"), NUNCA hay fallback a "abierto" si falta configurar, Y el literal
# "ALL" (mayúscula/minúscula/espacios, el que SÍ abre ALLOWED_USERS a todo
# el tenant) queda explícitamente RECHAZADO acá — nunca "todos" para
# Operaciones bajo ninguna configuración. Ausente/vacío/"ALL" = NADIE
# autorizado (fail-closed explícito). Provisorio hasta que un mecanismo de
# entitlement central (Entra Groups/App Roles) lo justifique.
OPERATIONS_ALLOWED_USERS = _env("OPERATIONS_ALLOWED_USERS", "")
# Allowlist explícita del workspace Comercial — MISMO contrato fail-closed
# que OPERATIONS_ALLOWED_USERS arriba (ver ese comentario): ausente/vacío/
# "ALL" = NADIE autorizado, nunca un fallback a "abierto". Provisorio hasta
# que exista un mecanismo de entitlement central (Commercial Hub Workspace
# Foundation, ver HANDOFF).
COMMERCIAL_ALLOWED_USERS = _env("COMMERCIAL_ALLOWED_USERS", "")
# Allowlist explícita del workspace Capital Humano (Phase 1 — Hub Walking
# Skeleton) — MISMO contrato fail-closed que OPERATIONS_ALLOWED_USERS/
# COMMERCIAL_ALLOWED_USERS arriba: ausente/vacío/"ALL" = NADIE autorizado,
# nunca un fallback a "abierto". Provisorio hasta que exista un mecanismo
# de entitlement central (Entra Groups/App Roles) — MISMO criterio que los
# otros dos workspaces, sin roles internos (hrbp/hiring_manager) todavía:
# esto es solo la frontera de admisión al workspace, no autorización de
# capacidad.
HUMAN_CAPITAL_ALLOWED_USERS = _env("HUMAN_CAPITAL_ALLOWED_USERS", "")
# Datos SENSIBLES de Capital Humano (hoy: «Remuneración pretendida» de Entrevistas). Lista de correos separados por coma (p. ej.
# `joconnor@danwor.com,otra.persona@danwor.com`; se aceptan el alias compacto `usuario` y mayúsculas/espacios). Falta o vacía = NADIE ve ni edita el importe (fail-closed);
# `ALL` NO abre nada; el rol de owner NO es una excepción implícita.
HC_SENSITIVE_DATA_ALLOWED_USERS = _env("HC_SENSITIVE_DATA_ALLOWED_USERS", "")
# Capital Humano Phase 4.1 — Profile Documents (SharePoint, primer slice
# CV). Identidad ESTABLE de Graph (site_id/drive_id/item_id de la carpeta
# raíz de CVs) — NUNCA una URL de sharing (esas son solo insumo de
# discovery/setup, ver webapp/services/profile_document_service.py).
# Ausente/vacío = CONFIG_INCOMPLETE explícito (mismo contrato fail-closed
# que el resto de config de integración de este Hub) — nunca un fallback
# silencioso ni una resolución de path repetida en cada request.
HC_SHAREPOINT_SITE_ID  = _env("HC_SHAREPOINT_SITE_ID", "")
HC_SHAREPOINT_DRIVE_ID = _env("HC_SHAREPOINT_DRIVE_ID", "")
HC_CV_ROOT_ITEM_ID     = _env("HC_CV_ROOT_ITEM_ID", "")
# Diagnóstico OPCIONAL, nunca usado para resolver rutas en runtime (ticket
# §11: "no repeated path traversal if stable item identity is
# available") — solo referencia humana de dónde vive HC_CV_ROOT_ITEM_ID.
HC_CV_ROOT_PATH         = _env("HC_CV_ROOT_PATH", "")
# CCHH Catalog Foundation: identidad del workbook de catálogos gobernados
# (`Catalogos_CCHH.xlsx`). Vive en el MISMO site/drive que el resto de
# Capital Humano (`HC_SHAREPOINT_SITE_ID`/`HC_SHAREPOINT_DRIVE_ID`, arriba)
# -- gobernanza de config corrective: NUNCA declarar una segunda variable
# de drive redundante para un recurso que ya vive en un drive conocido. La
# IDENTIDAD canónica del workbook es `HC_SHAREPOINT_DRIVE_ID`+
# `HC_CATALOG_ITEM_ID` (estables), NUNCA un path -- la ruta humana
# (`CCHH HUB/Configuracion/Catalogos_CCHH.xlsx`) es una constante de
# discovery/documentación (`CATALOG_WORKBOOK_PATH`, ver
# human_capital_catalog_repository.py), nunca config de runtime. El
# refresh es un READ de Graph: usa el token de LECTURA del Hub
# (User.Read/Sites.Read.All), nunca el scope de escritura documental
# (HC_DOCUMENT_WRITE_SCOPE).
HC_CATALOG_ITEM_ID      = _env("HC_CATALOG_ITEM_ID", "")
# Fase 4.1.1 corrective (§5): el scope Selected de Graph que la acción de
# escritura de documentos de Capital Humano pide ADEMÁS de
# BASE_GRAPH_SCOPES (User.Read/Sites.Read.All, sin cambios para el resto
# del Hub) — tenant-dependiente, nunca hardcodeado (dedicated library ->
# Lists.SelectedOperations.Selected; shared library + carpeta ->
# Files.SelectedOperations.Selected u otro scope Selected documentado,
# decisión de setup del tenant, no de este código). Un string de scope NO
# es un secreto: se expone tal cual vía `/api/auth/microsoft/config` (ver
# webapp/routers/auth.py) para que `hub_auth.js` lo consuma sin necesitar
# un backend env var que el JS estático no puede leer. Ausente = fail
# closed (CONFIG_INCOMPLETE, ver profile_document_service.require_graph_config).
HC_DOCUMENT_WRITE_SCOPE = _env("HC_DOCUMENT_WRITE_SCOPE", "")
# Compartir perfiles → «Enviar por correo» (CCHH): scope DELEGADO ADICIONAL para que el selector busque usuarios del directorio Microsoft
# Entra (`/users?$search`). El mínimo del endpoint es `User.ReadBasic.All` (sujeto a verificación real). VACÍO por defecto = búsqueda de
# directorio EXPLÍCITAMENTE DESHABILITADA (prerequisito sin conceder): el resto del diálogo (Copiar, Abrir Outlook) sigue funcionando. No es
# secreto: se expone vía `/api/auth/microsoft/config` para que `hub_auth.js` pida ESTE scope adicional, igual que `HC_DOCUMENT_WRITE_SCOPE`.
# NUNCA se concede a la identidad técnica de notificaciones (client credentials, solo `Mail.Send`): la búsqueda usa el token DELEGADO del usuario.
HC_DIRECTORY_SEARCH_SCOPE = _env("HC_DIRECTORY_SEARCH_SCOPE", "")
# Proveedor de destinatarios de «Enviar por correo» — modalidad EXPLÍCITA (nunca un fallback automático ante errores de Graph):
#   "directory" (default, definitivo): directorio Microsoft Entra con el token delegado (requiere HC_DIRECTORY_SEARCH_SCOPE consentido).
#   "allowlist" (TRANSITORIO, retirable sin tocar la UI): catálogo gobernado = HUMAN_CAPITAL_ALLOWED_USERS (mismo parser y normalización
#   que la admisión a Capital Humano: alias compacto + AUTH_DEFAULT_DOMAIN), solo direcciones del dominio corporativo. Sin destinatarios externos.
# TRANSVERSAL (todas las verticales con «Compartir»): `SHARE_RECIPIENTS_PROVIDER` = directory (default) | allowlist (la allowlist de admisión de
# la vertical de la operación, resuelta por el backend). `HC_SHARE_RECIPIENTS_PROVIDER` queda SOLO como compatibilidad transitoria (se lee si el
# nombre nuevo no está definido); retirarlo cuando el entorno use `SHARE_RECIPIENTS_PROVIDER`.
SHARE_RECIPIENTS_PROVIDER = _env("SHARE_RECIPIENTS_PROVIDER", "").strip().lower()
HC_SHARE_RECIPIENTS_PROVIDER = _env("HC_SHARE_RECIPIENTS_PROVIDER", "").strip().lower()
# Carga masiva de CVs — Excel modelo descargable (owner, paridad con la app
# vigente). A diferencia de HC_SHAREPOINT_SITE_ID/DRIVE_ID/HC_CV_ROOT_ITEM_ID
# arriba, esto NO es identidad Graph (site_id/drive_id/item_id) -- es
# deliberadamente el link de sharing compartido de SharePoint, tal cual
# (owner: "el link compartido ya funciona directamente para usuarios
# autorizados", sin agregar una dependencia Graph nueva para esto). Constante
# ESTÁTICA de código, no env var (owner: "no proliferar env vars para assets
# funcionales estables") -- el archivo en sí NUNCA se duplica/regenera en
# este repo, sólo se enlaza.
HC_BULK_IMPORT_TEMPLATE_URL = "https://danwor.sharepoint.com/:x:/s/Comunicaciones/IQD3fDpMJOn2TZJeHT5hz0BfAfIuEVQGL0aeoQx8MZA7jCI?e=aoYIt3"
# Bandeja de Carga masiva (`webapp/services/cv_inbox.py`): ubicación FIJA de la
# zona de entrada que administra Capital Humano = la carpeta `Perfiles/carga-masiva`
# MISMA (link de compartir confirmado por el owner el 2026-11-03). Mismo criterio que
# la plantilla de arriba: constantes ESTÁTICAS de código, no env vars ni feature
# flags. Se resuelve con el MISMO descubrimiento Graph `/shares` que usó la
# importación histórica (`sharepoint_graph_diagnostics.discover_sharing_link`);
# `drive_id`/`item_id` se obtienen en cada uso, nunca se configuran, y NO se busca
# otra subcarpeta adentro. `HC_CV_INBOX_FOLDER_NAME` solo VERIFICA que el link
# apunte a esa carpeta. NO es el repositorio gobernado de CVs (`HC_CV_ROOT_ITEM_ID`).
HC_CV_INBOX_FOLDER_URL = "https://danwor.sharepoint.com/:f:/s/Comunicaciones/IgDR9_OoIFlfRJv_u8CKhUwZAQ-H6qLeeDrmaYhKCGwaL3E?e=YFf0Jy"
HC_CV_INBOX_FOLDER_NAME = "carga-masiva"
HC_CV_INBOX_PARENT_NAME = "Perfiles"
# Editor de contenido de Estrategia Comercial (Commercial Strategy — edit
# authorization): DOS preguntas independientes — "¿puedo VER Estrategia?"
# (COMMERCIAL_ALLOWED_USERS, arriba) vs "¿puedo EDITARLA?" (acá). Estar en
# COMMERCIAL_ALLOWED_USERS NUNCA implica poder editar — ver
# webapp.commercial_access.can_edit_strategy_user. MISMO parser/normalización
# que COMMERCIAL_ALLOWED_USERS (ver auth_service._csv_users) y MISMO contrato
# fail-closed: ausente/vacío/"ALL" = NADIE puede editar, nunca un fallback a
# "todo autorizado de Comercial" ni a APP_OWNER. Ejemplo:
# CONTENT_OWNER=joconnor,bjawor
# ALCANCE: es la capacidad TRANSVERSAL de gobierno de edición de contenidos del Hub, no una propiedad de Estrategia. Hoy protege Estrategia Comercial y las Presentaciones
# (Comercial → Presentaciones: puede editar CUALQUIER instancia, sin importar quién la creó, siempre dentro de la autorización de Comercial; ver
# webapp.services.commercial_presentations.can_edit_presentation_user). Los seeds/templates institucionales NO se editan desde la UI con esta capacidad: se gobiernan por código/deploy.
CONTENT_OWNER = _env("CONTENT_OWNER", "")
# Moderación de COMUNIDAD (Cartelera Virtual): MISMO patrón que CONTENT_OWNER — allowlist EXPLÍCITA, fail-closed (ausente/vacío/"ALL" = nadie
# modera), sin bypass de APP_OWNER. Pregunta ORTOGONAL a Capital Humano: moderar Comunidad NO da acceso a la vertical CCHH y estar en
# HUMAN_CAPITAL_ALLOWED_USERS NO da moderación. Habilita retirar y eliminar publicaciones ajenas, fijar, aprobar/rechazar, retirar comentarios y
# resolver reportes (ver webapp.services.cartelera_social). Ejemplo: COMMUNITY_OWNER=joconnor,mperez
COMMUNITY_OWNER = _env("COMMUNITY_OWNER", "")
# Usage Metrics como capacidad de HUB (owner ticket "HUB METRICS — CENTRALIZE
# ACCESS AND ENABLE BY VERTICAL"): DOS preguntas independientes — "¿puedo
# entrar al vertical?" (ALLOWED_USERS/OPERATIONS_ALLOWED_USERS/
# COMMERCIAL_ALLOWED_USERS, arriba) vs "¿puedo ver Usage Metrics?" (acá).
# Entrar a un vertical NUNCA implica ver sus métricas — nunca se acoplan.
# MISMO parser/normalización que OPERATIONS_ALLOWED_USERS (ver
# auth_service._csv_users) PERO con un contrato de MIGRACIÓN distinto y a
# propósito, no fail-closed: ausente/vacío ⇒ preserva el comportamiento
# HISTÓRICO de Usage Metrics (APP_OWNER-only, ver webapp/access.py); una vez
# configurada la lista explícita, ES la única autoridad — sin bypass oculto
# de APP_OWNER (si el dueño necesita seguir viendo Metrics, su identidad debe
# estar acá explícita, auditable en config, como cualquier otro usuario). El
# literal "ALL" queda rechazado igual que en Operations/Comercial — Metrics
# nunca se abre a "todos" por accidente. Ver webapp/hub_metrics_access.py.
HUB_METRICS_ALLOWED_USERS = _env("HUB_METRICS_ALLOWED_USERS", "")
# Superficie de Usage Metrics por vertical — slugs canónicos separados por
# coma (MISMO delimitador que todas las listas de arriba), case-insensitive.
# "operations" habilita la entrada de Usage Metrics DESDE Operations (además
# del acceso Copiloto/admin existente, que no depende de esta variable — ver
# §7 del ticket). "commercial" queda deliberadamente FUERA del default: Comercial
# no se habilita todavía, aunque el diseño ya lo soporta con solo agregar el
# slug acá (sin código nuevo) cuando el owner lo autorice. Vacío/ausente =
# ningún vertical adicional expone Metrics (el entry point de Copiloto/admin
# sigue intacto de cualquier forma).
HUB_METRICS_ENABLED_VERTICALS = _env("HUB_METRICS_ENABLED_VERTICALS", "operations")
# Credenciales del CRM Odoo (Commercial Hub — Batch 1, read-only). Server-side
# EXCLUSIVAMENTE — el browser nunca las ve ni las envía; ver
# webapp/services/odoo_client.py. Sin default de producción (ni URL/DB
# reales ni credenciales): ausente/vacío en CUALQUIERA de las cuatro ⇒
# `webapp.services.commercial_service` trata Comercial como "sin configurar"
# y falla contextual/fail-soft (nunca rompe el Hub completo). No hay editor
# de estas variables desde el browser — solo `.env`/entorno del deploy.
ODOO_URL      = _env("ODOO_URL", "")
ODOO_DB       = _env("ODOO_DB", "")
ODOO_USERNAME = _env("ODOO_USERNAME", "")
ODOO_API_KEY  = _env("ODOO_API_KEY", "")
# Cierre del dialog de invitación (/desafio) cuando la app corre enmascarada en
# el frame de danwor.com: la cruz navega la ventana completa (target=_top) a esta
# URL "limpia" para que el refresh no vuelva a pasar por /desafio. Sin frame
# (host directo o local), el dialog se cierra en el lugar y esta URL no se usa.
DESAFIO_CLOSE_URL = _env("DESAFIO_CLOSE_URL", "https://danwor.com.ar/copiloto/")
AUTH_DEFAULT_DOMAIN = _env("AUTH_DEFAULT_DOMAIN", "danwor.com").lower().lstrip("@")

# Secreto para firmar la cookie de sesión de la webapp (FastAPI). En producción
# definir SESSION_SECRET por entorno; el default solo sirve para desarrollo.
SESSION_SECRET   = _env("SESSION_SECRET", "danwor-copiloto-dev-secret-cambiar-en-produccion")
SESSION_MAX_AGE  = int(_env("SESSION_MAX_AGE", "28800"))  # 8 horas en segundos
# Atributos de la cookie de sesión. Cuando la app va embebida en un iframe de otro
# dominio (p. ej. danwor.com/copiloto sobre el host de DigitalOcean), la cookie es
# "de tercera parte": debe ser SameSite=None; Secure para viajar. En local (http)
# se deja Lax (default). En producción: SESSION_COOKIE_SAMESITE=none + SESSION_COOKIE_SECURE=true.
SESSION_COOKIE_SAMESITE = _env("SESSION_COOKIE_SAMESITE", "lax").lower()
SESSION_COOKIE_SECURE   = _env("SESSION_COOKIE_SECURE", "false").lower() in {"1", "true", "yes", "on"}

# Logging liviano de adopción inicial.
# OFF: no escribe nada. ON/TRUE/1/YES: registra eventos JSONL diarios. VERBOSE regostra también el detalle de cada request (para debug de adopción).
LOG_ACTIVITY = _env("LOG_ACTIVITY", "VERBOSE").upper()

# SharePoint / Graph — Casos SAP internos.
# Se leen con token delegado del usuario autenticado. No se usa client_secret.
SHAREPOINT_CASES_ENABLED = _env("SHAREPOINT_CASES_ENABLED", "ON").upper()
SHAREPOINT_CASES_SITE_ID = _env(
    "SHAREPOINT_CASES_SITE_ID",
    "danwor.sharepoint.com,87f47e3b-f792-4537-bcac-8a26d5488789,616ef0c6-fda4-427e-92fb-5f8470732185",
)
SHAREPOINT_CASES_LIST_ID = _env(
    "SHAREPOINT_CASES_LIST_ID",
    "973e8de0-35e2-4ba1-950b-34eaf88348fd",
)
SHAREPOINT_CASES_TOP_K = int(_env("SHAREPOINT_CASES_TOP_K", "5"))
SHAREPOINT_CASES_MIN_SCORE = float(_env("SHAREPOINT_CASES_MIN_SCORE", "6"))
SHAREPOINT_CASES_CACHE_TTL = int(_env("SHAREPOINT_CASES_CACHE_TTL", "300"))

# SharePoint / Graph — Catálogo CSN (PILOTO, no productivo).
# Carpeta "CSN" con los exports CDS crudos por cliente/dominio, leída con el
# token delegado del usuario (mismo scope Sites.Read.All que los casos). Es el
# link de compartir de la carpeta; el generador lo resuelve vía Graph /shares.
SHAREPOINT_CATALOG_CSN_URL = _env(
    "SHAREPOINT_CATALOG_CSN_URL",
    "https://danwor.sharepoint.com/:f:/s/PrcticaAnalytics/IgDMABujBXLDSIAVxSj6GI9LAdb4FvQjQckGYhQvuc-tIIg?e=PEazSD",
)

# SharePoint / Graph — matriz de roles de seguridad (archivo Excel independiente).
# Se descarga al staging temporal como <cliente>/Seguridad/*.xlsx para que el
# generador de seguridad la procese junto con DAC/linaje sin mover el activo.
SHAREPOINT_SECURITY_ROLE_MATRIX_URL = _env(
    "SHAREPOINT_SECURITY_ROLE_MATRIX_URL",
    "https://danwor.sharepoint.com/:x:/s/PrcticaAnalytics/IQC_KaECHiU5TrOjJBpDhkC7AeH7NJUQhq3AACTGOSpltG8?e=n6CNhy",
)
SHAREPOINT_SECURITY_ROLE_MATRIX_CLIENT = _env("SHAREPOINT_SECURITY_ROLE_MATRIX_CLIENT", "Danone")

# SharePoint / Graph — libro Excel PRIVADO con los perfiles de conexión Datasphere por cliente (link de compartir). SOLO lo usa el selector
# "Cliente" del dueño de la app en Assessment ad-hoc y Publicar modelo (webapp/services/datasphere_profiles.py). Sin valor por defecto: si falta,
# el selector no se muestra y el formulario manual sigue igual. Contiene secretos: nunca se expone ni se registra.
SHAREPOINT_DSP_OAUTH_URL = _env("SHAREPOINT_DSP_OAUTH_URL", "")

# SharePoint / Graph — Staffing (Operations, Batch 2 de aceleración post-Fase 2).
# Sitio "Gestión": Asignaciones por proyecto / Proyectos / Colaboradores.
# El site ID NO está establecido en este repo/HANDOFF — a diferencia de
# SHAREPOINT_CASES_SITE_ID/SHAREPOINT_CATALOG_CSN_URL arriba, que sí tienen un
# valor real conocido, este queda sin default: webapp/services/
# staffing_repository.py falla explícitamente si se intenta usar sin
# configurar. Prerequisito de despliegue pendiente antes de Batch 3 (ver
# HANDOFF, Batch 2).
SHAREPOINT_GESTION_SITE_ID = _env("SHAREPOINT_GESTION_SITE_ID", "").strip()
# Los 3 list ID sí fueron provistos como referencia conocida al autorizar este
# batch — KNOWN FROM LEGACY SOURCE CONFIGURATION (evidencia de Power Query
# legado), NO todavía LIVE GRAPH VALIDATED en este entorno. No aparecían
# antes en repo/HANDOFF (verificado, sin contradicción) — quedan como
# default configurable, pendientes de confirmar contra una lectura real de
# Graph (ver HANDOFF, Batch 2, prerequisito de validación).
SHAREPOINT_ASIGNACIONES_LIST_ID = _env(
    "SHAREPOINT_ASIGNACIONES_LIST_ID", "c7c96b06-b32d-4386-8228-dd8e1f9926b0",
).strip()
SHAREPOINT_PROYECTOS_LIST_ID = _env(
    "SHAREPOINT_PROYECTOS_LIST_ID", "efa2e279-593e-4321-867f-1ff982d800f6",
).strip()
SHAREPOINT_COLABORADORES_LIST_ID = _env(
    "SHAREPOINT_COLABORADORES_LIST_ID", "6e512cd3-394a-461f-abcd-6613f2c21113",
).strip()
# Cliente — LIVE GRAPH VALIDATED (revisión PBI, ver HANDOFF): confirmado
# contra el sitio Gestión real con un token delegado real (mismo mecanismo
# de diagnóstico temporal que Batch 3), no una inferencia. A diferencia de
# los 3 de arriba (todavía "known from legacy source configuration"), este
# SÍ tiene evidencia Graph real detrás.
SHAREPOINT_CLIENTE_LIST_ID = _env(
    "SHAREPOINT_CLIENTE_LIST_ID", "9c09571c-4fb8-4841-8f0d-4def03b3130d",
).strip()
# Horas por proyectos — hecho mensual de Cartera (Reporting Integral real-data
# Fase 1, ver artifacts/reporting-integral-v0/real-data-lineage.md). MISMO
# sitio Gestión que las 4 de arriba; GUID derivado de la partición M del PBIP
# (`.../lists(guid'6c3a8689-...')`). Pendiente de LIVE GRAPH VALIDATION.
SHAREPOINT_HORAS_PROYECTOS_LIST_ID = _env(
    "SHAREPOINT_HORAS_PROYECTOS_LIST_ID", "6c3a8689-e7ed-4a2c-b358-10c5ca1b37b8",
).strip()
# User Information List (system list `userInformation`, MISMO sitio Gestión)
# — LIVE GRAPH VALIDATED: id confirmado enumerando las listas del sitio con
# un token delegado real. Resuelve Colaboradores.Colaborador_x002e_LookupId
# → email (Time Logs Reports.Email → Colaboradores.EMail_Colaborador del
# TMDL del PBIP no es un campo directo del person field en Graph; el email
# vive en esta lista, NO en Colaboradores).
SHAREPOINT_USER_INFORMATION_LIST_ID = _env(
    "SHAREPOINT_USER_INFORMATION_LIST_ID", "72120868-9ce9-4e08-bf04-e7a62a71a3ab",
).strip()

# Internal names de columna Graph para las 3 listas de Staffing. A
# diferencia de los list ID arriba, estos NO tienen ningún valor conocido —
# ni de Power Query legado ni de ningún otro lugar del repo/HANDOFF — así
# que NO llevan default (corrective pass, Batch 2): los nombres que se
# usaban antes (ColaboradorLookupId, ProyectoLookupId, Asignacion, Estado,
# FechaInicio, FechaFin, y Title para nombre de proyecto/colaborador) eran
# una inferencia estilística sobre la convención de otras listas
# (sharepoint_cases.py), NUNCA confirmada contra el sitio Gestión real —
# quedan removidos como default de producción. Vacíos hasta que alguien con
# acceso al sitio los confirme (Graph Explorer / `$select` sobre
# .../lists/{id}/columns) y los configure. La app NO falla al importar por
# esto — solo webapp/services/staffing_repository.py falla explícito si se
# intenta LEER Staffing sin esta configuración (ver Batch 2 en HANDOFF).
SHAREPOINT_ASIGNACIONES_FIELD_COLABORADOR_LOOKUP = _env(
    "SHAREPOINT_ASIGNACIONES_FIELD_COLABORADOR_LOOKUP", "",
).strip()
SHAREPOINT_ASIGNACIONES_FIELD_PROYECTO_LOOKUP = _env(
    "SHAREPOINT_ASIGNACIONES_FIELD_PROYECTO_LOOKUP", "",
).strip()
SHAREPOINT_ASIGNACIONES_FIELD_ALLOCATION = _env(
    "SHAREPOINT_ASIGNACIONES_FIELD_ALLOCATION", "",
).strip()
SHAREPOINT_ASIGNACIONES_FIELD_STATUS = _env(
    "SHAREPOINT_ASIGNACIONES_FIELD_STATUS", "",
).strip()
SHAREPOINT_ASIGNACIONES_FIELD_START_DATE = _env(
    "SHAREPOINT_ASIGNACIONES_FIELD_START_DATE", "",
).strip()
SHAREPOINT_ASIGNACIONES_FIELD_END_DATE = _env(
    "SHAREPOINT_ASIGNACIONES_FIELD_END_DATE", "",
).strip()
SHAREPOINT_PROYECTOS_FIELD_TITLE = _env("SHAREPOINT_PROYECTOS_FIELD_TITLE", "").strip()
SHAREPOINT_COLABORADORES_FIELD_TITLE = _env("SHAREPOINT_COLABORADORES_FIELD_TITLE", "").strip()
# Enriquecimiento OPCIONAL (Asignaciones Dashboard v1) — campo real de
# Colaboradores confirmado contra Graph en Batch 3 (displayName
# "Disponibilidad de asignación", choices Full Time/Part Time), pero
# deliberadamente sin default de producción, mismo mecanismo que los 8
# campos de arriba: no hardcodear un mapeo de tenant. A diferencia de esos
# 8, este NO es requerido — su ausencia degrada a "Sin dato", nunca rompe
# la carga de Staffing (ver StaffingFieldMapping.missing_fields()).
SHAREPOINT_COLABORADORES_FIELD_DISPONIBILIDAD = _env(
    "SHAREPOINT_COLABORADORES_FIELD_DISPONIBILIDAD", "",
).strip()
# Cliente (revisión PBI, ver HANDOFF) — mismo mecanismo que
# `..._DISPONIBILIDAD` arriba: enriquecimiento OPCIONAL, campo real
# confirmado contra Graph (Proyectos.EmpresaLookupId → Cliente.Title) pero
# SIN default de producción a propósito. Su ausencia degrada a
# client_id/client_name = None, nunca bloquea la carga de Staffing.
SHAREPOINT_PROYECTOS_FIELD_EMPRESA_LOOKUP = _env(
    "SHAREPOINT_PROYECTOS_FIELD_EMPRESA_LOOKUP", "",
).strip()
SHAREPOINT_CLIENTE_FIELD_TITLE = _env("SHAREPOINT_CLIENTE_FIELD_TITLE", "").strip()

# Detección de sección por texto (Nivel 2 de _find_matching_section)
# MIN_SECTION_WORDS  — mínimo de palabras significativas de la pregunta que deben
#                      aparecer en el cuerpo de la sección para considerar match.
#                      Subir para reducir falsos positivos.
# SECTION_STOPWORDS  — palabras que NO cuentan como señal de relevancia porque
#                      aparecen en casi todas las secciones del módulo.
MIN_SECTION_WORDS  = 3
SECTION_STOPWORDS  = {
    "datasphere", "sap", "datos", "dato", "sistema", "sistemas",
    "modulo", "seccion", "integracion", "flujo", "flujos",
}
