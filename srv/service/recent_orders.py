"""
"Recent orders" requests: understanding the question and wording the answer.

Examples understood (no LLM needed):
    "get me recent sales order details"      -> the latest order, with its items
    "get my recent order"                    -> the latest order created by me
    "get me orders from past 10 days"        -> all orders created in the last 10 days
    "show my last 3 orders" / "orders this week" / "latest orders"

Plain Python (no SAP / LLM calls) so it is easy to unit test.
"""
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from common.config import Config  # moved: was "from utils.config import Config"

_DELIVERY = {"A": "Not yet delivered", "B": "Partially delivered", "C": "Completely delivered"}
_PROCESS = {"A": "Not yet processed", "B": "In process", "C": "Completed"}


# ----------------------------------------------------------------------------- understanding the request
def build_request(days: Optional[int], count: Optional[int], mine: bool, items: bool = False) -> Dict[str, Any]:
    """Normalise days / count / mine into the request the handler uses (applies defaults and limits).
    items=True: every listed order is shown with its item lines (fewer orders, as each carries more data)."""
    if days is not None:
        days = max(0, min(int(days), 365))
    if count is None:
        # a date range lists everything in it (up to a limit); otherwise a handful of the newest
        count = Config.SAP_RECENT_MAX if days is not None else Config.SAP_RECENT_DEFAULT_COUNT
    limit = Config.SAP_RECENT_ITEMS_MAX if items else Config.SAP_RECENT_MAX
    count = max(1, min(int(count), limit))
    return {"days": days, "count": count, "mine": bool(mine), "items": bool(items),
            "details": count == 1 and days is None and not items}


def wants_items(text: str) -> bool:
    """'... with item details', 'items of each order', 'details of all of them'."""
    low = (text or "").lower()
    return bool(re.search(r"\b(line\s+)?items?\b", low) or re.search(r"\bdetails?\s+of\s+(each|every|all)\b", low))


# The scope of the last list is echoed through the conversation context so a follow-up such as
# "get the item details of each of the above orders" knows which orders "above" means.
LIST_FLOW = "recent_list"


def list_context(req: Dict[str, Any]) -> Dict[str, Any]:
    return {"flow": LIST_FLOW, "days": req["days"], "count": req["count"], "mine": req["mine"]}


def request_from_context(raw: Any) -> Optional[Dict[str, Any]]:
    """Scope of the previous list (validated: it comes from the browser), as an 'items' request, or None."""
    if not isinstance(raw, dict) or raw.get("flow") != LIST_FLOW:
        return None
    def num(v):
        return v if isinstance(v, int) and not isinstance(v, bool) else None
    return build_request(num(raw.get("days")), num(raw.get("count")), raw.get("mine") is True, items=True)


def parse_recent_request(text: str) -> Optional[Dict[str, Any]]:
    """Return the request if the message asks for recent / past-N-days orders, else None."""
    low = (text or "").lower()
    if not re.search(r"\borders?\b", low):
        return None
    # creating something, or asking about one specific order number, is not a 'recent orders' question
    if re.search(r"\b(create|place|add|new)\b", low) or re.search(r"\b\d{6,}\b", low):
        return None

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
    m = re.search(r"\b(?:last|latest|recent|newest|top|first)\s+(\d+)\s+(?:sales\s+)?orders?\b", low)
    if m:
        count = int(m.group(1))
    elif days is None and re.search(r"\b(?:recent|latest|last|newest)\s+(?:sales\s+)?order\b", low):
        count = 1                                   # singular: "my recent order"

    recent_word = re.search(r"\b(recent|recently|latest|last|newest|lately)\b", low)
    if days is None and count is None and not recent_word:
        return None
    # "my orders", "orders I created", "what did I order lately" (a standalone 'i' = the user)
    # --- OLD: mine = bool(re.search(r"\b(my|mine|i)\b", low))   ("orders created by me" was not recognised) ---
    mine = bool(re.search(r"\b(my|mine|i)\b", low) or re.search(r"\b(?:by|for)\s+me\b", low))
    return build_request(days, count, mine, items=wants_items(low))


# ----------------------------------------------------------------------------- wording the answer
def sap_date(value: Any) -> str:
    """'/Date(1700000000000)/' (OData V2) or an ISO date -> '04 Dec 2026'."""
    if not value:
        return "-"
    s = str(value)
    m = re.search(r"/Date\((-?\d+)", s)
    try:
        if m:
            return datetime.fromtimestamp(int(m.group(1)) / 1000, tz=timezone.utc).strftime("%d %b %Y")
        return datetime.fromisoformat(s[:10]).strftime("%d %b %Y")
    except (ValueError, OSError):
        return s[:10]


def money(amount: Any, currency: Any = "") -> str:
    try:
        return f"{float(amount):,.2f} {currency or ''}".strip()
    except (TypeError, ValueError):
        return f"{amount or '-'} {currency or ''}".strip()


def _qty(value: Any) -> str:
    try:
        return f"{float(value):g}"
    except (TypeError, ValueError):
        return str(value or "")


def order_line(o: Dict[str, Any]) -> str:
    delivery = _DELIVERY.get(o.get("OverallDeliveryStatus"), "")
    parts = [f"**{o.get('SalesOrder')}**", f"customer {o.get('SoldToParty') or '-'}", sap_date(o.get("CreationDate")),
             money(o.get("TotalNetAmount"), o.get("TransactionCurrency"))]
    if delivery:
        parts.append(delivery.lower())
    return "• " + " – ".join(parts)


