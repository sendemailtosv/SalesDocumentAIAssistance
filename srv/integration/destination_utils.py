"""
BTP Destination service helper (CAP / Cloud Foundry / Work Zone compatible).

Resolves a destination (default: 'S4HANA') through the SAP BTP Destination service
bound to the application, instead of reading S/4HANA details from env variables.

Flow:
  1. Read the Destination service binding from VCAP_SERVICES (Cloud Foundry) or from
     default-env.json (local runs; same file `cds bind` / `cf env` tooling produces).
  2. Fetch an OAuth token (client credentials) from the binding's XSUAA url.
  3. Call  <uri>/destination-configuration/v1/destinations/<name>
     and return the destinationConfiguration (URL, User, Password, sap-client ...).
  4. If the destination is ProxyType 'OnPremise' (Cloud Connector), requests are routed
     through the BTP Connectivity service proxy (needs a bound 'connectivity' service).
  5. PRINCIPAL PROPAGATION: if the destination has Authentication=PrincipalPropagation, no
     User/Password is used. The logged-in user's JWT is sent to the Connectivity proxy in the
     'SAP-Connectivity-Authentication' header; the Cloud Connector turns it into a short-lived
     certificate for that user, so S/4HANA runs the call as the real end user.
"""
import json
import os
import time
from typing import Any, Dict, Optional

import requests
from requests.adapters import HTTPAdapter

from common.logger_utils import setup_logger  # moved: was "from utils.logger_utils import setup_logger"

logger = setup_logger(__name__)

_CACHE_TTL_SECONDS = 300
_cache: Dict[str, Dict[str, Any]] = {}      # name -> {"ts": float, "cfg": dict}
_token_cache: Dict[str, Dict[str, Any]] = {}  # clientid -> {"exp": float, "token": str}


# --------------------------------------------------------------------------- #
# Service bindings
# --------------------------------------------------------------------------- #
def _load_vcap_services() -> Dict[str, Any]:
    """VCAP_SERVICES from the environment (CF) or default-env.json (local)."""
    raw = os.getenv("VCAP_SERVICES")
    if raw:
        return json.loads(raw)

    srv_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    for base in (os.getcwd(), srv_dir, os.path.dirname(srv_dir)):  # cwd, srv/, project root
        default_env = os.path.join(base, "default-env.json")
        if os.path.exists(default_env):
            with open(default_env, "r", encoding="utf-8") as f:
                return json.load(f).get("VCAP_SERVICES", {})

    return {}


def _get_binding(label: str, required: bool = True) -> Optional[Dict[str, Any]]:
    bindings = _load_vcap_services().get(label) or []
    if not bindings:
        if required:
            raise RuntimeError(
                f"No '{label}' service binding found. Bind the {label} service to the app "
                f"(VCAP_SERVICES) or provide default-env.json for local runs."
            )
        return None
    return bindings[0]["credentials"]


def get_service_credentials(label: str) -> Optional[Dict[str, Any]]:
    """Credentials of the first bound service instance with this label, or None."""
    return _get_binding(label, required=False)


def _get_service_token(credentials: Dict[str, Any]) -> str:
    """OAuth client-credentials token for a service binding (cached until shortly before expiry)."""
    cached = _token_cache.get(credentials["clientid"])
    if cached and cached["exp"] > time.time() + 60:
        return cached["token"]

    response = requests.post(
        f"{credentials['url']}/oauth/token",
        data={"grant_type": "client_credentials"},
        auth=(credentials["clientid"], credentials["clientsecret"]),
        timeout=30,
    )
    response.raise_for_status()
    body = response.json()
    _token_cache[credentials["clientid"]] = {
        "token": body["access_token"],
        "exp": time.time() + int(body.get("expires_in", 3600)),
    }
    return body["access_token"]


# --------------------------------------------------------------------------- #
# Destination lookup
# --------------------------------------------------------------------------- #
def get_destination(name: str) -> Dict[str, Any]:
    """Return the destinationConfiguration dict of the named destination (cached 5 min)."""
    cached = _cache.get(name)
    if cached and time.time() - cached["ts"] < _CACHE_TTL_SECONDS:
        return cached["cfg"]

    credentials = _get_binding("destination")
    token = _get_service_token(credentials)

    logger.info(f"Fetching destination '{name}' from Destination service")
    response = requests.get(
        f"{credentials['uri']}/destination-configuration/v1/destinations/{name}",
        headers={"Authorization": f"Bearer {token}"},
        timeout=30,
    )
    if response.status_code != 200:
        raise RuntimeError(
            f"Could not read destination '{name}': {response.status_code} - {response.text}"
        )

    cfg = response.json().get("destinationConfiguration", {})
    if not cfg.get("URL"):
        raise RuntimeError(f"Destination '{name}' has no URL configured")
    _cache[name] = {"ts": time.time(), "cfg": cfg}
    return cfg


