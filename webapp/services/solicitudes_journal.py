"""Signed incremental observations in the existing rich-text column.

The original HTML is never serialized again. New entries are escaped HTML;
only verified entries are given an actor/date in the read-only projection.
"""
from datetime import datetime, timedelta, timezone
from collections import Counter
from html import escape
from html.parser import HTMLParser
from uuid import uuid4

from jose import JWTError, jwt

from webapp.services import auth_service
from webapp.services.busqueda_repository import BUSINESS_TZ
from webapp.services import solicitudes_service as service

ISSUER = "danwor-solicitudes-observation-v1"
ZONE = BUSINESS_TZ
# Mismo mecanismo firmado en dos columnas enriquecidas: Comentarios (observaciones de Arquitectura, rechazo) y Descripción de la demanda
# (aclaraciones posteriores a la toma). El tipo de movimiento separa las columnas: una entrada firmada de una no se acepta en la otra.
CLARIFICATION = "Aclaración de la demanda"
_COLUMN_TEXT = {service.COMMENTS: ("Comentarios", "observación"), service.DESCRIPTION: ("Descripción de la demanda", "aclaración")}


def _accepts(column, movement):
    return movement == CLARIFICATION if column == service.DESCRIPTION else movement != CLARIFICATION


def _encode(data):
    return jwt.encode({"iss": ISSUER, **data}, auth_service.SESSION_SECRET, algorithm="HS256")


def _decode(token, kind, item_id):
    try:
        data = jwt.decode(token, auth_service.SESSION_SECRET, algorithms=["HS256"], issuer=ISSUER)
        if data.get("kind") != kind or data.get("item") != str(item_id):
            raise ValueError("scope")
        if not isinstance(data.get("id"), str) or len(data["id"]) != 32:
            raise ValueError("identity")
        return data
    except (JWTError, ValueError, TypeError) as exc:
        raise ValueError("La observación requiere una nueva versión del formulario. Conservá tu borrador y releé la solicitud.") from exc


ORIGIN_MOVEMENT = "Reclasificación"


def _decode_origin(token):
    try:
        data = jwt.decode(token, auth_service.SESSION_SECRET, algorithms=["HS256"], issuer=ISSUER)
    except (JWTError, ValueError, TypeError):
        return None
    keys = ("op", "scope", "base", "at", "actor", "text", "header")
    if data.get("kind") != "origin" or not all(isinstance(data.get(k), str) for k in keys) or len(data["op"]) != 32:
        return None
    return data


def origin_marker(*, op_id, scope, attempt, base_id, actor, now=None):
    """Marca de ORIGEN firmada para el PRIMER contenido de Comentarios de una solicitud creada por Reclasificar: viaja en el MISMO POST que la
    crea e identifica inequívocamente operación + contenedor + intento (sin columnas nuevas). Visible en SharePoint como una línea legible;
    el Hub la excluye del historial (el primer movimiento lo da la procedencia)."""
    at = now or datetime.now(timezone.utc)
    text = f"Reclasificación de la solicitud base #{base_id}"
    header = at.astimezone(ZONE).isoformat(timespec="seconds") + " — " + actor
    token = _encode({"kind": "origin", "op": str(op_id), "scope": str(scope), "attempt": int(attempt), "base": str(base_id),
                     "at": at.astimezone(timezone.utc).isoformat(), "actor": actor, "text": text, "header": header})
    return '<div data-dw-origin="' + escape(token, quote=True) + '"><p>' + escape(header) + '</p><p>' + escape(text) + '</p></div>'


def origins(html):
    """Marcas de origen VERIFICADAS presentes en un HTML de Comentarios."""
    return entries(html or "", "").origins


def issue(item_id, actor):
    if not actor:
        return ""
    return _encode({"kind": "ticket", "id": uuid4().hex, "item": str(item_id),
                    "actor_id": actor, "exp": datetime.now(timezone.utc) + timedelta(hours=24)})


