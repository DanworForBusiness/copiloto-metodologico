import os
import re
from datetime import date, timedelta
from fastapi import APIRouter, HTTPException
from .odoo_client import OdooClient
from .cache import cache

router = APIRouter()
odoo = OdooClient()


def safe_fetch(key: str, fetch_fn):
    try:
        return cache.get_or_set(key, fetch_fn)
    except Exception as e:
        import logging
        logging.getLogger(__name__).warning("Odoo dashboard query failed: %s", type(e).__name__)
        raise HTTPException(status_code=502, detail="No se pudo consultar Odoo.") from None


def _valid_stage_ids():
    stages = odoo.search_read("crm.stage", [], fields=["id", "name"])
    return [s["id"] for s in stages if s.get("name", "").strip()[:1] in "123456789"]


def _stage_prosp_ids(all_stages):
    """IDs de la etapa Prospecto (la primera etapa numerada, ej '1-Prospecto' o '0-Prospecto')."""
    # Buscar por nombre que contenga 'prospecto' (case-insensitive)
    ids = [s["id"] for s in all_stages if "prospecto" in s.get("name", "").lower()]
    if ids:
        return ids
    # Fallback: etapas que empiecen con "0" o "1" y sean las de menor secuencia numérica
    nums = sorted(
        [s for s in all_stages if s.get("name", "").strip()[:1].isdigit()],
        key=lambda s: int(s["name"].strip().split("-")[0])
    )
    return [nums[0]["id"]] if nums else []


def _stage_inicial_ids(all_stages):
    """IDs de la etapa Inicial (la segunda etapa numerada, ej '2-Inicial' o '1-Inicial')."""
    ids = [s["id"] for s in all_stages if "inicial" in s.get("name", "").lower()]
    if ids:
        return ids
    nums = sorted(
        [s for s in all_stages if s.get("name", "").strip()[:1].isdigit()],
        key=lambda s: int(s["name"].strip().split("-")[0])
    )
    return [nums[1]["id"]] if len(nums) > 1 else []


@router.get("/summary")
async def get_summary(tag_id: int = 0):
    def fetch():
        today = date.today()
        year_start = f"{today.year}-01-01"
        year_end   = f"{today.year}-12-31"
        td = _tag_domain(tag_id)

        # ── etapas ──────────────────────────────────────────────────────────
        all_stages    = odoo.search_read("crm.stage", [], fields=["id", "name"])
        valid_ids     = [s["id"] for s in all_stages if s.get("name", "").strip()[:1] in "123456789"]
        prospect_ids  = [s["id"] for s in all_stages if s.get("name", "").strip()[:1] == "0"]
        suspended_ids = [s["id"] for s in all_stages if "suspendido" in s.get("name", "").lower()]

        # ── etiquetas NN / BI ────────────────────────────────────────────────
        all_tags = odoo.search_read("crm.tag", [], fields=["id", "name"])
        nn_tag = next((t for t in all_tags if "new" in t["name"].lower()), None)
        bi_tag = next((t for t in all_tags
                       if "base" in t["name"].lower() and "instal" in t["name"].lower()), None)
        nn_id = nn_tag["id"] if nn_tag else None
        bi_id = bi_tag["id"] if bi_tag else None
        nn_label = nn_tag["name"] if nn_tag else "New Names"
        bi_label = bi_tag["name"] if bi_tag else "Base Inst."

        def _in_nn(o): return nn_id and nn_id in (o.get("tag_ids") or [])
        def _in_bi(o): return bi_id and bi_id in (o.get("tag_ids") or [])

        # ── prospectos ───────────────────────────────────────────────────────
        if prospect_ids:
            prsp = odoo.search_read("crm.lead",
                domain=[["type","=","opportunity"],["active","=",True],
                        ["stage_id","in",prospect_ids]] + td,
                fields=["tag_ids", "lead_properties", "probability", "expected_revenue"])
        else:
            prsp = []

        # ── activas 1–8 ──────────────────────────────────────────────────────
        active_opps = odoo.search_read("crm.lead",
            domain=[["type","=","opportunity"],["active","=",True],
                    ["stage_id","in",valid_ids]] + td,
            fields=["expected_revenue", "probability", "lead_properties", "tag_ids"])

        def _agg(lst):
            hrs  = sum(_get_property_num(o.get("lead_properties"), "Horas") for o in lst)
            rev  = round(sum(o.get("expected_revenue",0) or 0 for o in lst), 2)
            wrev = round(sum((o.get("probability",0) or 0)/100*(o.get("expected_revenue",0) or 0) for o in lst), 2)
            whrs = round(sum((o.get("probability",0) or 0)/100*_get_property_num(o.get("lead_properties"),"Horas") for o in lst), 1)
            return {"count": len(lst), "hours": hrs, "revenue": rev, "w_revenue": wrev, "w_hours": whrs}

        act_all = _agg(active_opps)
        act_nn  = _agg([o for o in active_opps if _in_nn(o)])
        act_bi  = _agg([o for o in active_opps if _in_bi(o)])

        prsp_all = _agg(prsp)
        prsp_nn  = _agg([o for o in prsp if _in_nn(o)])
        prsp_bi  = _agg([o for o in prsp if _in_bi(o)])

        # ── pipeline total (etapas 0 + 1–8) ─────────────────────────────────
        pipeline_opps = active_opps + prsp
        pipe_all = _agg(pipeline_opps)
        pipe_nn  = _agg([o for o in pipeline_opps if _in_nn(o)])
        pipe_bi  = _agg([o for o in pipeline_opps if _in_bi(o)])

        # ── ganadas ──────────────────────────────────────────────────────────
        won_opps = odoo.search_read("crm.lead", [
            ["type","=","opportunity"],["stage_id.is_won","=",True],
            ["date_closed",">=",year_start],["date_closed","<=",year_end],
        ] + td, fields=["lead_properties","tag_ids","expected_revenue"])

        def _won_agg(lst):
            return {"count": len(lst),
                    "hours":   sum(_get_property_num(o.get("lead_properties"),"Horas") for o in lst),
                    "revenue": round(sum(o.get("expected_revenue") or 0 for o in lst), 2)}

        def _in_lic(o): return _has_licencias_si(o.get("lead_properties") or [])

        won_all = _won_agg(won_opps)
        won_nn  = _won_agg([o for o in won_opps if _in_nn(o)])
        won_bi  = _won_agg([o for o in won_opps if _in_bi(o)])
        won_lic = _won_agg([o for o in won_opps if _in_lic(o)])

        # ── perdidas ─────────────────────────────────────────────────────────
        lost_opps_raw = odoo.search_read("crm.lead", [
            ["type","=","opportunity"],["active","=",False],["probability","=",0],
            ["date_closed",">=",f"{year_start} 00:00:00"],
            ["date_closed","<=",f"{year_end} 23:59:59"],
        ] + td, fields=["lead_properties","tag_ids"])

        # Exclude "Cierre administrativo" and other excluded motivos
        lost_motivos = _resolve_lost_motivos(lost_opps_raw)
        lost_opps    = _filter_excluded_lost(lost_opps_raw, lost_motivos)

        lost_all = _won_agg(lost_opps)
        lost_nn  = _won_agg([o for o in lost_opps if _in_nn(o)])
        lost_bi  = _won_agg([o for o in lost_opps if _in_bi(o)])
        lost_lic = _won_agg([o for o in lost_opps if _in_lic(o)])

        # ── suspendidas (todas, sin filtro de año) ───────────────────────────
        if suspended_ids:
            susp_opps = odoo.search_read("crm.lead",
                domain=[["type","=","opportunity"],["active","=",True],
                        ["stage_id","in",suspended_ids]] + td,
                fields=["lead_properties","tag_ids"])
        else:
            susp_opps = []

        susp_all = _won_agg(susp_opps)
        susp_nn  = _won_agg([o for o in susp_opps if _in_nn(o)])
        susp_bi  = _won_agg([o for o in susp_opps if _in_bi(o)])

        won  = won_all["count"]
        lost = lost_all["count"]
        susp = susp_all["count"]
        conversion      = round(won / (won + lost)        * 100, 1) if (won + lost)        > 0 else 0
        conversion_susp = round(won / (won + lost + susp) * 100, 1) if (won + lost + susp) > 0 else 0

        return {
            "nn_label": nn_label, "bi_label": bi_label,
            # prospectos
            "prospects":    len(prsp),
            "prospects_nn": sum(1 for o in prsp if _in_nn(o)),
            "prospects_bi": sum(1 for o in prsp if _in_bi(o)),
            "prospects_hours":      prsp_all["hours"],
            "prospects_hours_nn":   prsp_nn["hours"],
            "prospects_hours_bi":   prsp_bi["hours"],
            "prospects_revenue":    prsp_all["revenue"],
            "prospects_revenue_nn": prsp_nn["revenue"],
            "prospects_revenue_bi": prsp_bi["revenue"],
            # pipeline total (etapas 0 + 1–8) — horas
            "pipeline_hours":    pipe_all["hours"],
            "pipeline_hours_nn": pipe_nn["hours"], "pipeline_hours_bi": pipe_bi["hours"],
            "pipeline_weighted_hours":    pipe_all["w_hours"],
            "pipeline_weighted_hours_nn": pipe_nn["w_hours"], "pipeline_weighted_hours_bi": pipe_bi["w_hours"],
            # activas
            "total_opportunities": act_all["count"],
            "total_nn": act_nn["count"], "total_bi": act_bi["count"],
            "total_hours": act_all["hours"],
            "total_hours_nn": act_nn["hours"], "total_hours_bi": act_bi["hours"],
            "total_revenue": act_all["revenue"],
            "total_revenue_nn": act_nn["revenue"], "total_revenue_bi": act_bi["revenue"],
            "weighted_hours": act_all["w_hours"],
            "weighted_hours_nn": act_nn["w_hours"], "weighted_hours_bi": act_bi["w_hours"],
            "weighted_revenue": act_all["w_revenue"],
            "weighted_revenue_nn": act_nn["w_revenue"], "weighted_revenue_bi": act_bi["w_revenue"],
            # ganadas
            "won": won_all["count"],
            "won_nn": won_nn["count"], "won_bi": won_bi["count"],
            "won_hours": won_all["hours"],
            "won_hours_nn": won_nn["hours"], "won_hours_bi": won_bi["hours"],
            "won_lic": won_lic["count"], "won_lic_revenue": won_lic["revenue"], "won_hours_lic": won_lic["hours"],
            # perdidas
            "lost": lost_all["count"],
            "lost_nn": lost_nn["count"], "lost_bi": lost_bi["count"],
            "lost_hours": lost_all["hours"],
            "lost_hours_nn": lost_nn["hours"], "lost_hours_bi": lost_bi["hours"],
            "lost_lic": lost_lic["count"],
            # suspendidas
            "suspended": susp_all["count"],
            "suspended_nn": susp_nn["count"], "suspended_bi": susp_bi["count"],
            "suspended_hours": susp_all["hours"],
            "suspended_hours_nn": susp_nn["hours"], "suspended_hours_bi": susp_bi["hours"],
            # conversión
            "conversion_rate":      conversion,
            "conversion_rate_susp": conversion_susp,
        }
    return safe_fetch(f"summary_{tag_id}", fetch)


@router.get("/pipeline")
async def get_pipeline(tag_id: int = 0):
    def fetch():
        valid_ids = _valid_stage_ids()
        opps = odoo.search_read(
            "crm.lead",
            domain=[["type", "=", "opportunity"], ["active", "=", True], ["stage_id", "in", valid_ids]] + _tag_domain(tag_id),
            fields=["stage_id", "expected_revenue", "lead_properties", "probability"],
        )
        stages: dict = {}
        for opp in opps:
            name = opp["stage_id"][1] if opp["stage_id"] else "Sin etapa"
            if name not in stages:
                stages[name] = {"count": 0, "revenue": 0.0, "hours": 0, "w_count": 0.0, "w_hours": 0.0}
            prob = (opp.get("probability", 0) or 0) / 100
            hrs  = _get_property_num(opp.get("lead_properties"), "Horas")
            stages[name]["count"]   += 1
            stages[name]["revenue"] += opp.get("expected_revenue", 0) or 0
            stages[name]["hours"]   += hrs
            stages[name]["w_count"] += prob
            stages[name]["w_hours"] += prob * hrs

        def _num(name: str) -> int:
            try:
                return int(name.strip()[0])
            except (ValueError, IndexError):
                return 99

        stages_list = sorted(
            [{"name": k, "count": v["count"], "revenue": round(v["revenue"], 2),
              "hours": v["hours"], "w_count": round(v["w_count"], 1), "w_hours": round(v["w_hours"], 1)}
             for k, v in stages.items()],
            key=lambda x: _num(x["name"])
        )
        return {
            "stages": stages_list,
            "total": len(opps),
            "total_revenue": round(sum(o.get("expected_revenue", 0) or 0 for o in opps), 2),
        }
    return safe_fetch(f"pipeline_{tag_id}", fetch)


@router.get("/kpi-detail")
async def get_kpi_detail(tag_id: int = 0, year: int = 0):
    def fetch():
        today = date.today()
        y = year if year > 0 else today.year
        year_start = f"{y}-01-01"
        year_end   = f"{y}-12-31"
        td = _tag_domain(tag_id)
        valid_ids = _valid_stage_ids()

        active_opps = odoo.search_read("crm.lead",
            domain=[["type", "=", "opportunity"], ["active", "=", True], ["stage_id", "in", valid_ids]] + td,
            fields=["name", "partner_id", "user_id", "stage_id", "expected_revenue", "probability", "priority", "lead_properties", "date_deadline", "source_id", "activity_date_deadline"],
            order="expected_revenue desc")

        won_opps = odoo.search_read("crm.lead",
            domain=[["type", "=", "opportunity"], ["stage_id.is_won", "=", True],
                    ["date_closed", ">=", year_start], ["date_closed", "<=", year_end]] + td,
            fields=["name", "partner_id", "user_id", "expected_revenue", "lead_properties", "priority", "date_closed", "source_id"],
            order="date_closed desc")

        lost_opps = odoo.search_read("crm.lead",
            domain=[["type", "=", "opportunity"], ["active", "=", False], ["probability", "=", 0],
                    ["date_closed", ">=", f"{year_start} 00:00:00"],
                    ["date_closed", "<=", f"{year_end} 23:59:59"]] + td,
            fields=["name", "partner_id", "user_id", "expected_revenue", "lead_properties", "priority", "date_closed", "source_id"],
            order="date_closed desc")

        # Resolve loss reasons and exclude "Cierre administrativo"
        lost_reason_map = _resolve_lost_motivos(lost_opps)
        lost_opps       = _filter_excluded_lost(lost_opps, lost_reason_map)

        def fmt(o, motivo_map=None):
            motivo = (motivo_map or {}).get(o.get("id"), "")
            dc    = (o.get("date_closed") or "")[:7]  # "YYYY-MM"
            props = o.get("lead_properties") or []
            # Cierre Ajustado takes priority; fall back to Cierre Esperado (date_deadline)
            cierre_aj = _get_property_date(props, PROP_CIERRE_AJUSTADO) or ""
            dd = (str(cierre_aj)[:7] if cierre_aj else "") or (o.get("date_deadline") or "")[:7]
            last_resp_raw = _get_property_date(props, PROP_ULTIMA_RESPUESTA)
            last_resp_fmt = None
            days_no_resp  = None
            if last_resp_raw:
                try:
                    resp_d = date.fromisoformat(str(last_resp_raw)[:10])
                    last_resp_fmt = resp_d.strftime("%d/%m/%Y")
                    days_no_resp  = (today - resp_d).days
                except Exception:
                    pass
            return {
                "name":            o.get("name", ""),
                "client":          o["partner_id"][1] if o.get("partner_id") else "",
                "seller":          o["user_id"][1]    if o.get("user_id")    else "",
                "stage":           o["stage_id"][1]   if o.get("stage_id")   else "",
                "horas":           _get_property_num(props, "Horas"),
                "horas_pond":      round(_get_property_num(props, "Horas") * (round((o.get("probability") or 0)) / 100), 1),
                "licencias":       _has_licencias_si(props),
                "tipo_opp":        _get_prop_label(props, "Tipo de Oportunidad"),
                "ingreso":         round(o.get("expected_revenue") or 0, 2),
                "motivo":          motivo,
                "priority":        o.get("priority", "0"),
                "probability":     round((o.get("probability") or 0)),
                "month":           dc,
                "date_closed":     (o.get("date_closed") or "")[:10],
                "date_deadline":   dd,
                "last_response":   last_resp_fmt,
                "days_no_response": days_no_resp,
                "origen":          o["source_id"][1] if o.get("source_id") else "",
                "next_activity":   (o.get("activity_date_deadline") or "")[:10],
            }

        return {
            "active": [fmt(o) for o in active_opps],
            "won":    [fmt(o) for o in won_opps],
            "lost":   [fmt(o, lost_reason_map) for o in lost_opps],
            "year":   y,
        }
    return safe_fetch(f"kpi_detail_{tag_id}_{year}", fetch)


