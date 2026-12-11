"""
Authentication for the Python service.

The Work Zone (managed) approuter authenticates the user and forwards the user's JWT in the
Authorization header (destination property HTML5.ForwardAuthToken=true). This module validates
that token against the XSUAA service instance bound to the app (sap-xssec) and requires the
scope $XSAPPNAME.User (granted through role collection AIChat_User).

Behaviour:
  * AUTH_REQUIRED=false                      -> no check (explicit opt-out)
  * XSUAA bound (Cloud Foundry)              -> token + scope are enforced
  * XSUAA not bound and running on CF        -> request is refused (fail closed, 503)
  * XSUAA not bound and running locally      -> allowed, with a warning (local development)
"""
import os
from typing import Optional

from fastapi import HTTPException, Request
from sap import xssec

from common.config import Config  # moved: was "from utils.config import Config"
from integration.destination_utils import get_service_credentials  # moved: was "from utils.destination_utils import get_service_credentials"
from common.logger_utils import setup_logger  # moved: was "from utils.logger_utils import setup_logger"

logger = setup_logger(__name__)


def _bearer_token(request: Request) -> Optional[str]:
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    return token if scheme.lower() == "bearer" and token else None


def _describe_token(token: str) -> str:
    """Unverified, non-secret JWT header/claims (kid, iss, aud, cid, zid, jku, scope names) for troubleshooting."""
    import base64
    import json

    def part(i):
        seg = token.split(".")[i]
        return json.loads(base64.urlsafe_b64decode(seg + "=" * (-len(seg) % 4)))

    try:
        h, p = part(0), part(1)
        scopes = [s for s in p.get("scope", []) if not s.startswith("openid")]
        return json.dumps({
            "kid": h.get("kid"), "jku": h.get("jku"), "iss": p.get("iss"), "aud": p.get("aud"),
            "cid": p.get("cid") or p.get("azp"), "zid": p.get("zid"), "grant_type": p.get("grant_type"),
            "scopes": scopes[:10],
        })
    except Exception as ex:  # not a JWT / malformed
        return f"<unreadable: {ex}>"


# --- OLD: def require_auth(request: Request) -> None:  (returned nothing) ---
# --- NEW: returns the user's JWT so the endpoint can forward it to S/4HANA
#     (principal propagation). A dependency return value is used instead of a ContextVar
#     because sync dependencies run in a threadpool and would not share context. ---
def require_auth(request: Request) -> Optional[str]:
    """FastAPI dependency: validate the XSUAA JWT and scope; return the user's JWT (or None)."""
    if not Config.AUTH_REQUIRED:
        return _bearer_token(request)

    credentials = get_service_credentials("xsuaa")
    if credentials is None:
        if os.getenv("VCAP_APPLICATION"):
            logger.error("XSUAA service is not bound - refusing request")
            raise HTTPException(status_code=503, detail="Authentication is not configured")
        logger.warning("No XSUAA binding found (local run) - authentication skipped")
        return _bearer_token(request)

    header = request.headers.get("Authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise HTTPException(status_code=401, detail="Missing bearer token")

    try:
        context = xssec.create_security_context(token, credentials)
    except Exception as e:  # invalid signature / expired / wrong audience ...
        # --- NEW (diagnostics): log NON-secret claims of the rejected token (the token itself is
        #     never logged) to see who issued it and for which audience ---
        logger.warning(f"Token validation failed: {e} | token claims: {_describe_token(token)} "
                       f"| expected xsuaa clientid={credentials.get('clientid')} url={credentials.get('url')}")
        raise HTTPException(status_code=401, detail="Invalid token")

    if not context.check_scope(Config.AUTH_SCOPE):
        logger.warning(f"User {context.get_logon_name()} lacks scope {Config.AUTH_SCOPE}")
        raise HTTPException(status_code=403, detail="Insufficient scope")

    return token
