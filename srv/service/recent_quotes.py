"""
"Recent / open quotations" requests: understanding the question and wording the answer.

Examples understood (no LLM needed):
    "show me 5 quotes"                                   -> the newest 5 quotations
    "latest quote"                                       -> the newest quotation, in detail
    "quotes created by me" / "my quotations"             -> only quotations created by the signed-in user
    "quotes whose sales order is not yet created"        -> open quotations (no follow-up document yet)
    "unconverted quotes from the past 30 days"
    "my open quotes"

"Open" = no follow-up document (sales order) yet, judged by the overall processing status of the quotation
(Config.SAP_QUOTE_OPEN_FILTER, default: OverallSDProcessStatus eq 'A').

QUOTATION TYPE (NEW): every quotation list first asks which type of quotation (SalesQuotationType) is meant. The
types - only those starting with Z - and their descriptions are read from the system (A_SalesQuotationType). The
user answers with the number, the type code, part of the description, or "all types". A type named in the question
("ZQT1 quotes") is used directly. See type_question / parse_type_answer / type_in_text.

Plain Python (no SAP / LLM calls) so it is easy to unit test.
"""
import re
from typing import Any, Dict, List, Optional

from service.recent_orders import money, sap_date, scope_text  # moved: was "from reuse.recent_orders import money, sap_date, scope_text"
from common.config import Config  # moved: was "from utils.config import Config"

_STATUS = {"A": "not yet converted", "B": "partly converted", "C": "converted to a sales order"}

_QUOTE = r"quot(?:e|es|ation|ations)"
_QUOTE_RE = re.compile(rf"\b{_QUOTE}\b", re.I)

# "not yet converted", "no sales order", "without follow-up", "unconverted", "open", "pending" ...
_OPEN_RE = re.compile(
    r"\b(open|unconverted|un-converted|pending|outstanding|follow[\s-]?up)\b"
    r"|\bnot\s+(?:yet\s+)?(?:been\s+)?(?:converted|followed|ordered|turned|created)\b"
    r"|\b(?:no|without|not\s+having)\s+(?:a\s+|any\s+)?(?:sales\s+)?(?:order|follow[\s-]?up)\b"
    r"|\b(?:sales\s+)?order\b.{0,30}\b(?:not\s+(?:yet\s+)?(?:been\s+)?(?:created|made|placed)|yet\s+to\s+be)\b",
    re.I)

# a "quotes" question, as opposed to "create an order from quotation 20000123"
_NOT_A_LIST_RE = re.compile(r"\b(create|place|add|new)\b|\b\d{6,}\b", re.I)


_TYPE_CODE_RE = re.compile(r"\bZ[A-Z0-9_]{1,9}\b")   # case-sensitive on purpose: Z + capitals / digits


def is_quote_list_request(text: str) -> bool:
    low = text or ""
    return bool(_QUOTE_RE.search(low)) and not _NOT_A_LIST_RE.search(low)


def build_request(days: Optional[int], count: Optional[int], mine: bool, open_only: bool) -> Dict[str, Any]:
    """Normalise the request (applies defaults and limits)."""
    if days is not None:
        days = max(0, min(int(days), 365))
    if count is None:
        if days is not None:
            count = Config.SAP_RECENT_MAX
        elif open_only:
            count = Config.SAP_QUOTE_OPEN_DEFAULT_COUNT
        else:
            count = Config.SAP_RECENT_DEFAULT_COUNT
    count = max(1, min(int(count), Config.SAP_RECENT_MAX))
    # NEW: type = chosen SalesQuotationType code (None = all types), type_label = "code - description" for the answer text,
    #      type_chosen = the type question has been answered (or is not needed)
    return {"days": days, "count": count, "mine": bool(mine), "open": bool(open_only),
            "details": count == 1 and days is None, "type": None, "type_label": None, "type_chosen": False}