@router.get("/pipeline-by-month")
async def get_pipeline_by_month(tag_id: int = 0):
    def fetch():
        all_stages   = odoo.search_read("crm.stage", [], fields=["id", "name"])
        # Include stages 0–8 (same scope as Pipeline Total KPI)
        pipeline_ids = [s["id"] for s in all_stages
                        if s.get("name", "").strip()[:1] in "012345678"]
        opps = odoo.search_read("crm.lead",
            domain=[["type", "=", "opportunity"], ["active", "=", True], ["stage_id", "in", pipeline_ids]] + _tag_domain(tag_id),
            fields=["name", "partner_id", "user_id", "stage_id",
                    "expected_revenue", "date_deadline", "probability", "lead_properties"])

        def _empty_bucket():
            return {"count": 0, "revenue": 0.0, "hours": 0.0, "weighted_hours": 0.0, "opps": []}

        by_month: dict = {}
        no_date = _empty_bucket()
        for opp in opps:
            props = opp.get("lead_properties") or []
            # Prefer "Cierre Ajustado" property; fall back to standard date_deadline
            cierre_aj = _get_property_date(props, PROP_CIERRE_AJUSTADO) or ""
            dd_std    = opp.get("date_deadline") or ""
            dd        = cierre_aj or dd_std          # primary: ajustado, fallback: esperado
            rev  = opp.get("expected_revenue", 0) or 0
            hrs  = _get_property_num(props, "Horas")
            prob = (opp.get("probability", 0) or 0) / 100
            if dd:
                bucket = by_month.setdefault(dd[:7], _empty_bucket())
            else:
                bucket = no_date
            bucket["count"] += 1
            bucket["revenue"] += rev
            bucket["hours"] += hrs
            bucket["weighted_hours"] += prob * hrs
            bucket["opps"].append({
                "name":           opp.get("name", ""),
                "client":         opp["partner_id"][1] if opp.get("partner_id") else "",
                "seller":         opp["user_id"][1]    if opp.get("user_id")    else "",
                "stage":          opp["stage_id"][1]   if opp.get("stage_id")   else "",
                "deadline":       dd,
                "deadline_adj":   bool(cierre_aj),   # True si usó Cierre Ajustado
                "revenue":        rev,
                "hours":          hrs,
                "probability":    round((opp.get("probability", 0) or 0)),
            })

        def _fmt_bucket(k, v):
            return {
                "month":           k,
                "count":           v["count"],
                "revenue":         round(v["revenue"], 2),
                "hours":           round(v["hours"], 1),
                "weighted_hours":  round(v["weighted_hours"], 1),
                "opportunities":   sorted(v["opps"], key=lambda o: o["deadline"] or ""),
            }

        result = sorted(
            [_fmt_bucket(k, v) for k, v in by_month.items()],
            key=lambda x: x["month"]
        )
        if no_date["count"]:
            result.append(_fmt_bucket("Sin fecha", no_date))
        return result
    return safe_fetch(f"pipeline_by_month_{tag_id}", fetch)


@router.get("/by-seller")
async def get_by_seller():
    def fetch():
        opps = odoo.search_read(
            "crm.lead",
            domain=[["type", "=", "opportunity"], ["active", "=", True]],
            fields=["user_id", "expected_revenue"],
        )
        sellers = {}
        for opp in opps:
            name = opp["user_id"][1] if opp["user_id"] else "Sin asignar"
            if name not in sellers:
                sellers[name] = {"count": 0, "revenue": 0.0}
            sellers[name]["count"] += 1
            sellers[name]["revenue"] += opp.get("expected_revenue", 0) or 0

        return sorted(
            [{"seller": k, "count": v["count"], "revenue": round(v["revenue"], 2)} for k, v in sellers.items()],
            key=lambda x: x["revenue"], reverse=True,
        )
    return safe_fetch("by_seller", fetch)


PROP_ULTIMA_RESPUESTA  = "Fecha de Ultima Respuesta"
PROP_CIERRE_AJUSTADO   = "Cierre Ajustado"

# Motivos de pérdida que se excluyen de TODOS los reportes de perdidas
EXCLUDED_LOST_MOTIVOS = {"cierre administrativo"}


def _is_excluded_motivo(motivo: str) -> bool:
    return (motivo or "").lower().strip() in EXCLUDED_LOST_MOTIVOS


def _resolve_lost_motivos(opps: list) -> dict:
    """
    Given a list of lost crm.lead records (must be active=False),
    returns a dict {opp_id: motivo_label}.
    Tries lost_reason_id (Odoo ≤16) then lost_reason_ids (Odoo 17+),
    falls back to the custom lead_properties field.
    """
    if not opps:
        return {}
    opp_ids   = [o["id"] for o in opps]
    lr_domain = [["id", "in", opp_ids], ["active", "=", False]]
    result: dict = {}

    # Attempt 1 — Many2one (Odoo ≤16)
    try:
        recs = odoo.search_read("crm.lead", domain=lr_domain, fields=["id", "lost_reason_id"])
        for r in recs:
            val = r.get("lost_reason_id")
            if val and isinstance(val, (list, tuple)) and len(val) > 1 and val[1]:
                result[r["id"]] = val[1]
    except Exception:
        pass

    # Attempt 2 — Many2many (Odoo 17+)
    if not any(result.values()):
        try:
            recs2 = odoo.search_read("crm.lead", domain=lr_domain, fields=["id", "lost_reason_ids"])
            id_to_rids = {r["id"]: (r.get("lost_reason_ids") or []) for r in recs2}
            all_rids   = list({rid for rids in id_to_rids.values() for rid in rids})
            if all_rids:
                rname_recs = odoo.search_read(
                    "crm.lost.reason", domain=[["id", "in", all_rids]], fields=["id", "name"]
                )
                rid_to_name = {r["id"]: r["name"] for r in rname_recs}
                for oid, rids in id_to_rids.items():
                    if rids:
                        label = " / ".join(rid_to_name[rid] for rid in rids if rid in rid_to_name)
                        if label:
                            result[oid] = label
        except Exception:
            pass

    # Fallback — custom lead_properties for opps still without a label
    for o in opps:
        if o["id"] not in result:
            props = o.get("lead_properties") or []
            if props:
                result[o["id"]] = _get_prop_label(props, "Motivo de Perdida Danwor")

    return result


def _filter_excluded_lost(opps: list, motivo_map: dict) -> list:
    """Remove lost opps whose motivo is in EXCLUDED_LOST_MOTIVOS."""
    return [o for o in opps if not _is_excluded_motivo(motivo_map.get(o["id"], ""))]


def _prop_match(prop: dict, label: str) -> bool:
    return isinstance(prop, dict) and prop.get("string", "").strip() == label


def _resolve_selection_label(prop: dict):
    """Resolve the display label of a selection property.
    Tries the selection list first; if empty, treats the raw value as the label."""
    val = prop.get("value")
    if not val or not isinstance(val, str):
        return None
    label = next(
        (opt[1] for opt in (prop.get("selection") or []) if opt[0] == val),
        None,
    )
    return label or val  # fallback: value already is the display text


def _get_property_date(properties, label: str):
    if not properties or properties is False:
        return None
    for prop in properties:
        if _prop_match(prop, label) and prop.get("type") == "date":
            val = prop.get("value")
            return val if val and val is not False else None
    return None


def _has_licencias_si(properties) -> bool:
    """Returns True if the 'Licencias' property has the display label 'Si'."""
    if not properties or properties is False:
        return False
    for prop in properties:
        if not _prop_match(prop, "Licencias"):
            continue
        label = _resolve_selection_label(prop)
        return (label or "").strip().lower() in ("si", "sí", "yes")
    return False


def _get_property_num(properties, label: str) -> int:
    if not properties or properties is False:
        return 0
    for prop in properties:
        if _prop_match(prop, label) and prop.get("value") not in (None, False, ""):
            try:
                return int(prop["value"])
            except (ValueError, TypeError):
                return 0
    return 0


def _get_prop_label(props: list, label: str) -> str:
    """Devuelve el texto de la selección activa de una propiedad."""
    prop = next((p for p in props if _prop_match(p, label)), None)
    if not prop:
        return "Sin definir"
    val = prop.get("value")
    if not val:
        return "Sin definir"
    sel_label = next(
        (opt[1] for opt in (prop.get("selection") or []) if opt[0] == val),
        None
    )
    return sel_label if sel_label else "Sin definir"


def _tag_domain(tag_id: int) -> list:
    return [["tag_ids", "in", [tag_id]]] if tag_id > 0 else []


@router.get("/tags")
async def get_tags():
    def fetch():
        tags = odoo.search_read("crm.tag", [], fields=["id", "name"])
        return sorted([{"id": t["id"], "name": t["name"]} for t in tags], key=lambda x: x.get("name", ""))
    return safe_fetch("tags", fetch)


@router.get("/stages")
async def get_stages():
    def fetch():
        stages = odoo.search_read("crm.stage", [], fields=["id", "name"], order="sequence asc")
        return [{"id": s["id"], "name": s["name"]} for s in stages]
    return safe_fetch("stages", fetch)


@router.get("/relevamiento")
async def get_relevamiento(stage_id: int = 0, stage_ids: str = "", tag_id: int = 0, year: int = 0):
    cache_key = f"relevamiento_{stage_id}_{stage_ids}_{tag_id}_{year}"

    def fetch():
        td = _tag_domain(tag_id)
        if stage_id > 0:
            domain = [["type", "=", "opportunity"], ["active", "=", True], ["stage_id", "=", stage_id]] + td
        elif stage_ids:
            ids = [int(x) for x in stage_ids.split(",") if x.strip().isdigit()]
            domain = [["type", "=", "opportunity"], ["active", "=", True], ["stage_id", "in", ids]] + td
        else:
            domain = [["type", "=", "opportunity"], ["active", "=", True]] + td

        if year > 0:
            domain += [
                ["create_date", ">=", f"{year}-01-01 00:00:00"],
                ["create_date", "<=", f"{year}-12-31 23:59:59"],
            ]

        opps = odoo.search_read(
            "crm.lead",
            domain=domain,
            fields=["name", "partner_id", "user_id", "expected_revenue", "lead_properties",
                    "stage_id", "tag_ids", "probability", "priority"],
            order="stage_id asc, name asc",
        )

        opp_ids = [o["id"] for o in opps]

        # Traer TODAS las actividades de estas oportunidades
        acts_by_opp: dict = {}
        if opp_ids:
            activities = odoo.search_read(
                "mail.activity",
                domain=[["res_model", "=", "crm.lead"], ["res_id", "in", opp_ids]],
                fields=["res_id", "date_deadline", "activity_type_id", "summary"],
                order="date_deadline asc",
            )
            for act in activities:
                rid = act["res_id"]
                acts_by_opp.setdefault(rid, [])
                raw_dd = act.get("date_deadline")
                if not raw_dd or raw_dd is False:
                    continue
                try:
                    act_date = date.fromisoformat(str(raw_dd)[:10])
                    act_type = act["activity_type_id"][1] if act.get("activity_type_id") else ""
                    acts_by_opp[rid].append({
                        "date": act_date.strftime("%d/%m/%Y"),
                        "days_until": (act_date - date.today()).days,
                        "type": act_type,
                        "summary": act.get("summary") or "",
                    })
                except Exception:
                    pass

        all_tag_ids = list({tid for o in opps for tid in (o.get("tag_ids") or [])})
        tag_names = {}
        if all_tag_ids:
            tags = odoo.search_read("crm.tag", [["id", "in", all_tag_ids]], fields=["id", "name"])
            tag_names = {t["id"]: t["name"] for t in tags}

        today = date.today()
        result = []
        for opp in opps:
            raw_date = _get_property_date(opp.get("lead_properties"), PROP_ULTIMA_RESPUESTA)
            days_elapsed = None
            fecha_fmt = None
            if raw_date:
                try:
                    d = date.fromisoformat(str(raw_date)[:10])
                    days_elapsed = (today - d).days
                    fecha_fmt = d.strftime("%d/%m/%Y")
                except Exception:
                    pass

            props = opp.get("lead_properties") or []

            lic_prop = next((p for p in props if _prop_match(p, "Licencias")), None)
            lic_label = _resolve_selection_label(lic_prop) if lic_prop else None

            horas = next(
                (p.get("value") for p in props
                 if _prop_match(p, "Horas") and p.get("value") not in (None, False, "")),
                None
            )

            tags = [tag_names[tid] for tid in (opp.get("tag_ids") or []) if tid in tag_names]

            result.append({
                "name": opp.get("name", ""),
                "client": opp["partner_id"][1] if opp.get("partner_id") else "",
                "seller": opp["user_id"][1] if opp.get("user_id") else "",
                "stage": opp["stage_id"][1] if opp.get("stage_id") else "",
                "revenue": opp.get("expected_revenue", 0) or 0,
                "probability": opp.get("probability"),
                "horas": horas,
                "activities": acts_by_opp.get(opp["id"], []),
                "last_response": fecha_fmt,
                "days_elapsed": days_elapsed,
                "tags": tags,
                "licencias": lic_label,
                "tipo_opp": _get_prop_label(opp.get("lead_properties") or [], "Tipo de Oportunidad"),
                "priority": opp.get("priority", "0"),
            })

        return {"opportunities": result, "total": len(result)}

    return safe_fetch(cache_key, fetch)


@router.get("/debug-cliente-field")
async def debug_cliente_field():
    """Diagnóstico del campo 'Es Cliente?' — muestra todos los valores/labels disponibles."""
    try:
        all_partners = odoo.search_read("res.partner", domain=[], fields=["id", "name", "properties"])
        # Find the property and all its selection options
        prop_info = None
        value_counts: dict = {}
        for p in all_partners:
            props = p.get("properties")
            if not isinstance(props, list):
                continue
            for prop in props:
                raw_label = prop.get("string", "")
                if _fix_odoo_str(raw_label).strip().lower() in _CLIENTE_PROP_LABELS:
                    if prop_info is None:
                        prop_info = {
                            "string": raw_label,
                            "name": prop.get("name"),
                            "selection": prop.get("selection"),
                        }
                    val = prop.get("value") or ""
                    label = _resolve_selection_label(prop) or val or "(vacío)"
                    value_counts[label] = value_counts.get(label, 0) + 1
                    break

        si_ids, _  = _get_partner_ids_by_cliente_value(_CLIENTE_SI_LABELS)
        ex_ids, _  = _get_partner_ids_by_cliente_value(_CLIENTE_EX_LABELS)
        return {
            "prop_info": prop_info,
            "value_distribution": value_counts,
            "total_si": len(si_ids) if si_ids else 0,
            "total_ex": len(ex_ids) if ex_ids else 0,
        }
    except Exception as e:
        return {"error": str(e)}


@router.get("/debug-record")
async def debug_record(name: str = "Contreras"):
    """Lee todos los campos x_ de una oportunidad con sus valores reales. Ej: ?name=Contreras"""
    try:
        opps = odoo.search_read(
            "crm.lead",
            domain=[["type", "=", "opportunity"], ["name", "ilike", name]],
            fields=["name", "stage_id"],
            limit=1,
        )
        if not opps:
            return {"error": f"No se encontró oportunidad con nombre '{name}'"}

        record_id = opps[0]["id"]
        all_fields_meta = odoo.fields_get("crm.lead", attributes=["string", "type"])

        # Leer TODOS los campos x_ sin importar si tienen valor o no
        x_fields = [k for k in all_fields_meta if k.startswith("x_")]
        record = odoo.execute("crm.lead", "read", [[record_id]], {"fields": x_fields})
        if not record:
            return {"error": "No se pudo leer el registro"}

        rec = record[0]
        props_rec = odoo.execute("crm.lead", "read", [[record_id]], {"fields": ["lead_properties"]})[0]

        return {
            "record": opps[0]["name"],
            "stage": opps[0]["stage_id"][1] if opps[0].get("stage_id") else "—",
            "lead_properties": props_rec.get("lead_properties"),
        }
    except Exception as e:
        raise HTTPException(status_code=502, detail=str(e))


