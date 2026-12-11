"""
Conversation logic for creating a sales order step by step (slot filling).

The backend is stateless: the state of an unfinished order travels in a small 'context' dict that
the UI sends back with every message:

    {"flow": "create_order",
     "mode": None | "direct" | "quote",          # direct order, or with reference to a quotation
     "awaiting": "mode" | <field> | "confirm",   # what the assistant asked last
     "draft": {"sales_organization": "1000", "customer_id": "...", ...}}

Everything here is plain Python (no SAP / LLM calls), so it is easy to unit test.
The context comes from the browser, so clean_context() never trusts it.
"""
import calendar
import re
from datetime import date, datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from common.config import Config  # moved: was "from utils.config import Config"

FLOW = "create_order"
UNIT = Config.SAP_ORDER_UNIT   # NEW: unit of measure is always TON; never asked, a typed unit is ignored

# fields asked per mode, in the order they are asked
# --- OLD: sales_organization was asked for in both flows:
#     DIRECT_FIELDS = ["customer_id", "material_code", "quantity", "sales_organization"]
#     QUOTE_FIELDS = ["quote_id", "sales_organization"]
# --- NEW: it is optional - not asked; Config.SAP_DEFAULT_SALES_ORG (1000) is used unless the user names one
#     ("... sales org 2000" is still understood, also when changing the summary) ---
DIRECT_FIELDS = ["customer_id", "material_code", "quantity"]
QUOTE_FIELDS = ["quote_id"]
DEFAULT_SALES_ORG = Config.SAP_DEFAULT_SALES_ORG
DEFAULT_PO_TYPE = Config.SAP_DEFAULT_PO_TYPE   # NEW: purchase order type, default DE, never asked


def sales_org(ctx_or_draft: Dict[str, Any]) -> str:
    """Sales organization to use: the one the user gave, else the default."""
    draft = ctx_or_draft.get("draft", ctx_or_draft)
    return draft.get("sales_organization") or DEFAULT_SALES_ORG
def po_type(ctx_or_draft: Dict[str, Any]) -> str:
    """Customer purchase order type to use: the one the user gave, else the default (DE)."""
    draft = ctx_or_draft.get("draft", ctx_or_draft)
    return draft.get("purchase_order_type") or DEFAULT_PO_TYPE


# --- OLD: ALL_FIELDS = ["customer_id", "material_code", "quantity", "sales_organization", "quote_id"] ---
def order_type(ctx_or_draft: Dict[str, Any]) -> str:
    """Sales order type to use: the one the user gave, else the default (ZOR)."""
    draft = ctx_or_draft.get("draft", ctx_or_draft)
    return draft.get("order_type") or Config.SAP_SALES_ORDER_TYPE


def quote_required(ctx_or_draft: Dict[str, Any]) -> bool:
    """True when the order type can only be created with reference to a quotation (ZOR)."""
    return order_type(ctx_or_draft).upper() in Config.SAP_QUOTE_REQUIRED_TYPES


ALL_FIELDS = ["customer_id", "material_code", "quantity", "sales_organization", "quote_id", "purchase_order_type",
              "order_type", "customer_reference", "ofa_date", "bfa_date", "dlv_date"]   # NEW: + "bfa_date", "dlv_date"
# --- OLD: DRAFT_KEYS = ALL_FIELDS + ["unit"]  (unit was part of the draft, default PC) ---
# NEW: 'quote_customer' = sold-to party read from the quotation (used when the user gives no customer)
# 'quote_ofa' = OFA committed date read from the quotation (ISO text)
# 'quote_bfa' = BFA committed date read from the quotation (ISO text)   (NEW)
# 'quote_dlv' = delivery committed date read from the quotation (ISO text)   (NEW)
# NEW: 'x_<API property>' = optional custom header field typed by the user (see EXTRA_FIELDS)
# 'quote_cref' = customer reference (PurchaseOrderByCustomer) read from the quotation   (NEW)
DRAFT_KEYS = ALL_FIELDS + ["quote_customer", "quote_ofa", "quote_bfa", "quote_dlv", "quote_cref"]   # + extra keys, added below