def parse_quote_request(text: str) -> Optional[Dict[str, Any]]:
    """Return the request if the message asks to list / get quotations, else None."""
    # NEW: an upper-case type code in the sentence ("latest ZQT1 quote") is taken out for the wording check only
    text = _TYPE_CODE_RE.sub(" ", text or "")
    if not is_quote_list_request(text):
        return None
    low = (text or "").lower()

    days: Optional[int] = None
    m = re.search(r"\b(?:past|last|previous|within(?: the)?(?: last| past)?)\s+(\d+)\s+days?\b", low)
    if m:
        days = int(m.group(1))
    elif re.search(r"\b(?:past|last|this)\s+week\b", low):
        days = 7
    elif re.search(r"\b(?:past|last|this)\s+month\b", low):
        days = 30
    elif re.search(r"\btoday\b", low):
        days = 0

    count: Optional[int] = None
    # "5 quotes", "last 5 quotations", "get me 3 latest open quotes" (days are handled above: "10 days")
    m = (re.search(rf"\b(?:last|latest|recent|newest|top|first)\s+(\d{{1,3}})\s+(?:(?:open|unconverted)\s+)?{_QUOTE}\b", low)
         or re.search(rf"\b(\d{{1,3}})\s+(?:(?:latest|recent|newest|last|open|unconverted)\s+)*{_QUOTE}\b", low))
    if m:
        count = int(m.group(1))
    elif days is None and re.search(rf"\b(?:recent|latest|last|newest)\s+(?:(?:open|unconverted)\s+)?(?:sales\s+)?quot(?:e|ation)\b", low):
        count = 1                                   # singular: "latest quote"

    open_only = bool(_OPEN_RE.search(low))
    # "my quotes", "quotes created by me", "quotes I created" (a standalone 'i' = the user)
    mine = bool(re.search(r"\b(my|mine|i)\b", low) or re.search(r"\b(?:by|for)\s+me\b", low))

    # a bare mention such as "tell me about quotations" is not a list request
    recent_word = re.search(r"\b(recent|recently|latest|last|newest|lately|show|list|get|give|find|fetch|display)\b", low)
    plural = re.search(r"\bquot(?:es|ations)\b", low)
    if days is None and count is None and not open_only and not mine and not (recent_word and plural):
        return None
    return build_request(days, count, mine, open_only)


# --- NEW: ONE sentence that asks for a quotation AND an order for it: "fetch the recent open quote and create an
#     order for it". It used to go to the model as a plain "create order" with no quotation number, and the assistant
#     asked for the number. Now the quotation is fetched first and the user is asked to confirm the order. ---
_CHAIN_RE = re.compile(
    r"^(?P<head>.*?)[\s,;]*(?:\band\b|\bthen\b|\band\s+then\b|,)\s*(?:please\s+)?(?:to\s+)?"
    r"(?:create|place|make|raise|book)\b(?P<tail>.*)$", re.I | re.S)
_REFERS_BACK_RE = re.compile(r"\b(it|that|this|them|the\s+(?:same\s+)?(?:quot(?:e|ation)|one))\b|\bfrom\s+(?:it|that|this)\b", re.I)


def parse_chained(text: str) -> Optional[Dict[str, Any]]:
    """'fetch recent open quote and create order for it' -> the request for the quotation (newest one, count 1) with
    then_order = True. None when the sentence is not of that kind (no number of a quotation is given, the order part
    refers back to the quotation)."""
    t = text or ""
    m = _CHAIN_RE.match(t)
    if not m or re.search(r"\b\d{6,}\b", t):
        return None
    head, tail = m.group("head"), m.group("tail")
    if not _QUOTE_RE.search(head) or not re.search(r"\border\b", tail, re.I) or not _REFERS_BACK_RE.search(tail):
        return None
    req = parse_quote_request(head)
    if req is None:   # "get the quote and create an order for it": no word like latest / open, still the newest one
        low = head.lower()
        req = build_request(None, 1, bool(re.search(r"\b(my|mine|i)\b|\b(?:by|for)\s+me\b", low)), bool(_OPEN_RE.search(low)))
    # one quotation only: the order is created from a single quotation
    req = {**req, "count": 1, "details": True, "then_order": True}
    return req


_OFFER_RE = re.compile(r"\d{6,12}")   # a quotation number echoed by the browser: digits only, checked before use