@router.get("/fields")
async def list_custom_fields(search: str = ""):
    try:
        all_fields = odoo.fields_get("crm.lead", attributes=["string", "type"])
        term = search.lower().strip()
        return {
            k: {"label": v["string"], "type": v["type"]}
            for k, v in all_fields.items()
            if not term or term in v["string"].lower() or term in k.lower()
        }
    except Exception as e:
        raise HTTPException(status_code=502, detail=str(e))


@router.get("/opp-by-month")
async def get_opp_by_month(tag_id: int = 0):
    def fetch():
        all_stages = odoo.search_read("crm.stage", [], fields=["id", "name"])
        stage_0_ids = _stage_prosp_ids(all_stages)   # e.g. "1-Prospecto"
        stage_1_ids = _stage_inicial_ids(all_stages)  # e.g. "2-Inicial"
        if not stage_1_ids:
            return []

        # Última transición prospecto (0) → inicial (1) por tracking
        # Usamos mail.tracking.value para filtrar old_value y new_value a la vez
        tracking_vals = odoo.search_read(
            "mail.tracking.value",
            domain=[
                ["field_id.name", "=", "stage_id"],
                ["old_value_integer", "in", stage_0_ids],
                ["new_value_integer", "in", stage_1_ids],
                ["mail_message_id.model", "=", "crm.lead"],
            ],
            fields=["mail_message_id"],
        ) if stage_0_ids else []

        last_entry: dict = {}  # lead_id -> "YYYY-MM-DD"
        if tracking_vals:
            msg_ids = [t["mail_message_id"][0] for t in tracking_vals if t.get("mail_message_id")]
            messages = odoo.search_read(
                "mail.message",
                domain=[["id", "in", msg_ids], ["model", "=", "crm.lead"]],
                fields=["res_id", "date"],
                order="date asc",  # asc para que el último sobrescriba
            )
            for msg in messages:
                rid = msg["res_id"]
                last_entry[rid] = msg["date"][:10]  # sobreescribe → queda el más reciente

        # Fallback: sin historial de transición, usar create_date de todas las opps
        # (cubre casos donde no hay etapa 0, o la opp saltó directo a etapa 1+)
        direct = odoo.search_read(
            "crm.lead",
            domain=[["type", "=", "opportunity"], ["active", "in", [True, False]]],
            fields=["id", "create_date"],
        )
        for lead in direct:
            if lead["id"] not in last_entry and lead.get("create_date"):
                last_entry[lead["id"]] = lead["create_date"][:10]

        first_entry = last_entry

        if not first_entry:
            return []

        # Filtrar por tag si aplica
        if tag_id > 0:
            tagged = odoo.search_read(
                "crm.lead",
                domain=[["tag_ids", "in", [tag_id]], ["active", "in", [True, False]]],
                fields=["id"],
            )
            tagged_ids = {l["id"] for l in tagged}
            first_entry = {k: v for k, v in first_entry.items() if k in tagged_ids}
            if not first_entry:
                return []

        # Estado actual de cada oportunidad
        opp_ids = list(first_entry.keys())
        opps = odoo.search_read(
            "crm.lead",
            domain=[["id", "in", opp_ids], ["active", "in", [True, False]]],
            fields=["id", "name", "partner_id", "user_id", "stage_id", "probability", "active",
                    "source_id", "lead_properties", "campaign_id", "expected_revenue"],
        )
        opp_map = {o["id"]: o for o in opps}


        # Agrupar por mes usando el jueves de la semana ISO
        # (semanas que cruzan dos meses van al mes del jueves)
        by_month: dict = {}
        for opp_id, entry_date in first_entry.items():
            _d = date.fromisoformat(entry_date)
            _thursday = _d - timedelta(days=_d.weekday()) + timedelta(days=3)
            month = _thursday.strftime("%Y-%m")
            opp = opp_map.get(opp_id)
            if not opp:
                continue

            prob   = opp.get("probability", 0) or 0
            active = opp.get("active", True)
            stage_name = opp["stage_id"][1] if opp.get("stage_id") else "Sin etapa"

            # Excluir etapa Prospecto (aún no entró al pipeline)
            if opp["stage_id"][0] in stage_0_ids if opp.get("stage_id") else False:
                continue

            if not active and prob == 0:
                status = "Perdida"
            elif prob == 100:
                status = "Ganada"
            else:
                status = stage_name

            src    = opp.get("source_id")
            origen = src[1] if isinstance(src, list) and len(src) > 1 else "Sin definir"
            camp   = opp.get("campaign_id")
            campana = camp[1] if isinstance(camp, list) and len(camp) > 1 else "Sin campaña"

            props    = opp.get("lead_properties") or []
            horas    = _get_property_num(props, "Horas")
            tipo_opp = _get_prop_label(props, "Tipo de Oportunidad")
            ingreso  = round(opp.get("expected_revenue") or 0, 2)
            by_month.setdefault(month, []).append({
                "name":       opp.get("name", ""),
                "client":     opp["partner_id"][1] if opp.get("partner_id") else "",
                "seller":     opp["user_id"][1]    if opp.get("user_id")    else "",
                "stage":      stage_name,
                "status":     status,
                "origen":     origen,
                "entry_date": entry_date,
                "entry_fmt":  date.fromisoformat(entry_date).strftime("%d/%m/%Y"),
                "horas":      horas if horas else None,
                "licencias":  _has_licencias_si(props),
                "campana":    campana,
                "tipo_opp":   tipo_opp,
                "ingreso":    ingreso if ingreso else None,
            })

        result = []
        for month in sorted(by_month.keys(), reverse=True):
            opps_sorted = sorted(by_month[month], key=lambda x: x["entry_date"])
            result.append({"month": month, "count": len(opps_sorted), "opportunities": opps_sorted})

        return result

    return safe_fetch(f"opp_by_month_{tag_id}", fetch)


@router.get("/prospectos-detail")
async def get_prospectos_detail(tag_id: int = 0):
    """Retorna prospectos activos (type=opportunity, etapa 0) con detalle individual."""
    def fetch():
        td    = _tag_domain(tag_id)
        today = date.today()
        all_stages   = odoo.search_read("crm.stage", domain=[], fields=["id", "name"])
        stage_0_ids  = _stage_prosp_ids(all_stages)
        if not stage_0_ids:
            return []
        leads = odoo.search_read(
            "crm.lead",
            domain=[["type", "=", "opportunity"], ["active", "=", True],
                    ["stage_id", "in", stage_0_ids]] + td,
            fields=["name", "partner_id", "partner_name", "user_id", "stage_id", "source_id",
                    "expected_revenue", "probability", "priority", "lead_properties", "create_date", "date_deadline",
                    "date_last_stage_update"],
            order="create_date desc",
        )
        lead_ids = [o["id"] for o in leads]
        # Próxima actividad: mínima fecha por lead
        next_act_map = {}
        if lead_ids:
            acts = odoo.search_read(
                "mail.activity",
                domain=[["res_model", "=", "crm.lead"], ["res_id", "in", lead_ids]],
                fields=["res_id", "date_deadline"],
            )
            for a in acts:
                rid = a["res_id"]
                dd  = (a.get("date_deadline") or "")[:10]
                if dd and (rid not in next_act_map or dd < next_act_map[rid]):
                    next_act_map[rid] = dd

        result = []
        for o in leads:
            props = o.get("lead_properties") or []
            last_resp_raw = _get_property_date(props, PROP_ULTIMA_RESPUESTA)
            last_resp_fmt = None
            days_no_resp  = None
            if last_resp_raw:
                try:
                    resp_d = date.fromisoformat(str(last_resp_raw)[:10])
                    last_resp_fmt = resp_d.strftime("%d/%m/%Y")
                    days_no_resp  = (today - resp_d).days
                except Exception:
                    pass
            client = ""
            if o.get("partner_id"):
                client = o["partner_id"][1]
            elif o.get("partner_name"):
                client = o["partner_name"]
            cierre_aj_p = _get_property_date(props, PROP_CIERRE_AJUSTADO) or ""
            dd_p = (str(cierre_aj_p)[:7] if cierre_aj_p else "") or (o.get("date_deadline") or "")[:7]
            next_act_raw = next_act_map.get(o["id"], "")
            next_act_fmt = ""
            if next_act_raw:
                try:
                    next_act_fmt = date.fromisoformat(next_act_raw).strftime("%d/%m/%Y")
                except Exception:
                    pass
            create_raw = (o.get("create_date") or "")[:10]
            create_fmt = ""
            if create_raw:
                try:
                    create_fmt = date.fromisoformat(create_raw).strftime("%d/%m/%Y")
                except Exception:
                    pass
            stage_raw = (o.get("date_last_stage_update") or "")[:10]
            days_in_stage = None
            if stage_raw:
                try:
                    days_in_stage = (today - date.fromisoformat(stage_raw)).days
                except Exception:
                    pass
            result.append({
                "name":            o.get("name", ""),
                "client":          client,
                "seller":          o["user_id"][1] if o.get("user_id") else "",
                "stage":           o["stage_id"][1] if o.get("stage_id") else "",
                "origen":          (o["source_id"][1] if isinstance(o.get("source_id"), list) and len(o["source_id"]) > 1 else ""),
                "horas":           _get_property_num(props, "Horas"),
                "licencias":       _has_licencias_si(props),
                "tipo_opp":        _get_prop_label(props, "Tipo de Oportunidad"),
                "ingreso":         round(o.get("expected_revenue") or 0, 2),
                "priority":        o.get("priority", "0"),
                "probability":     round((o.get("probability") or 0)),
                "create_date":     create_fmt,
                "date_deadline":   dd_p,
                "next_activity":   next_act_fmt,
                "last_response":   last_resp_fmt,
                "days_no_response": days_no_resp,
                "days_in_stage":   days_in_stage,
            })
        return result
    return safe_fetch(f"prospectos_detail_{tag_id}", fetch)


@router.get("/conversion-prospecto")
async def get_conversion_prospecto(tag_id: int = 0, year: int = 0):
    """Tasa de conversión Prospecto → Inicial para el año dado (default: año actual)."""
    def fetch():
        target_year = year if year > 0 else date.today().year
        all_stages  = odoo.search_read("crm.stage", [], fields=["id", "name"])
        stage_0_ids = set(_stage_prosp_ids(all_stages))
        if not stage_0_ids:
            return {"year": target_year, "total": 0, "converted": 0, "pct": 0, "opps_total": [], "opps_converted": []}

        td = _tag_domain(tag_id)
        year_start = f"{target_year}-01-01 00:00:00"
        year_end   = f"{target_year}-12-31 23:59:59"

        common_fields = ["id", "name", "partner_id", "partner_name", "user_id",
                         "stage_id", "lead_properties", "create_date", "active", "probability"]
        date_domain   = [["create_date", ">=", year_start], ["create_date", "<=", year_end]]

        # Opps (prospectos avanzados o en etapa 0)
        all_opps = odoo.search_read(
            "crm.lead",
            domain=[["type", "=", "opportunity"], ["active", "in", [True, False]]] + date_domain + td,
            fields=common_fields,
        )

        # Identificar crm.lead que tuvieron cambio Oportunidad → Lead (volvieron a lead)
        # via mail.tracking.value: new_value_char="Lead" para el campo type
        revert_tracks = odoo.search_read(
            "mail.tracking.value",
            domain=[["new_value_char", "=", "Lead"],
                    ["old_value_char", "=", "Oportunidad"]],
            fields=["mail_message_id"],
        )
        if revert_tracks:
            msg_ids = [t["mail_message_id"][0] for t in revert_tracks if t.get("mail_message_id")]
            revert_msgs = odoo.search_read(
                "mail.message",
                domain=[["id", "in", msg_ids], ["model", "=", "crm.lead"]],
                fields=["res_id"],
            )
            reverted_ids = list({m["res_id"] for m in revert_msgs if m.get("res_id")})
        else:
            reverted_ids = []

        if reverted_ids:
            returned_leads = odoo.search_read(
                "crm.lead",
                domain=[["id", "in", reverted_ids], ["type", "=", "lead"],
                        ["active", "in", [True, False]]] + date_domain + td,
                fields=common_fields,
            )
        else:
            returned_leads = []

        def _opp_row(o, record_type="opportunity"):
            props  = o.get("lead_properties") or []
            client = (o["partner_id"][1] if o.get("partner_id") else o.get("partner_name") or "")
            return {
                "id":          o["id"],
                "name":        o.get("name", ""),
                "client":      client,
                "seller":      o["user_id"][1] if o.get("user_id") else "",
                "stage":       o["stage_id"][1] if o.get("stage_id") else "",
                "stage_id":    o["stage_id"][0] if o.get("stage_id") else None,
                "licencias":   _has_licencias_si(props),
                "tipo_opp":    _get_prop_label(props, "Tipo de Oportunidad"),
                "create_date": (o.get("create_date") or "")[:10],
                "active":      o.get("active", True),
                "record_type": record_type,
            }

        rows           = [_opp_row(o, "opportunity") for o in all_opps]
        returned_rows  = [_opp_row(o, "lead") for o in returned_leads]
        converted      = [r for r in rows if r["stage_id"] not in stage_0_ids]
        # Total para el % = opps + leads devueltos (ambos pasaron por prospecto)
        total_for_pct  = len(rows) + len(returned_rows)

        return {
            "year":                target_year,
            "total":               total_for_pct,
            "converted":           len(converted),
            "pct":                 round(len(converted) / total_for_pct * 100) if total_for_pct else 0,
            "opps_total":          rows,
            "opps_converted":      converted,
            "opps_returned_lead":  returned_rows,
        }
    return safe_fetch(f"conversion_prospecto_{tag_id}_{year}", fetch)


@router.get("/prospectos-by-month")
async def get_prospectos_by_month(tag_id: int = 0):
    """Oportunidades en etapa Prospecto agrupadas por mes de creación."""
    def fetch():
        all_stages  = odoo.search_read("crm.stage", [], fields=["id", "name"])
        stage_0_ids = _stage_prosp_ids(all_stages)
        if not stage_0_ids:
            return []

        td = _tag_domain(tag_id)
        prospectos = odoo.search_read(
            "crm.lead",
            domain=[["type", "=", "opportunity"], ["stage_id", "in", stage_0_ids],
                    ["active", "=", True]] + td,
            fields=["id", "name", "partner_id", "user_id", "stage_id",
                    "source_id", "lead_properties", "create_date",
                    "date_last_stage_update", "campaign_id", "expected_revenue"],
            order="create_date asc",
        )

        # Buscar fecha de conversión Lead→Oportunidad para todos los prospectos
        prosp_ids = [o["id"] for o in prospectos]
        conversion_dates: dict = {}
        if prosp_ids:
            # field_id para 'type' en crm.lead (campo que cambia Lead→Oportunidad)
            type_fields = odoo.search_read("ir.model.fields",
                [["model","=","crm.lead"],["name","=","type"]], ["id"], limit=1)
            if type_fields:
                type_field_id = type_fields[0]["id"]
                conv_msgs = odoo.search_read(
                    "mail.message",
                    [["model","=","crm.lead"],["res_id","in",prosp_ids],
                     ["tracking_value_ids","!=",False]],
                    ["res_id","date","tracking_value_ids"],
                )
                tv_ids = [tv for m in conv_msgs for tv in (m.get("tracking_value_ids") or [])]
                if tv_ids:
                    tvs = odoo.search_read(
                        "mail.tracking.value",
                        [["id","in",tv_ids],["field_id","=",type_field_id],
                         ["new_value_char","=","Oportunidad"]],
                        ["id","mail_message_id"],
                    )
                    tv_to_msg = {tv["id"]: tv["mail_message_id"][0] for tv in tvs if tv.get("mail_message_id")}
                    for msg in conv_msgs:
                        for tv_id in (msg.get("tracking_value_ids") or []):
                            if tv_id in tv_to_msg:
                                rid = msg["res_id"]
                                d = (msg.get("date") or "")[:10]
                                if d and (rid not in conversion_dates or d < conversion_dates[rid]):
                                    conversion_dates[rid] = d

        by_month: dict = {}
        for opp in prospectos:
            entry_date = (conversion_dates.get(opp["id"])
                          or (opp.get("date_last_stage_update") or "")[:10]
                          or (opp.get("create_date") or "")[:10])
            if not entry_date:
                continue
            _d = date.fromisoformat(entry_date)
            _thursday = _d - timedelta(days=_d.weekday()) + timedelta(days=3)
            month = _thursday.strftime("%Y-%m")
            src    = opp.get("source_id")
            origen = src[1] if isinstance(src, list) and len(src) > 1 else "Sin definir"
            camp   = opp.get("campaign_id")
            campana = camp[1] if isinstance(camp, list) and len(camp) > 1 else "Sin campaña"
            props2   = opp.get("lead_properties") or []
            horas    = _get_property_num(props2, "Horas")
            tipo_opp = _get_prop_label(props2, "Tipo de Oportunidad")
            ingreso  = round(opp.get("expected_revenue") or 0, 2)
            last_resp_raw = _get_property_date(props2, PROP_ULTIMA_RESPUESTA)
            last_resp_fmt = None
            if last_resp_raw:
                try:
                    last_resp_fmt = date.fromisoformat(str(last_resp_raw)[:10]).strftime("%d/%m/%Y")
                except Exception:
                    pass
            by_month.setdefault(month, []).append({
                "name":          opp.get("name", ""),
                "client":        opp["partner_id"][1] if opp.get("partner_id") else "",
                "seller":        opp["user_id"][1]    if opp.get("user_id")    else "",
                "stage":         opp["stage_id"][1]   if opp.get("stage_id")   else "",
                "status":        "Prospecto",
                "origen":        origen,
                "entry_date":    entry_date,
                "entry_fmt":     date.fromisoformat(entry_date).strftime("%d/%m/%Y"),
                "horas":         horas if horas else None,
                "licencias":     _has_licencias_si(props2),
                "campana":       campana,
                "tipo_opp":      tipo_opp,
                "ingreso":       ingreso if ingreso else None,
                "last_response": last_resp_fmt,
            })

        result = []
        for month in sorted(by_month.keys(), reverse=True):
            opps_sorted = sorted(by_month[month], key=lambda x: x["entry_date"])
            result.append({"month": month, "count": len(opps_sorted), "opportunities": opps_sorted})
        return result

    return safe_fetch(f"prospectos_by_month_{tag_id}", fetch)


