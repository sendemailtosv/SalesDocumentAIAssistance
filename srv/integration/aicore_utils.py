"""
SAP AI Core / Generative AI Hub helper - resolved through a BTP DESTINATION.

The LLM is consumed through the SAP Generative AI Hub (gen-ai-hub-sdk) instead of calling a
third-party provider directly. The AI Core connection details are NOT taken from a service
binding or env variables but from the BTP destination named 'aicore' (Config.AICORE_DESTINATION_NAME),
read through the Destination service exactly like the 'S4HANA' destination.

Expected destination 'aicore' (subaccount level):
    Type                      HTTP
    URL                       AI Core API URL, e.g. https://api.ai.prod.eu-central-1.aws.ml.hana.ondemand.com
                              (the '/v2' suffix is added automatically if missing)
    Proxy Type                Internet
    Authentication            OAuth2ClientCredentials
    Client ID / Client Secret from the AI Core service key
    Token Service URL         <service-key url>/oauth/token
    Additional properties     URL.headers.AICORE_MODEL_NAME     = <model name>      (e.g. gpt-4o-mini)
    (destination URL headers) URL.headers.AICORE_RESOURCE_GROUP = <resource group>  (default 'default')
                              URL.headers.AICORE_DEPLOYMENT_ID  = <deployment id>   (optional)
    Each one falls back to the env variable / Config default of the same name when not set on the destination.

The destination values are exported to the AICORE_* variables the SDK reads (in-process only).
Nothing is hard-coded and no LLM provider key is used.
"""
import os
import threading

from common.config import Config  # moved: was "from utils.config import Config"
from integration.destination_utils import get_destination  # moved: was "from utils.destination_utils import get_destination"
from common.logger_utils import setup_logger  # moved: was "from utils.logger_utils import setup_logger"

logger = setup_logger(__name__)

_lock = threading.Lock()
_configured_for: dict = {}   # snapshot of the destination values already exported


def _dest_attr(cfg: dict, key: str, default=None):
    """Destination URL header attribute 'URL.headers.<key>' (plain '<key>' property also accepted)."""
    return cfg.get(f"URL.headers.{key}") or cfg.get(key) or default


# --- OLD: def configure_aicore_env() -> None:  (model / resource group / deployment id came from
#     env variables only; resource group from 'URL.headers.AI-Resource-Group') ---
# --- NEW: returns the model settings read from the destination URL headers ---
def configure_aicore_env() -> dict:
    """Read destination 'aicore', export AICORE_* for gen-ai-hub-sdk (re-applied if it changes)
    and return {'model_name', 'deployment_id', 'resource_group'} read from its URL header attributes."""
    name = Config.AICORE_DESTINATION_NAME
    cfg = get_destination(name)  # cached 5 min by destination_utils

    base_url = cfg["URL"].rstrip("/")
    if not base_url.endswith("/v2"):
        base_url += "/v2"

    token_url = (cfg.get("tokenServiceURL") or "").rstrip("/")
    client_id = cfg.get("clientId")
    client_secret = cfg.get("clientSecret")
    if not (token_url and client_id and client_secret):
        raise RuntimeError(
            f"Destination '{name}' must use Authentication=OAuth2ClientCredentials with "
            f"Client ID, Client Secret and Token Service URL (AI Core service key values)."
        )
    if not token_url.endswith("/oauth/token"):
        token_url += "/oauth/token"

    # --- OLD: resource_group = cfg.get("AI-Resource-Group") or cfg.get("URL.headers.AI-Resource-Group")
    #                            or Config.AICORE_RESOURCE_GROUP ---
    # --- NEW: URL.headers.AICORE_RESOURCE_GROUP (legacy 'AI-Resource-Group' still honoured) ---
    resource_group = (
        _dest_attr(cfg, "AICORE_RESOURCE_GROUP")
        or _dest_attr(cfg, "AI-Resource-Group")
        or Config.AICORE_RESOURCE_GROUP
    )
    settings = {
        "model_name": _dest_attr(cfg, "AICORE_MODEL_NAME", Config.AICORE_MODEL_NAME),
        "deployment_id": _dest_attr(cfg, "AICORE_DEPLOYMENT_ID", Config.AICORE_DEPLOYMENT_ID),
        "resource_group": resource_group,
    }

    values = {
        "AICORE_AUTH_URL": token_url,
        "AICORE_CLIENT_ID": client_id,
        "AICORE_CLIENT_SECRET": client_secret,
        "AICORE_BASE_URL": base_url,
        "AICORE_RESOURCE_GROUP": resource_group,
    }
    with _lock:
        if values == _configured_for:
            return settings
        os.environ.update(values)
        _configured_for.clear()
        _configured_for.update(values)
    logger.info(
        f"AI Core settings loaded from destination '{name}' (model '{settings['model_name']}', "
        f"resource group '{resource_group}', deployment id '{settings['deployment_id'] or '-'}')"
    )
    return settings


def get_llm():
    """LangChain chat model served by the Generative AI Hub, configured from destination 'aicore'."""
    settings = configure_aicore_env()

    # imported lazily so the app (and /health) starts even if the destination is not ready yet,
    # and AFTER the AICORE_* variables are set (the SDK reads them when the proxy client is created)
    from gen_ai_hub.proxy.core.proxy_clients import get_proxy_client
    from gen_ai_hub.proxy.langchain.openai import ChatOpenAI

    kwargs = {}
    # --- OLD: if Config.AICORE_DEPLOYMENT_ID: kwargs["deployment_id"] = Config.AICORE_DEPLOYMENT_ID ---
    # --- NEW: model / deployment come from the destination URL headers (env as fallback) ---
    if settings["deployment_id"]:  # optional: pin a specific deployment, else resolved by model name
        kwargs["deployment_id"] = settings["deployment_id"]

    return ChatOpenAI(
        proxy_model_name=settings["model_name"],
        proxy_client=get_proxy_client("gen-ai-hub"),
        # --- OLD (BUG): max_tokens=1024  -> AI Core/Azure returned 400 "Unsupported parameter:
        #     'max_tokens' ... Use 'max_completion_tokens' instead" for gpt-5.x, so every call failed
        #     and the chatbot always gave the generic help text. ---
        # max_tokens=1024,
        # --- ATTEMPT 2 (did not help): model_kwargs={"max_completion_tokens": 2048}. The gen-ai-hub-sdk
        #     (gen_ai_hub/proxy/native/openai/clients.py, supports_max_completion_tokens) only recognises
        #     'gpt-4o' and 'o1/o3...' and silently renames max_completion_tokens back to max_tokens for
        #     every other model name, e.g. gpt-5.x. ---
        # --- NEW (FIX): no token limit parameter at all; the model's default output limit applies.
        #     (Replies here are a small JSON object / a short e-mail.) ---
        **kwargs,
    )