def offered_quote(context: Any) -> Optional[str]:
    """The quotation the assistant offered to create an order for (from the echoed context), or None."""
    if isinstance(context, dict) and context.get("flow") == "quote_list":
        v = str(context.get("offer") or "")
        if _OFFER_RE.fullmatch(v):
            return v
    return None


def offer_text(q: Dict[str, Any]) -> str:
    return (f"\n\nShall I create a sales order from quotation **{q.get('SalesQuotation')}**? "
            "Reply **yes** to continue, or **no** to leave it.")


# The scope of the last list is echoed through the conversation context (same idea as recent orders)
LIST_FLOW = "quote_list"


def list_context(req: Dict[str, Any]) -> Dict[str, Any]:
    return {"flow": LIST_FLOW, "days": req["days"], "count": req["count"], "mine": req["mine"], "open": req["open"]}


def offer_context(req: Dict[str, Any], quote_id: str) -> Dict[str, Any]:
    """NEW: list context plus the quotation the assistant offered to create an order for."""
    return {**list_context(req), "offer": str(quote_id)}


# ----------------------------------------------------------------------------- quotation type question (NEW)
PICK_FLOW = "quote_type_pick"          # context while the assistant waits for the user's choice of type
_ALL_RE = re.compile(r"\b(all|any|every|no\s+filter|skip|doesn'?t\s+matter|don'?t\s+care|no\s+preference|whatever)\b", re.I)
MAX_CHIPS = 8


def type_text(t: Dict[str, str]) -> str:
    """'ZQT1 - Standard quotation' (just the code when the system gave no description)."""
    return f"{t['code']} - {t['name']}" if t.get("name") else t["code"]


def pick_context(req: Dict[str, Any], original: str) -> Dict[str, Any]:
    """Context while waiting for the type. Only the scope of the list is kept; the types themselves are read
    again from the system on the answer (the browser's copy of a context is never trusted for a filter value)."""
    return {"flow": PICK_FLOW, "days": req["days"], "count": req["count"], "mine": req["mine"],
            "open": req["open"], "_last": (original or "")[:500],
            "then_order": bool(req.get("then_order"))}   # NEW: the chained "... and create an order for it"


def request_from_pick_context(ctx: Dict[str, Any]) -> Dict[str, Any]:
    """Rebuild the request from an echoed context, with every value checked."""
    def _int(v):
        try:
            return int(v) if v is not None and not isinstance(v, bool) else None
        except (TypeError, ValueError):
            return None
    req = build_request(_int(ctx.get("days")), _int(ctx.get("count")), bool(ctx.get("mine")), bool(ctx.get("open")))
    if ctx.get("then_order") is True:   # NEW: still the chained request: one quotation, then offer the order
        req = {**req, "count": 1, "details": True, "then_order": True}
    return req


def type_question(types: List[Dict[str, str]], req: Dict[str, Any], retry: bool = False) -> str:
    what = "open quotations" if req["open"] else "quotations"
    head = ("I didn't catch which type you mean. " if retry else "") + f"Which type of {what} do you want to see?"
    lines = [f"{i}. **{t['code']}**" + (f" - {t['name']}" if t.get("name") else "") for i, t in enumerate(types, 1)]
    return (head + " Reply with the number, the type, or part of its description:\n\n"
            + "\n".join(lines) + "\n\nOr reply **all types** to include every type.")


def type_chips(types: List[Dict[str, str]]) -> List[str]:
    return [t["code"] for t in types[:MAX_CHIPS]] + ["All types"]


def type_in_text(text: str, types: List[Dict[str, str]]) -> Optional[Dict[str, str]]:
    """A type code written in the question itself, e.g. 'show ZQT1 quotes'."""
    for t in types:
        if len(t["code"]) >= 2 and re.search(rf"(?<![A-Za-z0-9_]){re.escape(t['code'])}(?![A-Za-z0-9_])", text or "", re.I):
            return t
    return None