LABELS = {
    "customer_id": "customer",
    "material_code": "material",
    "quantity": "quantity",
    "sales_organization": "sales organization",
    "quote_id": "quotation number",
    "purchase_order_type": "purchase order type",
    "order_type": "order type",
    "customer_reference": "customer reference",
    "ofa_date": "OFA committed date",
    "bfa_date": "BFA committed date",
    "dlv_date": "delivery committed date",
}

QUESTIONS = {
    "customer_id": "Which customer is the order for? Please give me the customer (sold-to party) number.",
    "material_code": "Which material would you like to order?",
    "quantity": f"How many tons would you like to order?",   # quantities are always in TON
    "sales_organization": "Which sales organization should I create it under? (for example 1000)",
    # --- OLD: "What is the quotation number the order should refer to?" ---
    "quote_id": "Which quotation is the order for? Please give me the quotation number (required for order type ZOR).",
    "order_type": "Which order type should I use? (default ZOR)",
    "customer_reference": "What is the customer reference? (optional)",
    "ofa_date": "The quotation has no OFA committed date, and it is required for the order. "
                "What is the OFA committed date? (for example 2026-12-31 or 12/31/2026)",
    "bfa_date": "The quotation has no BFA committed date, and it is required for the order. "
                "What is the BFA committed date? (for example 2026-12-31 or 12/31/2026)",
    "dlv_date": "The quotation has no delivery committed date, and it is required for the order. "
                "What is the delivery committed date? (for example 2026-12-31 or 12/31/2026)",
    "purchase_order_type": "Which purchase order type should I use? (default DE)",
}

MODE_QUESTION = ("Should I create the order **with reference to a quotation**, "
                 "or **directly** (you give me the customer, material and quantity)?")
START_PREFACE = "Sure, I can help with that. "

CANCEL_RE = re.compile(r"\b(cancel|abort|stop|never ?mind|forget it|start over)\b", re.I)
_YES = {"yes", "y", "yeah", "yep", "yup", "sure", "ok", "okay", "confirm", "confirmed", "proceed",
        "go", "correct", "right", "please"}
_NO = {"no", "n", "nope", "nah", "wrong"}
# single words that must never be taken as a customer / material / org / quotation value
_STOPWORDS = _YES | _NO | {"hi", "hello", "hey", "thanks", "thank", "quote", "quotation", "direct",
                           "directly", "help", "what", "why", "how", "none", "skip"}

_VALID_AWAITING = {"mode", "confirm"} | set(ALL_FIELDS)

# ----------------------------------------------------------------------------- optional custom fields (NEW)
# The user may give or change these while the order is created (at any step, e.g. "Walmart store no. 123, tax status X").
# They are copied from the quotation by default (Config.SAP_QUOTE_COPY_FIELDS); what the user types wins.
# API property -> (description shown to the user, extra phrases that are understood). The technical name in S/4HANA
# is ZZ1_<property>; the three required dates (OFA, BFA, delivery) have their own questions and are not listed here.
EXTRA_FIELDS = {
    "ZZCOMM_DK": ("Commission multiplier for Deck", ["commission multiplier deck"]),
    "ZZCOMM_JS": ("Commission multiplier for Joist", ["commission multiplier joist"]),
    "ZZCOMM_GF": ("Commission multiplier for Grating Fab", ["commission multiplier grating fab"]),
    "ZZCOMM_GP": ("Commission multiplier for Grating Panel", ["commission multiplier grating panel"]),
    "ZZTAXEQ": ("Include tax", ["tax included"]),
    "BOND0": ("Job Bond", ["bond"]),
    "ZZRECYCLED": ("Recycled content %", ["recycled content", "recycled"]),
    "ZZWMRMJ": ("Remodel job", ["remodel"]),
    "ZZTAXST": ("Tax status", []),
    "ZZWMOAF": ("Trigger ord. ack.", ["trigger order acknowledgement", "trigger order ack", "trigger ack"]),
    "ZZWMDPO": ("Walmart Deck PO", ["walmart deck purchase order"]),
    "ZZWMJPO": ("Walmart Joist PO", ["walmart joist purchase order"]),
    "ZZWMSN": ("Walmart store no.", ["walmart store number", "walmart store", "store no", "store number"]),
    "ZZWMDEPT": ("WM dept no.", ["wm department", "wm dept", "walmart department"]),
}
EXTRA_KEYS = ["x_" + k for k in EXTRA_FIELDS]
DRAFT_KEYS = DRAFT_KEYS + EXTRA_KEYS
for _api, (_desc, _alt) in EXTRA_FIELDS.items():
    LABELS["x_" + _api] = _desc


