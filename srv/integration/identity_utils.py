"""
Who is the logged-in user in S/4HANA?  ("show MY orders")

The user logs in with SAP Cloud Identity Services (IAS). The JWT we receive carries the e-mail address,
but not the SAP user id (the id S/4HANA stores in CreatedByUser). The IAS 'loginName' is that id, so:

    JWT  -> e-mail  -> IAS SCIM  GET <dest URL>/Users?filter=emails.value eq "<email>"  -> userName

The IAS URL and credentials come from the BTP destination 'Identity_Authentication_Connectivity_IDS'
(URL = https://<tenant>.accounts.ondemand.com/scim). Result is cached per e-mail for one hour.
Every failure returns None (the caller then falls back to its old behaviour) and is logged.
"""
import base64
import json
import time
from typing import Any, Dict, Optional

import requests

from common.config import Config  # moved: was "from utils.config import Config"
from integration.destination_utils import get_cloud_identity_destination  # moved: was "from utils.destination_utils import get_cloud_identity_destination"
from common.logger_utils import setup_logger  # moved: was "from utils.logger_utils import setup_logger"

logger = setup_logger(__name__)

_CACHE_TTL_SECONDS = 3600
_cache: Dict[str, Dict[str, Any]] = {}   # email -> {"ts": float, "login": str | None}


def token_email(token: Optional[str]) -> Optional[str]:
    """E-mail claim of the user's JWT. The token was already validated by require_auth, so its payload is
    only decoded here (no second signature check)."""
    if not token:
        return None
    try:
        seg = token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(seg + "=" * (-len(seg) % 4)))
    except Exception:
        return None
    for key in ("email", "mail"):
        if claims.get(key):
            return str(claims[key]).strip()
    user_name = str(claims.get("user_name") or "")
    return user_name if "@" in user_name else None


def token_display_name(token: Optional[str]) -> Optional[str]:
    """NEW: the user's full name for the greeting: given_name + family_name of the JWT, else 'name', else made from the
    e-mail / login ('first.last@x.com' -> 'First Last'). The token was already validated by require_auth."""
    if not token:
        return None
    try:
        seg = token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(seg + "=" * (-len(seg) % 4)))
    except Exception:
        return None
    full = " ".join(str(claims.get(k) or "").strip() for k in ("given_name", "family_name")).strip()
    if not full:
        full = str(claims.get("name") or "").strip()
    if not full:
        ident = str(claims.get("email") or claims.get("user_name") or "").split("@")[0]
        parts = [p for p in ident.replace("_", ".").replace("-", ".").split(".") if p and not p.isdigit()]
        full = " ".join(p.capitalize() for p in parts)
    return full[:80] or None


def _find_key(node: Any, key: str) -> Optional[str]:
    """First non-empty value of `key` anywhere in a (nested) SCIM resource."""
    if isinstance(node, dict):
        if node.get(key):
            return str(node[key])
        for child in node.values():
            found = _find_key(child, key)
            if found:
                return found
    elif isinstance(node, list):
        for child in node:
            found = _find_key(child, key)
            if found:
                return found
    return None


def _scim_users_url(base_url: str) -> str:
    base = base_url.rstrip("/")
    if base.lower().endswith("/users"):
        return base
    if not base.lower().endswith("/scim"):
        base += "/scim"
    return base + "/Users"


def lookup_login_name(email: str) -> Optional[str]:
    """IAS loginName of the user with this e-mail (upper-case, as SAP stores user ids), or None."""
    key = email.lower()
    cached = _cache.get(key)
    if cached and time.time() - cached["ts"] < _CACHE_TTL_SECONDS:
        return cached["login"]

    login = None
    try:
        dest = get_cloud_identity_destination(Config.IAS_DESTINATION_NAME)
        cfg = dest["cfg"]
        headers = {"Accept": "application/scim+json, application/json", **dest["auth_header"]}
        # requests URL-encodes the filter value (spaces, quotes, '@')
        params = {"filter": 'emails.value eq "' + email.replace('"', '') + '"'}
        response = requests.get(_scim_users_url(cfg["URL"]), params=params, headers=headers, timeout=30)
        if response.status_code != 200:
            logger.error(f"IAS user lookup returned {response.status_code}: {response.text[:300]}")
        else:
            resources = response.json().get("Resources") or []
            if not resources:
                logger.warning("IAS user lookup: no user found for the logged-in e-mail address")
            else:
                if len(resources) > 1:
                    logger.warning(f"IAS user lookup: {len(resources)} users share this e-mail, using the first")
                # --- OLD: 'loginName' first, userName as fallback:
                # value = _find_key(resources[0], "loginName") or resources[0].get("userName")
                # --- NEW: the SAP user id is the SCIM attribute 'userName' of the result ---
                value = resources[0].get("userName")
                login = value.strip().upper() if value else None
    except Exception as e:
        logger.error(f"IAS user lookup failed: {type(e).__name__}: {e}")

    # failures are cached briefly too, so a broken destination does not slow down every message
    _cache[key] = {"ts": time.time() if login else time.time() - _CACHE_TTL_SECONDS + 120, "login": login}
    return login


def sap_user_of(token: Optional[str]) -> Optional[str]:
    """SAP user id (IAS loginName) of the logged-in user, or None when it cannot be determined."""
    email = token_email(token)
    if not email:
        logger.warning("No e-mail claim in the user's token - cannot look up the IAS loginName")
        return None
    return lookup_login_name(email)