def validate_column(columns, name=service.COMMENTS):
    column = next((c for c in columns if c.get("name") == name), {})
    text = column.get("text") or {}
    if (column.get("readOnly") is not False or column.get("calculated") is not None
            or text.get("allowMultipleLines") is not True
            or text.get("appendChangesToExistingText") is not False
            or text.get("textType") != "richText"):
        label, noun = _COLUMN_TEXT[name]
        raise ValueError(f"No se pudo confirmar la configuración de {label}. Tu {noun} se conserva sin enviar.")
    return text


class _Entries(HTMLParser):
    def __init__(self, html, item_id, column=service.COMMENTS):
        super().__init__(convert_charrefs=False)
        self.html, self.item_id, self.column = html, item_id, column
        self.offsets = [0]
        for line in html.splitlines(keepends=True):
            self.offsets.append(self.offsets[-1] + len(line))
        self.depth, self.active, self.entries, self.ranges = 0, None, [], []
        # Toda marca gobernada (`data-dw-observation`) en orden de documento: verificada o NO verificable (firma inválida, de otra
        # columna/ítem o texto alterado fuera del Hub). Las no verificables se conservan y se exponen aparte, nunca como texto libre.
        self.markers = []
        # Marcas de ORIGEN (`data-dw-origin`, Reclasificar): identificador técnico firmado de la operación que creó el ítem. Se verifican y se
        # EXCLUYEN del historial y del contenido heredado (no son movimientos visibles); una marca alterada queda como contenido heredado.
        self.origins = []

    def _position(self):
        line, col = self.getpos()
        return self.offsets[line - 1] + col

    def handle_starttag(self, tag, attrs):
        if tag != "div":
            return
        self.depth += 1
        if self.active:
            return
        attributes = dict(attrs)
        if "data-dw-origin" in attributes:
            self.active = (self.depth, self._position(), _decode_origin(attributes["data-dw-origin"] or ""), "origin")
            return
        if "data-dw-observation" not in attributes:
            return
        data = None
        try:
            data = _decode(attributes["data-dw-observation"] or "", "entry", self.item_id)
            stamp = datetime.fromisoformat(data["at"])
            if (stamp.utcoffset() != timedelta(0) or not all(isinstance(data[k], str) for k in ("actor", "text", "movement"))
                    or not _accepts(self.column, data["movement"])):
                data = None
        except (ValueError, KeyError, TypeError):
            data = None
        self.active = (self.depth, self._position(), data, "entry")

    def handle_endtag(self, tag):
        if tag != "div":
            return
        if self.active and self.depth == self.active[0]:
            _, start, data, kind = self.active
            end = self._position() + len("</div>")
            actual = service.narrative_text(self.html[start:end])
            if kind == "origin":
                if data is not None and actual.split() == (data["header"] + chr(10) + data["text"]).split():
                    self.origins.append(data)
                    self.ranges.append((start, end))
                self.active = None
                self.depth = max(0, self.depth - 1)
                return
            if data is not None and actual.split() == (data["header"] + "\n" + data["text"]).split():
                self.entries.append(data)
                self.ranges.append((start, end))
                self.markers.append(("verified", data, (start, end)))
            else:
                self.markers.append(("unverifiable", actual, (start, end)))
            self.active = None
        self.depth = max(0, self.depth - 1)


def entries(html, item_id, column=service.COMMENTS):
    parser = _Entries(html or "", item_id, column)
    parser.feed(html or "")
    parser.close()
    return parser


def _rows(parsed):
    return [{"id": e["id"], "movement": e["movement"], "date": datetime.fromisoformat(e["at"]).astimezone(ZONE).strftime("%d/%m/%Y %H:%M"),
             "actor": e["actor"], "text": e["text"], "at": e["at"]} for e in parsed.entries]


UNVERIFIABLE = "Aclaración no verificable"


def _unverifiable_row(index, text):
    return {"id": f"unverifiable:{index}", "movement": UNVERIFIABLE, "date": "—", "actor": "—", "text": text, "at": "", "verified": False}