@router.get("/lead-conversion")
async def get_lead_conversion(tag_id: int = 0):
    def fetch():
        td = _tag_domain(tag_id)

        # ── Stage classification ──────────────────────────────────────────────
        all_stages   = odoo.search_read("crm.stage", [], fields=["id", "name"])
        lead_stage_ids    = {s["id"] for s in all_stages
                             if s.get("name", "").strip().lower() == "lead"}
        prospect_stage_ids = {s["id"] for s in all_stages
                              if s.get("name", "").strip()[:1] == "0"}
        opp_stage_ids      = {s["id"] for s in all_stages
                              if s.get("name", "").strip()[:1] in "123456789"}

        # ── 1. Leads still in "Lead" stage (type=lead OR type=opp but still in Lead stage)
        active_leads = odoo.search_read(
            "crm.lead",
            domain=[["type", "=", "lead"], ["active", "=", True]] + td,
            fields=["id", "name", "partner_id", "partner_name", "user_id", "create_date", "source_id", "medium_id", "campaign_id", "stage_id"],
        )
        # Also include type='opportunity' but still in Lead stage = not really converted
        opp_in_lead_stage = odoo.search_read(
            "crm.lead",
            domain=[["type", "=", "opportunity"], ["active", "=", True],
                    ["stage_id", "in", list(lead_stage_ids)]] + td if lead_stage_ids else [["id", "=", -1]],
            fields=["id", "name", "partner_id", "user_id", "create_date", "source_id", "stage_id"],
        ) if lead_stage_ids else []

        all_active_leads = active_leads + opp_in_lead_stage

        # ── 2. Lost/archived leads ────────────────────────────────────────────
        lost_leads = odoo.search_read(
            "crm.lead",
            domain=[["type", "=", "lead"], ["active", "=", False]] + td,
            fields=["id", "name", "partner_id", "partner_name", "user_id", "create_date", "source_id", "medium_id", "campaign_id"],
        )

        # ── 3. Converted: type changed lead→opportunity via tracking ─────────
        all_msgs = odoo.search_read(
            "mail.message",
            domain=[["model", "=", "crm.lead"],
                    ["tracking_value_ids.field_id.name", "=", "type"]],
            fields=["id", "res_id", "date"],
        )
        msg_ids = [m["id"] for m in all_msgs]
        converted_ids    = set()
        conversion_dates = {}

        if msg_ids:
            tvs = odoo.search_read(
                "mail.tracking.value",
                domain=[["mail_message_id", "in", msg_ids],
                        ["field_id.name", "=", "type"],
                        ["old_value_char", "ilike", "lead"],
                        ["new_value_char", "ilike", "opor"]],
                fields=["mail_message_id"],
            )
            tv_msg_ids = {tv["mail_message_id"][0] for tv in tvs}
            for m in all_msgs:
                if m["id"] in tv_msg_ids:
                    oid = m["res_id"]
                    converted_ids.add(oid)
                    if oid not in conversion_dates or m["date"] < conversion_dates[oid]:
                        conversion_dates[oid] = m["date"]

        # Exclude those still in "Lead" stage — they reverted
        active_lead_ids = {l["id"] for l in all_active_leads}
        converted_ids -= active_lead_ids

        conv_to_prospect  = []  # currently in stage 0
        conv_to_opp       = []  # stages 1-8 still active
        conv_to_won       = []  # ganadas
        conv_to_lost_opp  = []  # perdidas (after being converted)
        if converted_ids:
            # No tag domain here — IDs are already specific; tag domain can
            # silently drop archived (Perdida) records in some Odoo versions.
            opp_records = odoo.search_read(
                "crm.lead",
                domain=[["id", "in", list(converted_ids)], ["active", "in", [True, False]]],
                fields=["id", "name", "partner_id", "partner_name", "user_id", "create_date",
                        "stage_id", "probability", "source_id", "medium_id", "campaign_id", "active"],
            )
            for o in opp_records:
                sid = o["stage_id"][0] if isinstance(o.get("stage_id"), (list, tuple)) else None
                conv_date = (conversion_dates.get(o["id"], "") or "")[:10]
                stage_name = o["stage_id"][1] if o.get("stage_id") else ""
                # Determine outcome label
                prob = o.get("probability", 0) or 0
                active_flag = o.get("active", True)
                if prob == 100:
                    outcome = "Ganada"
                elif not active_flag and prob == 0:
                    outcome = "Perdida"
                elif not active_flag:
                    outcome = "Archivada"
                else:
                    outcome = "Activa"

                rec = {
                    "name":         o.get("name", ""),
                    "company":      o["partner_id"][1] if o.get("partner_id") else (o.get("partner_name") or ""),
                    "_co_key":      (o["partner_id"][0] if o.get("partner_id") else 0,
                                     o["partner_id"][1] if o.get("partner_id") else (o.get("partner_name") or "")),
                    "client":       o["partner_id"][1]  if o.get("partner_id")  else "",
                    "seller":       o["user_id"][1]     if o.get("user_id")     else "",
                    "stage":        stage_name,
                    "outcome":      outcome,
                    "probability":  prob,
                    "create_date":  (o.get("create_date") or "")[:10],
                    "convert_date": conv_date,
                    "campana":      o["campaign_id"][1] if o.get("campaign_id") else "",
                    "medio":        o["medium_id"][1]   if o.get("medium_id")   else "",
                    "origen":       o["source_id"][1]   if o.get("source_id")   else "",
                }
                if sid in prospect_stage_ids:
                    conv_to_prospect.append(rec)
                elif rec["outcome"] == "Ganada":
                    conv_to_won.append(rec)
                elif rec["outcome"] == "Perdida":
                    conv_to_lost_opp.append(rec)
                else:
                    conv_to_opp.append(rec)  # stages 1-8 still active

        def _fmt(l):
            if l.get("partner_id"):
                pid     = l["partner_id"][0]
                company = l["partner_id"][1]
            else:
                pid     = 0
                company = l.get("partner_name") or "Sin empresa"
            return {
                "name":        l.get("name", ""),
                "company":     company,
                "_co_key":     (pid, company),
                "client":      l["partner_id"][1]   if l.get("partner_id")   else "",
                "seller":      l["user_id"][1]       if l.get("user_id")      else "",
                "create_date": (l.get("create_date") or "")[:10],
                "campana":     l["campaign_id"][1]   if l.get("campaign_id")  else "",
                "medio":       l["medium_id"][1]     if l.get("medium_id")    else "",
                "origen":      l["source_id"][1]     if l.get("source_id")    else "",
            }

        # ── Funnel metrics ────────────────────────────────────────────────────
        n_still_lead  = len(all_active_leads)
        n_lost_lead   = len(lost_leads)
        n_any_conv    = len(conv_to_prospect) + len(conv_to_opp) + len(conv_to_won) + len(conv_to_lost_opp)
        n_adv_opp     = len(conv_to_opp) + len(conv_to_won) + len(conv_to_lost_opp)
        n_won         = len(conv_to_won)
        n_lost_opp    = len(conv_to_lost_opp)
        total         = n_still_lead + n_lost_lead + n_any_conv

        # ── Leads por año ────────────────────────────────────────────────────
        all_records = (
            [_fmt(l) for l in all_active_leads] +
            [_fmt(l) for l in lost_leads] +
            conv_to_prospect + conv_to_opp + conv_to_won + conv_to_lost_opp
        )
        leads_by_year: dict = {}
        for r in all_records:
            yr = (r.get("create_date") or "")[:4]
            if yr and yr.isdigit():
                leads_by_year[yr] = leads_by_year.get(yr, 0) + 1
        leads_per_year = [{"year": yr, "count": c}
                          for yr, c in sorted(leads_by_year.items())]

        # ── UTM hierarchy: campaña → medio → origen ──────────────────────────
        all_conv = conv_to_prospect + conv_to_opp + conv_to_won + conv_to_lost_opp
        n_total_conv = len(all_conv)

        # Flat origen summary (kept for backward compat)
        origen_counts: dict = {}
        for r in all_conv:
            o = r.get("origen") or "Sin definir"
            origen_counts[o] = origen_counts.get(o, 0) + 1
        origen_summary = sorted(
            [{"origen": k, "count": v,
              "pct": round(v / n_total_conv * 100, 1) if n_total_conv else 0}
             for k, v in origen_counts.items()],
            key=lambda x: -x["count"]
        )

        # Hierarchical summary: campana → medio → origen → count
        utm_tree: dict = {}
        for r in all_conv:
            ca = r.get("campana") or "Sin campaña"
            me = r.get("medio")   or "Sin medio"
            or_ = r.get("origen") or "Sin origen"
            utm_tree.setdefault(ca, {}).setdefault(me, {}).setdefault(or_, 0)
            utm_tree[ca][me][or_] += 1

        utm_hierarchy = []
        for ca, medios in sorted(utm_tree.items(), key=lambda x: -sum(sum(v.values()) for v in x[1].values())):
            ca_count = sum(sum(v.values()) for v in medios.values())
            medio_list = []
            for me, origs in sorted(medios.items(), key=lambda x: -sum(x[1].values())):
                me_count = sum(origs.values())
                origen_list = [{"origen": or_, "count": c}
                               for or_, c in sorted(origs.items(), key=lambda x: -x[1])]
                medio_list.append({"medio": me, "count": me_count, "origenes": origen_list})
            utm_hierarchy.append({"campana": ca, "count": ca_count, "medios": medio_list})


        # ── Unique companies ──────────────────────────────────────────────────
        def _co(lst): return {r["_co_key"] for r in lst if r.get("company")}

        all_companies   = (
            _co([_fmt(l) for l in all_active_leads]) |
            _co([_fmt(l) for l in lost_leads]) |
            _co(conv_to_prospect) | _co(conv_to_opp) |
            _co(conv_to_won) | _co(conv_to_lost_opp)
        )
        conv_companies  = _co(conv_to_prospect) | _co(conv_to_opp) | _co(conv_to_won) | _co(conv_to_lost_opp)
        adv_companies   = _co(conv_to_opp) | _co(conv_to_won) | _co(conv_to_lost_opp)

        still_lead_fmts = [_fmt(l) for l in all_active_leads]
        lost_lead_fmts  = [_fmt(l) for l in lost_leads]

        total_co          = len(all_companies)
        n_any_conv_co     = len(conv_companies)
        n_adv_opp_co      = len(adv_companies)
        n_won_co          = len(_co(conv_to_won))
        n_lost_opp_co     = len(_co(conv_to_lost_opp))
        n_still_lead_co   = len(_co(still_lead_fmts))
        n_lost_lead_co    = len(_co(lost_lead_fmts))

        def pct(n, denom=None):
            d = denom if denom is not None else total_co
            return round(n / d * 100, 1) if d else 0

        return {
            "total":              total,
            "total_companies":    total_co,
            "still_lead":            n_still_lead,
            "still_lead_companies":  n_still_lead_co,
            "lost_lead":             n_lost_lead,
            "lost_lead_companies":   n_lost_lead_co,
            "any_conv":           n_any_conv,
            "any_conv_companies": n_any_conv_co,
            "adv_opp":            n_adv_opp,
            "adv_opp_companies":  n_adv_opp_co,
            "won":                n_won,
            "won_companies":      n_won_co,
            "lost_opp":           n_lost_opp,
            "lost_opp_companies": n_lost_opp_co,
            # Rates based on unique companies
            "rate_any_conv":   pct(n_any_conv_co),
            "rate_adv_opp":    pct(n_adv_opp_co),
            "rate_won":        pct(n_won_co),
            "rate_lost_opp":   pct(n_lost_opp_co),
            "origen_summary":  origen_summary,
            "utm_hierarchy":   utm_hierarchy,
            "leads_per_year":  leads_per_year,
            # Detail lists
            "prospect_list":   conv_to_prospect,
            "opp_list":        conv_to_opp,
            "won_list":        conv_to_won,
            "lost_opp_list":   conv_to_lost_opp,
            "still_lead_list": still_lead_fmts,
            "lost_lead_list":  lost_lead_fmts,
        }

    return safe_fetch(f"lead_conversion_{tag_id}", fetch)


@router.get("/lead-conversion/summary")
async def get_lead_conversion_summary(tag_id: int = 0):
    """Returns only the KPI numbers (no detail lists) — fast for dashboard load."""
    full = await get_lead_conversion(tag_id)
    return {k: full[k] for k in (
        "total", "total_companies", "still_lead", "still_lead_companies",
        "lost_lead", "lost_lead_companies", "any_conv", "any_conv_companies",
        "adv_opp", "adv_opp_companies", "won", "won_companies",
        "lost_opp", "lost_opp_companies",
        "rate_any_conv", "rate_adv_opp", "rate_won", "rate_lost_opp",
        "origen_summary", "utm_hierarchy", "leads_per_year",
    )}


@router.get("/origen")
async def get_origen(tag_id: int = 0):
    def fetch():
        valid_ids = _valid_stage_ids()
        opps = odoo.search_read(
            "crm.lead",
            domain=[["type", "=", "opportunity"], ["active", "=", True], ["stage_id", "in", valid_ids]] + _tag_domain(tag_id),
            fields=["name", "partner_id", "user_id", "stage_id", "source_id",
                    "expected_revenue", "probability", "lead_properties"],
        )
        buckets: dict = {}
        for opp in opps:
            src   = opp.get("source_id")
            label = src[1] if isinstance(src, list) and len(src) > 1 else "Sin definir"
            if label not in buckets:
                buckets[label] = {"count": 0, "opportunities": []}
            buckets[label]["count"] += 1
            buckets[label]["opportunities"].append({
                "name":        opp.get("name", ""),
                "client":      opp["partner_id"][1] if opp.get("partner_id") else "",
                "seller":      opp["user_id"][1]    if opp.get("user_id")    else "",
                "stage":       opp["stage_id"][1]   if opp.get("stage_id")   else "",
                "revenue":     opp.get("expected_revenue", 0) or 0,
                "probability": opp.get("probability"),
                "horas":       _get_property_num(opp.get("lead_properties"), "Horas") or None,
            })
        total = sum(b["count"] for b in buckets.values())
        return sorted(
            [{"label": k, "count": v["count"],
              "pct": round(v["count"] / total * 100, 1) if total else 0,
              "opportunities": v["opportunities"]}
             for k, v in buckets.items()],
            key=lambda x: -x["count"]
        )
    return safe_fetch(f"origen_{tag_id}", fetch)


