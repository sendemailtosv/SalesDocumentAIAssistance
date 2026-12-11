"""
Turns technical failures (HTTP status codes, exception names) into plain-language chat messages.

The user sees an explanation of what went wrong and what to do next; the raw technical text is
kept on a short "Technical detail" line so support can still diagnose the cause.
"""
import re
from typing import Optional

_DETAIL_MAX = 300


def _detail(technical: Optional[str]) -> str:
    text = " ".join(str(technical or "").split())
    if not text:
        return ""
    if len(text) > _DETAIL_MAX:
        text = text[:_DETAIL_MAX] + "…"
    return f"\n\nTechnical detail: {text}"


def _has(text: str, *words: str) -> bool:
    low = text.lower()
    return any(w in low for w in words)


def friendly_sap_error(action: str, status_code: Optional[int], technical: Optional[str]) -> str:
    """Plain-language message for a failed S/4HANA call. `action` e.g. "read order 3000000022"."""
    tech = str(technical or "")
    segment = re.search(r"segment '([^']+)'", tech)
    service = re.search(r"No service found for namespace '[^']*', name '([^']+)'", tech)
    if service:
        # NEW: the OData service itself is not activated in S/4HANA (/IWFND/MAINT_SERVICE)
        why = (f"The S/4HANA service {service.group(1)} is not active, so I can't read the quotation. "
               "Please ask your SAP team to activate it (transaction /IWFND/MAINT_SERVICE).")
    elif status_code == 404 and _has(tech, "was not found", "has no items") and _has(tech, "quotation"):
        why = "I couldn't find that quotation, or it has no items. Please check the quotation number and try again."
    elif status_code == 404 and segment:
        # --- NEW: "Resource not found for segment 'X'" is NOT a wrong order number: S/4HANA's service could not
        #     resolve a part ('X') of the request - a setup / request-content problem ---
        why = (f"S/4HANA's sales order service could not process part of the request ('{segment.group(1)}' was not "
               "found). This is a configuration or request-format problem, not something you typed wrong. "
               "Please contact your SAP support team and give them the technical detail below.")
    elif status_code == 404 and _has(action, "create"):
        why = ("S/4HANA could not find something the order depends on (for example the service or the referenced "
               "document). Please check the details you gave and contact your SAP support team if it continues.")
    elif status_code == 404:
        why = ("S/4HANA has no record of it. Please check the number and try again "
               "(for example, make sure it is a sales order and not a delivery or an invoice).")
    elif status_code == 401:
        why = ("S/4HANA did not accept your sign-in, so I couldn't access the data. "
               "Please sign out and sign in again. If this keeps happening, contact your SAP support team.")
    elif status_code == 403:
        why = ("You don't have permission to do this in S/4HANA. "
               "Please ask your SAP administrator for the required authorization.")
    elif status_code == 400:
        why = ("S/4HANA could not process the request because some of the information is not valid. "
               "Please check the values and try again.")
    elif status_code and 500 <= status_code < 600:
        why = ("S/4HANA ran into a problem while handling the request. "
               "Please try again in a few minutes; if it continues, contact your SAP support team.")
    elif _has(tech, "timeout", "timed out"):
        why = "S/4HANA took too long to respond. Please try again in a moment."
    elif _has(tech, "proxy", "connection", "cloud connector", "connectivity", "unreachable", "refused"):
        why = ("I couldn't reach S/4HANA. The connection through the Cloud Connector may be down. "
               "Please try again later or contact your SAP support team.")
    elif _has(tech, "destination", "principal propagation", "user token", "token"):
        why = ("The connection settings to S/4HANA (destination or sign-in propagation) are not working. "
               "Please contact your BTP administrator.")
    else:
        why = "Something went wrong while talking to S/4HANA. Please try again, or contact support if it continues."
    return f"❌ I wasn't able to {action}. {why}{_detail(tech)}"


def friendly_ai_error(technical: Optional[str]) -> str:
    """Plain-language message for a failed AI Core / language-model call."""
    tech = str(technical or "")
    if _has(tech, "429", "rate limit", "too many requests", "quota"):
        why = "The AI service is busy right now. Please wait a moment and try again."
    elif _has(tech, "401", "403", "unauthorized", "forbidden", "invalid_client", "credentials"):
        why = ("The assistant could not sign in to the AI service. "
               "Please contact your BTP administrator to check the 'aicore' destination.")
    elif _has(tech, "404", "deployment", "model not found", "resource group"):
        why = ("The AI model or deployment could not be found. "
               "Please contact your BTP administrator to check the AI Core model settings.")
    elif _has(tech, "timeout", "timed out", "connection"):
        why = "The AI service did not respond in time. Please try again."
    elif _has(tech, "destination", "aicore"):
        why = "The AI service connection is not configured correctly. Please contact your BTP administrator."
    elif _has(tech, "not valid json", "jsondecode", "json"):
        why = "I couldn't understand the AI service's answer. Please rephrase your question and try again."
    else:
        why = "The AI service is not available right now. Please try again in a moment."
    return f"❌ I couldn't process your request. {why}{_detail(tech)}"


def friendly_generic_error(technical: Optional[str]) -> str:
    """Plain-language message for an unexpected error inside the assistant."""
    return ("❌ Sorry, something unexpected went wrong on my side. "
            f"Please try again; if it continues, contact support.{_detail(technical)}")