def description_view(html, item_id):
    """Descripción consolidada (texto original, correcciones previas a la toma y contenido histórico SIN marcas gobernadas) +
    aclaraciones en orden de documento (= cronológico: solo se anexan). Una aclaración firmada que ya no verifica (alterada fuera del
    Hub, de otra columna o ítem) NO se promueve al texto consolidado: se conserva y se muestra como «no verificable»."""
    html = html or ""
    parsed = entries(html, item_id, service.DESCRIPTION)
    clarifications, cursor, rest = [], 0, []
    for index, (kind, data, (start, end)) in enumerate(parsed.markers):
        rest.append(html[cursor:start])
        cursor = end
        clarifications.append({**_rows(_Single(data))[0], "verified": True} if kind == "verified" else _unverifiable_row(index, data))
    rest.append(html[cursor:])
    return service.narrative_text("".join(rest)), clarifications


class _Single:
    def __init__(self, data):
        self.entries = [data]


def description_mode(fields, item_id):
    """`direct` (no tomada y sin aclaraciones: se corrige por reemplazo) · `append` (tomada y vigente: solo se agregan aclaraciones)
    · `closed` (rechazada o cerrada: solo lectura, misma clasificación que el listado). Las aclaraciones firmadas nunca se reescriben."""
    from webapp.services import solicitudes_admission as admission
    fields = fields or {}
    if fields.get(service.FUNNEL) in admission.CLOSED_FUNNEL or fields.get(service.STATUS) in ("Finalizado", "Suspendido"):
        return "closed"
    if admission.description_correction_open(fields) and not entries(fields.get(service.DESCRIPTION), item_id, service.DESCRIPTION).markers:
        return "direct"
    return "append"


def history(html, item_id, description=None):
    parsed = entries(html, item_id)
    described = entries(description, item_id, service.DESCRIPTION)
    rows = _rows(parsed) + _rows(described)
    rows.sort(key=lambda row: datetime.fromisoformat(row["at"]), reverse=True)
    rows.extend(_unverifiable_row(i, text) for i, (kind, text, _) in enumerate(described.markers) if kind == "unverifiable")
    original, cursor, rest = html or "", 0, []
    for start, end in parsed.ranges:
        rest.append(original[cursor:start])
        cursor = end
    rest.append(original[cursor:])
    legacy = service.narrative_text("".join(rest))
    if legacy.strip():
        rows.append({"movement": "Observación heredada", "date": "—", "actor": "—", "text": legacy, "at": ""})
    return rows


# Coverage of the reconstructed history: WHY a projection may be incomplete, not just a boolean.
# Informative codes describe the scope SharePoint retains (never an operational failure); warning codes mean a
# movement may exist that cannot be verified. `retryable` only when repeating the same read can improve it.
COVERAGE = {
    # code: (level, retryable, message)
    'retention_limited': ('info', False, 'Historial disponible desde la primera versión conservada por SharePoint.'),
    'version_limit': ('info', False, 'Se muestran los movimientos de las versiones más recientes; las anteriores exceden el límite de lectura.'),
    'version_gap': ('warning', False, 'Algunos movimientos no pueden verificarse porque faltan versiones intermedias.'),
    'ambiguous_version': ('warning', False, 'Algunas versiones de SharePoint tienen una identificación inválida o duplicada: sus movimientos no se muestran.'),
    'unverified_time': ('warning', False, 'Algunas versiones no tienen una fecha verificable: sus movimientos no se muestran.'),
    'malformed_value': ('warning', False, 'Algunos valores de las versiones no tienen un formato verificable: esos cambios no se muestran.'),
    'missing_fields': ('warning', True, 'No se pudieron leer los datos de algunas versiones: sus movimientos no se muestran.'),
    'version_read_error': ('warning', True, 'No se pudieron leer algunas versiones en SharePoint: sus movimientos no se muestran.'),
    'opening_mismatch': ('warning', False, 'La apertura se acredita con la metadata de la solicitud en SharePoint, que difiere de su versión 1.0: el detalle de la Apertura indica la diferencia.'),
    'tail_mismatch': ('warning', True, 'La solicitud tiene cambios posteriores a la última versión que informó SharePoint: los movimientos más recientes pueden faltar.'),
}
_LEVEL_ORDER = {'info': 1, 'warning': 2}
TAIL_TOLERANCE = timedelta(seconds=1)