@router.get("/lost-reasons")
async def get_lost_reasons(tag_id: int = 0):
    def fetch():
        today = date.today()
        year_start = f"{today.year}-01-01"
        year_end   = f"{today.year}-12-31"
        opps = odoo.search_read(
            "crm.lead",
            domain=[
                ["type", "=", "opportunity"], ["active", "=", False], ["probability", "=", 0],
                ["date_closed", ">=", f"{year_start} 00:00:00"],
                ["date_closed", "<=", f"{year_end} 23:59:59"],
            ] + _tag_domain(tag_id),
            fields=["name", "partner_id", "expected_revenue", "lead_properties"],
        )

        # Resolve loss reasons, exclude "Cierre administrativo"
        lost_reason_map_lr = _resolve_lost_motivos(opps)
        opps = _filter_excluded_lost(opps, lost_reason_map_lr)

        reasons: dict = {}
        for opp in opps:
            props  = opp.get("lead_properties") or []
            motivo = lost_reason_map_lr.get(opp["id"], "Sin definir")
            horas  = _get_property_num(props, "Horas")
            entry  = reasons.setdefault(motivo, {"count": 0, "total_revenue": 0.0, "total_hours": 0, "opportunities": []})
            entry["count"]         += 1
            entry["total_revenue"] += opp.get("expected_revenue", 0) or 0
            entry["total_hours"]   += horas
            entry["opportunities"].append({
                "name":    opp.get("name", ""),
                "client":  opp["partner_id"][1] if opp.get("partner_id") else "",
                "revenue": opp.get("expected_revenue", 0) or 0,
                "horas":   horas or None,
            })
        return sorted(
            [{"label": k, "count": v["count"], "total_revenue": round(v["total_revenue"], 2),
              "total_hours": v["total_hours"], "opportunities": v["opportunities"]}
             for k, v in reasons.items()],
            key=lambda x: -x["count"]
        )
    return safe_fetch(f"lost_reasons_{tag_id}", fetch)


@router.get("/lost-history")
async def get_lost_history(tag_id: int = 0):
    def fetch():
        current_year = date.today().year
        td = _tag_domain(tag_id)

        # Fetch ALL lost opps without any date filter — filter in Python.
        # This correctly captures records with NULL/False date_closed that
        # Odoo's ORM excludes from date comparison operators.
        opps = odoo.search_read(
            "crm.lead",
            domain=[
                ["type",        "=", "opportunity"],
                ["active",      "=", False],
                ["probability", "=", 0],
            ] + td,
            fields=["name", "partner_id", "user_id", "stage_id",
                    "expected_revenue", "date_closed", "lead_properties", "tag_ids"],
            order="date_closed desc",
        )

        # Exclude current-year records (those are shown in the main dashboard)
        def _is_history(opp):
            dc = (opp.get("date_closed") or "")[:4]
            if dc and dc.isdigit() and int(dc) >= current_year:
                return False   # current year → belongs to main dashboard
            return True        # no date OR year < current year → history

        opps = [o for o in opps if _is_history(o)]

        # Resolve & filter motivos
        lost_reason_map = _resolve_lost_motivos(opps)
        opps = _filter_excluded_lost(opps, lost_reason_map)

        result = []
        for opp in opps:
            props  = opp.get("lead_properties") or []
            dc     = (opp.get("date_closed") or "")[:10]
            motivo = lost_reason_map.get(opp["id"], "Sin definir")
            result.append({
                "name":        opp.get("name", ""),
                "client":      opp["partner_id"][1] if opp.get("partner_id") else "",
                "seller":      opp["user_id"][1]    if opp.get("user_id")    else "",
                "stage":       opp["stage_id"][1]   if opp.get("stage_id")   else "",
                "date_closed": dc,
                "year":        dc[:4] if dc else "Sin fecha",
                "revenue":     opp.get("expected_revenue", 0) or 0,
                "horas":       _get_property_num(props, "Horas") or None,
                "motivo":      motivo,
            })

        return result

    return safe_fetch(f"lost_history_{tag_id}", fetch)


from fastapi import Depends as _Depends
from .identity import get_current_user as _get_current_user

@router.get("/my-tasks/users")
async def get_my_tasks_users(current_user: dict = _Depends(_get_current_user)):
    """Returns the list of unique Odoo user names that have pending activities."""
    acts = odoo.search_read(
        "mail.activity",
        domain=[["res_model", "=", "crm.lead"]],
        fields=["user_id"],
    )
    names = sorted({(a["user_id"][1] if a.get("user_id") else "") for a in acts if a.get("user_id")})
    return names


@router.get("/my-tasks")
async def get_my_tasks(odoo_user: str = "", tag_id: int = 0, current_user: dict = _Depends(_get_current_user)):
    """
    Returns pending activities for the given Odoo user name, filtered by tag if provided.
    Order is personalised per dashboard user (saved in task_order table).
    """
    from .database import get_conn

    # Restrict to leads with the given tag (if any)
    if tag_id > 0:
        tagged_leads = odoo.search_read(
            "crm.lead",
            domain=[["tag_ids", "in", [tag_id]], ["active", "in", [True, False]]],
            fields=["id"],
        )
        tagged_ids = [l["id"] for l in tagged_leads]
        if not tagged_ids:
            return []
        act_domain = [["res_model", "=", "crm.lead"], ["res_id", "in", tagged_ids]]
    else:
        act_domain = [["res_model", "=", "crm.lead"]]

    acts = odoo.search_read(
        "mail.activity",
        domain=act_domain,
        fields=["id", "res_id", "date_deadline", "activity_type_id", "summary", "note", "user_id"],
        order="date_deadline asc",
    )

    # Filter by the requested Odoo user name (exact match, case-insensitive)
    target = odoo_user.strip().lower()
    if target:
        acts = [a for a in acts
                if (a.get("user_id") or ["", ""])[1].strip().lower() == target]

    if not acts:
        return []

    lead_ids = list({a["res_id"] for a in acts if a.get("res_id")})
    leads = odoo.search_read(
        "crm.lead",
        domain=[["id", "in", lead_ids], ["active", "in", [True, False]]],
        fields=["id", "name", "partner_id", "stage_id", "probability", "lead_properties", "priority"],
    )
    lead_map = {l["id"]: l for l in leads}

    today = date.today()
    result = []
    for act in acts:
        lead  = lead_map.get(act.get("res_id"), {})
        props = lead.get("lead_properties") or []
        raw_dd = act.get("date_deadline")
        fecha_fmt  = None
        days_until = None
        if raw_dd and raw_dd is not False:
            try:
                d = date.fromisoformat(str(raw_dd)[:10])
                fecha_fmt  = d.strftime("%d/%m/%Y")
                days_until = (d - today).days
            except Exception:
                pass

        raw_note = act.get("note") or ""
        note = re.sub(r"<[^>]+>", " ", raw_note).strip() if raw_note else ""
        note = re.sub(r"\s+", " ", note).strip()

        result.append({
            "task_key":    str(act["id"]),
            "act_id":      act["id"],
            "opp":         lead.get("name", ""),
            "client":      lead["partner_id"][1] if lead.get("partner_id") else "",
            "stage":       lead["stage_id"][1]   if lead.get("stage_id")   else "",
            "probability": lead.get("probability"),
            "horas":       _get_property_num(props, "Horas") or None,
            "priority":    lead.get("priority", "0"),
            "type":        act["activity_type_id"][1] if act.get("activity_type_id") else "",
            "summary":     act.get("summary") or "",
            "note":        note,
            "date":        fecha_fmt,
            "days_until":  days_until,
        })

    # Apply saved order for this dashboard user
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT task_key, position FROM task_order WHERE user_id = ? ORDER BY position",
            (current_user["id"],)
        ).fetchall()
    saved_order = {r["task_key"]: r["position"] for r in rows}

    def sort_key(t):
        if t["task_key"] in saved_order:
            return (0, saved_order[t["task_key"]])
        return (1, t["days_until"] if t["days_until"] is not None else 9999)

    result.sort(key=sort_key)
    return result


@router.get("/activities")
async def get_activities(tag_id: int = 0):
    def fetch():
        act_domain = [["res_model", "=", "crm.lead"]]
        if tag_id > 0:
            tagged = odoo.search_read(
                "crm.lead",
                domain=[["tag_ids", "in", [tag_id]], ["active", "in", [True, False]]],
                fields=["id"],
            )
            tagged_ids = [l["id"] for l in tagged]
            act_domain.append(["res_id", "in", tagged_ids])

        acts = odoo.search_read(
            "mail.activity",
            domain=act_domain,
            fields=["res_id", "date_deadline", "activity_type_id", "summary", "note", "user_id"],
            order="date_deadline asc",
        )

        lead_ids = list({a["res_id"] for a in acts if a.get("res_id")})
        lead_map: dict = {}
        if lead_ids:
            leads = odoo.search_read(
                "crm.lead",
                domain=[["id", "in", lead_ids], ["active", "in", [True, False]]],
                fields=["id", "name", "partner_id"],
            )
            lead_map = {l["id"]: l for l in leads}

        today = date.today()
        result = []
        for act in acts:
            lead = lead_map.get(act.get("res_id"), {})
            raw_dd = act.get("date_deadline")
            fecha_fmt  = None
            days_until = None
            if raw_dd and raw_dd is not False:
                try:
                    d = date.fromisoformat(str(raw_dd)[:10])
                    fecha_fmt  = d.strftime("%d/%m/%Y")
                    days_until = (d - today).days
                except Exception:
                    pass

            raw_note = act.get("note") or ""
            note = re.sub(r"<[^>]+>", " ", raw_note).strip() if raw_note else ""
            note = re.sub(r"\s+", " ", note).strip()

            result.append({
                "opp":        lead.get("name", ""),
                "opp_id":     act.get("res_id"),
                "client":     lead["partner_id"][1] if lead.get("partner_id") else "",
                "user":       act["user_id"][1]          if act.get("user_id")          else "",
                "type":       act["activity_type_id"][1] if act.get("activity_type_id") else "",
                "summary":    act.get("summary") or "",
                "note":       note,
                "date":       fecha_fmt,
                "days_until": days_until,
            })

        return result

    return safe_fetch(f"activities_{tag_id}", fetch)


