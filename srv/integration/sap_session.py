import base64
import requests
from typing import Dict, Optional
from common.config import Config  # moved: was "from utils.config import Config"
from integration.destination_utils import (  # moved: was "from utils.destination_utils import ("
    get_s4hana_connection,
    configure_session_for_destination,
    is_principal_propagation,
)
from common.logger_utils import setup_logger  # moved: was "from utils.logger_utils import setup_logger"
import json

logger = setup_logger(__name__)

class SAPAuth:
    # --- OLD: def __init__(self): ---
    # --- NEW: user_token = logged-in user's JWT, needed for PrincipalPropagation destinations.
    #     SAPAuth (and its session/cookies/CSRF token) is created PER REQUEST, so one user's
    #     SAP session is never reused for another user. ---
    def __init__(self, user_token: Optional[str] = None):
        self.user_token = user_token
        # --- OLD (env variables) ---
        # self.username = Config.SAP_USERNAME
        # self.password = Config.SAP_PASSWORD
        # self.client = Config.SAP_CLIENT
        # self.base_url = Config.SAP_BASE_URL
        # --- NEW: fetched from BTP destination 'S4HANA' (lazily, see properties below,
        #     so the app starts even if the destination is not reachable yet) ---
        self._conn: Optional[Dict[str, Optional[str]]] = None
        self.session = requests.Session()
        self.csrf_token = None

    def _destination(self) -> Dict[str, Optional[str]]:
        """Resolve the S/4HANA destination once (the Destination service call itself is cached).

        Name = Config.SAP_DESTINATION_NAME: 'S4HANA', or 'S4HANA_LOCAL_TEST' when SAP_LOCAL_TEST=true locally."""
        if self._conn is None:
            conn = get_s4hana_connection(Config.SAP_DESTINATION_NAME, Config.SAP_CLIENT_DEFAULT)
            # --- OLD: configure_session_for_destination(self.session, conn) ---
            # --- NEW: also pass the user token (principal propagation via Cloud Connector) ---
            configure_session_for_destination(self.session, conn, self.user_token)
            self._conn = conn
        return self._conn

    @property
    def username(self) -> Optional[str]:
        return self._destination()["username"]

    @property
    def password(self) -> Optional[str]:
        return self._destination()["password"]

    @property
    def client(self) -> Optional[str]:
        return self._destination()["client"]

    @property
    def base_url(self) -> str:
        return self._destination()["base_url"]

    @property
    def principal_propagation(self) -> bool:
        return is_principal_propagation(self._destination())

    def _authorization_header(self) -> Dict[str, str]:
        """Authorization header for SAP.

        BasicAuthentication  -> Basic user:password from the destination.
        PrincipalPropagation -> NO Authorization header: the Cloud Connector authenticates the
                                user with the certificate it generates from the forwarded JWT.
        """
        if self.principal_propagation:
            return {}
        encoded = base64.b64encode(f"{self.username}:{self.password}".encode()).decode()
        return {"Authorization": f"Basic {encoded}"}

    def get_basic_auth_header(self) -> Dict[str, str]:
        """Generate authentication headers for SAP (Basic, or none for principal propagation)"""
        # --- OLD: always Basic ---
        # credentials = f"{self.username}:{self.password}"
        # encoded_credentials = base64.b64encode(credentials.encode()).decode()
        # return {"Authorization": f"Basic {encoded_credentials}", ...
        # --- NEW: Authorization header depends on destination auth type ---
        return {
            **self._authorization_header(),
            "Content-Type": "application/json",
            "Accept": "application/json",
            "sap-client": self.client,
            "Cache-Control": "no-cache",
            "Connection": "keep-alive"
        }
    
    def get_csrf_token_and_cookies(self) -> Optional[str]:
        """Get CSRF token and establish session cookies like Postman"""
        try:
            # Clear any existing cookies
            self.session.cookies.clear()
            
            # --- OLD: always Basic ---
            # headers = {
            #     "Authorization": f"Basic {base64.b64encode(f'{self.username}:{self.password}'.encode()).decode()}",
            # --- NEW: Basic, or none for principal propagation ---
            headers = {
                **self._authorization_header(),
                "x-csrf-token": "fetch",
                "Accept": "application/json",
                "sap-client": self.client
            }
            
            logger.info("Getting CSRF token and establishing session...")
            response = self.session.get(
                f"{self.base_url}{Config.SAP_API_PATH}",
                headers=headers,
                timeout=30
            )
            
            logger.info(f"CSRF response status: {response.status_code}")
            logger.info(f"CSRF response headers: {dict(response.headers)}")
            logger.info(f"Session cookies after CSRF: {dict(self.session.cookies)}")
            
            if response.status_code in [200, 404]:
                csrf_token = response.headers.get("x-csrf-token")
                if csrf_token:
                    self.csrf_token = csrf_token
                    logger.info(f"✅ CSRF token obtained: {csrf_token[:10]}...")
                    logger.info(f"✅ Session cookies established: {len(self.session.cookies)} cookies")
                    
                    # Log cookie details
                    for cookie in self.session.cookies:
                        logger.info(f"Cookie: {cookie.name}={cookie.value[:50]}...")
                    
                    return csrf_token
                else:
                    logger.error("CSRF token not found in response headers")
                    return None
            else:
                logger.error(f"Failed to get CSRF token: {response.status_code} - {response.text}")
                return None
                
        except Exception as e:
            logger.error(f"Error getting CSRF token: {str(e)}")
            return None
    
    def make_sap_request(self, url: str, payload: dict) -> requests.Response:
        """Make SAP request using established session and cookies"""
        if not self.csrf_token:
            raise Exception("CSRF token not available. Call get_csrf_token_and_cookies first.")
        
        # Use minimal headers like Postman - let requests handle cookies automatically
        headers = {
            "x-csrf-token": self.csrf_token,
            "Content-Type": "application/json",
            "Accept": "application/json",
            # --- OLD: "Authorization": f"Basic {...}" (always Basic) ---
            # --- NEW: Basic, or none for principal propagation ---
            **self._authorization_header(),
        }
        
        logger.info("Making SAP request with established session...")
        logger.info(f"Using {len(self.session.cookies)} session cookies")
        logger.info(f"Request headers: {json.dumps({k: v for k, v in headers.items() if k != 'Authorization'}, indent=2)}")
        
        # Let the session handle cookies automatically
        response = self.session.post(
            url,
            headers=headers,
            json=payload,
            timeout=120000
        )
        
        return response
    