def coverage_summary(codes):
    """Presentation of a set of coverage codes: the most severe level wins; info codes never read as errors."""
    codes = set(codes)
    if 'version_read_error' in codes:
        codes.discard('missing_fields')                                         # una versión que no se pudo leer es la causa de sus datos faltantes: un solo mensaje
    known = sorted({c for c in codes if c in COVERAGE}, key=lambda c: (-_LEVEL_ORDER[COVERAGE[c][0]], c))
    if not known:
        return {'codes': [], 'level': 'complete', 'messages': [], 'retryable': False, 'partial': False}
    level = COVERAGE[known[0]][0]
    return {'codes': known, 'level': level, 'messages': [COVERAGE[c][2] for c in known],
            'retryable': any(COVERAGE[c][1] for c in known), 'partial': level == 'warning'}


def _actor(identity_set):
    """WHO of a SharePoint identity set (`createdBy` / `lastModifiedBy`). An unattributed change only affects WHO, not whether it happened:
    it is shown explicitly, never invented."""
    identity_set = identity_set if isinstance(identity_set, dict) else {}
    user = identity_set.get('user') if isinstance(identity_set.get('user'), dict) else {}
    actor = user.get('displayName') or user.get('email') or user.get('id')
    if isinstance(actor, str) and actor.strip():
        return actor
    app = identity_set.get('application') if isinstance(identity_set.get('application'), dict) else {}
    name = app.get('displayName')
    return f'Aplicación: {name}' if isinstance(name, str) and name.strip() else 'No identificado en SharePoint'


def _stamp(value):
    moment = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    if moment.utcoffset() is None:
        raise ValueError('Unverified time')
    return moment


def opening_row(item, item_id, versions=None):
    """«Apertura»: the first verifiable event of every request, from SharePoint SYSTEM metadata of the item (`createdDateTime` +
    `createdBy`) — the source of truth, which survives version retention, so it covers existing and new requests without writing anything.

    Never invented: without a verifiable creation time there is no row. When version 1.0 is retained it is CROSS-CHECKED: a contradiction
    (another instant, another author or an unverifiable version time) never hides the opening — the row states the exact difference and
    carries the `opening_mismatch` coverage code so its cause can be identified. One row per item (`creation:<id>`)."""
    item = item if isinstance(item, dict) else {}
    stamp = service.created_moment(item)                                   # MISMA fuente que la fecha «Creada» del landing
    if stamp is None:
        return None
    actor = _actor(item.get('createdBy'))
    local = lambda moment: moment.astimezone(ZONE).strftime('%d/%m/%Y %H:%M')
    differences = []
    first = next((v for v in versions or () if isinstance(v, dict) and v.get('id') == '1.0'), None)
    if first is not None:
        try:
            first_stamp = _stamp(first['lastModifiedDateTime'])
            if abs(first_stamp - stamp) > TAIL_TOLERANCE:
                differences.append(f'fecha {local(first_stamp)}')
        except (KeyError, ValueError, TypeError):
            differences.append('fecha no verificable')
        first_actor = _actor(first.get('lastModifiedBy'))
        if first_actor != actor:
            differences.append(f'autor {first_actor}')
    row = {'id': f'creation:{item_id}', 'movement': 'Apertura', 'date': local(stamp), 'at': stamp.isoformat(), 'actor': actor,
           'text': 'Apertura de la solicitud', 'source': 'SharePoint', 'issues': ()}
    if differences:
        row['text'] += ' · Metadata de la solicitud; la versión 1.0 de SharePoint difiere: ' + ', '.join(differences)
        row['issues'] = ('opening_mismatch',)
    return row


def opening_issues(rows):
    """Coverage codes contributed by the opening row (if any)."""
    return {code for row in rows if row.get('id', '').startswith('creation:') for code in row.get('issues') or ()}