def extra_fields() -> Dict[str, str]:
    """The optional fields that are switched on (those listed in SAP_QUOTE_COPY_FIELDS): API property -> description."""
    return {k: v[0] for k, v in EXTRA_FIELDS.items() if k in Config.SAP_QUOTE_COPY_FIELDS}


def _alias_regex(phrase: str) -> str:
    words = [re.escape(w.strip(".")) for w in phrase.split()]
    return r"\.?\s+".join(words) + r"\.?"


_EXTRA_VALUE_OK = re.compile(r"[A-Za-z0-9 .,%_\-/#]{1,40}")


def parse_extra_fields(text: str) -> Dict[str, str]:
    """'Walmart store no. 123 and tax status X' -> {'x_ZZWMSN': '123', 'x_ZZTAXST': 'X'}. Plain rules, no AI call.
    A field is recognised by its description, its API property or one of the short phrases; the value is what follows
    up to the next field or a comma / semicolon."""
    active = extra_fields()
    if not active or not text:
        return {}
    phrases = []   # (regex, api)
    for api, desc in active.items():
        for p in [desc.lower(), api.lower()] + EXTRA_FIELDS[api][1]:
            phrases.append((_alias_regex(p), api))
    phrases.sort(key=lambda t: -len(t[0]))   # longest first: 'Walmart Deck PO' before 'Walmart'
    hits = []   # (start, end, api)
    taken = []
    for rx, api in phrases:
        for m in re.finditer(r"(?<![A-Za-z0-9_])" + rx + r"(?![A-Za-z0-9_])", text, re.I):
            if any(m.start() < e and s < m.end() for s, e in taken):
                continue
            taken.append((m.start(), m.end()))
            hits.append((m.start(), m.end(), api))
    hits.sort()
    out: Dict[str, str] = {}
    for i, (s, e, api) in enumerate(hits):
        stop = hits[i + 1][0] if i + 1 < len(hits) else len(text)
        value = text[e:stop]
        value = re.split(r"[;,]|\s+and\s+", value, maxsplit=1, flags=re.I)[0]
        value = re.sub(r"^\s*(?:is|are|=|:|to|as|of|should be|must be)\b\s*|^\s*[=:]\s*", "", value, flags=re.I)
        value = value.strip().strip("\"'").strip()
        if value and _EXTRA_VALUE_OK.fullmatch(value) and value.lower() not in ("please", "ok"):
            out["x_" + api] = value
    return out


def display_value(value: Any) -> str:
    """Value read from S/4HANA -> text for the form: dates as 2026-12-31, booleans as Yes / No, empty -> ''."""
    if value is None or value == "":
        return ""
    if isinstance(value, bool):
        return "Yes" if value else "No"
    iso = from_odata_date(value) if isinstance(value, str) and value.startswith("/Date(") else None
    return iso or str(value).strip()


def extra_values(draft: Dict[str, Any]) -> Dict[str, str]:
    """API property -> value typed by the user (only the optional fields that are switched on)."""
    active = extra_fields()
    return {k: str(draft["x_" + k]) for k in active if draft.get("x_" + k)}
_MAX_LEN = 40


# ----------------------------------------------------------------------------- state helpers
def new_context() -> Dict[str, Any]:
    return {"flow": FLOW, "mode": None, "awaiting": None, "draft": {}}