def scope_text(req: Dict[str, Any]) -> str:
    days = req["days"]
    if days is None:
        return ""
    if days == 0:
        return " created today"
    return f" created in the past {days} day{'s' if days != 1 else ''}"


def list_message(orders: List[Dict[str, Any]], total: int, req: Dict[str, Any], filtered_by_user: Optional[str],
                 mine_unfiltered: bool) -> str:
    who = "your" if req["mine"] else "the"
    shown = len(orders)
    if req["days"] is None:
        head = f"Here are {who} {shown} most recent sales order{'s' if shown != 1 else ''}"
    else:
        head = f"I found {total} sales order{'s' if total != 1 else ''}{scope_text(req)}"
    if filtered_by_user:
        head += f" (created by {filtered_by_user})"
    if req.get("items"):
        text = head + ", with their items:\n\n" + "\n\n".join(order_with_items(o) for o in orders)
    else:
        text = head + ":\n\n" + "\n".join(order_line(o) for o in orders)
    if total > shown:
        text += f"\n\n(Showing the newest {shown} of {total}.)"
    if mine_unfiltered:
        # --- OLD: "with single sign-on I can't filter by creator ..." (now the IAS loginName is looked up first) ---
        text += ("\n\nNote: I couldn't determine your SAP user id, so these are the orders "
                 "S/4HANA lets you see, not only yours.")
    return text


def empty_message(req: Dict[str, Any], filtered_by_user: Optional[str]) -> str:
    who = f" created by {filtered_by_user}" if filtered_by_user else ""
    if req["days"] is None:
        return f"I couldn't find any sales orders{who}."
    return f"I couldn't find any sales orders{who}{scope_text(req)}."


def reference_text(d: Dict[str, Any]) -> str:
    """'Referenced quotation: 20000123' for an order created with reference to a document, else ''.
    Looks at the header (ReferenceSDDocument) and, if empty there, at the items."""
    items = ((d.get("to_Item") or {}).get("results")) or []
    refs: List[str] = []
    for src in [d] + items:
        ref = (src.get("ReferenceSDDocument") or "").strip()
        if ref and ref.strip("0") and ref not in refs:      # ignore empty / all-zero values
            refs.append(ref)
    if not refs:
        return ""
    is_quote = (d.get("ReferenceSDDocumentCategory") or Config.SAP_QUOTATION_CATEGORY) == Config.SAP_QUOTATION_CATEGORY
    label = "Referenced quotation" if is_quote else "Referenced document"
    return f"{label}: {', '.join(refs)}"


def detail_message(d: Dict[str, Any], mine: bool) -> str:
    """Natural-language details of one order (header + items)."""
    head = "Here is your most recent sales order" if mine else "Here is the most recent sales order"
    lines = [f"{head}, **{d.get('SalesOrder')}**:", "",
             f"• Customer: {d.get('SoldToParty') or '-'}",
             f"• Created: {sap_date(d.get('CreationDate'))}" + (f" by {d['CreatedByUser']}" if d.get("CreatedByUser") else ""),
             f"• Sales organization: {d.get('SalesOrganization') or '-'}",
             f"• Order value: {money(d.get('TotalNetAmount'), d.get('TransactionCurrency'))}",
             f"• Processing status: {_PROCESS.get(d.get('OverallSDProcessStatus'), d.get('OverallSDProcessStatus') or '-')}",
             f"• Delivery status: {_DELIVERY.get(d.get('OverallDeliveryStatus'), d.get('OverallDeliveryStatus') or '-')}"]
    ref = reference_text(d)
    if ref:
        lines.append(f"• {ref}")
    items = ((d.get("to_Item") or {}).get("results")) or []
    if items:
        lines += ["", f"Items ({len(items)}):"] + item_lines(items, d.get("TransactionCurrency"))
    return "\n".join(lines)


def item_lines(items: List[Dict[str, Any]], currency: Any = "", indent: str = "") -> List[str]:
    """One bullet per item (max 10): '10: HR coil – 10 TON – 1,250.50 USD'."""
    out = []
    for it in items[:10]:
        name = it.get("SalesOrderItemText") or it.get("Material") or ""
        line = f"{indent}• {it.get('SalesOrderItem')}: {name} – {_qty(it.get('RequestedQuantity'))} {it.get('RequestedQuantityUnit') or ''}".rstrip()
        if it.get("NetAmount") not in (None, ""):
            line += f" – {money(it.get('NetAmount'), it.get('TransactionCurrency') or currency)}"
        out.append(line)
    if len(items) > 10:
        out.append(f"{indent}…and {len(items) - 10} more.")
    return out


def order_with_items(o: Dict[str, Any]) -> str:
    """An order's summary line followed by its items (orders fetched with $expand=to_Item)."""
    items = ((o.get("to_Item") or {}).get("results")) or []
    lines = [order_line(o)]
    lines += item_lines(items, o.get("TransactionCurrency"), indent="    ") if items else ["    (no items)"]
    return "\n".join(lines)


def since_date(days: int) -> str:
    """OData V2 datetime literal content for 'orders from the last N days' (start of that day, UTC)."""
    return (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT00:00:00")
