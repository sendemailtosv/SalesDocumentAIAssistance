import requests
import json
import time
from typing import Dict, Any, Optional
from datetime import datetime
from urllib.parse import quote
from service.recent_orders import since_date  # NEW: "orders from the past N days"  # moved: was "from reuse.recent_orders import since_date"
from common.config import Config  # moved: was "from utils.config import Config"
from integration.sap_session import SAPAuth  # renamed from utils.auth_utils (same class, same code)  # moved: was "from utils.sap_session import SAPAuth"
from integration.identity_utils import sap_user_of  # NEW: IAS loginName of the logged-in user  # moved: was "from utils.identity_utils import sap_user_of"
from common.logger_utils import setup_logger  # moved: was "from utils.logger_utils import setup_logger"
from common.data_utils import DataProcessor  # moved: was "from utils.data_utils import DataProcessor"

logger = setup_logger(__name__)

# NEW: quotation types (customizing, the same for every user) are cached for a few minutes per system
_TYPE_CACHE: Dict[str, Any] = {}
_TYPE_CACHE_SECONDS = 600


def _type_description(row: Dict[str, Any], code_field: str) -> str:
    """Description of a quotation type row: the configured field, else the first text property whose name
    contains Name / Description / Text (the real property name is not known in advance)."""
    configured = Config.SAP_QUOTE_TYPE_NAME_FIELD
    if configured:
        return str(row.get(configured) or "").strip()
    texts = [k for k, v in row.items() if k != code_field and not k.startswith(("__", "to_"))
             and isinstance(v, str) and v.strip()]
    for hint in ("name", "description", "text"):
        for k in texts:
            if hint in k.lower():
                return row[k].strip()
    return ""


def _sap_error_text(response) -> str:
    """Readable message from an S/4HANA OData error body (JSON or text), else a short body excerpt."""
    try:
        body = response.json()
        err = body.get("error", {}) if isinstance(body, dict) else {}
        msg = err.get("message")
        if isinstance(msg, dict):
            msg = msg.get("value")
        if msg:
            return f"{msg} (code: {err.get('code', 'n/a')})"
    except ValueError:
        pass
    return (response.text or "").strip()[:300] or response.reason or "no response body"