def clean_context(raw: Any) -> Optional[Dict[str, Any]]:
    """Validate a context sent by the browser; return None when it is not a usable order flow."""
    if not isinstance(raw, dict) or raw.get("flow") != FLOW:
        return None
    mode = raw.get("mode")
    awaiting = raw.get("awaiting")
    if mode not in (None, "direct", "quote") or awaiting not in _VALID_AWAITING | {None}:
        return None
    draft: Dict[str, Any] = {}
    raw_draft = raw.get("draft")
    if isinstance(raw_draft, dict):
        for key in DRAFT_KEYS:
            value = raw_draft.get(key)
            if isinstance(value, (str, int, float)) and not isinstance(value, bool):
                value = str(value).strip()
                if value and len(value) <= _MAX_LEN:
                    draft[key] = value
    return {"flow": FLOW, "mode": mode, "awaiting": awaiting, "draft": draft}


def fields_for(mode: Optional[str]) -> List[str]:
    return QUOTE_FIELDS if mode == "quote" else DIRECT_FIELDS


# ----------------------------------------------------------------------------- dates (OFA committed date)
_DATE_FORMATS = ("%Y-%m-%d", "%Y/%m/%d", "%m/%d/%Y", "%m-%d-%Y", "%d %b %Y", "%d %B %Y", "%b %d %Y", "%B %d %Y",
                 "%b %d, %Y", "%B %d, %Y", "%d-%b-%Y")