def merge_rows(rows, extra):
    """Same history plus other dated movements (e.g. Hub records), newest first; unsigned legacy content stays at the end."""
    known = {r.get('id') for r in rows if r.get('id')}
    dated = [r for r in rows if r.get('at')] + [r for r in extra if r.get('id') not in known]
    dated.sort(key=lambda r: datetime.fromisoformat(r['at']), reverse=True)
    return dated + [r for r in rows if not r.get('at')]


def with_opening(rows, item, item_id, versions=None):
    """Same history, plus its opening (if verifiable), newest first; unsigned legacy content stays at the end."""
    opening = opening_row(item, item_id, versions)
    if opening is None or any(r.get('id') == opening['id'] for r in rows):
        return rows
    dated = [r for r in rows if r.get('at')] + [opening]
    dated.sort(key=lambda r: datetime.fromisoformat(r['at']), reverse=True)
    return dated + [r for r in rows if not r.get('at')]


def version_history_coverage(html, item_id, versions, *, issues=(), current_modified=None, description=None):
    """One history projection: signed observations plus verified ADJACENT versions, and a structured coverage.

    Never infer a transition from the current item, the oldest retained version or across missing versions.
    Graph omits empty columns from a version's `fields`: an absent operational column is an EMPTY value, not
    missing metadata (a version without any `fields` object is). Stable version identities prevent duplicates.
    """
    from webapp.services import solicitudes_admission as admission
    rows = history(html, item_id, description)
    codes = set(issues)
    indexed, ambiguous = {}, set()
    for version in versions:
        try:
            identity = version['id']
            parts = identity.split('.')
            if len(parts) != 2 or not all(p.isascii() and p.isdecimal() for p in parts):
                raise ValueError('Unknown version numbering')
            key = tuple(map(int, parts))
            if key in ambiguous:
                continue
            if key in indexed and indexed[key] != version:
                ambiguous.add(key)
                del indexed[key]
                raise ValueError('Conflicting version identity')
            indexed[key] = version
        except (ValueError, KeyError, TypeError, AttributeError):
            codes.add('ambiguous_version')
    ordered = sorted(indexed.items())
    # A single version 1.0 (created, never edited) is COMPLETE coverage: its only movement is the opening (`opening_row`), nothing to report.
    if ordered and ordered[0][0] != (1, 0):
        codes.add('retention_limited')                                          # retention before the first observed version is not evidence of creation
    if current_modified is not None and ordered:
        try:
            latest = datetime.fromisoformat(ordered[-1][1]['lastModifiedDateTime'].replace('Z', '+00:00'))
            current = datetime.fromisoformat(current_modified.replace('Z', '+00:00'))
            if latest.utcoffset() is None or current.utcoffset() is None:
                codes.add('unverified_time')
            elif current - latest > TAIL_TOLERANCE:                             # two Graph representations of the same instant may differ in precision
                codes.add('tail_mismatch')
        except (KeyError, ValueError, TypeError, AttributeError):
            codes.add('unverified_time')

    def value(fields, key):
        return fields.get(key)                                                  # absent = empty (Graph omits empty columns)

    def commitment(fields):
        status = value(fields, service.STATUS)
        dates = (value(fields, service.PLANNED), value(fields, service.ACTUAL))
        if (isinstance(status, str) and status in admission.COMMITMENT_STATES) or any(service.date_key(d) for d in dates):
            return True
        if (status is not None and not isinstance(status, str)) or any(d and not service.date_key(d) for d in dates):
            return None
        return False

    for (old_key, old), (new_key, new) in zip(ordered, ordered[1:]):
        contiguous = (new_key == (old_key[0], old_key[1] + 1)
                      or (old_key[1] == 0 and new_key == (old_key[0] + 1, 0)))
        before, after = old.get('fields'), new.get('fields')
        if not contiguous:
            codes.add('version_gap')
            continue
        if not isinstance(before, dict) or not isinstance(after, dict):
            codes.add('missing_fields')
            continue
        try:
            stamp = datetime.fromisoformat(new['lastModifiedDateTime'].replace('Z', '+00:00'))
            previous_stamp = datetime.fromisoformat(old['lastModifiedDateTime'].replace('Z', '+00:00'))
            if stamp.utcoffset() is None or previous_stamp.utcoffset() is None or stamp < previous_stamp:
                raise ValueError('Unverified version time')
        except (ValueError, KeyError, TypeError, AttributeError):
            codes.add('unverified_time')
            continue
        actor = _actor(new.get('lastModifiedBy'))
        common = {'date': stamp.astimezone(ZONE).strftime('%d/%m/%Y %H:%M'), 'at': stamp.isoformat(),
                  'actor': actor, 'version': new['id'], 'source': 'SharePoint'}
        if value(before, service.FUNNEL) == admission.REQUESTED and value(after, service.FUNNEL) == admission.APPROVED:
            prior, effective = commitment(before), commitment(after)
            reason = ('Reconciliación de compromiso existente' if prior is True and effective is True else
                      'Aprobación por compromiso nuevo' if prior is False and effective is True else
                      'Motivo no determinable a partir de las versiones disponibles')
            rows.append({**common, 'id': f'version:{item_id}:{new["id"]}:funnel',
                         'movement': 'Reclasificación de Funnel', 'before': admission.REQUESTED,
                         'after': admission.APPROVED, 'badge_kind': 'funnel', 'text': reason})
        for key, label in ((service.STATUS, 'Cambio de Arquitectura'), (service.PLANNED, 'Cambio de fecha planificada'), (service.ACTUAL, 'Cambio de fecha real')):
            a, b = value(before, key), value(after, key)
            if key != service.STATUS:
                if any(v and not service.date_key(v) for v in (a, b)):
                    codes.add('malformed_value')
                    continue
                a, b = service.date_key(a), service.date_key(b)
            elif any(v is not None and not isinstance(v, str) for v in (a, b)):
                codes.add('malformed_value')
                continue
            if a != b:
                rows.append({**common, 'id': f'version:{item_id}:{new["id"]}:{key}', 'movement': label,
                             'before': a if key == service.STATUS else service.display_date(a),
                             'after': b if key == service.STATUS else service.display_date(b),
                             'badge_kind': 'architecture' if key == service.STATUS else '', 'text': ''})
        # Descripción de la demanda: mismo origen (versiones de SharePoint: autor, fecha), valor anterior y nuevo como texto plano.
        # Se compara el TEXTO (no el HTML que SharePoint puede re-serializar) para no inventar movimientos.
        a, b = value(before, service.DESCRIPTION), value(after, service.DESCRIPTION)
        if any(v is not None and not isinstance(v, str) for v in (a, b)):
            codes.add('malformed_value')
        else:
            a, b = (description_view(v, item_id)[0].strip() for v in (a, b))       # sin aclaraciones firmadas: esas tienen su propia fila
            if a != b:
                rows.append({**common, 'id': f'version:{item_id}:{new["id"]}:description', 'movement': 'Cambio de descripción',
                             'text': f'Anterior: {a or "—"}\nNueva: {b or "—"}'})
    rows.sort(key=lambda r: datetime.fromisoformat(r['at']) if r.get('at') else datetime.min.replace(tzinfo=timezone.utc), reverse=True)
    return rows, coverage_summary(codes)