def get_cloud_identity_destination(name: str) -> Dict[str, Any]:
    """NEW: destination config PLUS a ready-to-use Authorization header (not cached - tokens expire).

    Handles BasicAuthentication (User/Password) and OAuth2 destinations (the Destination service returns the
    token in 'authTokens'); NoAuthentication gives an empty header. Returns {"cfg": {...}, "auth_header": {...}}.
    """
    credentials = _get_binding("destination")
    token = _get_service_token(credentials)
    response = requests.get(
        f"{credentials['uri']}/destination-configuration/v1/destinations/{name}",
        headers={"Authorization": f"Bearer {token}"},
        timeout=30,
    )
    if response.status_code != 200:
        raise RuntimeError(f"Could not read destination '{name}': {response.status_code} - {response.text}")
    body = response.json()
    cfg = body.get("destinationConfiguration", {})
    if not cfg.get("URL"):
        raise RuntimeError(f"Destination '{name}' has no URL configured")

    header: Dict[str, str] = {}
    auth_tokens = body.get("authTokens") or []
    if auth_tokens and not auth_tokens[0].get("error"):
        header = {"Authorization": f"{auth_tokens[0].get('type', 'Bearer')} {auth_tokens[0].get('value')}"}
    elif (cfg.get("Authentication") or "").lower() == "basicauthentication" and cfg.get("User"):
        import base64
        raw = f"{cfg['User']}:{cfg.get('Password', '')}".encode()
        header = {"Authorization": "Basic " + base64.b64encode(raw).decode()}
    elif auth_tokens:
        raise RuntimeError(f"Destination '{name}' could not get a token: {auth_tokens[0].get('error')}")
    return {"cfg": cfg, "auth_header": header}


def get_s4hana_connection(name: str, default_client: Optional[str] = None) -> Dict[str, Optional[str]]:
    """
    Map a destination to the values the app previously got from env variables:
      base_url  <- URL
      username  <- User
      password  <- Password
      client    <- 'sap-client' destination property (or URL.headers.sap-client)
    plus proxy_type / location_id for Cloud Connector (OnPremise) destinations.
    """
    cfg = get_destination(name)
    return {
        "base_url": cfg["URL"].rstrip("/"),
        "username": cfg.get("User"),
        "password": cfg.get("Password"),
        "client": cfg.get("sap-client") or cfg.get("URL.headers.sap-client") or default_client,
        "proxy_type": cfg.get("ProxyType", "Internet"),
        "location_id": cfg.get("CloudConnectorLocationId"),
        # NEW: expose the destination's authentication type (BasicAuthentication by default)
        "authentication": cfg.get("Authentication", "BasicAuthentication"),
    }


def is_principal_propagation(conn: Dict[str, Optional[str]]) -> bool:
    """True when the destination uses Authentication=PrincipalPropagation."""
    return (conn.get("authentication") or "").lower() == "principalpropagation"


# --------------------------------------------------------------------------- #
# Cloud Connector (OnPremise) support via the Connectivity service proxy
# --------------------------------------------------------------------------- #
class ConnectivityProxyAdapter(HTTPAdapter):
    """Adds a fresh Connectivity-proxy bearer token to every request sent through the proxy."""

    # --- OLD: no user token support (technical user / Basic only) ---
    # def __init__(self, credentials, location_id=None, **kwargs):
    # --- NEW: optional user_token for principal propagation ---
    def __init__(self, credentials: Dict[str, Any], location_id: Optional[str] = None,
                 user_token: Optional[str] = None, **kwargs):
        self._credentials = credentials
        self._location_id = location_id
        self._user_token = user_token
        super().__init__(**kwargs)

    def add_headers(self, request, **kwargs):
        request.headers["Proxy-Authorization"] = f"Bearer {_get_service_token(self._credentials)}"
        if self._location_id:
            request.headers["SAP-Connectivity-SCC-Location_ID"] = self._location_id
        # NEW: principal propagation - the end user's JWT tells the Cloud Connector WHO to
        # create the certificate for (Proxy-Authorization above identifies the *app*).
        if self._user_token:
            request.headers["SAP-Connectivity-Authentication"] = f"Bearer {self._user_token}"


# --- OLD: def configure_session_for_destination(session, conn) -> None: ---
# --- NEW: user_token added; required for PrincipalPropagation destinations ---
def configure_session_for_destination(session: requests.Session, conn: Dict[str, Optional[str]],
                                      user_token: Optional[str] = None) -> None:
    """Route the session through the Connectivity proxy when the destination is OnPremise.

    For PrincipalPropagation destinations the logged-in user's JWT (user_token) is required.
    """
    is_onpremise = (conn.get("proxy_type") or "").lower() == "onpremise"

    if is_principal_propagation(conn):
        if not is_onpremise:
            # Only Cloud Connector principal propagation is implemented here.
            raise RuntimeError(
                "Destination uses PrincipalPropagation but ProxyType is not 'OnPremise'. "
                "Only Cloud Connector principal propagation is supported."
            )
        if not user_token:
            raise RuntimeError(
                "Destination uses PrincipalPropagation but no user JWT is available. "
                "Call the service through the approuter (logged-in user) with AUTH_REQUIRED=true."
            )

    if not is_onpremise:
        return

    creds = _get_binding("connectivity")
    proxy = f"http://{creds['onpremise_proxy_host']}:{creds['onpremise_proxy_http_port']}"
    session.proxies.update({"http": proxy})
    # --- OLD ---
    # session.mount("http://", ConnectivityProxyAdapter(creds, conn.get("location_id")))
    # --- NEW: pass the user token (only used for PrincipalPropagation) ---
    session.mount(
        "http://",
        ConnectivityProxyAdapter(
            creds,
            conn.get("location_id"),
            user_token=user_token if is_principal_propagation(conn) else None,
        ),
    )
    logger.info(f"Session routed through Connectivity proxy {proxy}")