def parse_date(text: str) -> Optional[str]:
    """'2026-12-31', '12/31/2026', '31 Dec 2026' ... -> '2026-12-31' (ISO), or None. Slash dates are month/day."""
    t = " ".join((text or "").strip().strip(".,!?;:").split())
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(t, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def to_odata_date(iso: str) -> str:
    """'2026-12-31' -> '/Date(1798675200000)/' (OData V2 Edm.DateTime, UTC midnight)."""
    return f"/Date({calendar.timegm(date.fromisoformat(iso).timetuple()) * 1000})/"


def from_odata_date(value: Any) -> Optional[str]:
    """'/Date(1798675200000)/' or an ISO / 'YYYYMMDD' text -> '2026-12-31'; None for empty / initial values."""
    s = str(value or "").strip()
    m = re.search(r"/Date\((-?\d+)", s)
    if m:
        d = datetime.fromtimestamp(int(m.group(1)) / 1000, tz=timezone.utc).date()
        return None if d.year < 1900 else d.isoformat()
    if re.fullmatch(r"\d{8}", s) and s != "00000000":
        return f"{s[:4]}-{s[4:6]}-{s[6:]}"
    return parse_date(s[:10]) if s else None


def missing_fields(ctx: Dict[str, Any]) -> List[str]:
    missing = [f for f in fields_for(ctx["mode"]) if not ctx["draft"].get(f)]
    # NEW: the OFA committed date is required: taken from the quotation, else asked (after the quotation number)
    d = ctx["draft"]
    if Config.SAP_OFA_FIELD and ctx["mode"] == "quote" and d.get("quote_id") and not (d.get("ofa_date") or d.get("quote_ofa")):
        missing.append("ofa_date")
    # NEW: the same for the BFA committed date
    if Config.SAP_BFA_FIELD and ctx["mode"] == "quote" and d.get("quote_id") and not (d.get("bfa_date") or d.get("quote_bfa")):
        missing.append("bfa_date")
    # NEW: and the delivery committed date
    if Config.SAP_DLV_FIELD and ctx["mode"] == "quote" and d.get("quote_id") and not (d.get("dlv_date") or d.get("quote_dlv")):
        missing.append("dlv_date")
    return missing


def infer_mode(draft: Dict[str, Any], text: str = "") -> Optional[str]:
    """Pick direct / quote from what the user already told us; None = we have to ask."""
    if draft.get("quote_id"):
        return "quote"
    # NEW: the chat only offers orders with reference to a quotation: always for order type ZOR, and for every type
    # unless the direct dialogue is switched on (SAP_DIRECT_ORDER_ENABLED). The direct logic below is kept for later.
    if not Config.SAP_DIRECT_ORDER_ENABLED or quote_required(draft):
        return "quote"
    mode = detect_mode(text)
    if mode:
        return mode
    if any(draft.get(f) for f in ("customer_id", "material_code", "quantity")):
        return "direct"
    return None


def detect_mode(text: str) -> Optional[str]:
    low = (text or "").lower()
    if re.search(r"\b(without|no|not|don'?t)\b.{0,20}\b(quot\w*|reference|ref)\b", low) or \
            re.search(r"\b(direct\w*|from scratch|manual\w*|new order)\b", low):
        return "direct"
    if re.search(r"\b(quot\w*|reference|refer\w*|ref)\b", low):
        return "quote"
    return None


def is_cancel(text: str) -> bool:
    return bool(CANCEL_RE.search(text or ""))


def _first_word(text: str) -> str:
    words = re.findall(r"[a-z']+", (text or "").lower())
    return words[0] if words else ""


def is_yes(text: str) -> bool:
    return _first_word(text) in _YES


def is_retry(text: str) -> bool:
    """NEW: 'try again', 'retry', 'again' - repeat the step that just failed (same as saying yes at the confirm step)."""
    return bool(re.search(r"\b(try\s+again|retry|again)\b", text or "", re.I))


def is_no(text: str) -> bool:
    return _first_word(text) in _NO


# ----------------------------------------------------------------------------- reading answers
def _fmt_qty(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else str(value)


def parse_field(field: str, text: str) -> Optional[Dict[str, str]]:
    """Read a short, direct answer (one token) to the question we asked, without calling the LLM.
    Returns the draft update, or None when the reply is not a simple answer."""
    t = (text or "").strip().strip(".,!?;:").strip()
    if not t:
        return None
    if field == "quantity":
        m = re.fullmatch(r"(\d+(?:[.,]\d+)?)\s*([A-Za-z]{1,3})?", t)
        if not m:
            return None
        qty = float(m.group(1).replace(",", "."))
        if qty <= 0:
            return None
        # --- OLD: a typed unit (e.g. "10 KG") was stored in the draft ---
        # --- NEW: unit is always TON, so any unit typed after the number is ignored ---
        return {"quantity": _fmt_qty(qty)}
    if field in ("ofa_date", "bfa_date", "dlv_date"):   # OLD: if field == "ofa_date":
        iso = parse_date(t)
        return {field: iso} if iso else None
    if len(t.split()) != 1 or t.lower() in _STOPWORDS:
        return None
    if field in ("sales_organization", "purchase_order_type", "order_type"):
        return {field: t.upper()} if re.fullmatch(r"[A-Za-z0-9]{1,4}", t) else None
    if field in ("customer_id", "material_code", "quote_id"):
        return {field: t} if re.fullmatch(r"[A-Za-z0-9_\-./]{1,%d}" % _MAX_LEN, t) else None
    return None


def merge_entities(ctx: Dict[str, Any], entities: Dict[str, Any]) -> List[str]:
    """Copy values the LLM extracted into the draft (validated). Returns the fields that changed."""
    changed: List[str] = []
    draft = ctx["draft"]
    for key in ALL_FIELDS:   # OLD: ALL_FIELDS + ["unit"] - the unit is fixed (TON), so it is never merged
        value = (entities or {}).get(key)
        if value is None or str(value).strip().lower() in ("", "null", "none"):
            continue
        value = str(value).strip()
        if key == "quantity":
            try:
                qty = float(value.replace(",", "."))
            except ValueError:
                continue
            if qty <= 0:
                continue
            value = _fmt_qty(qty)
        elif key in ("ofa_date", "bfa_date", "dlv_date"):   # OLD: elif key == "ofa_date":
            value = parse_date(value) or ""
            if not value:
                continue
        elif key == "customer_reference":
            value = re.sub(r"[^A-Za-z0-9 _\-./#]", "", value).strip()[:35]
            if not value:
                continue
        elif key in ("sales_organization", "purchase_order_type", "order_type"):
            if not re.fullmatch(r"[A-Za-z0-9]{1,4}", value):
                continue
            value = value.upper()
        elif key == "unit":
            if not re.fullmatch(r"[A-Za-z]{1,3}", value):
                continue
            value = value.upper()
        if len(value) > _MAX_LEN:
            continue
        if draft.get(key) != value:
            draft[key] = value
            if key != "unit":
                changed.append(key)
    return changed


_QUOTE_WORD_NUM = re.compile(r"\b(?:quot\w*|qtn|quote\s*no\.?|reference|ref)\s*(?:number|no\.?|#|id)?\s*[:#]?\s*(\d{5,12})\b", re.I)
_BIG_NUM = re.compile(r"(?<![\w.])(\d{6,12})(?![\w.])")


def fill_quote_id(entities: Dict[str, Any], text: str) -> Dict[str, Any]:
    """NEW: when the extraction gave no quotation number, take it from the sentence: the number after the word
    'quotation / quote / ref', else the only long number in the message ('create order for 2002388467'). A number the
    model put into another field (customer, order id ...) is moved. Several different numbers -> nothing guessed."""
    ent = dict(entities or {})
    if str(ent.get("quote_id") or "").strip().lower() not in ("", "null", "none"):
        return ent
    if not quote_required({}) and Config.SAP_DIRECT_ORDER_ENABLED:
        return ent   # direct orders are possible: a lone number may be a customer
    m = _QUOTE_WORD_NUM.search(text or "")
    number = m.group(1) if m else None
    if not number:
        found = set(_BIG_NUM.findall(text or ""))
        if len(found) == 1:
            number = found.pop()
    if not number:
        return ent
    for key in ("customer_id", "order_id", "material_code", "quantity", "customer_reference"):
        if str(ent.get(key) or "").strip() == number:
            ent[key] = None
    ent["quote_id"] = number
    return ent


def llm_hint(ctx: Dict[str, Any]) -> str:
    """Tell the extraction model which question the user is answering."""
    awaiting = ctx.get("awaiting")
    if awaiting in LABELS:
        asked = f"The assistant just asked the user for the {LABELS[awaiting]} while creating a sales order."
    elif awaiting == "confirm":
        asked = "The assistant showed a sales order summary; the user may want to change a value."
    else:
        asked = "The assistant is creating a sales order and asked whether to use a quotation or a direct order."
    return f"{asked} Order details so far: {ctx['draft']}. The user's message is probably a reply to that."


# ----------------------------------------------------------------------------- what to say next
def _acknowledge(changed: List[str], draft: Dict[str, Any]) -> str:
    if not changed:
        return ""
    parts = []
    for f in changed:
        value = draft[f]
        if f == "quantity":
            value = f"{value} {UNIT}"   # OLD: draft.get('unit', 'PC')
        parts.append(f"{LABELS[f]} **{value}**")
    return "Got it – " + ", ".join(parts) + ". "


def summary(ctx: Dict[str, Any]) -> str:
    d = ctx["draft"]
    # NEW: shows the default (1000) when the user gave no sales organization
    org = f"**{sales_org(ctx)}**" + ("" if d.get("sales_organization") else " (default)")
    pot = f"**{po_type(ctx)}**" + ("" if d.get("purchase_order_type") else " (default)")   # NEW
    otype = f"**{order_type(ctx)}**" + ("" if d.get("order_type") else " (default)")
    # --- OLD: cref = f"**{d['customer_reference']}**" if d.get("customer_reference") else "none (optional)" ---
    # NEW: the quotation's customer reference is used unless the user gives another one
    if d.get("customer_reference"):
        cref = f"**{d['customer_reference']}**"
    elif d.get("quote_cref"):
        cref = f"**{d['quote_cref']}** (from the quotation)"
    else:
        cref = "none (optional)"
    if d.get("ofa_date"):
        ofa = f"• OFA committed date: **{d['ofa_date']}**"
    elif d.get("quote_ofa"):
        ofa = f"• OFA committed date: **{d['quote_ofa']}** (from the quotation)"
    else:
        ofa = ""
    # NEW: BFA committed date line
    if d.get("bfa_date"):
        bfa = f"• BFA committed date: **{d['bfa_date']}**"
    elif d.get("quote_bfa"):
        bfa = f"• BFA committed date: **{d['quote_bfa']}** (from the quotation)"
    else:
        bfa = ""
    # NEW: delivery committed date line
    if d.get("dlv_date"):
        dlv = f"• Delivery committed date: **{d['dlv_date']}**"
    elif d.get("quote_dlv"):
        dlv = f"• Delivery committed date: **{d['quote_dlv']}** (from the quotation)"
    else:
        dlv = ""
    if ctx["mode"] == "quote":
        lines = [f"• Quotation: **{d['quote_id']}**",
                 f"• Order type: {otype}",
                 f"• Sales organization: {org}",
                 f"• Purchase order type: {pot}",
                 f"• Customer reference: {cref}",
                 "• Items and prices: copied from the quotation"]
        if Config.SAP_OFA_FIELD and ofa:
            lines.insert(-1, ofa)
        if Config.SAP_BFA_FIELD and bfa:
            lines.insert(-1, bfa)
        if Config.SAP_DLV_FIELD and dlv:
            lines.insert(-1, dlv)
        for api, value in extra_values(d).items():   # NEW: optional fields typed by the user
            lines.insert(-1, f"• {EXTRA_FIELDS[api][0]}: **{value}**")
        if d.get("customer_id"):
            lines.insert(2, f"• Customer: **{d['customer_id']}**")
        elif d.get("quote_customer"):
            lines.insert(2, f"• Customer: **{d['quote_customer']}** (from the quotation)")
        else:
            lines.insert(2, "• Customer: taken from the quotation")
    else:
        lines = ["• Type: direct order",
                 f"• Customer: **{d['customer_id']}**",
                 f"• Material: **{d['material_code']}**",
                 f"• Quantity: **{d['quantity']} {UNIT}**",   # OLD: d.get('unit', 'PC')
                 f"• Sales organization: {org}",
                 f"• Order type: {otype}",
                 f"• Purchase order type: {pot}",
                 f"• Customer reference: {cref}"]   # OLD: **{d['sales_organization']}**
    return "\n".join(lines)


def next_step(ctx: Dict[str, Any], changed: Optional[List[str]] = None,
              preface: str = "") -> Tuple[str, List[str]]:
    """Decide the assistant's next message and quick replies, and update ctx['awaiting']."""
    ack = preface + _acknowledge(changed or [], ctx["draft"])

    if ctx["mode"] is None:
        ctx["awaiting"] = "mode"
        return ack + MODE_QUESTION, ["With reference to a quotation", "Create directly", "Cancel"]

    missing = missing_fields(ctx)
    if missing:
        ctx["awaiting"] = missing[0]
        return ack + QUESTIONS[missing[0]], ["Cancel"]

    ctx["awaiting"] = "confirm"
    hint = ("" if (ctx["draft"].get("customer_reference") or ctx["draft"].get("quote_cref")) else
            "You can add a customer reference (optional), e.g. 'customer reference PO-123'.\n\n")
    # NEW: the optional custom fields can be given or changed here too
    if ctx["mode"] == "quote" and extra_fields():
        # --- OLD: a long sentence listing every field name ---
        # NEW: the fields are shown as a form under this message (values of the quotation filled in, the form can be hidden)
        hint += ("Optional fields from the quotation are available below (hidden). Click the line 'Optional order fields' "
                 "to open the list if you want to see or change them.\n\n")
    return (f"{ack}Here is what I am about to create:\n\n{summary(ctx)}\n\n{hint}Shall I go ahead?",
            ["Yes, create it", "No, change something", "Cancel"])