def _fix_odoo_str(s: str) -> str:
    """
    Odoo's XML-RPC sometimes returns UTF-8 strings that were mis-decoded as
    latin-1, so accented characters and ñ appear corrupted (e.g. 'Ã±' instead
    of 'ñ').  Re-encode as latin-1 bytes then decode as UTF-8 to restore them.
    """
    if not isinstance(s, str):
        return s
    try:
        return s.encode("latin-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return s


# Labels that identify the "Es Cliente?" property (normalised, lower-case).
_CLIENTE_PROP_LABELS = {"es cliente?", "es cliente", "¿es cliente?", "¿es cliente"}
# Display value considered as "Si" (normalised lower-case)
_CLIENTE_SI_LABELS   = {"si", "sí", "yes", "true"}
# Display value considered as "Ex" (normalised lower-case)
_CLIENTE_EX_LABELS   = {"ex", "ex cliente", "ex-cliente", "ex clientes", "ex-clientes", "excliente", "exclientes"}


def _get_partner_ids_by_cliente_value(target_labels: set):
    """
    Returns (partner_ids, all_partners) for res.partner records where the
    'Es Cliente?' property display label is in target_labels.
    all_partners is returned so callers can reuse the fetch.
    """
    try:
        all_partners = odoo.search_read(
            "res.partner",
            domain=[],
            fields=["id", "name", "properties"],
        )
    except Exception:
        return None, []

    if not all_partners:
        return None, []

    prop_internal_name = None
    target_key         = None

    for p in all_partners:
        props = p.get("properties")
        if not isinstance(props, list):
            continue
        for prop in props:
            raw_label   = prop.get("string", "")
            fixed_label = _fix_odoo_str(raw_label).strip().lower()
            if fixed_label not in _CLIENTE_PROP_LABELS:
                continue
            prop_internal_name = prop.get("name")
            for key, display in (prop.get("selection") or []):
                if _fix_odoo_str(display).strip().lower() in target_labels:
                    target_key = key
                    break
            break
        if prop_internal_name:
            break

    if not prop_internal_name or not target_key:
        return None, all_partners

    result = []
    for p in all_partners:
        props = p.get("properties")
        if not isinstance(props, list):
            continue
        for prop in props:
            if prop.get("name") == prop_internal_name and prop.get("value") == target_key:
                result.append(p["id"])
                break

    return result, all_partners


def _get_cliente_partner_ids():
    ids, _ = _get_partner_ids_by_cliente_value(_CLIENTE_SI_LABELS)
    return ids


def _get_ex_cliente_partner_ids():
    ids, _ = _get_partner_ids_by_cliente_value(_CLIENTE_EX_LABELS)
    return ids


def _expand_partner_ids_with_contacts(company_ids: list):
    """Returns (all_ids, contact_to_company, company_names) expanding company_ids
    to include child contacts, mapping each back to its commercial partner."""
    if not company_ids:
        return [], {}, {}
    child_partners = odoo.search_read(
        "res.partner",
        domain=[["commercial_partner_id", "in", company_ids], ["id", "not in", company_ids]],
        fields=["id", "commercial_partner_id"],
    )
    contact_to_company = {p["id"]: p["commercial_partner_id"][0]
                          for p in child_partners if p.get("commercial_partner_id")}
    all_ids = company_ids + list(contact_to_company.keys())
    company_ids_needed = set(contact_to_company.values())
    company_names = {}
    if company_ids_needed:
        recs = odoo.search_read("res.partner", domain=[["id", "in", list(company_ids_needed)]], fields=["id", "name"])
        company_names = {r["id"]: r["name"] for r in recs}
    return all_ids, contact_to_company, company_names


def _resolve_opp_partner(opp: dict, contact_to_company: dict, company_names: dict):
    """Returns (pid, pname) resolving a contact to its parent company if needed."""
    if opp.get("partner_id"):
        raw_pid   = opp["partner_id"][0]
        raw_pname = opp["partner_id"][1]
        if raw_pid in contact_to_company:
            pid   = contact_to_company[raw_pid]
            pname = company_names.get(pid, raw_pname)
        else:
            pid, pname = raw_pid, raw_pname
    else:
        pid, pname = 0, "Sin cliente"
    return pid, pname


@router.get("/clients")
async def get_clients(tag_id: int = 0):
    def fetch():
        all_stages   = odoo.search_read("crm.stage", [], fields=["id", "name"])
        valid_ids    = set(s["id"] for s in all_stages if s.get("name", "").strip()[:1] in "123456789")
        prospect_ids = set(s["id"] for s in all_stages if s.get("name", "").strip()[:1] == "0")

        # Build domain: filter by partner "Cliente" = Si field
        cliente_ids = _get_cliente_partner_ids()
        if cliente_ids is not None:
            all_partner_ids, contact_to_company, company_names = _expand_partner_ids_with_contacts(cliente_ids)
            partner_domain = [["partner_id", "in", all_partner_ids]]
        else:
            contact_to_company = {}
            company_names      = {}
            partner_domain     = _tag_domain(tag_id)

        # All active leads for qualifying partners, any stage
        all_active = odoo.search_read(
            "crm.lead",
            domain=[["type", "=", "opportunity"], ["active", "=", True]] + partner_domain,
            fields=["id", "name", "partner_id", "user_id", "stage_id",
                    "expected_revenue", "probability", "lead_properties"],
            order="partner_id asc, name asc",
        )

        clients: dict = {}
        for opp in all_active:
            pid, pname = _resolve_opp_partner(opp, contact_to_company, company_names)

            sid    = opp["stage_id"][0] if isinstance(opp.get("stage_id"), (list, tuple)) else opp.get("stage_id")
            seller = opp["user_id"][1]  if opp.get("user_id") else ""

            if pid not in clients:
                clients[pid] = {"id": pid, "name": pname, "active": [], "prospects": [], "_sellers": set(), "_has_licencias": False}

            props = opp.get("lead_properties") or []
            rec = {
                "name":        opp.get("name", ""),
                "seller":      seller,
                "stage":       opp["stage_id"][1] if opp.get("stage_id") else "",
                "revenue":     opp.get("expected_revenue", 0) or 0,
                "probability": opp.get("probability"),
                "horas":       _get_property_num(props, "Horas"),
                "licencias":   _has_licencias_si(props),
            }

            # Always register the seller regardless of stage
            if seller:
                clients[pid]["_sellers"].add(seller)
            if rec["licencias"]:
                clients[pid]["_has_licencias"] = True

            if sid in valid_ids:
                clients[pid]["active"].append(rec)
            elif sid in prospect_ids:
                clients[pid]["prospects"].append(rec)

        # Also include partners marked as "Cliente" that have NO open opportunities
        # so they appear in the list even with 0 activas / 0 prospectos
        if cliente_ids is not None:
            opp_partner_ids = set(clients.keys())
            missing_ids = [pid for pid in cliente_ids if pid not in opp_partner_ids and pid != 0]
            if missing_ids:
                partner_recs = odoo.search_read(
                    "res.partner",
                    domain=[["id", "in", missing_ids]],
                    fields=["id", "name"],
                )
                for p in partner_recs:
                    clients[p["id"]] = {
                        "id": p["id"], "name": p["name"],
                        "active": [], "prospects": [], "_sellers": set(), "_has_licencias": False,
                    }

        # --- Won opps for these partners (horas_ganadas, ultimo_proyecto) ---
        all_partner_id_list = list(clients.keys())
        won_opps = []
        if all_partner_id_list:
            won_opps = odoo.search_read(
                "crm.lead",
                domain=[
                    ["type", "=", "opportunity"],
                    ["stage_id.is_won", "=", True],
                    ["partner_id", "in", all_partner_id_list],
                ],
                fields=["name", "partner_id", "date_closed", "lead_properties"],
                order="date_closed desc",
            )

        won_by_partner: dict = {}
        for wo in won_opps:
            raw_pid = wo.get("partner_id")
            if not raw_pid:
                continue
            pid = raw_pid[0] if isinstance(raw_pid, (list, tuple)) else raw_pid
            # Map contact → company if needed
            pid = contact_to_company.get(pid, pid)
            if pid not in won_by_partner:
                won_by_partner[pid] = {"horas_ganadas": 0, "ultimo_proyecto": None, "ultimo_fecha": None}
            h = _get_property_num(wo.get("lead_properties") or [], "Horas")
            won_by_partner[pid]["horas_ganadas"] += (h or 0)
            fecha = wo.get("date_closed") or ""
            if won_by_partner[pid]["ultimo_fecha"] is None or fecha > won_by_partner[pid]["ultimo_fecha"]:
                won_by_partner[pid]["ultimo_fecha"]   = fecha
                won_by_partner[pid]["ultimo_proyecto"] = wo.get("name", "")

        # --- Segmento from partner properties ---
        segmento_by_partner: dict = {}
        if all_partner_id_list:
            partner_recs_props = odoo.search_read(
                "res.partner",
                domain=[["id", "in", all_partner_id_list], ["is_company", "=", True]],
                fields=["id", "properties"],
            )
            for pr in partner_recs_props:
                seg = _get_partner_prop(pr.get("properties") or [], _PROP_SEGMENTO)
                if seg:
                    segmento_by_partner[pr["id"]] = seg

        result = []
        for c in clients.values():
            pid = c["id"]
            won_info = won_by_partner.get(pid, {})
            c["sellers"]         = sorted(c.pop("_sellers"))
            c["has_licencias"]   = c.pop("_has_licencias")
            c["horas_ganadas"]   = round(won_info.get("horas_ganadas", 0), 1)
            c["ultimo_proyecto"] = won_info.get("ultimo_proyecto") or ""
            c["segmento"]        = segmento_by_partner.get(pid, "")
            result.append(c)
        result.sort(key=lambda c: (-len(c["active"]), -len(c["prospects"]), c["name"].lower()))
        return {"clients": result, "total": len(result)}

    return safe_fetch(f"clients_by_campo_cliente_{tag_id}", fetch)


@router.get("/ex-clients")
async def get_ex_clients(tag_id: int = 0):
    """Partners where 'Es Cliente?' = 'Ex', with their opportunity history."""
    def fetch():
        all_stages   = odoo.search_read("crm.stage", [], fields=["id", "name"])
        valid_ids    = set(s["id"] for s in all_stages if s.get("name", "").strip()[:1] in "123456789")
        prospect_ids = set(s["id"] for s in all_stages if s.get("name", "").strip()[:1] == "0")

        ex_ids = _get_ex_cliente_partner_ids()
        if not ex_ids:
            return {"clients": [], "total": 0}

        all_ex_ids, ex_contact_to_company, ex_company_names = _expand_partner_ids_with_contacts(ex_ids)
        partner_domain = [["partner_id", "in", all_ex_ids]]

        # Active opportunities (may still have open opps)
        all_active = odoo.search_read(
            "crm.lead",
            domain=[["type", "=", "opportunity"], ["active", "=", True]] + partner_domain,
            fields=["id", "name", "partner_id", "user_id", "stage_id",
                    "expected_revenue", "probability", "lead_properties"],
            order="partner_id asc, name asc",
        )
        # Inactive (won/lost) opportunities
        all_inactive = odoo.search_read(
            "crm.lead",
            domain=[["type", "=", "opportunity"], ["active", "=", False]] + partner_domain,
            fields=["id", "name", "partner_id", "user_id", "stage_id",
                    "expected_revenue", "probability", "lead_properties"],
            order="partner_id asc, name asc",
        )

        clients: dict = {}

        def _add_opp(opp, bucket):
            pid, pname = _resolve_opp_partner(opp, ex_contact_to_company, ex_company_names)
            sid   = opp["stage_id"][0] if isinstance(opp.get("stage_id"), (list, tuple)) else opp.get("stage_id")
            seller = opp["user_id"][1] if opp.get("user_id") else ""
            props  = opp.get("lead_properties") or []
            if pid not in clients:
                clients[pid] = {"id": pid, "name": pname, "active": [], "prospects": [], "history": [], "_sellers": set(), "_has_licencias": False}
            rec = {
                "name": opp.get("name", ""), "seller": seller,
                "stage": opp["stage_id"][1] if opp.get("stage_id") else "",
                "revenue": opp.get("expected_revenue", 0) or 0,
                "probability": opp.get("probability"),
                "horas": _get_property_num(props, "Horas"),
                "licencias": _has_licencias_si(props),
            }
            clients[pid][bucket].append(rec)
            if seller:
                clients[pid]["_sellers"].add(seller)
            if rec["licencias"]:
                clients[pid]["_has_licencias"] = True

        for opp in all_active:
            sid = opp["stage_id"][0] if isinstance(opp.get("stage_id"), (list, tuple)) else opp.get("stage_id")
            bucket = "active" if sid in valid_ids else ("prospects" if sid in prospect_ids else "history")
            _add_opp(opp, bucket)

        for opp in all_inactive:
            _add_opp(opp, "history")

        # Include ex-clients with no opportunities
        opp_partner_ids = set(clients.keys())
        missing_ids = [pid for pid in ex_ids if pid not in opp_partner_ids and pid != 0]
        if missing_ids:
            for p in odoo.search_read("res.partner", domain=[["id", "in", missing_ids]], fields=["id", "name"]):
                clients[p["id"]] = {"id": p["id"], "name": p["name"], "active": [], "prospects": [], "history": [], "_sellers": set(), "_has_licencias": False}

        result = []
        for c in clients.values():
            c["sellers"]       = sorted(c.pop("_sellers"))
            c["has_licencias"] = c.pop("_has_licencias")
            result.append(c)
        result.sort(key=lambda c: (c["name"].lower()))
        return {"clients": result, "total": len(result)}

    return safe_fetch("ex_clients", fetch)


@router.get("/leads")
async def get_leads(tag_id: int = 0):
    """Devuelve todos los leads (type='lead') agrupados por empresa."""
    def fetch():
        td = _tag_domain(tag_id)
        leads = odoo.search_read(
            "crm.lead",
            domain=[["type", "=", "lead"], ["active", "=", True]] + td,
            fields=["name", "partner_name", "contact_name", "partner_id",
                    "user_id", "stage_id", "phone", "email_from",
                    "expected_revenue", "priority", "create_date", "source_id"],
            order="partner_name asc, name asc",
        )

        companies: dict = {}  # key: (partner_id or 0, partner_name) -> entry
        for lead in leads:
            # Resolve company name: prefer linked partner, then partner_name field
            if lead.get("partner_id"):
                pid   = lead["partner_id"][0]
                pname = lead["partner_id"][1]
            else:
                pid   = 0
                pname = lead.get("partner_name") or "Sin empresa"

            key = (pid, pname)
            if key not in companies:
                companies[key] = {
                    "id":    pid,
                    "name":  pname,
                    "leads": [],
                }
            companies[key]["leads"].append({
                "name":    lead.get("name", ""),
                "contact": lead.get("contact_name") or "",
                "seller":  lead["user_id"][1]    if lead.get("user_id")    else "",
                "stage":   lead["stage_id"][1]   if lead.get("stage_id")   else "",
                "phone":   lead.get("phone") or "",
                "email":   lead.get("email_from") or "",
                "revenue": lead.get("expected_revenue") or 0,
                "priority": lead.get("priority") or "0",
                "source":  lead["source_id"][1] if lead.get("source_id") else "",
                "create_date": (lead.get("create_date") or "")[:10],
            })

        result = sorted(
            list(companies.values()),
            key=lambda c: (c["name"].lower() if c["name"] != "Sin empresa" else "zzz"),
        )
        total_leads = sum(len(c["leads"]) for c in result)
        return {
            "companies": result,
            "total_companies": len(result),
            "total_leads": total_leads,
        }
    return safe_fetch(f"leads_{tag_id}", fetch)


# ── Perfil de licenciamiento por cliente ─────────────────────────────────────
# Property hash keys on res.partner (Odoo 17 custom properties)
_PROP_PARTNER_LIC  = "85e69c44e445398f"  # Partner de Licencia
_PROP_AE_SAP       = "e85a4881542a93b0"  # AE SAP
_PROP_ARQUITECTURA = "8bcae38dc5e849eb"  # Arquitectura Actual (tags)
_PROP_MONTO        = "4495d8705b9b212c"  # Monto Contrato
_PROP_VENCIMIENTO  = "c084bf66dd492576"  # Vencimiento Contrato
_PROP_TIPO_CONTRAT = "148e42f95b7b9dc8"  # Tipo de Contrato SAP
_PROP_SEGMENTO     = "dd859ad74685c28e"  # Segmento de la Cuenta
_PROP_ES_CLIENTE   = "2397af606d6cf8a3"  # Es Cliente?


def _get_partner_prop(properties, key):
    """Extract a partner property value by hash key."""
    for p in (properties or []):
        if p.get("name") == key:
            val = p.get("value")
            if not val:
                return None
            t = p.get("type")
            if t == "selection":
                sel = p.get("selection") or []
                label = next((s[1] for s in sel if s[0] == val), None)
                return label or val
            if t == "tags":
                tags = p.get("tags") or []
                # val is a list of tag keys
                if isinstance(val, list):
                    tag_map = {t[0]: t[1] for t in tags}
                    return [tag_map.get(v, v) for v in val]
                return val
            if t in ("monetary", "float", "integer"):
                return val
            return val
    return None


from .database import get_conn as _get_conn


@router.get("/license-profiles")
async def get_license_profiles():
    def fetch():
        # Use the same partner set as the clients endpoint
        cliente_ids = _get_cliente_partner_ids()
        if cliente_ids is not None:
            domain = [["id", "in", cliente_ids], ["active", "=", True]]
        else:
            domain = [["active", "=", True], ["is_company", "=", True]]

        partners = odoo.search_read(
            "res.partner",
            domain=domain,
            fields=["id", "name", "properties", "currency_id"],
            order="name asc",
        )

        # Buscar oportunidades activas con licencias=Si (active=True excluye las perdidas en Odoo 17)
        opps_lic = odoo.search_read(
            "crm.lead",
            [["active", "=", True], ["type", "=", "opportunity"]],
            ["partner_id", "lead_properties"]
        )
        raw_partner_ids = set()
        for o in opps_lic:
            if _has_licencias_si(o.get("lead_properties") or []):
                pid = o["partner_id"][0] if o.get("partner_id") else None
                if pid:
                    raw_partner_ids.add(pid)
        # Resolver a empresa raíz (commercial_partner_id) para cubrir contactos hijos
        partners_with_lic_opp = set()
        partners_with_lic_opp_names = set()  # nombres normalizados para match por nombre
        if raw_partner_ids:
            p_recs = odoo.search_read(
                "res.partner",
                [["id", "in", list(raw_partner_ids)]],
                ["id", "name", "commercial_partner_id"]
            )
            for pr in p_recs:
                cpid = pr["commercial_partner_id"][0] if pr.get("commercial_partner_id") else pr["id"]
                partners_with_lic_opp.add(cpid)
                # También guardar el nombre normalizado para match fuzzy
                name = (pr.get("name") or "").strip().lower()
                if name:
                    partners_with_lic_opp_names.add(name)
                cp_name = (pr["commercial_partner_id"][1] if pr.get("commercial_partner_id") else pr.get("name") or "").strip().lower()
                if cp_name:
                    partners_with_lic_opp_names.add(cp_name)

        result = []
        for p in partners:
            props = p.get("properties") or []
            partner_lic   = _get_partner_prop(props, _PROP_PARTNER_LIC)
            ae_sap        = _get_partner_prop(props, _PROP_AE_SAP)
            arquitectura  = _get_partner_prop(props, _PROP_ARQUITECTURA) or []
            monto         = _get_partner_prop(props, _PROP_MONTO)
            vencimiento   = _get_partner_prop(props, _PROP_VENCIMIENTO)
            tipo_contrato = _get_partner_prop(props, _PROP_TIPO_CONTRAT)
            segmento      = _get_partner_prop(props, _PROP_SEGMENTO)

            result.append({
                "id":              p["id"],
                "name":            p["name"],
                "partner_lic":     partner_lic,
                "ae_sap":          ae_sap,
                "arquitectura":    arquitectura if isinstance(arquitectura, list) else ([arquitectura] if arquitectura else []),
                "monto":           monto,
                "vencimiento":     vencimiento,
                "tipo_contrato":   tipo_contrato,
                "segmento":        segmento,
                "has_opp_lic":     (p["id"] in partners_with_lic_opp) or
                                   any(p["name"].strip().lower() in n or n in p["name"].strip().lower()
                                       for n in partners_with_lic_opp_names if len(n) >= 4),
            })

        # Load archived state from DB
        with _get_conn() as conn:
            archived_rows = conn.execute("SELECT partner_id FROM license_profile_archived").fetchall()
        archived_ids = {r["partner_id"] for r in archived_rows}

        for r in result:
            r["archived"] = r["id"] in archived_ids

        result.sort(key=lambda r: (r["archived"], r["name"].lower()))
        return {"profiles": result, "total": len(result)}

    return safe_fetch("license_profiles", fetch)


from pydantic import BaseModel as _BM2


class _ArchiveBody(_BM2):
    partner_id: int
    archived: bool


@router.post("/license-profiles/archive")
async def set_license_profile_archived(body: _ArchiveBody):
    with _get_conn() as conn:
        if body.archived:
            conn.execute(
                "INSERT OR IGNORE INTO license_profile_archived (partner_id) VALUES (?)",
                (body.partner_id,)
            )
        else:
            conn.execute("DELETE FROM license_profile_archived WHERE partner_id = ?", (body.partner_id,))
        conn.commit()
    # Invalidate cache so next load reflects change
    cache.invalidate("license_profiles")
    return {"status": "ok"}


@router.get("/temperatura")
async def get_temperatura(tag_id: int = 0):
    """Opportunities in stages 1-8 with any of the 4 qualification fields empty."""
    def fetch():
        td = _tag_domain(tag_id)
        all_stages = odoo.search_read("crm.stage", [], fields=["id", "name"])
        valid_ids  = [s["id"] for s in all_stages if s.get("name", "").strip()[:1] in "2345678"]
        if not valid_ids:
            return {"opportunities": [], "total": 0}

        opps = odoo.search_read(
            "crm.lead",
            domain=[["type", "=", "opportunity"], ["active", "=", True],
                    ["stage_id", "in", valid_ids]] + td,
            fields=["id", "name", "partner_id", "user_id", "stage_id",
                    "expected_revenue", "probability", "lead_properties",
                    "activity_date_deadline",
                    "x_studio_tiene_presupuesto", "x_studio_timing_del_proyecto",
                    "x_studio_decisor", "x_studio_prioridad_cliente"],
            order="stage_id asc, name asc",
        )

        result = []
        for o in opps:
            presup  = o.get("x_studio_tiene_presupuesto") or False
            timing  = o.get("x_studio_timing_del_proyecto") or False
            decisor = o.get("x_studio_decisor") or False
            prior   = o.get("x_studio_prioridad_cliente") or False

            # Only include if at least one qualification field is empty
            missing = []
            if not presup:  missing.append("¿Tiene Presupuesto?")
            if not timing:  missing.append("Timing del Proyecto")
            if not decisor: missing.append("Decisor")
            if not prior:   missing.append("Prioridad Cliente")
            if not missing:
                continue

            props = o.get("lead_properties") or []
            result.append({
                "id":        o["id"],
                "name":      o.get("name", ""),
                "client":    o["partner_id"][1] if o.get("partner_id") else "",
                "seller":    o["user_id"][1]    if o.get("user_id")    else "",
                "stage":     o["stage_id"][1]   if o.get("stage_id")   else "",
                "revenue":   o.get("expected_revenue", 0) or 0,
                "probability": o.get("probability", 0) or 0,
                "presupuesto": presup or "",
                "timing":      timing or "",
                "decisor":     decisor or "",
                "prioridad":   prior or "",
                "missing":     missing,
                "licencias":      _has_licencias_si(props),
                "tipo_opp":       _get_prop_label(props, "Tipo de Oportunidad"),
                "next_activity":  (o.get("activity_date_deadline") or "")[:10],
            })

        return {"opportunities": result, "total": len(result)}

    return safe_fetch(f"temperatura_{tag_id}", fetch)


@router.get("/pipeline-analytics")
async def get_pipeline_analytics(tag_id: int = 0):
    def fetch():
        today = date.today()
        year_start = f"{today.year}-01-01"
        year_end   = f"{today.year}-12-31"
        td = _tag_domain(tag_id)

        # ── stages 1-8 sorted by sequence (conversion/age logic uses these) ──
        all_stages = odoo.search_read("crm.stage", [], fields=["id", "name", "sequence"], order="sequence asc")
        valid_stages = [s for s in all_stages if s.get("name", "").strip()[:1] in "123456789"]
        valid_stages.sort(key=lambda s: (int(s["name"].strip()[0]), s.get("sequence", 99)))
        valid_ids = [s["id"] for s in valid_stages]
        # stages 1-9 + Target for stagnant (broader)
        stagnant_stages = [s for s in all_stages
                           if s.get("name","").strip()[:1] in "123456789"
                           or s.get("name","").strip().lower() == "target"]
        stagnant_ids = [s["id"] for s in stagnant_stages]

        EMPTY = {
            "pipeline_age":      {"avg_days": 0, "count": 0, "opportunities": []},
            "avg_time_per_stage": [],
            "stage_conversion":   [],
            "avg_close_time":    {"avg_days": 0, "count": 0, "opportunities": []},
            "stagnant":          {"count": 0, "opportunities": [], "threshold_days": 21},
        }
        if not valid_ids:
            return EMPTY

        # ── active opps (stages 1-8) ─────────────────────────────────────────
        active_opps = odoo.search_read("crm.lead",
            domain=[["type", "=", "opportunity"], ["active", "=", True],
                    ["stage_id", "in", valid_ids]] + td,
            fields=["id", "name", "partner_id", "user_id", "stage_id",
                    "create_date", "probability", "priority", "lead_properties",
                    "activity_date_deadline"])
        active_ids = [o["id"] for o in active_opps]

        # ── stagnant opps (stages 1-9 + Target, broader set) ─────────────────
        stagnant_opps = odoo.search_read("crm.lead",
            domain=[["type", "=", "opportunity"], ["active", "=", True],
                    ["stage_id", "in", stagnant_ids]] + td,
            fields=["id", "name", "partner_id", "user_id", "stage_id",
                    "create_date", "probability", "priority", "lead_properties",
                    "activity_date_deadline"])

        # ── won opps this year ───────────────────────────────────────────────
        won_opps = odoo.search_read("crm.lead",
            domain=[["type", "=", "opportunity"], ["stage_id.is_won", "=", True],
                    ["date_closed", ">=", year_start],
                    ["date_closed", "<=", year_end]] + td,
            fields=["id", "name", "partner_id", "user_id", "create_date", "date_closed"])
        won_ids = [o["id"] for o in won_opps]

        all_opp_ids = list(set(active_ids + won_ids))

        # ── stage transitions via mail tracking ──────────────────────────────
        # transitions_by_opp: opp_id -> [(date_str, old_stage_id, new_stage_id)]
        transitions_by_opp: dict = {}

        if all_opp_ids:
            messages = odoo.search_read(
                "mail.message",
                domain=[
                    ["model", "=", "crm.lead"],
                    ["res_id", "in", all_opp_ids],
                    ["tracking_value_ids.field_id.name", "=", "stage_id"],
                ],
                fields=["id", "res_id", "date"],
                order="date asc",
            )
            msg_ids    = [m["id"] for m in messages]
            msg_by_id  = {m["id"]: m for m in messages}

            if msg_ids:
                tracking = odoo.search_read(
                    "mail.tracking.value",
                    domain=[
                        ["mail_message_id", "in", msg_ids],
                        ["field_id.name", "=", "stage_id"],
                    ],
                    fields=["mail_message_id", "old_value_integer", "new_value_integer"],
                )
                for tv in tracking:
                    mid_raw = tv.get("mail_message_id")
                    msg_id  = mid_raw[0] if isinstance(mid_raw, (list, tuple)) else mid_raw
                    msg     = msg_by_id.get(msg_id)
                    if not msg:
                        continue
                    opp_id = msg["res_id"]
                    dt_str = str(msg["date"])[:10]
                    old_s  = tv.get("old_value_integer") or None
                    new_s  = tv.get("new_value_integer") or None
                    if old_s or new_s:
                        transitions_by_opp.setdefault(opp_id, []).append((dt_str, old_s, new_s))

        valid_ids_set = set(valid_ids)

        # helper: get opp from either list
        opp_lookup = {o["id"]: o for o in active_opps}
        opp_lookup.update({o["id"]: o for o in won_opps})

        # ── 1. Edad del pipeline ─────────────────────────────────────────────
        ages = []
        for o in active_opps:
            if o.get("create_date"):
                cd  = date.fromisoformat(str(o["create_date"])[:10])
                age = (today - cd).days
                ages.append({
                    "name":        o.get("name", ""),
                    "client":      o["partner_id"][1] if o.get("partner_id") else "",
                    "seller":      o["user_id"][1]    if o.get("user_id")    else "",
                    "stage":       o["stage_id"][1]   if o.get("stage_id")   else "",
                    "create_date": str(o["create_date"])[:10],
                    "age_days":    age,
                })
        ages.sort(key=lambda x: -x["age_days"])
        avg_age = round(sum(a["age_days"] for a in ages) / len(ages), 1) if ages else 0

        # ── 2. Tiempo promedio de cierre ─────────────────────────────────────
        close_times = []
        for o in won_opps:
            if o.get("create_date") and o.get("date_closed"):
                cd   = date.fromisoformat(str(o["create_date"])[:10])
                dc   = date.fromisoformat(str(o["date_closed"])[:10])
                days = (dc - cd).days
                if days >= 0:
                    close_times.append({
                        "name":   o.get("name", ""),
                        "client": o["partner_id"][1] if o.get("partner_id") else "",
                        "seller": o["user_id"][1]    if o.get("user_id")    else "",
                        "days":   days,
                    })
        close_times.sort(key=lambda x: -x["days"])
        avg_close = round(sum(c["days"] for c in close_times) / len(close_times), 1) if close_times else 0

        # ── 3. Oportunidades estancadas ──────────────────────────────────────
        STAGNANT_DAYS = 21
        stagnant = []
        for o in stagnant_opps:
            opp_id = o["id"]
            trans  = sorted(transitions_by_opp.get(opp_id, []), key=lambda x: x[0])
            if trans:
                last_date = date.fromisoformat(trans[-1][0])
            elif o.get("create_date"):
                last_date = date.fromisoformat(str(o["create_date"])[:10])
            else:
                continue
            days_stag = (today - last_date).days
            props_stag = o.get("lead_properties") or []
            last_resp_raw = _get_property_date(props_stag, PROP_ULTIMA_RESPUESTA)
            last_resp_fmt = None
            if last_resp_raw:
                try:
                    last_resp_fmt = date.fromisoformat(str(last_resp_raw)[:10]).strftime("%d/%m/%Y")
                except Exception:
                    pass
            if days_stag > STAGNANT_DAYS:
                stagnant.append({
                    "name":          o.get("name", ""),
                    "client":        o["partner_id"][1] if o.get("partner_id") else "",
                    "seller":        o["user_id"][1]    if o.get("user_id")    else "",
                    "stage":         o["stage_id"][1]   if o.get("stage_id")   else "",
                    "days_stagnant": days_stag,
                    "last_move_date": last_date.strftime("%d/%m/%Y"),
                    "last_response": last_resp_fmt,
                    "priority":      o.get("priority", "0"),
                    "licencias":     _has_licencias_si(props_stag),
                    "tipo_opp":      _get_prop_label(props_stag, "Tipo de Oportunidad"),
                    "next_activity": (o.get("activity_date_deadline") or "")[:10],
                })
        stagnant.sort(key=lambda x: -x["days_stagnant"])

        # ── Estancadas por respuesta: activas con respuesta > 14 días ─────────
        RESPONSE_DAYS = 7
        by_response = []
        for o in stagnant_opps:
            props_r  = o.get("lead_properties") or []
            resp_raw = _get_property_date(props_r, PROP_ULTIMA_RESPUESTA)
            days_no_resp = None
            if resp_raw:
                try:
                    resp_date = date.fromisoformat(str(resp_raw)[:10])
                    days_no_resp = (today - resp_date).days
                except Exception:
                    pass
            if days_no_resp is None or days_no_resp > RESPONSE_DAYS:
                resp_fmt = None
                if resp_raw and days_no_resp is not None:
                    try:
                        resp_fmt = date.fromisoformat(str(resp_raw)[:10]).strftime("%d/%m/%Y")
                    except Exception:
                        pass
                by_response.append({
                    "name":           o.get("name", ""),
                    "client":         o["partner_id"][1] if o.get("partner_id") else "",
                    "seller":         o["user_id"][1]    if o.get("user_id")    else "",
                    "stage":          o["stage_id"][1]   if o.get("stage_id")   else "",
                    "last_response":  resp_fmt,
                    "days_no_response": days_no_resp,
                    "priority":       o.get("priority", "0"),
                    "licencias":      _has_licencias_si(props_r),
                    "tipo_opp":       _get_prop_label(props_r, "Tipo de Oportunidad"),
                    "next_activity":  (o.get("activity_date_deadline") or "")[:10],
                })
        by_response.sort(key=lambda x: -(x["days_no_response"] or 9999))

        # ── 4. Tiempo promedio por etapa ─────────────────────────────────────
        stage_times: dict = {sid: [] for sid in valid_ids}

        for opp_id, trans in transitions_by_opp.items():
            trans_sorted = sorted(trans, key=lambda x: x[0])
            opp_data     = opp_lookup.get(opp_id)
            if not opp_data or not opp_data.get("create_date"):
                continue
            create_dt = date.fromisoformat(str(opp_data["create_date"])[:10])
            stage_enters: dict = {}

            # Seed: first transition's old_stage entered at create_date
            if trans_sorted and trans_sorted[0][1]:
                stage_enters[trans_sorted[0][1]] = create_dt

            for dt_str, old_s, new_s in trans_sorted:
                dt = date.fromisoformat(dt_str)
                if old_s and old_s in stage_enters:
                    elapsed = (dt - stage_enters[old_s]).days
                    if elapsed >= 0 and old_s in stage_times:
                        stage_times[old_s].append(elapsed)
                if new_s:
                    stage_enters[new_s] = dt

        avg_per_stage = []
        for s in valid_stages:
            sid   = s["id"]
            times = stage_times.get(sid, [])
            avg_per_stage.append({
                "stage":        s["name"],
                "avg_days":     round(sum(times) / len(times), 1) if times else None,
                "sample_count": len(times),
            })

        # ── 5. Tasa de conversión etapa a etapa ──────────────────────────────
        stage_reached: dict = {sid: set() for sid in valid_ids}

        # From tracking history: mark each stage an opp reached via new_value_integer
        for opp_id, trans in transitions_by_opp.items():
            for _, _, new_s in trans:
                if new_s in stage_reached:
                    stage_reached[new_s].add(opp_id)

        # Currently active opps are in their current stage
        for o in active_opps:
            cur = o["stage_id"][0] if isinstance(o.get("stage_id"), (list, tuple)) else o.get("stage_id")
            if cur and cur in stage_reached:
                stage_reached[cur].add(o["id"])

        stage_conversion = []

        # ── Prospecto → Inicial conversion ───────────────────────────────────
        stage0_ids_list = _stage_prosp_ids(all_stages)
        stage0_stages   = [s for s in all_stages if s["id"] in set(stage0_ids_list)]
        stage1_id_first = valid_stages[0]["id"] if valid_stages else None

        if stage0_ids_list and stage1_id_first:
            # Opps currently in stage 0
            prsp_now = odoo.search_read(
                "crm.lead",
                domain=[["type","=","opportunity"],["active","=",True],["stage_id","in",stage0_ids_list]] + td,
                fields=["id"],
            )
            prsp_set = {o["id"] for o in prsp_now}
            # Opps that ever left stage 0 (tracking: old_value_integer in stage0_ids_list)
            prsp_msgs = odoo.search_read(
                "mail.message",
                domain=[
                    ["model","=","crm.lead"],
                    ["tracking_value_ids.field_id.name","=","stage_id"],
                    ["tracking_value_ids.old_value_integer","in",stage0_ids_list],
                ],
                fields=["res_id"],
            )
            for m in prsp_msgs:
                prsp_set.add(m["res_id"])

            prsp_entered = len(prsp_set)

            # Among those, how many reached stage 1
            adv_msgs = []
            if prsp_set:
                adv_msgs = odoo.search_read(
                    "mail.message",
                    domain=[
                        ["model","=","crm.lead"],
                        ["res_id","in",list(prsp_set)],
                        ["tracking_value_ids.field_id.name","=","stage_id"],
                        ["tracking_value_ids.new_value_integer","=",stage1_id_first],
                    ],
                    fields=["res_id"],
                )
            prsp_advanced = len({m["res_id"] for m in adv_msgs})
            prsp_rate     = round(prsp_advanced / prsp_entered * 100, 1) if prsp_entered > 0 else 0
            prsp_stage_name = stage0_stages[0]["name"] if stage0_stages else "0-Prospecto"
            stage_conversion.append({
                "stage":      prsp_stage_name,
                "next_stage": valid_stages[0]["name"] if valid_stages else None,
                "entered":    prsp_entered,
                "advanced":   prsp_advanced,
                "rate":       prsp_rate,
                "is_prospect": True,
            })

        for i, s in enumerate(valid_stages):
            sid     = s["id"]
            entered = len(stage_reached[sid])
            if i + 1 < len(valid_stages):
                next_sid  = valid_stages[i + 1]["id"]
                advanced  = len(stage_reached[sid] & stage_reached[next_sid])
                rate      = round(advanced / entered * 100, 1) if entered > 0 else 0
                next_name = valid_stages[i + 1]["name"]
            else:
                advanced  = None
                rate      = None
                next_name = None
            stage_conversion.append({
                "stage":     s["name"],
                "next_stage": next_name,
                "entered":   entered,
                "advanced":  advanced,
                "rate":      rate,
            })

        return {
            "pipeline_age":      {"avg_days": avg_age, "count": len(ages), "opportunities": ages},
            "avg_time_per_stage": avg_per_stage,
            "stage_conversion":   stage_conversion,
            "avg_close_time":    {"avg_days": avg_close, "count": len(close_times), "opportunities": close_times},
            "stagnant":          {"count": len(stagnant), "opportunities": stagnant, "by_response": by_response, "threshold_days": STAGNANT_DAYS},
        }

    return safe_fetch(f"pipeline_analytics_{tag_id}", fetch)


@router.post("/refresh")
async def refresh_cache():
    cache.clear()
    return {"status": "cache cleared"}


import json as _json_obj
from pydantic import BaseModel as _BaseModel

class ObjectivosBody(_BaseModel):
    nn: float = 0
    bi: float = 0

@router.get("/objectives")
async def get_objectives():
    from .database import get_conn
    with get_conn() as conn:
        row = conn.execute("SELECT value FROM app_settings WHERE key='objectives'").fetchone()
    if row:
        return _json_obj.loads(row["value"])
    return {"nn": 0, "bi": 0}

@router.post("/objectives")
async def save_objectives(body: ObjectivosBody):
    val = _json_obj.dumps({"nn": body.nn, "bi": body.bi})
    from .database import get_conn
    with get_conn() as conn:
        conn.execute("INSERT OR REPLACE INTO app_settings (key, value) VALUES ('objectives', ?)", (val,))
        conn.commit()
    return {"status": "ok"}


def _parse_plan_targets(plans, all_targets):
    """Convierte una lista de planes y sus targets en { year: { Q1: amount, ..., _state: "approved"|"draft" } }"""
    plan_ids = {p["id"] for p in plans}
    plan_states = {p["id"]: p.get("state", "") for p in plans}
    result = {}
    for t in all_targets:
        if t.get("plan_id") and t["plan_id"][0] not in plan_ids:
            continue
        parts = (t.get("name") or "").strip().split()
        if len(parts) == 2 and parts[0].isdigit() and parts[1].upper().startswith("Q"):
            year = parts[0]
            quarter = parts[1].upper()
            state = plan_states.get(t["plan_id"][0], "") if t.get("plan_id") else ""
            if year not in result:
                result[year] = {}
            result[year][quarter] = result[year].get(quarter, 0) + round(t.get("amount") or 0, 2)
            # Guardar estado: si al menos un plan del año está aprobado, marcar como aprobado
            if result[year].get("_state") != "approved":
                result[year]["_state"] = state
    return result


@router.get("/lic-cierres-odoo")
async def get_lic_cierres_odoo():
    """
    Devuelve targets trimestrales de todos los planes de comisiones agrupados por tipo:
    { "lic": { "2026": { "Q1": 0, ..., "_state": "approved" } }, "nn": { ... }, "bi": { ... } }
    """
    def fetch():
        all_plans = odoo.search_read(
            "sale.commission.plan", [],
            ["id", "name", "state", "date_from", "date_to"]
        )
        if not all_plans:
            return {"lic": {}, "nn": {}, "bi": {}}

        plan_ids = [p["id"] for p in all_plans]
        all_targets = odoo.search_read(
            "sale.commission.plan.target",
            [("plan_id", "in", plan_ids)],
            ["name", "plan_id", "amount"]
        )

        def _plans(keyword):
            return [p for p in all_plans if keyword in p.get("name", "").lower()]

        return {
            "lic": _parse_plan_targets(_plans("licencia"),   all_targets),
            "nn":  _parse_plan_targets(_plans("new names"),  all_targets),
            "bi":  _parse_plan_targets(_plans("base instal"), all_targets),
        }

    return safe_fetch("lic_cierres_odoo", fetch)


@router.get("/campaigns")
async def get_campaigns():
    """Devuelve campañas de utm.campaign con fechas y responsable."""
    def fetch():
        recs = odoo.search_read(
            "utm.campaign", [("active", "=", True)],
            ["id", "name", "user_id", "stage_id",
             "x_fecha_inicio_campana", "x_fecha_fin_campana"]
        )
        result = []
        for r in recs:
            fi = r["x_fecha_inicio_campana"] or None
            ff = r["x_fecha_fin_campana"] or None
            if not fi or not ff:
                continue
            result.append({
                "id":         r["id"],
                "name":       r["name"],
                "responsable": r["user_id"][1] if r.get("user_id") else None,
                "stage":      r["stage_id"][1] if r.get("stage_id") else None,
                "fecha_inicio": fi,
                "fecha_fin":    ff,
            })
        def sort_key(x):
            m = re.match(r"^(\d+)", x["name"])
            return int(m.group(1)) if m else 9999
        result.sort(key=sort_key)
        return result
    return safe_fetch("campaigns", fetch)


@router.get("/leads-table")
async def get_leads_table(
    search: str = "",
    stage: str = "",
    user: str = "",
    campaign: str = "",
    priority: str = "",
    offset: int = 0,
    limit: int = 50,
):
    """Devuelve leads (type=lead) con paginación y filtros."""
    _PRIORITY_MAP = {"normal": "0", "baja": "1", "alta": "2", "muy alta": "3"}
    domain = [["type", "=", "lead"], ["active", "=", True]]
    if search:
        domain += ["|", ["name", "ilike", search], ["partner_name", "ilike", search]]
    if stage:
        domain.append(["stage_id.name", "=", stage])
    if user:
        domain.append(["user_id.name", "=", user])
    if campaign:
        domain.append(["campaign_id.name", "=", campaign])
    if priority:
        pvals = [v.strip() for v in priority.split(",") if v.strip()]
        if len(pvals) == 1:
            domain.append(["priority", "=", pvals[0]])
        elif pvals:
            domain.append(["priority", "in", pvals])

    total = odoo.execute("crm.lead", "search_count", [domain])
    recs = odoo.search_read(
        "crm.lead",
        domain=domain,
        fields=["id", "name", "partner_name", "contact_name", "email_from",
                "user_id", "stage_id", "campaign_id", "source_id",
                "create_date", "date_deadline", "lead_properties", "priority",
                "activity_date_deadline"],
        order="priority desc, create_date desc",
        limit=limit,
        offset=offset,
    )

    def _prop_label_lead(props, label):
        for p in (props or []):
            if p.get("string") == label and p.get("value"):
                return _resolve_selection_label(p)
        return None

    def _prop_tags_lead(props, label):
        for p in (props or []):
            if p.get("string") == label and p.get("type") == "tags":
                vals = p.get("value") or []
                tags_map = {t[0]: t[1] for t in (p.get("tags") or [])}
                return [tags_map.get(v, v) for v in vals]
        return []

    result = []
    for r in recs:
        props = r.get("lead_properties") or []
        result.append({
            "id":            r["id"],
            "name":          r["name"],
            "empresa":       r["partner_name"] or "",
            "contacto":      r["contact_name"] or "",
            "email":         r["email_from"] or "",
            "vendedor":      r["user_id"][1] if r.get("user_id") else "",
            "etapa":         r["stage_id"][1] if r.get("stage_id") else "",
            "campana":       r["campaign_id"][1] if r.get("campaign_id") else "",
            "fuente":        r["source_id"][1] if r.get("source_id") else "",
            "fecha_creacion": (r["create_date"] or "")[:10],
            "fecha_limite":  r["date_deadline"] or "",
            "prox_actividad": r.get("activity_date_deadline") or "",
            "tipo_opp":      _prop_label_lead(props, "Tipo de Oportunidad"),
            "industria":     _prop_label_lead(props, "Industria"),
            "tecnologia":    _prop_tags_lead(props, "Tecnología"),
            "origen":        _prop_label_lead(props, "Origen Estratégico"),
            "priority":      {"0": "Normal", "1": "Media", "2": "Alta", "3": "Muy alta"}.get(r.get("priority", "0"), "Normal"),
        })

    return {"leads": result, "total": total, "offset": offset, "limit": limit}


@router.get("/leads-table/facets")
async def get_leads_facets():
    """Devuelve valores únicos para los filtros de leads."""
    recs = odoo.search_read(
        "crm.lead",
        domain=[["type", "=", "lead"], ["active", "=", True]],
        fields=["stage_id", "user_id", "campaign_id"],
    )
    stages    = sorted({r["stage_id"][1]    for r in recs if r.get("stage_id")})
    users     = sorted({r["user_id"][1]     for r in recs if r.get("user_id")})
    campaigns = sorted({r["campaign_id"][1] for r in recs if r.get("campaign_id")})
    return {"stages": stages, "users": users, "campaigns": campaigns}


# ---------------------------------------------------------------------------
# Forecast
# ---------------------------------------------------------------------------
@router.get("/forecast")
async def get_forecast():
    """Todas las oportunidades activas con datos para el forecast de horas/importe."""
    def fetch():
        opps = odoo.search_read(
            "crm.lead",
            domain=[["type", "=", "opportunity"], ["active", "=", True]],
            fields=["id", "name", "partner_id", "user_id", "stage_id",
                    "date_deadline", "probability", "expected_revenue",
                    "lead_properties"],
            order="date_deadline asc",
            limit=1000,
        )

        # Tipos de oportunidad para filtros
        tipo_opp_map = {}  # value_id -> label (resolved once)

        all_stages = odoo.search_read("crm.stage", [], ["id", "name", "sequence"])
        # Solo etapas 1-9 y Target para filtros de forecast
        fc_stage_names = {s["id"]: s["name"] for s in all_stages
                          if s["name"].strip()[:1].isdigit() or s["name"].strip().lower() == "target"}

        result = []
        for o in opps:
            props        = o.get("lead_properties") or []
            horas        = _get_property_num(props, "Horas")
            ingreso      = round(o.get("expected_revenue") or 0, 0)
            tipo_opp_raw = _get_prop_label(props, "Tipo de Oportunidad")
            is_lic       = _has_licencias_si(props)
            cierre_ajust = _get_property_date(props, "Cierre Ajustado") or ""

            tipo_lower = (tipo_opp_raw or "").lower()
            if is_lic:
                tipo_filtro = "licencias"
            elif "base" in tipo_lower or "installed" in tipo_lower:
                tipo_filtro = "base"
            elif "new" in tipo_lower or "nombre" in tipo_lower or "name" in tipo_lower:
                tipo_filtro = "new"
            else:
                tipo_filtro = "servicios"

            stage_id   = o["stage_id"][0] if o.get("stage_id") else None
            stage_name = o["stage_id"][1] if o.get("stage_id") else ""

            ultima_resp = _get_property_date(props, PROP_ULTIMA_RESPUESTA) or ""

            result.append({
                "id":             o["id"],
                "name":           o.get("name", ""),
                "client":         o["partner_id"][1] if o.get("partner_id") else "",
                "seller":         o["user_id"][1]    if o.get("user_id")    else "",
                "stage":          stage_name,
                "stage_id":       stage_id,
                "deadline":       (o.get("date_deadline") or ""),
                "cierre_ajust":   cierre_ajust,
                "probability":    o.get("probability") or 0,
                "horas":          horas,
                "ingreso":        ingreso,
                "tipo_opp":       tipo_opp_raw or "",
                "tipo_filtro":    tipo_filtro,
                "licencias":      is_lic,
                "ultima_respuesta": ultima_resp,
            })

        # Oportunidades ganadas (para Plan vs Real)
        won_raw = odoo.search_read(
            "crm.lead",
            domain=[["type", "=", "opportunity"], ["stage_id.is_won", "=", True],
                    ["active", "in", [True, False]]],
            fields=["id", "name", "user_id", "stage_id", "date_closed",
                    "date_deadline", "lead_properties", "expected_revenue"],
            limit=2000,
        )
        won_result = []
        for o in won_raw:
            props = o.get("lead_properties") or []
            horas = _get_property_num(props, "Horas")
            w_is_lic = _has_licencias_si(props)
            w_tipo_raw = _get_prop_label(props, "Tipo de Oportunidad")
            w_tipo_lower = (w_tipo_raw or "").lower()
            if w_is_lic:
                w_tipo_filtro = "licencias"
            elif "base" in w_tipo_lower or "installed" in w_tipo_lower:
                w_tipo_filtro = "base"
            elif "new" in w_tipo_lower or "nombre" in w_tipo_lower or "name" in w_tipo_lower:
                w_tipo_filtro = "new"
            else:
                w_tipo_filtro = "servicios"
            won_result.append({
                "id":          o["id"],
                "name":        o.get("name", ""),
                "seller":      o["user_id"][1] if o.get("user_id") else "",
                "stage":       o["stage_id"][1] if o.get("stage_id") else "",
                "date_closed": (o.get("date_closed") or "")[:10],
                "deadline":    (o.get("date_deadline") or "")[:10],
                "horas":       horas,
                "ingreso":     round(o.get("expected_revenue") or 0, 0),
                "tipo_filtro": w_tipo_filtro,
                "licencias":   w_is_lic,
            })

        sellers     = sorted({r["seller"] for r in result if r["seller"]})
        fc_stages   = sorted(
            {r["stage"] for r in result if r["stage_id"] in fc_stage_names},
            key=lambda s: next((st["sequence"] for st in all_stages if st["name"] == s), 99)
        )
        return {"opps": result, "sellers": sellers, "stages": fc_stages,
                "won_opps": won_result}

    return safe_fetch("forecast", fetch)


# ---------------------------------------------------------------------------
# Controles de Carga
# ---------------------------------------------------------------------------
@router.get("/load-controls")
async def get_load_controls():
    """Oportunidades activas con campos de calidad de datos para controles de carga."""
    def fetch():
        opps = odoo.search_read(
            "crm.lead",
            domain=[["type", "=", "opportunity"], ["active", "=", True]],
            fields=["id", "name", "partner_id", "user_id", "stage_id",
                    "date_deadline", "expected_revenue", "probability",
                    "activity_date_deadline", "lead_properties"],
            order="user_id asc, name asc",
            limit=2000,
        )

        from datetime import date as _date
        today_str = str(_date.today())

        # Etapas para saber el número de etapa
        all_stages = odoo.search_read("crm.stage", [], fields=["id", "name"])
        stage_num = {}
        for s in all_stages:
            nm = s.get("name", "").strip()
            if nm and nm[0].isdigit():
                try:
                    stage_num[s["id"]] = int(nm[0])
                except Exception:
                    pass

        # Fecha del último cambio de etapa por opp (via tracking de mail)
        opp_ids = [o["id"] for o in opps]
        stage_moves = {}
        if opp_ids:
            moves = odoo.search_read(
                "mail.message",
                domain=[
                    ["model", "=", "crm.lead"],
                    ["res_id", "in", opp_ids],
                    ["tracking_value_ids.field_id.name", "=", "stage_id"],
                ],
                fields=["res_id", "date"],
                order="date desc",
                limit=5000,
            )
            for m in moves:
                rid = m["res_id"]
                d   = str(m.get("date") or "")[:10]
                if rid not in stage_moves or d > stage_moves[rid]:
                    stage_moves[rid] = d

        result = []
        for o in opps:
            props        = o.get("lead_properties") or []
            horas        = _get_property_num(props, "Horas")
            ingreso      = round(o.get("expected_revenue") or 0, 0)
            probability  = o.get("probability") or 0
            is_lic       = _has_licencias_si(props)
            tipo_opp_raw = _get_prop_label(props, "Tipo de Oportunidad")
            cierre_ajust = _get_property_date(props, "Cierre Ajustado") or ""
            ultima_resp  = _get_property_date(props, PROP_ULTIMA_RESPUESTA) or ""
            deadline     = (o.get("date_deadline") or "")
            next_act     = (o.get("activity_date_deadline") or "")
            sid          = o["stage_id"][0] if o.get("stage_id") else None
            snum         = stage_num.get(sid, 0)  # 0 = etapa sin número (target, etc)
            stage_since  = stage_moves.get(o["id"]) or str(o.get("create_date") or "")[:10]

            tipo_lower = (tipo_opp_raw or "").lower()
            if is_lic:
                tipo_filtro = "licencias"
            elif "base" in tipo_lower or "installed" in tipo_lower:
                tipo_filtro = "base"
            elif "new" in tipo_lower or "nombre" in tipo_lower or "name" in tipo_lower:
                tipo_filtro = "new"
            else:
                tipo_filtro = "servicios"

            result.append({
                "id":               o["id"],
                "name":             o.get("name", ""),
                "client":           o["partner_id"][1] if o.get("partner_id") else "",
                "seller":           o["user_id"][1]    if o.get("user_id")    else "",
                "stage":            o["stage_id"][1]   if o.get("stage_id")   else "",
                "stage_num":        snum,
                "deadline":         deadline,
                "cierre_ajust":     cierre_ajust,
                "horas":            horas,
                "horas_pond":       round(horas * (probability / 100), 1) if horas and probability else 0,
                "ingreso":          ingreso,
                "probability":      probability,
                "tipo_opp":         tipo_opp_raw or "",
                "tipo_filtro":      tipo_filtro,
                "licencias":        is_lic,
                "ultima_respuesta": ultima_resp,
                "next_activity":    next_act,
                "stage_since":      stage_since,
                "today":            today_str,
            })

        sellers = sorted({r["seller"] for r in result if r["seller"]})
        return {"opps": result, "sellers": sellers}

    return safe_fetch("load_controls", fetch)