class SAPService:
    # --- OLD: def __init__(self):  self.auth = SAPAuth() ---
    # --- NEW: user_token enables principal propagation ---
    def __init__(self, user_token: Optional[str] = None):
        self.auth = SAPAuth(user_token)
        # --- OLD (env variable) ---
        # self.base_url = Config.SAP_BASE_URL
        # --- NEW: base URL comes from BTP destination 'S4HANA' (resolved lazily in SAPAuth,
        #     see base_url property below) ---
        self.api_path = Config.SAP_API_PATH
        self.data_processor = DataProcessor()

    @property
    def base_url(self) -> str:
        return self.auth.base_url

    def create_sales_order(self, order_data: Dict[str, Any]) -> Dict[str, Any]:
        """Create sales order with proper cookie session handling"""
        logger.info(f"=== SAP CREATE ORDER START ===")
        logger.info(f"Input order_data: {json.dumps(order_data, indent=2)}")

        try:
            # Step 1: Validate data
            # NEW: order_data["reference_quote"] set => order is created WITH REFERENCE TO A QUOTATION
            #      (items/prices are copied by S/4HANA); otherwise it is a direct order.
            reference_quote = order_data.get("reference_quote")
            if not order_data.get("sales_organization"):
                return {"success": False, "error": "Invalid order data: sales organization is missing"}
            if reference_quote:
                pass  # the quotation supplies customer, material and quantity
            elif not self.data_processor.validate_sales_order_data(order_data):
                return {"success": False, "error": "Invalid order data"}

            # Step 2: Get CSRF token AND establish session cookies
            logger.info("Step 2: Getting CSRF token and establishing session cookies...")
            csrf_token = self.auth.get_csrf_token_and_cookies()
            if not csrf_token:
                return {"success": False, "error": "Failed to get CSRF token and establish session"}

            # Step 3: Create SAP payload
            logger.info("Step 3: Creating SAP payload...")
            # --- OLD: SalesOrganization "1000", channel "10", division "10", type "ZOR" hard-coded ---
            # sap_payload = {"SoldToParty": ..., "SalesOrganization": "1000", "DistributionChannel": "10",
            #                "OrganizationDivision": "10", "SalesOrderType": "ZOR", ...}
            # --- NEW: sales organization comes from the user; the rest from Config ---
            sap_payload = {
                "SalesOrganization": str(order_data["sales_organization"]),
                "DistributionChannel": Config.SAP_DISTRIBUTION_CHANNEL,
                "OrganizationDivision": Config.SAP_DIVISION,
                # --- OLD: "SalesOrderType": Config.SAP_SALES_ORDER_TYPE,  (the type chosen in the chat is now used) ---
                "SalesOrderType": str(order_data.get("order_type") or Config.SAP_SALES_ORDER_TYPE),
                # NEW: customer purchase order type, default DE (Config.SAP_DEFAULT_PO_TYPE)
                "CustomerPurchaseOrderType": str(order_data.get("po_type") or Config.SAP_DEFAULT_PO_TYPE),
                "SalesOrderDate": f"/Date({int(datetime.now().timestamp() * 1000)})/",
            }
            if order_data.get("customer_reference"):   # NEW: optional customer reference (customer PO number)
                sap_payload["PurchaseOrderByCustomer"] = str(order_data["customer_reference"])
            if reference_quote:
                # NEW: with reference to a quotation: header reference, S/4HANA copies the quotation items
                # (the header reference can be switched off with SAP_QUOTE_HEADER_REFERENCE=false, but only when the
                #  items carry the reference - decided below once the quotation's items are known)
                if order_data.get("customer_id"):
                    sap_payload["SoldToParty"] = str(order_data["customer_id"])
                # NEW: the items must reference the quotation items too (ReferenceSDDocument + ReferenceSDDocumentItem),
                # so the quotation's items are read first. If they cannot be read, only the header reference is sent.
                # --- OLD: failures were only logged and the order was sent with the header reference alone
                #     (the user never saw "service API_SALES_QUOTATION_SRV not active"). ---
                # --- NEW: stop and tell the user why the quotation could not be read ---
                q_items, q_failure = self.get_quotation_items(str(reference_quote))
                if q_failure:
                    return q_failure
                if q_items:
                    sap_payload["to_Item"] = {"results": [{
                        "SalesOrderItem": it["item"],
                        "ReferenceSDDocument": str(reference_quote),
                        "ReferenceSDDocumentItem": it["item"],
                        "Material": it["material"],
                        "RequestedQuantity": it["quantity"],
                        # --- OLD: "RequestedQuantityUnit": Config.SAP_ORDER_UNIT,   # always TON ---
                        # --- NEW: the quotation's own unit; the configured default only if the quotation has none ---
                        "RequestedQuantityUnit": it["unit"] or Config.SAP_ORDER_UNIT,
                    } for it in q_items]}
                # NEW: copy configured header fields (e.g. the custom 'OFA committed date' of Additional Data B)
                # --- OLD: ... + ([Config.SAP_OFA_FIELD] if Config.SAP_OFA_FIELD else []) ---
                # NEW: the BFA committed date is copied as well
                copy_fields = list(dict.fromkeys(Config.SAP_QUOTE_COPY_FIELDS + [f for f in (Config.SAP_OFA_FIELD, Config.SAP_BFA_FIELD, Config.SAP_DLV_FIELD) if f]))
                if copy_fields:
                    copied = self.get_quotation_fields(str(reference_quote), copy_fields)
                    sap_payload.update(copied)
                    logger.info(f"Fields copied from quotation {reference_quote}: {list(copied)}")
                # NEW: an OFA committed date given by the user wins over the quotation's
                if Config.SAP_OFA_FIELD and order_data.get("ofa_date"):
                    sap_payload[Config.SAP_OFA_FIELD] = order_data["ofa_date"]
                # NEW: same for the BFA committed date
                if Config.SAP_BFA_FIELD and order_data.get("bfa_date"):
                    sap_payload[Config.SAP_BFA_FIELD] = order_data["bfa_date"]
                # NEW: and for the delivery committed date
                if Config.SAP_DLV_FIELD and order_data.get("dlv_date"):
                    sap_payload[Config.SAP_DLV_FIELD] = order_data["dlv_date"]
                # NEW: optional custom fields typed by the user win over the quotation's values. A yes/no answer is
                # turned into true/false when the quotation's own value for that field is a boolean, else X / empty.
                for api, text_value in (order_data.get("extra_fields") or {}).items():
                    sample = sap_payload.get(api)
                    low = text_value.strip().lower()
                    if low in ("yes", "y", "true", "x", "on") or low in ("no", "n", "false", "off"):
                        flag = low in ("yes", "y", "true", "x", "on")
                        sap_payload[api] = flag if isinstance(sample, bool) else ("X" if flag else "")
                    else:
                        sap_payload[api] = text_value
                if Config.SAP_QUOTE_HEADER_REFERENCE or not q_items:
                    sap_payload["ReferenceSDDocument"] = str(reference_quote)
                    sap_payload["ReferenceSDDocumentCategory"] = Config.SAP_QUOTATION_CATEGORY
            else:
                sap_payload["SoldToParty"] = str(order_data["customer_id"])
                sap_payload["to_Item"] = {
                    "results": [{
                        "SalesOrderItem": "10",
                        "Material": str(order_data["material_code"]),
                        "RequestedQuantity": str(order_data["quantity"]),
                        # --- OLD: order_data.get("unit") or "PC" ---
                        # --- NEW: always TON (Config.SAP_ORDER_UNIT), whatever unit was passed in ---
                        "RequestedQuantityUnit": Config.SAP_ORDER_UNIT
                    }]
                }

            logger.info(f"SAP Payload: {json.dumps(sap_payload, indent=2)}")

            # Step 4: Make request using established session
            url = f"{self.base_url}{self.api_path}/A_SalesOrder"
            logger.info(f"Step 4: Making request to: {url}")

            response = self.auth.make_sap_request(url, sap_payload)

            # Step 5: Process response
            logger.info(f"Response Status: {response.status_code}")
            logger.info(f"Response Body: {response.text}")

            if response.status_code in [200, 201]:
                try:
                    result = response.json()
                    sales_order_id = result.get("d", {}).get("SalesOrder", "Unknown")

                    return {
                        "success": True,
                        "sales_order_id": sales_order_id,
                        "message": f"Order {sales_order_id} created successfully",
                        "data": result
                    }
                except json.JSONDecodeError:
                    return {
                        "success": True,
                        "sales_order_id": "Created",
                        "message": "Order created successfully",
                        "raw_response": response.text
                    }
            else:
                # --- OLD: "error": f"SAP API error: {status}" and cookies echoed back in 'details' ---
                # --- NEW: status code + SAP's own message (so the chat can explain it); no cookies returned ---
                sap_msg = _sap_error_text(response)
                logger.error(f"S/4HANA returned {response.status_code} on create: {sap_msg}")
                return {
                    "success": False,
                    "status_code": response.status_code,
                    "error": f"S/4HANA returned HTTP {response.status_code}: {sap_msg}",
                    "details": {"response_body": response.text[:2000]}
                }

        except Exception as e:
            logger.error(f"Error creating sales order: {type(e).__name__}: {e}")
            return {"success": False, "error": f"{type(e).__name__}: {e}"}
        finally:
            logger.info("=== SAP CREATE ORDER END ===")

    def get_sales_order(self, sales_order_id: str) -> Dict[str, Any]:
        """Get sales order details"""
        try:
            headers = self.auth.get_basic_auth_header()
            url = f"{self.base_url}{self.api_path}/A_SalesOrder('{sales_order_id}')?$expand=to_Item"

            response = self.auth.session.get(url, headers=headers, timeout=30)

            if response.status_code == 200:
                return {"success": True, "data": response.json()}
            else:
                # --- OLD: every non-200 was reported as "Order not found: <status>" ---
                # return {"success": False, "error": f"Order not found: {response.status_code}",
                #         "details": response.text}
                # --- NEW: real HTTP status + SAP error message; 404 is the only real "not found" ---
                sap_msg = _sap_error_text(response)
                logger.error(f"S/4HANA returned {response.status_code} for order {sales_order_id}: {sap_msg}")
                return {
                    "success": False,
                    "status_code": response.status_code,
                    "error": f"S/4HANA returned HTTP {response.status_code}: {sap_msg}",
                    "details": response.text[:2000]
                }

        except Exception as e:
            # --- OLD: return {"success": False, "error": str(e)} (type lost, e.g. proxy / destination errors) ---
            # --- NEW: include exception type so connection / destination / auth problems are recognisable ---
            logger.error(f"Error getting sales order: {type(e).__name__}: {e}")
            return {"success": False, "error": f"{type(e).__name__}: {e}"}

    def get_quotation_items(self, quote_id: str):
        """Items of a quotation: returns (items, failure). items = [{item, material, unit, quantity}] from
        API_SALES_QUOTATION_SRV; failure = None, or a {success False, status_code, error} dict explaining why they
        could not be read (service not active, quotation not found, no items, ...) so the caller can tell the user."""
        try:
            url = (f"{self.base_url}{Config.SAP_QUOTATION_API_PATH}/A_SalesQuotation('{quote_id.replace(chr(39), '')}')/to_Item"
                   "?$select=SalesQuotationItem,Material,RequestedQuantity,RequestedQuantityUnit")
            response = self.auth.session.get(url, headers=self.auth.get_basic_auth_header(), timeout=60)
            if response.status_code != 200:
                sap_msg = _sap_error_text(response)
                logger.error(f"Could not read quotation {quote_id} items: HTTP {response.status_code} {sap_msg}")
                if response.status_code == 404 and "no service found" not in sap_msg.lower():
                    sap_msg = f"Quotation {quote_id} was not found. {sap_msg}"
                return [], {"success": False, "status_code": response.status_code,
                            "error": f"S/4HANA returned HTTP {response.status_code}: {sap_msg}"}
            items = [{"item": r.get("SalesQuotationItem"), "material": r.get("Material"),
                      "unit": (r.get("RequestedQuantityUnit") or "").strip() or None,   # unit as stored on the quotation
                      "quantity": f"{float(r.get('RequestedQuantity') or 1):g}"}   # "10.000" -> "10", "100" -> "100"
                     for r in response.json().get("d", {}).get("results", [])]
            items = [i for i in items if i["item"] and i["material"]]
            if not items:
                return [], {"success": False, "status_code": 404,
                            "error": f"Quotation {quote_id} has no items (or was not found)"}
            return items, None
        except Exception as e:
            logger.error(f"Could not read quotation {quote_id} items: {type(e).__name__}: {e}")
            return [], {"success": False, "error": f"{type(e).__name__}: {e}"}

    def get_quotation_fields(self, quote_id: str, fields: list) -> Dict[str, Any]:
        """Values of the given header fields of a quotation ({} if unreadable). Used to copy custom fields."""
        try:
            url = (f"{self.base_url}{Config.SAP_QUOTATION_API_PATH}/A_SalesQuotation('{quote_id.replace(chr(39), '')}')"
                   "?$select=" + quote(",".join(fields), safe=","))
            response = self.auth.session.get(url, headers=self.auth.get_basic_auth_header(), timeout=60)
            if response.status_code != 200:
                logger.error(f"Could not read fields {fields} of quotation {quote_id}: HTTP {response.status_code} "
                             f"{_sap_error_text(response)}")
                # NEW: one unknown field fails the whole read: try the fields one by one so the others still work
                if len(fields) > 1:
                    merged = {}
                    for one in fields:
                        merged.update(self.get_quotation_fields(quote_id, [one]))
                    return merged
                return {}
            d = response.json().get("d", {})
            return {f: d[f] for f in fields if d.get(f) not in (None, "")}
        except Exception as e:
            logger.error(f"Could not read fields of quotation {quote_id}: {type(e).__name__}: {e}")
            return {}

    def get_quotation_customer(self, quote_id: str) -> Optional[str]:
        """Sold-to party of a quotation (the default customer of an order created from it), or None."""
        try:
            url = (f"{self.base_url}{Config.SAP_QUOTATION_API_PATH}/A_SalesQuotation('{quote_id.replace(chr(39), '')}')"
                   "?$select=SoldToParty")
            response = self.auth.session.get(url, headers=self.auth.get_basic_auth_header(), timeout=60)
            if response.status_code != 200:
                logger.warning(f"Could not read the customer of quotation {quote_id}: HTTP {response.status_code}")
                return None
            return (response.json().get("d", {}).get("SoldToParty") or "").strip() or None
        except Exception as e:
            logger.warning(f"Could not read the customer of quotation {quote_id}: {type(e).__name__}: {e}")
            return None

    def my_sap_user(self) -> Optional[str]:
        """SAP user whose orders are 'my orders': the destination's technical user (Basic authentication).
        With principal propagation the SAP user name is not known here (it is mapped by the Cloud
        Connector), so no creator filter is applied (None) - S/4HANA's own authorizations apply."""
        # --- NEW: first the logged-in person's own SAP id = IAS loginName (looked up by e-mail via destination
        #     'Identity_Authentication_Connectivity_IDS'); the old behaviour below is the fallback ---
        login = sap_user_of(self.auth.user_token)
        if login:
            return login
        if self.auth.principal_propagation:
            return None
        return (self.auth.username or "").strip().upper() or None

    def get_recent_sales_orders(self, days: Optional[int] = None, count: int = 5,
                                created_by: Optional[str] = None, items: bool = False) -> Dict[str, Any]:
        """Newest sales orders: the last `count`, optionally only those created in the last `days` days
        and/or by `created_by`. Returns {success, orders, total} (total = all matches, before $top)."""
        try:
            count = max(1, min(int(count), Config.SAP_RECENT_MAX))
            filters = []
            if days is not None:
                filters.append(f"CreationDate ge datetime'{since_date(int(days))}'")
            if created_by:
                filters.append("CreatedByUser eq '" + created_by.replace("'", "''") + "'")
            select = ("SalesOrder,SalesOrderType,SoldToParty,CreationDate,CreatedByUser,TotalNetAmount,"
                      "TransactionCurrency,OverallSDProcessStatus,OverallDeliveryStatus")
            query = [
                "$select=" + select,
                "$orderby=" + quote("CreationDate desc,SalesOrder desc"),
                f"$top={count}",
                "$inlinecount=allpages",
            ]
            if items:   # NEW: items of every order in the same call
                query[0] += ",to_Item"
                query.append("$expand=to_Item")
            if filters:
                query.append("$filter=" + quote(" and ".join(filters), safe="'(),=:"))
            url = f"{self.base_url}{self.api_path}/A_SalesOrder?" + "&".join(query)
            logger.info(f"Recent orders query: {url}")

            response = self.auth.session.get(url, headers=self.auth.get_basic_auth_header(), timeout=60)
            if response.status_code != 200:
                sap_msg = _sap_error_text(response)
                logger.error(f"S/4HANA returned {response.status_code} for recent orders: {sap_msg}")
                return {"success": False, "status_code": response.status_code,
                        "error": f"S/4HANA returned HTTP {response.status_code}: {sap_msg}",
                        "details": response.text[:2000]}
            d = response.json().get("d", {})
            orders = d.get("results", [])
            try:
                total = int(d.get("__count", len(orders)))
            except (TypeError, ValueError):
                total = len(orders)
            return {"success": True, "orders": orders, "total": total}
        except Exception as e:
            logger.error(f"Error getting recent sales orders: {type(e).__name__}: {e}")
            return {"success": False, "error": f"{type(e).__name__}: {e}"}

    # --- OLD: def get_recent_quotations(self, days=None, count=5, created_by=None, open_only=False) ---
    # --- NEW: + quote_type = only quotations of this SalesQuotationType (chosen by the user from the system's types) ---
    def get_recent_quotations(self, days: Optional[int] = None, count: int = 5, created_by: Optional[str] = None,
                              open_only: bool = False, quote_type: Optional[str] = None) -> Dict[str, Any]:
        """NEW: newest quotations (API_SALES_QUOTATION_SRV), optionally only those created in the last `days` days,
        by `created_by`, and/or still open (no follow-up document yet: Config.SAP_QUOTE_OPEN_FILTER).
        Returns {success, quotations, total} (total = all matches, before $top)."""
        try:
            count = max(1, min(int(count), Config.SAP_RECENT_MAX))
            filters = []
            if open_only and Config.SAP_QUOTE_OPEN_FILTER:
                filters.append(f"({Config.SAP_QUOTE_OPEN_FILTER})")
            if days is not None:
                filters.append(f"CreationDate ge datetime'{since_date(int(days))}'")
            if created_by:
                filters.append("CreatedByUser eq '" + created_by.replace("'", "''") + "'")
            if quote_type:   # NEW: the code always comes from the system's own type list (never typed by the user)
                filters.append("SalesQuotationType eq '" + quote_type.replace("'", "''") + "'")
            select = ("SalesQuotation,SalesQuotationType,SoldToParty,CreationDate,CreatedByUser,TotalNetAmount,"
                      "TransactionCurrency,OverallSDProcessStatus")
            query = [
                "$select=" + select,
                "$orderby=" + quote("CreationDate desc,SalesQuotation desc"),
                f"$top={count}",
                "$inlinecount=allpages",
            ]
            if filters:
                query.append("$filter=" + quote(" and ".join(filters), safe="'(),=:"))
            url = f"{self.base_url}{Config.SAP_QUOTATION_API_PATH}/A_SalesQuotation?" + "&".join(query)
            logger.info(f"Recent quotations query: {url}")

            response = self.auth.session.get(url, headers=self.auth.get_basic_auth_header(), timeout=60)
            if response.status_code != 200:
                sap_msg = _sap_error_text(response)
                logger.error(f"S/4HANA returned {response.status_code} for recent quotations: {sap_msg}")
                return {"success": False, "status_code": response.status_code,
                        "error": f"S/4HANA returned HTTP {response.status_code}: {sap_msg}",
                        "details": response.text[:2000]}
            d = response.json().get("d", {})
            quotations = d.get("results", [])
            try:
                total = int(d.get("__count", len(quotations)))
            except (TypeError, ValueError):
                total = len(quotations)
            return {"success": True, "quotations": quotations, "total": total}
        except Exception as e:
            logger.error(f"Error getting recent quotations: {type(e).__name__}: {e}")
            return {"success": False, "error": f"{type(e).__name__}: {e}"}

    def get_quotation_types(self) -> Dict[str, Any]:
        """NEW: the quotation types of the system whose code starts with Config.SAP_QUOTE_TYPE_PREFIX (Z*), with
        their descriptions: entity Config.SAP_QUOTE_TYPE_ENTITY of API_SALES_QUOTATION_SRV.
        Returns {success, types: [{"code", "name"}, ...]} sorted by code (cached for 10 minutes)."""
        # NEW: fixed list from configuration (SAP_QUOTE_TYPES): no call to S/4HANA
        fixed = []
        for part in (Config.SAP_QUOTE_TYPES or "").split(","):
            code, _, name = part.partition("=")
            if code.strip():
                fixed.append({"code": code.strip().upper(), "name": name.strip()})
        if fixed:
            return {"success": True, "types": sorted(fixed, key=lambda t: t["code"]), "reason": ""}
        try:
            hit = _TYPE_CACHE.get(self.base_url)
            if hit and time.time() - hit[0] < _TYPE_CACHE_SECONDS:
                return hit[1]
            code_field, prefix = Config.SAP_QUOTE_TYPE_CODE_FIELD, Config.SAP_QUOTE_TYPE_PREFIX
            base = f"{self.base_url}{Config.SAP_QUOTATION_API_PATH}/{Config.SAP_QUOTE_TYPE_ENTITY}?$top=500"
            urls = []
            if prefix:   # let S/4HANA filter first; if it cannot, read all and filter here
                urls.append(base + "&$filter=" + quote(f"startswith({code_field},'{prefix.replace(chr(39), chr(39) * 2)}')",
                                                      safe="'(),=:"))
            urls.append(base)
            response = None
            for url in urls:
                logger.info(f"Quotation types query: {url}")
                response = self.auth.session.get(url, headers=self.auth.get_basic_auth_header(), timeout=60)
                if response.status_code == 200:
                    break
            if response is None or response.status_code != 200:
                sap_msg = _sap_error_text(response) if response is not None else "no response"
                logger.error(f"S/4HANA returned {getattr(response, 'status_code', '-')} for quotation types: {sap_msg}")
                return {"success": False, "status_code": getattr(response, "status_code", None),
                        "error": f"S/4HANA returned HTTP {getattr(response, 'status_code', '-')}: {sap_msg}"}
            rows = response.json().get("d", {}).get("results", [])
            types: Dict[str, str] = {}
            for row in rows:
                code = str(row.get(code_field) or "").strip()
                if code and code.upper().startswith(prefix.upper()) and code not in types:
                    types[code] = _type_description(row, code_field)
            result = [{"code": c, "name": types[c]} for c in sorted(types)]
            # NEW: when nothing usable was found, say why (shown to the user and logged), instead of silently skipping the question
            reason = ""
            if not result:
                keys = sorted(rows[0].keys())[:15] if rows else []
                if not rows:
                    reason = f"the entity {Config.SAP_QUOTE_TYPE_ENTITY} returned no entries"
                elif not any(code_field in row for row in rows):
                    reason = f"the entity has no field {code_field} (its fields: {', '.join(keys)})"
                else:
                    reason = f"none of its {len(rows)} entries has a type code starting with {prefix}"
                logger.warning(f"No quotation type could be offered: {reason}")
            outcome = {"success": True, "types": result, "reason": reason}
            _TYPE_CACHE[self.base_url] = (time.time(), outcome)
            return outcome
        except Exception as e:
            logger.error(f"Error getting quotation types: {type(e).__name__}: {e}")
            return {"success": False, "error": f"{type(e).__name__}: {e}"}

    # --- REMOVED: get_material_price (only returned a fixed mock price) ---