def parse_type_answer(text: str, types: List[Dict[str, str]]):
    """The user's answer to the type question.
    Returns ("all", None), ("type", {code, name}) or None when it is not an answer."""
    t = (text or "").strip()
    if not t or len(t) > 80:
        return None
    if _ALL_RE.search(t) and len(re.findall(r"\w+", t)) <= 5:
        return ("all", None)
    m = re.fullmatch(r"\W*(?:no\.?\s*|number\s*|option\s*|#\s*)?(\d{1,2})\W*", t.lower())
    if m:
        n = int(m.group(1))
        return ("type", types[n - 1]) if 1 <= n <= len(types) else None
    hit = type_in_text(t, types)
    if hit:
        return ("type", hit)
    low = re.sub(r"\s+", " ", t.lower()).strip(" .?!")
    if len(low) >= 3:
        found = [x for x in types if x.get("name") and (low in x["name"].lower() or x["name"].lower() in low)]
        if len(found) == 1:
            return ("type", found[0])
    return None


# ----------------------------------------------------------------------------- wording the answer
def quote_line(q: Dict[str, Any], show_status: bool) -> str:
    parts = [f"**{q.get('SalesQuotation')}**", f"customer {q.get('SoldToParty') or '-'}", sap_date(q.get("CreationDate")),
             money(q.get("TotalNetAmount"), q.get("TransactionCurrency"))]
    status = _STATUS.get(q.get("OverallSDProcessStatus"))
    if show_status and status:
        parts.append(status)
    return "• " + " – ".join(parts)


def _what(req: Dict[str, Any], plural: bool) -> str:
    word = "quotation" + ("s" if plural else "")
    return f"open {word}" if req["open"] else word


def list_message(quotes: List[Dict[str, Any]], total: int, req: Dict[str, Any], filtered_by_user: Optional[str],
                 mine_unfiltered: bool) -> str:
    who = "your " if req["mine"] and filtered_by_user else ""
    shown = len(quotes)
    if req["days"] is None:
        head = f"Here {'are' if shown != 1 else 'is'} {who}{shown} most recent {_what(req, shown != 1)}"
    else:
        head = f"I found {total} {_what(req, total != 1)}{scope_text(req)}"
    if req.get("type_label"):   # NEW
        head += f" of type {req['type_label']}"
    if filtered_by_user:
        head += f" (created by {filtered_by_user})"
    if req["open"]:
        head += " with no sales order created yet"
    text = head + ":\n\n" + "\n".join(quote_line(q, show_status=not req["open"]) for q in quotes)
    if total > shown:
        text += f"\n\n(Showing the newest {shown} of {total}.)"
    if mine_unfiltered:
        text += ("\n\nNote: I couldn't determine your SAP user id, so these are the quotations "
                 "S/4HANA lets you see, not only yours.")
    return text


def detail_message(q: Dict[str, Any], req: Dict[str, Any], mine_unfiltered: bool) -> str:
    """The single newest quotation, in a few lines."""
    head = "Here is your latest" if req["mine"] and not mine_unfiltered else "Here is the latest"
    head += " open quotation" if req["open"] else " quotation"
    if req.get("type_label"):   # NEW
        head += f" of type {req['type_label']}"
    lines = [f"{head}, **{q.get('SalesQuotation')}**:", "",
             f"• Customer: {q.get('SoldToParty') or '-'}",
             f"• Created: {sap_date(q.get('CreationDate'))}" + (f" by {q['CreatedByUser']}" if q.get("CreatedByUser") else ""),
             f"• Quotation type: {q.get('SalesQuotationType') or '-'}",
             f"• Net value: {money(q.get('TotalNetAmount'), q.get('TransactionCurrency'))}",
             f"• Status: {_STATUS.get(q.get('OverallSDProcessStatus'), q.get('OverallSDProcessStatus') or '-')}"]
    if mine_unfiltered:
        lines += ["", "Note: I couldn't determine your SAP user id, so this is the newest quotation "
                      "S/4HANA lets you see, not necessarily yours."]
    return "\n".join(lines)


def empty_message(req: Dict[str, Any], filtered_by_user: Optional[str]) -> str:
    who = f" created by {filtered_by_user}" if filtered_by_user else ""
    tail = " that have no sales order yet" if req["open"] else ""
    kind = f" of type {req['type_label']}" if req.get("type_label") else ""   # NEW
    return f"I couldn't find any {_what(req, True)}{kind}{who}{scope_text(req)}{tail}."