def version_history(html, item_id, versions, *, partial=False, current_modified=None, description=None):
    """Compatibility wrapper: `(rows, partial)` where `partial` means a WARNING-level gap (retention and a single
    version are informative scope, not partial coverage)."""
    rows, coverage = version_history_coverage(html, item_id, versions, issues=('version_read_error',) if partial else (),
                                              current_modified=current_modified, description=description)
    return rows, coverage['partial']


def _legacy(html, parsed):
    parts, cursor = [], 0
    for start, end in parsed.ranges:
        parts.append(html[cursor:start])
        cursor = end
    return ''.join(parts) + html[cursor:]


class _LegacyContract(HTMLParser):
    """Compare preserved content, not SharePoint's serialization wrappers.

    This is not a sanitizer. Rendering remains escaped plain text. Formatting
    attributes already present must remain; added provider wrappers may vary.
    """
    def __init__(self, html):
        super().__init__(convert_charrefs=True)
        self.structure, self.attributes = [], Counter()
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        if tag not in {'div', 'span', 'p', 'br', 'tbody'}:
            self.structure.append(('start', tag))
        for key, value in attrs:
            if key in {'href', 'src', 'alt', 'title', 'colspan', 'rowspan', 'style', 'class'} and value:
                if key == 'class':
                    value = ' '.join(sorted(value.split()))
                elif key == 'style':
                    value = ';'.join(sorted(':'.join(part.strip() for part in rule.split(':', 1))
                                            for rule in value.split(';') if rule.strip()))
                self.attributes[(tag, key, value)] += 1

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        if tag not in {'div', 'span', 'p', 'br', 'tbody', 'img', 'hr', 'input', 'meta', 'link'}:
            self.structure.append(('end', tag))


