import os
from dotenv import load_dotenv

load_dotenv()

class Config:
    # SAP Configuration
    # --- OLD (env variables) - replaced by BTP destination lookup ---
    # SAP_BASE_URL = os.getenv("SAP_BASE_URL", "https://your-sap-system.com")
    # SAP_CLIENT = os.getenv("SAP_CLIENT", "800")
    # SAP_USERNAME = os.getenv("SAP_USERNAME")
    # SAP_PASSWORD = os.getenv("SAP_PASSWORD")
    # --- NEW: URL / user / password / client are resolved from this destination
    #     (see integration/destination_utils.py). Client defaults to 100 as before. ---
    # --- OLD: always the BTP destination 'S4HANA' ---
    # SAP_DESTINATION_NAME = "S4HANA"
    # --- NEW: for LOCAL TESTING only. Put  SAP_LOCAL_TEST=true  in srv/.env (never in mta.yaml) and the
    #     app uses destination 'S4HANA_LOCAL_TEST' instead (name overridable with SAP_LOCAL_TEST_DESTINATION).
    #     The switch is ignored on Cloud Foundry (VCAP_APPLICATION is set there), so a deployed app
    #     can never use the test destination by mistake. ---
    SAP_LOCAL_TEST = (os.getenv("SAP_LOCAL_TEST", "false").lower() == "true"
                      and not os.getenv("VCAP_APPLICATION"))
    SAP_DESTINATION_NAME = (os.getenv("SAP_LOCAL_TEST_DESTINATION", "S4HANA_LOCAL_TEST")
                            if SAP_LOCAL_TEST else "S4HANA_SBX")
    SAP_CLIENT_DEFAULT = "100"
    SAP_API_PATH = "/sap/opu/odata/sap/API_SALES_ORDER_SRV"
    # NEW: defaults used when creating sales orders (previously hard-coded in odata_processor.py;
    # the values below are the same as before, now overridable by environment variable).
    # The sales organization is no longer hard-coded: the assistant asks the user for it.
    SAP_DISTRIBUTION_CHANNEL = os.getenv("SAP_DISTRIBUTION_CHANNEL", "10")
    SAP_DIVISION = os.getenv("SAP_DIVISION", "10")
    SAP_SALES_ORDER_TYPE = os.getenv("SAP_SALES_ORDER_TYPE", "ZOR")
    # NEW: the unit of measure of every ordered quantity is always TON (a unit typed by the user is ignored).
    # 'TON' is the SAP unit code used here; if your system uses another code for tons (e.g. 'TO' for metric
    # tons) set the environment variable SAP_ORDER_UNIT instead of changing the code.
    SAP_ORDER_UNIT = os.getenv("SAP_ORDER_UNIT", "TON")
    # NEW: sales organization used when the user does not name one (the assistant no longer asks for it)
    SAP_DEFAULT_SALES_ORG = os.getenv("SAP_DEFAULT_SALES_ORG", "1000")
    # NEW: customer purchase order type (header field CustomerPurchaseOrderType) used when the user gives none
    SAP_DEFAULT_PO_TYPE = os.getenv("SAP_DEFAULT_PO_TYPE", "DE")
    # NEW: order types that MUST be created with reference to a quotation (comma separated)
    SAP_QUOTE_REQUIRED_TYPES = [t.strip().upper() for t in os.getenv("SAP_QUOTE_REQUIRED_TYPES", "ZOR").split(",") if t.strip()]
    # NEW: header fields COPIED from the quotation to the order (comma separated OData property names), e.g. custom
    # fields of the Additional Data B tab such as YY1_OFACommittedDate_SDH. Needed when S/4HANA rejects the order with
    # "... must be populated". The names are the OData properties of API_SALES_QUOTATION_SRV / API_SALES_ORDER_SRV.
    # --- OLD: default "" (no extra fields copied) ---
    # NEW: default = the custom fields of the quotation / order service layers (the technical names are ZZ1_<name>; the
    # API property is the name WITHOUT "ZZ1_", like ZZCDOFA / ZZCDBFA). Values are copied as they are, empty ones are skipped.
    #   ZZCOMM_DK Commission multiplier Deck       ZZCOMM_JS Commission multiplier Joist
    #   ZZCDDLV   Delv comm. date                  ZZTAXEQ   Include tax
    #   BOND0     Job Bond                         ZZRECYCLED Recycled content %
    #   ZZWMRMJ   Remodel job                      ZZTAXST   Tax status
    #   ZZWMOAF   Trigger ord. ack.                ZZWMDPO   Walmart Deck PO
    #   ZZWMJPO   Walmart Joist PO                 ZZWMSN    Walmart store no.
    #   ZZWMDEPT  WM dept no.                      ZZCOMM_GF Commission multiplier Grating Fab
    #   ZZCOMM_GP Commission multiplier Grating Panel
    # Set SAP_QUOTE_COPY_FIELDS to another list to change it (an empty value copies nothing).
    _DEFAULT_COPY_FIELDS = ("ZZCOMM_DK,ZZCOMM_JS,ZZCDDLV,ZZTAXEQ,BOND0,ZZRECYCLED,ZZWMRMJ,ZZTAXST,ZZWMOAF,ZZWMDPO,"
                            "ZZWMJPO,ZZWMSN,ZZWMDEPT,ZZCOMM_GF,ZZCOMM_GP")
    SAP_QUOTE_COPY_FIELDS = [f.strip() for f in os.getenv("SAP_QUOTE_COPY_FIELDS", _DEFAULT_COPY_FIELDS).split(",") if f.strip()]
    # NEW: custom header field "OFA committed date" (Additional Data B tab; mandatory in S/4HANA for these orders).
    # Copied from the quotation when it has a value, otherwise the assistant asks the user for it.
    # Set SAP_OFA_FIELD to an empty value to switch this off.
    SAP_OFA_FIELD = os.getenv("SAP_OFA_FIELD", "ZZCDOFA").strip()
    # NEW: custom header field "BFA committed date" (Additional Data B tab; S/4HANA otherwise rejects the order with
    # "BFA committed date in Add. Data B must be populated"). Same handling as the OFA date: copied from the quotation
    # when it has a value, otherwise the assistant asks the user. Empty value = switched off.
    SAP_BFA_FIELD = os.getenv("SAP_BFA_FIELD", "ZZCDBFA").strip()
    # NEW: custom header field "Delivery committed date" (Delv comm. date, Additional Data B; S/4HANA otherwise rejects
    # the order with "Delivery committed date in Additional Data B must be populated"). Same handling as OFA / BFA.
    SAP_DLV_FIELD = os.getenv("SAP_DLV_FIELD", "ZZCDDLV").strip()
    # NEW: the "direct order" (customer + material + quantity) dialogue is switched OFF in the chat; the backend logic
    # is kept for the future. Set SAP_DIRECT_ORDER_ENABLED=true to offer it again (only for order types that do not
    # require a quotation).
    SAP_DIRECT_ORDER_ENABLED = os.getenv("SAP_DIRECT_ORDER_ENABLED", "false").lower() == "true"
    # NEW: "show my recent orders": how many to list when the user gives no number, and the upper limit
    SAP_RECENT_DEFAULT_COUNT = int(os.getenv("SAP_RECENT_DEFAULT_COUNT", "5"))
    SAP_RECENT_MAX = int(os.getenv("SAP_RECENT_MAX", "50"))
    # NEW: most orders listed together with their items ("item details of each order") - each carries more data
    SAP_RECENT_ITEMS_MAX = int(os.getenv("SAP_RECENT_ITEMS_MAX", "10"))
    # NEW: "my orders" -> the user's SAP id is the IAS loginName, looked up by e-mail through this BTP destination
    # (URL https://<tenant>.accounts.ondemand.com/scim)
    IAS_DESTINATION_NAME = os.getenv("IAS_DESTINATION_NAME", "Identity_Authentication_Connectivity_IDS")
    SAP_QUOTATION_API_PATH = os.getenv("SAP_QUOTATION_API_PATH", "/sap/opu/odata/sap/API_SALES_QUOTATION_SRV")  # NEW: reads quotation items
    # NEW: send ReferenceSDDocument / ReferenceSDDocumentCategory on the order HEADER as well as on the items.
    # Set to "false" to test with item-level references only (if S/4HANA rejects the header reference).
    SAP_QUOTE_HEADER_REFERENCE = os.getenv("SAP_QUOTE_HEADER_REFERENCE", "true").lower() != "false"
    SAP_QUOTATION_CATEGORY = "B"   # SD document category of a quotation (reference category)
    # NEW: "open / unconverted quotations" = no follow-up document (sales order) yet. Judged by the overall
    # processing status of the quotation header (A = not yet processed). OData $filter expression, overridable
    # if your system uses another field, e.g. "OverallSDProcessStatus ne 'C'" to include partly converted ones.
    SAP_QUOTE_OPEN_FILTER = os.getenv("SAP_QUOTE_OPEN_FILTER", "OverallSDProcessStatus eq 'A'")
    # NEW: how many open quotations are listed when the user gives no number (newest first)
    SAP_QUOTE_OPEN_DEFAULT_COUNT = int(os.getenv("SAP_QUOTE_OPEN_DEFAULT_COUNT", "10"))
    # NEW: quotation lists first ask WHICH TYPE of quotation (SalesQuotationType). The types come from the system:
    # entity A_SalesQuotationType of API_SALES_QUOTATION_SRV, only types whose code starts with the prefix (Z*).
    # The description field is detected (a property with Name / Description / Text in its name) unless
    # SAP_QUOTE_TYPE_NAME_FIELD is set. SAP_QUOTE_ASK_TYPE=false switches the question off.
    SAP_QUOTE_ASK_TYPE = os.getenv("SAP_QUOTE_ASK_TYPE", "true").lower() != "false"
    # NEW: fixed list of quotation types offered to the user, "CODE=Description,CODE=Description". When it is not empty
    #      NOTHING is read from S/4HANA for the type question. Set SAP_QUOTE_TYPES= (empty) to read them from the
    #      system again (settings below).
    SAP_QUOTE_TYPES = os.getenv("SAP_QUOTE_TYPES", "ZQT=Quotation,ZQTP=Panel Quotation").strip()
    SAP_QUOTE_TYPE_ENTITY = os.getenv("SAP_QUOTE_TYPE_ENTITY", "A_SalesQuotationType").strip()
    SAP_QUOTE_TYPE_PREFIX = os.getenv("SAP_QUOTE_TYPE_PREFIX", "Z").strip()
    SAP_QUOTE_TYPE_CODE_FIELD = os.getenv("SAP_QUOTE_TYPE_CODE_FIELD", "SalesQuotationType").strip()
    SAP_QUOTE_TYPE_NAME_FIELD = os.getenv("SAP_QUOTE_TYPE_NAME_FIELD", "").strip()

    # --- OLD: direct OpenAI (API key) ---
    # OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
    # OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-3.5-turbo")
    # --- NEW: SAP AI Core / Generative AI Hub. Connection details (URL, client id/secret, token url)
    #     come from the BTP destination below; only the model / deployment is configured here. ---
    # --- NEWER: AI Core is resolved through destination 'aicore' (see integration/aicore_utils.py),
    #     no longer through an 'aicore' service binding ---
    AICORE_DESTINATION_NAME = "aicore"
    # The three values below are the ENVIRONMENT-VARIABLE FALLBACKS: AICORE_MODEL_NAME /
    # AICORE_RESOURCE_GROUP / AICORE_DEPLOYMENT_ID set as URL headers on the 'aicore' destination
    # take precedence; they are used only when the destination does not define them.
    # (Read once at import, i.e. BEFORE aicore_utils exports the resolved values to os.environ,
    # so a removed destination header always falls back to the real environment value.)
    AICORE_MODEL_NAME = os.getenv("AICORE_MODEL_NAME", "gpt-4o-mini")   # model name in your AI Core deployment
    AICORE_DEPLOYMENT_ID = os.getenv("AICORE_DEPLOYMENT_ID")             # optional: pin a deployment
    AICORE_RESOURCE_GROUP = os.getenv("AICORE_RESOURCE_GROUP", "default")
    
    # Security: the /chat endpoint requires a valid XSUAA JWT (forwarded by the Work Zone
    # approuter). Set AUTH_REQUIRED=false only to turn this off explicitly (e.g. troubleshooting).
    AUTH_REQUIRED = os.getenv("AUTH_REQUIRED", "true").lower() != "false"
    AUTH_SCOPE = "$XSAPPNAME.User"

    # Application Configuration
    LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO")
    DEBUG = os.getenv("DEBUG", "False").lower() == "true"