def confirms_append(expected, observed, item_id, entry_id, column=service.COMMENTS):
    """Confirm the signed entry and the preserved history after Graph normalization.

    No missing, changed or duplicate signed entries, or lost legacy content,
    links, tables, images or existing formatting attributes are accepted.
    """
    if not isinstance(expected, str) or not isinstance(observed, str):
        return False
    before, after = entries(expected, item_id, column), entries(observed, item_id, column)
    before_ids = [e['id'] for e in before.entries]
    after_ids = [e['id'] for e in after.entries]
    if (entry_id not in before_ids or before_ids != after_ids
            or len(set(after_ids)) != len(after_ids) or before.entries != after.entries):
        return False
    a, b = _legacy(expected, before), _legacy(observed, after)
    if service.narrative_text(a) != service.narrative_text(b):
        return False
    old, new = _LegacyContract(a), _LegacyContract(b)
    return old.structure == new.structure and not (old.attributes - new.attributes)


def append(original, text, ticket, item_id, user, columns, *, movement="Observación de Arquitectura", now=None, column=service.COMMENTS):
    if not _accepts(column, movement):
        raise ValueError("Movimiento no admitido en esta columna.")
    definition = validate_column(columns, column)
    label, noun = _COLUMN_TEXT[column]
    if not isinstance(text, str) or not text.strip():
        raise ValueError(f"Ingresá una {noun}.")
    identity = _decode(ticket, "ticket", item_id)
    if identity.get("actor_id") != user.get("sub"):
        raise ValueError(f"La {noun} no pertenece a tu formulario.")
    if any(e["id"] == identity["id"] for e in entries(original, item_id, column).entries):
        raise ValueError(f"Esta {noun} ya está registrada. Releé la solicitud antes de enviar otra intervención.")
    at = now or datetime.now(timezone.utc)
    if at.tzinfo is None:
        raise ValueError("La fecha del servidor debe ser inequívoca.")
    actor = user.get("email") or user.get("name") or user["sub"]
    text = service.normalize_narrative(text.strip())
    # The visible header includes the UTC offset even when read outside the Hub.
    header = at.astimezone(ZONE).isoformat(timespec="seconds") + " — " + actor
    data = {"kind": "entry", "id": identity["id"], "item": str(item_id), "at": at.astimezone(timezone.utc).isoformat(),
            "actor": actor, "text": text, "header": header, "movement": movement}
    token = _encode(data)
    addition = '<div data-dw-observation="' + escape(token, quote=True) + '"><p>' + escape(header) + '</p><p>' + escape(text).replace('\n', '<br>') + '</p></div>'
    combined = (original or "") + addition
    limit = definition.get("maxLength")
    if isinstance(limit, int) and limit > 0 and len(combined.encode("utf-16-le")) // 2 > limit:
        raise ValueError(f"La {noun} supera la capacidad disponible de {label}. Acortá el texto; no se modificó el historial.")
    return combined, identity["id"]
