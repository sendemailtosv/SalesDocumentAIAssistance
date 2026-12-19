# Sales Order AI Assistant - Project Documentation

Project folder: `sales-assis-dest_aicore`  |  MTA id: `sales-assist-dest-aicore`  |  Documented build: **1.3.6**

> The diagrams use [Mermaid](https://mermaid.js.org). They render in GitHub / GitLab, and in VS Code with the
> "Markdown Preview Mermaid Support" extension. Section 6.1 also has a plain-text diagram.

---

## 1. What the project does

A chat assistant, embedded in **SAP Build Work Zone**, that talks to **S/4HANA** on behalf of the signed-in user:

| Capability | Example message |
|---|---|
| Create a sales order **with reference to a quotation** | "Create a sales order" -> asks for the quotation number |
| Show recent orders, with or without item details | "get me orders from past 10 days", "item details of each of the above orders" |
| Show "my" orders | "get my recent order" |
| **Fetch a quotation and create the order in one sentence** (NEW): the newest (open) quotation is fetched, then the user is asked to confirm | "fetch the recent open quote and create an order for it" -> (type question) -> quotation shown -> "Shall I create a sales order from quotation 2000123456?" -> "yes" starts the normal create-order dialogue |
| List quotations (latest, N, mine, open = no sales order yet). **Asks which type first**: the types starting with Z and their descriptions are read from S/4HANA | "show my open quotes" -> "Which type of open quotations?" -> "2" or "ZQT1" or "all types" |
| Check an order's status / details (incl. referenced quotation) | "check status of order 3000000030" |

Defaults: order type `ZOR`, purchase order type `DE`, sales organization `1000`, unit `TON`, customer taken from the
quotation, customer reference optional, OFA committed date (`ZZCDOFA`) BFA committed date (`ZZCDBFA`) and delivery committed date (`ZZCDDLV`) taken from the quotation or asked.

A natural-language language model (SAP AI Core / Generative AI Hub) is used **only to understand free text**; all
business rules (what to ask next, defaults, validation) are plain Python.

---

## 2. Architecture

```mermaid
flowchart LR
    U["User browser<br/>SAP Build Work Zone"] -->|"sign in"| IASP["SAP Cloud Identity Services (IAS)<br/>identity proxy + AUTHORIZATION<br/>roles / groups assigned here"]
    IASP -->|"federated login<br/>SAML / OIDC"| ENTRA["Azure Entra ID<br/>AUTHENTICATION<br/>password, MFA"]
    U --> AR["Managed approuter<br/>xs-app.json"]
    AR -->|"route /chat<br/>destination srv-api<br/>OAuth2UserTokenExchange"| API["Python FastAPI app<br/>Cloud Foundry<br/>main.py"]
    AR -->|"other routes"| H5["HTML5 App Repository<br/>UI5 app"]

    subgraph BTP["SAP BTP services bound to the Python app"]
        XS["XSUAA<br/>token validation"]
        DS["Destination service"]
        CN["Connectivity service<br/>proxy"]
    end

    API --> XS
    API --> DS
    DS -.->|"destination aicore"| AIC["SAP AI Core<br/>Generative AI Hub<br/>LLM deployment"]
    DS -.->|"destination S4HANA"| S4["S/4HANA OData<br/>API_SALES_ORDER_SRV<br/>API_SALES_QUOTATION_SRV"]
    DS -.->|"destination Identity_Authentication_Connectivity_IDS"| IAS["SAP Cloud Identity Services<br/>SCIM /scim/Users"]
    API -->|"if ProxyType OnPremise"| CN --> CC["Cloud Connector"] --> S4
    API -->|"gen-ai-hub-sdk<br/>OAuth client credentials"| AIC
    API -->|"requests"| IAS
```

BTP services and resources (from `mta.yaml`):

| Resource | Service / plan | Purpose |
|---|---|---|
| `sales-assist-dest-aicore-xsuaa` | xsuaa / application | Scope `$XSAPPNAME.User`, role collection `AIChat_User` (assigned to users through IAS); validates the user's JWT. Trusts IAS, not Entra ID directly |
| `sales-assist-dest-aicore-destination` | destination / lite | Holds the `srv-api` destination; read by the backend for `S4HANA`, `aicore`, IAS |
| `sales-assist-dest-aicore-connectivity` | connectivity / lite | Proxy to the Cloud Connector for `OnPremise` destinations |
| `sales-assist-dest-aicore-html5-repo-host` | html5-apps-repo / app-host | Stores the UI5 app for the managed approuter |

---

## 3. Repository structure

```
sales-assis-dest_aicore/
  mta.yaml                    MTA descriptor (modules, services, srv-api destination, timeout 120000 ms)
  xs-security.json            XSUAA scope and role collection
  DEPLOYMENT.md               Destination / deployment instructions
  ENABLE_CUSTOM_FIELDS.md     How to expose custom fields (OFA date) in the APIs
  PROJECT_DOCUMENTATION.md    This file
  mta_archives/               Built *.mtar files (latest 1.3.6)
  app/aichat/                 UI5 front end
    webapp/Component.js, manifest.json, xs-app.json
    webapp/view/Main.view.xml
    webapp/controller/Main.controller.js
    webapp/css/style.css
    _backup_old_ui/           Previous UI (kept for reference)
  srv/                        Python back end (FastAPI)
    main.py                   HTTP entry point
    security/                 Authentication: JWT validation with XSUAA (require_auth)
    service/                  Service layer: chat orchestration, order flow, recent orders / quotations, error texts
    integration/              Integration layer: S/4HANA OData, SAP session, destinations, AI Core, IAS lookup
    common/                   Shared: config, logging, data helpers
    model/entities.py         Pydantic models
    pyproject.toml            Dependencies (requirements.txt only points at it)
    Procfile                  uvicorn main:app
```

---

## 4. Python libraries and where they are used

Declared in `srv/pyproject.toml`:

| Library | Version rule | Purpose | Used in |
|---|---|---|---|
| `fastapi` | 0.115.14 | HTTP API (`/chat`, `/health`, `/`), dependency injection, CORS | `main.py`, `security/security_utils.py` |
| `uvicorn` | 0.34.3 | ASGI server (`uvicorn main:app`) | `Procfile`, `mta.yaml` command, `main.py` (local run) |
| `pydantic` | 2.* | Request / response models | `main.py`, `model/entities.py` |
| `requests` | latest | All outgoing HTTP: Destination service, S/4HANA OData, IAS SCIM, XSUAA token | `integration/destination_utils.py`, `integration/sap_session.py`, `integration/odata_processor.py`, `integration/identity_utils.py` |
| `requests.adapters.HTTPAdapter` | (part of requests) | Adds Connectivity-proxy headers to every on-premise call | `integration/destination_utils.py` |
| `python-dotenv` | latest | Reads a local `.env` | `common/config.py` |
| `sap-xssec` | >=4.5,<5 | Validates the XSUAA JWT and checks the scope | `security/security_utils.py` (`from sap import xssec`) |
| `generative-ai-hub-sdk[all]` | >=4.0 | SAP Generative AI Hub client: `get_proxy_client`, LangChain `ChatOpenAI` that routes to AI Core | `integration/aicore_utils.py` |
| `langchain-core` | >=0.3,<2 | `ChatPromptTemplate`, `JsonOutputParser`, the `prompt \| llm \| parser` chain | `integration/llm_utils.py` |
| Python standard library | - | `json`, `os`, `re`, `time`, `threading`, `base64`, `logging`, `datetime`, `calendar`, `urllib.parse`, `typing` | most files |

Front end: **SAPUI5/OpenUI5** (min 1.120; libraries `sap.m`, `sap.f`, `sap.ui.core`), jQuery `$.ajax` for the call
to `/chat`; build tools `@ui5/cli` and `@sap/ux-ui5-tooling`.

Build tools: `mbt` (MTA build), Cloud Foundry CLI (`cf deploy`).

---

## 5. Python files - responsibilities

### `srv/main.py`
FastAPI app. `POST /chat` (a plain `def`, so FastAPI runs it in a thread pool and `/health` stays responsive),
`GET /health` (returns the configured unit), `GET /`. Builds one `ChatbotService(user_token)` per request.

### `srv/api/` - entry-point security

| File | Responsibility | Uses |
|---|---|---|
| `security_utils.py` | `require_auth` dependency: validates the JWT with the XSUAA binding, checks scope, returns the token | `sap-xssec`, `fastapi` |

### `srv/service/` - service layer (business logic)

| File | Responsibility | Key functions | Uses |
|---|---|---|---|
| `chatbot_service.py` | Orchestrator. Decides what the message means and which handler runs | `process_message`, `_route`, `handle_recent_orders`, `handle_recent_quotations`, `_continue_quote_type_pick`, `handle_create_sales_order`, `_continue_create_flow`, `_check_quotation`, `_submit_order`, `handle_check_order_status` | all modules below |
| `order_flow.py` | Pure-Python dialogue state for creating an order: fields, defaults, parsing, summary, next question | `new_context`, `clean_context`, `merge_entities`, `parse_field`, `next_step`, `summary`, `missing_fields`, date helpers | `common.config` |
| `recent_orders.py` | Understands "recent orders" phrases without the LLM; formats results | `parse_recent_request`, `build_request`, `wants_items`, `list_message`, `detail_message`, `reference_text` | `common.config` |
| `recent_quotes.py` | Understands "latest / N / my / open (unconverted) quotations" phrases without the LLM; formats results. Open = no sales order yet, by `SAP_QUOTE_OPEN_FILTER` (default `OverallSDProcessStatus eq 'A'`) | `parse_quote_request`, `build_request`, `list_message`, `detail_message`, `type_question`, `parse_type_answer`, `type_in_text`, `pick_context` | `recent_orders`, `common.config` |
| `nlp_processor.py` | Thin wrapper: creates an `LLMExtractor` and extracts intent and entities | `extract_sales_order_details` | `llm_utils` |

`error_messages.py` is also in this folder: Turns HTTP / SAP / AI errors into plain-language messages.

### `srv/integration/` - integration layer (S/4HANA, AI Core, IAS, destinations)

| File | Responsibility | Key functions | Uses |
|---|---|---|---|
| `odata_processor.py` | The only module that talks to S/4HANA OData | `create_sales_order`, `get_sales_order`, `get_recent_sales_orders`, `get_quotation_types`, `get_quotation_items`, `get_quotation_customer`, `get_quotation_fields`, `my_sap_user` | `requests`, `sap_session`, `identity_utils` |

| File | Responsibility | Uses |
|---|---|---|
| `destination_utils.py` | Reads VCAP_SERVICES, gets service tokens, reads destinations (`get_destination`, `get_cloud_identity_destination`), builds the Connectivity-proxy session | `requests` |
| `sap_session.py` (`SAPAuth`) | Per-request S/4HANA session: resolves destination `S4HANA`, builds auth header (Basic or none for principal propagation), fetches the CSRF token, performs POSTs | `requests`, `destination_utils` |
| `aicore_utils.py` | Reads destination `aicore`, exports `AICORE_*` variables, returns the LangChain chat model | `generative-ai-hub-sdk`, `destination_utils` |
| `llm_utils.py` (`LLMExtractor`) | The two prompts: extract intent / entities (JSON), and write the order-status text | `langchain-core`, `aicore_utils` |
| `identity_utils.py` | Finds the user's SAP id: JWT e-mail -> IAS SCIM -> `userName` | `requests`, `destination_utils` |

### `srv/common/` - shared helpers

| File | Responsibility | Uses |
|---|---|---|
| `config.py` | All settings and defaults (environment overridable) | `python-dotenv` |
| `data_utils.py` | Small helpers (date format, order data validation) | `re` |
| `logger_utils.py` | Console logger | `logging` |

### `srv/model/`

| File | Responsibility | Uses |
|---|---|---|
| `model/entities.py` | `ChatbotResponse` (message, data, context, suggestions) and other models | `pydantic` |

### UI (`app/aichat/webapp/`)
`Main.view.xml` (page, scrollable chat, prompt box), `Main.controller.js` (chat bubbles, sends `{message, context}`
to `chat`, keeps the returned `context`, shows chips and the typing indicator), `css/style.css` (Nucor-style bubbles). The right side panel "What I can do" (in `Main.view.xml`) lists what the assistant can do, with clickable examples that are sent as messages (`onExample`); it collapses to a narrow strip with the arrow button or the hint button in the page header (`onToggleHelp`).

---

## 6. End-to-end execution: request to response

### 6.1 Overview (plain text)

```
 Browser (UI5 Main.controller.js)  POST chat  {message, context}
        |
        v
 Managed approuter (Work Zone)     user already signed in: Entra ID (authentication) via IAS proxy (roles);
        |                          route ^/chat -> destination
        |                          sales-assist-dest-aicore-srv-api  (OAuth2UserTokenExchange, timeout 120 s)
        v
 FastAPI  main.py  POST /chat      Depends(require_auth)  -> sap-xssec validates JWT + scope
        |
        v
 ChatbotService.process_message(message, context)
        |
        +-- context = unfinished order?  ----------------------------> _continue_create_flow
        +-- recent-orders wording?  (regex, NO AI call) ------------> handle_recent_orders
        +-- otherwise: LLM extracts intent + entities (AI Core) ----> _route
                                    |
        +---------------------------+-------------------+
        v                           v                   v
 create_sales_order        check_order_status    list_recent_orders / help text
        |                           |                   |
        v                           v                   v
 odata_processor.py  ----> destination S4HANA ----> S/4HANA OData (via Cloud Connector if OnPremise)
        |
        v
 ChatbotResponse {message, data, context, suggestions}  ->  JSON  ->  UI renders bubble + chips
```

### 6.2 Sequence of one chat request

```mermaid
sequenceDiagram
    autonumber
    participant UI as UI5 app (browser)
    participant AR as Managed approuter
    participant API as FastAPI /chat (main.py)
    participant XS as XSUAA (sap-xssec)
    participant CS as ChatbotService
    participant DS as Destination service
    participant AI as SAP AI Core (LLM)
    participant S4 as S/4HANA OData
    participant IAS as IAS SCIM

    UI->>AR: POST chat {message, context}
    AR->>API: POST /chat + user token (destination srv-api, OAuth2UserTokenExchange)
    API->>XS: validate JWT, check scope User (require_auth)
    XS-->>API: ok
    API->>CS: ChatbotService(user_token).process_message()
    alt order flow already running (context)
        CS->>CS: _continue_create_flow (order_flow.py)
    else recent-orders wording
        CS->>CS: recent_orders.parse_recent_request (no AI)
    else anything else
        CS->>DS: get destination aicore (aicore_utils)
        DS-->>CS: URL, client id/secret, model name
        CS->>AI: chain prompt, LLM, JSON parser (intent + entities)
        AI-->>CS: JSON
    end
    opt S/4HANA data needed
        CS->>DS: get destination S4HANA (destination_utils)
        DS-->>CS: URL, auth type, sap-client
        CS->>S4: OData calls (CSRF fetch, GET, POST) via Connectivity proxy if OnPremise
        S4-->>CS: JSON
    end
    opt "my orders"
        CS->>DS: get destination Identity_Authentication_Connectivity_IDS
        CS->>IAS: GET scim/Users?filter=emails.value eq email
        IAS-->>CS: userName
    end
    opt order status text
        CS->>AI: LLM writes the status message
    end
    CS-->>API: ChatbotResponse
    API-->>AR: JSON {response, data, context, suggestions}
    AR-->>UI: JSON
    UI->>UI: render bubble, store context, show chips
```

### 6.3 Detailed steps

| # | Step | Code | External call |
|---|---|---|---|
| 1 | User types a message; the controller posts `{message, context}` to the relative URL `chat` | `Main.controller.js` `_send` | - |
| 2 | Managed approuter matches route `^/chat(.*)$`. The user signed in earlier: Work Zone redirects to SAP Cloud Identity Services (IAS, the identity proxy), which federates the login to **Azure Entra ID** (authentication: password, MFA). IAS then supplies the **authorization** (roles / groups assigned to the user, mapped to role collection `AIChat_User`) | `webapp/xs-app.json` | IAS -> Entra ID, XSUAA |
| 3 | Approuter calls destination `sales-assist-dest-aicore-srv-api`, exchanges the user token for one valid for this app's XSUAA (OAuth2UserTokenExchange), waits up to 120 s | `mta.yaml` | Destination service |
| 4 | FastAPI receives `POST /chat`; `require_auth` validates signature, audience, expiry, and scope `$XSAPPNAME.User` | `security_utils.py` | XSUAA keys (sap-xssec) |
| 5 | `ChatbotService(user_token)` creates a per-request `SAPService` / `SAPAuth` and a lazy `LLMExtractor` | `chatbot_service.py` | - |
| 6 | **Routing** (section 6.4) | `process_message` | - |
| 7a | If the AI is needed: read destination `aicore`, export `AICORE_*`, build `ChatOpenAI` from the Gen-AI-Hub SDK, run the prompt chain | `aicore_utils.py`, `llm_utils.py` | Destination service -> AI Core token -> AI Core deployment |
| 7b | If S/4HANA data is needed: read destination `S4HANA`, route through Connectivity proxy (OnPremise), fetch a CSRF token, call OData | `destination_utils.py`, `sap_session.py`, `odata_processor.py` | Destination service -> Connectivity -> Cloud Connector -> S/4HANA |
| 7c | If "my orders": find the user's SAP id (cached 1 hour) | `identity_utils.py` | Destination service -> IAS SCIM |
| 8 | Handler builds a `ChatbotResponse` (text, optional `data`, new `context`, quick-reply `suggestions`) | `chatbot_service.py` | - |
| 9 | FastAPI returns JSON `{response, success, data, error, context, suggestions}` | `main.py` | - |
| 10 | UI renders the bubble, saves `context` for the next message, shows chips, scrolls, focuses the prompt box | `Main.controller.js` | - |

### 6.4 Routing decision in `process_message`

```mermaid
flowchart TD
    A["POST /chat message + context"] --> B{"valid order-flow context?<br/>order_flow.clean_context"}
    B -->|yes| C["_continue_create_flow"]
    B -->|no| D{"recent-orders wording?<br/>parse_recent_request (regex)"}
    D -->|yes| R["handle_recent_orders"]
    D -->|no| E{"asks for item details and a list was just shown?<br/>wants_items + context scope"}
    E -->|yes| R
    E -->|no| F["LLM call 1: extract intent + entities<br/>nlp_processor / llm_utils"]
    F --> G{"intent"}
    G -->|create_sales_order| H["handle_create_sales_order"]
    G -->|check_order_status| I["handle_check_order_status"]
    G -->|list_recent_orders| R
    G -->|"unknown (but quotation or 2 order fields given)"| H
    G -->|other| J["help text + chips"]
```

### 6.5 Create order (with reference to a quotation)

```mermaid
stateDiagram-v2
    [*] --> AskQuotation: "create a sales order"
    AskQuotation --> CheckQuote: quotation number given
    CheckQuote --> Stopped: service inactive / quotation missing / no items
    Stopped --> CheckQuote: "try again" or a new number
    CheckQuote --> AskOFA: quotation has no OFA committed date
    CheckQuote --> Confirm: date found on quotation
    AskOFA --> Confirm: valid date typed
    Confirm --> Confirm: change a value (org, order type, PO type, customer reference, OFA date)
    Confirm --> Submit: yes or try again
    Submit --> Confirm: S/4HANA error (draft kept)
    Submit --> Done: sales order created
    Done --> [*]
    Confirm --> [*]: cancel
```

S/4HANA calls made, in order:

| When | Call | Destination |
|---|---|---|
| Quotation number entered | `GET API_SALES_QUOTATION_SRV/A_SalesQuotation('<q>')/to_Item` (items) | S4HANA |
| same | `GET .../A_SalesQuotation('<q>')?$select=SoldToParty` (default customer) | S4HANA |
| same | `GET .../A_SalesQuotation('<q>')?$select=ZZCDOFA` (OFA date) `$select=ZZCDBFA` (BFA date) and `$select=ZZCDDLV` (delivery date) | S4HANA |
| User confirms | the three reads above again (items, copy fields) | S4HANA |
| same | `GET API_SALES_ORDER_SRV` with `x-csrf-token: fetch` | S4HANA |
| same | `POST API_SALES_ORDER_SRV/A_SalesOrder` (payload below) | S4HANA |
| After success | `GET A_SalesOrder('<id>')?$expand=to_Item` (read back what was saved) | S4HANA |

Payload sent (header and one item per quotation item):
```
SalesOrderType (ZOR), SalesOrganization (1000), DistributionChannel, OrganizationDivision, SalesOrderDate,
CustomerPurchaseOrderType (DE), SoldToParty (customer given, else quotation's), PurchaseOrderByCustomer (optional),
ReferenceSDDocument + ReferenceSDDocumentCategory "B", ZZCDOFA (OFA committed date), ZZCDBFA (BFA committed date), ZZCDDLV (delivery committed date),
to_Item.results[]: SalesOrderItem, ReferenceSDDocument, ReferenceSDDocumentItem, Material,
                   RequestedQuantity, RequestedQuantityUnit (the quotation's unit, else TON)
```

### 6.6 Recent orders

`handle_recent_orders` -> `GET A_SalesOrder?$select=...&$orderby=CreationDate desc,SalesOrder desc&$top=N&$inlinecount=allpages&$filter=...`
(`$expand=to_Item` when item details are requested). "My" orders add `CreatedByUser eq '<id>'`, where the id is the IAS
`userName` found by `identity_utils.py`; if it cannot be found, the old behaviour applies (destination user, or no
filter) and the reply says so. A single latest order also triggers `GET A_SalesOrder('<id>')?$expand=to_Item`.

### 6.6a Quotation lists and the type question

`handle_recent_quotations` serves "latest quote", "5 quotes", "my quotes" and "open quotes" (no sales order yet, by `SAP_QUOTE_OPEN_FILTER`). No AI call is used.

**Chained request (NEW, 1.3.8):** a sentence such as "fetch the recent open quote and create an order for it" is recognised by `recent_quotes.parse_chained` (a quotation word in the first part, "create / place ... order" in the second part referring back with "it / that / from it", and no quotation number given). The newest matching quotation is read (count 1; the quotation-type question is asked first as usual and the chained flag is kept in the context), shown, and the assistant asks "Shall I create a sales order from quotation X?". The offered number travels in the context (`offer`, digits only, checked on return). "yes" starts the create-order dialogue for that quotation (the usual checks of the quotation and the questions for missing fields follow); "no" ends it. Sentences with a quotation number, or without a back-reference, are not treated as chained and behave as before.
**Every quotation list first asks which type of quotation is meant** (`SAP_QUOTE_ASK_TYPE=false` switches this off):

| Step | What happens | Call |
|---|---|---|
| 1 | The wording is recognised (`recent_quotes.parse_quote_request`). | none |
| 2 | The quotation types come from the fixed list in `SAP_QUOTE_TYPES` (default `ZQT=Quotation,ZQTP=Panel Quotation`); nothing is read from S/4HANA for this. (If `SAP_QUOTE_TYPES` is set empty, they are read from `A_SalesQuotationType` as before.) | configuration only |
| 3 | The assistant lists the types and asks which one. The context is `quote_type_pick`; the chips are the type codes and "All types". | none |
| 4 | The user answers with the number, the code, part of the description, or "all types". A type code written in the question ("latest ZQT1 quote") skips the question. | the types are read again |
| 5 | The list is read with the chosen type added to the filter. | `GET .../A_SalesQuotation?...&$filter=(open filter) and SalesQuotationType eq 'ZQT1'` |

Special cases: no `Z` type in the system, or only one -> no question (the single type is used and shown); the types cannot be read -> the list is shown for every type with a note;
an answer that is really a new question is handled as a new question; "repeat" runs the original question again, not the answer.
The type code in the filter always comes from the system's own list, never from text typed by the user or echoed by the browser.
The description property of the entity is detected (first text property with Name, Description or Text in its name); set `SAP_QUOTE_TYPE_NAME_FIELD` if the wrong one is shown.
Descriptions are shown as the entity returns them (in one language); if the entity has no description, only the code is shown.

### 6.7 Check order status

`handle_check_order_status` -> `GET A_SalesOrder('<id>')?$expand=to_Item` -> **LLM call 2** writes the status text ->
the referenced quotation line is appended in Python.

---

## 7. AI models called

| Item | Value |
|---|---|
| Platform | SAP AI Core, **Generative AI Hub** (no third-party key, no service binding) |
| Client | `gen_ai_hub.proxy.langchain.openai.ChatOpenAI` + `get_proxy_client("gen-ai-hub")` |
| Model | Set on destination `aicore`, additional property `URL.headers.AICORE_MODEL_NAME`; fallback `AICORE_MODEL_NAME` env / default `gpt-4o-mini`. **The model actually in use is whatever that property says** - check the destination |
| Deployment / resource group | `URL.headers.AICORE_DEPLOYMENT_ID` (optional), `URL.headers.AICORE_RESOURCE_GROUP` (default `default`) |
| Authentication | Destination `aicore`: `OAuth2ClientCredentials` (client id / secret / token URL from the AI Core service key). No API key anywhere in the code |
| Token limit | None sent (an earlier `max_tokens` setting made some models fail) |

Two call sites, both in `integration/llm_utils.py`:

| # | Function | Purpose | Input | Output |
|---|---|---|---|---|
| 1 | `extract_sales_order_details` | Understand free text | The user message plus a hint about the question being answered | JSON `{intent, entities{customer_id, material_code, quantity, order_id, sales_organization, quote_id, purchase_order_type, order_type, customer_reference, ofa_date, days, count, mine ...}}` parsed by `JsonOutputParser` |
| 2 | `order_status_human_readable` | Write the order-status message | The order header / items from S/4HANA | Plain text (written like a short e-mail) |

**When the AI is NOT called** (faster, cheaper): recent-orders phrases (regex), item-detail follow-ups, simple one-word
answers while an order is being collected (customer, quotation number, date), yes / no / cancel / "try again".

Intents the model can return: `create_sales_order`, `check_order_status`, `list_recent_orders`, `unknown`.

---

## 8. Destinations and services called

| Destination / service | Type, authentication | Created where | Called from | When |
|---|---|---|---|---|
| `sales-assist-dest-aicore-srv-api` | HTTP, `OAuth2UserTokenExchange` (via XSUAA key), timeout 120000 ms | `mta.yaml` (destination-content module) | Managed approuter | Every `/chat` request |
| `sales_assist_dest_aicore_html_repo_host` | HTML5 app host | `mta.yaml` | Work Zone | Loading the UI |
| `S4HANA` | HTTP, `BasicAuthentication` **or** `PrincipalPropagation` (OnPremise), property `sap-client` | BTP cockpit (subaccount) | `destination_utils.get_s4hana_connection` -> `SAPAuth` | Every S/4HANA call |
| `aicore` | HTTP, `OAuth2ClientCredentials`, URL headers for model / resource group / deployment | BTP cockpit | `aicore_utils.configure_aicore_env` | First AI call, then cached 5 min |
| `Identity_Authentication_Connectivity_IDS` | HTTP, URL `https://<tenant>.accounts.ondemand.com/scim`, Basic or OAuth | BTP cockpit | `identity_utils.lookup_login_name` | "my orders" (result cached 1 hour) |
| Destination service API | `GET <uri>/destination-configuration/v1/destinations/<name>` | bound service | `destination_utils` | Reads each destination above (cached 5 min, except the IAS one which also returns auth tokens) |
| XSUAA | client credentials for the destination binding; JWT validation for users | bound service | `destination_utils._get_service_token`, `security_utils` | Token fetch, every request |
| Connectivity service | proxy host / port + token | bound service | `destination_utils.configure_session_for_destination` | S4HANA only when ProxyType is OnPremise; for principal propagation the user's JWT is sent in `SAP-Connectivity-Authentication` |

---

## 9. Conversation state (the `context` object)

The back end is stateless. The unfinished-order state travels in a small JSON `context` that the UI sends back with
every message; `order_flow.clean_context` never trusts it (allowed keys and lengths only).

```
{"flow": "create_order", "mode": "quote", "awaiting": "quote_id|ofa_date|confirm|...",
 "draft": {"quote_id", "customer_id", "customer_reference", "order_type", "purchase_order_type",
           "sales_organization", "ofa_date", "quote_customer", "quote_ofa", ...}}

{"flow": "recent_list", "days": 10, "count": 5, "mine": true}      # lets "item details of the above orders" work

{"flow": "quote_type_pick", "days": null, "count": 10, "mine": false, "open": true}   # waiting for the quotation type; the types
                                                                    # are read again from S/4HANA on the answer (never trusted from here)
```

---

## 10. Configuration (`srv/common/config.py`, environment overridable unless noted)

| Setting | Default | Meaning |
|---|---|---|
| `SAP_DESTINATION_NAME` / `SAP_CLIENT_DEFAULT` / `SAP_API_PATH` | `S4HANA` / `100` / `/sap/opu/odata/sap/API_SALES_ORDER_SRV` | fixed in code |
| `SAP_QUOTATION_API_PATH` | `/sap/opu/odata/sap/API_SALES_QUOTATION_SRV` | quotation service |
| `SAP_SALES_ORDER_TYPE` | `ZOR` | default order type |
| `SAP_DEFAULT_PO_TYPE` | `DE` | customer purchase order type |
| `SAP_DEFAULT_SALES_ORG` | `1000` | used when none is given |
| `SAP_DISTRIBUTION_CHANNEL` / `SAP_DIVISION` | `10` / `10` | sales area parts |
| `SAP_ORDER_UNIT` | `TON` | unit for direct orders and the fallback for quotation items |
| `SAP_QUOTE_REQUIRED_TYPES` | `ZOR` | order types that need a quotation |
| `SAP_DIRECT_ORDER_ENABLED` | `false` | turns the direct (no quotation) dialogue back on |
| `SAP_QUOTE_HEADER_REFERENCE` | `true` | also send the reference on the order header |
| `SAP_OFA_FIELD` | `ZZCDOFA` | custom OFA date field (empty = off) |
| `SAP_DLV_FIELD` | `ZZCDDLV` | delivery committed date (Delv comm. date, Additional Data B; S/4HANA rejects the order without it). Copied from the quotation, else asked (empty = off) |
| `SAP_BFA_FIELD` | `ZZCDBFA` | custom BFA committed date field (Additional Data B; S/4HANA rejects the order without it). Copied from the quotation, else asked (empty = off) |
| `SAP_QUOTE_COPY_FIELDS` | the 15 custom fields below | header fields copied as they are from the quotation to the order (empty values skipped; they are not asked from the user) |

**The user can give or change these fields while the order is created** (the three required dates have their own questions). At any step of a quotation order, and at the confirm step, a message such as `Walmart store no. 123, tax status X` or `include tax yes` is understood by plain rules (no AI call): a field is recognised by its description, its API property (`ZZWMSN=123`) or a short phrase (`store no`). The value is what follows up to the next field, a comma or a semicolon. At the confirm step the UI also shows these fields as a **collapsible form** under the summary (panel "Optional order fields (n of 14 filled)"): one input per field, filled with the quotation's value (marked "from quotation") or empty. The user changes or adds values and presses **Apply**, or leaves it alone. The panel is **hidden by default**; its arrow opens and hides it. Apply sends only the changed values as `API_FIELD=value; ...` (the chat shows readable labels). The form comes in the `form` property of the `/chat` response (`title`, `note`, `fields[{key,label,value,source}]`). The summary lists the values, and they replace the quotation's value on the order. A yes/no answer is sent as `true`/`false` when the quotation's value for that field is a boolean, otherwise as `X` or empty. The fields offered are those in `SAP_QUOTE_COPY_FIELDS`. Orders are only created, not changed afterwards, so nothing here updates an existing order.

Custom header fields copied by default (technical name `ZZ1_<name>` in S/4HANA, API property = name without `ZZ1_`):

| API property | Description | API property | Description |
|---|---|---|---|
| `ZZCOMM_DK` | Commission multiplier for Deck | `ZZWMRMJ` | Remodel job |
| `ZZCOMM_JS` | Commission multiplier for Joist | `ZZTAXST` | Tax status |
| `ZZCDDLV` | Delv comm. date | `ZZWMOAF` | Trigger ord. ack. |
| `ZZTAXEQ` | Include tax | `ZZWMDPO` | Walmart Deck PO |
| `BOND0` | Job Bond (`ZZ1_BOND0` has no `ZZ` after the prefix, so the property is `BOND0`) | `ZZWMJPO` | Walmart Joist PO |
| `ZZRECYCLED` | Recycled content % | `ZZWMSN` | Walmart store no. |
| `ZZWMDEPT` | WM dept no. | `ZZCOMM_GF` | Commission multiplier for Grating Fab |
| `ZZCOMM_GP` | Commission multiplier for Grating Panel | | |
| `SAP_QUOTE_ASK_TYPE` | `true` | quotation lists first ask which quotation type (`false` = never ask) |
| `SAP_QUOTE_TYPES` | `ZQT=Quotation,ZQTP=Panel Quotation` | fixed list of quotation types offered (`CODE=Description,...`); empty = read from S/4HANA using the settings below |
| `SAP_QUOTE_TYPE_ENTITY` / `SAP_QUOTE_TYPE_PREFIX` | `A_SalesQuotationType` / `Z` | entity of `API_SALES_QUOTATION_SRV` that lists the types, and the code prefix that is offered |
| `SAP_QUOTE_TYPE_CODE_FIELD` / `SAP_QUOTE_TYPE_NAME_FIELD` | `SalesQuotationType` / empty | property with the type code; property with the description (empty = detected: the first text property with Name, Description or Text in its name) |
| `SAP_RECENT_DEFAULT_COUNT` / `SAP_RECENT_MAX` / `SAP_RECENT_ITEMS_MAX` | `5` / `50` / `10` | recent-orders limits |
| `IAS_DESTINATION_NAME` | `Identity_Authentication_Connectivity_IDS` | IAS destination |
| `AICORE_MODEL_NAME` / `AICORE_RESOURCE_GROUP` / `AICORE_DEPLOYMENT_ID` | `gpt-4o-mini` / `default` / none | used only if the `aicore` destination does not define them |
| `AUTH_REQUIRED` | `true` | require a valid XSUAA token |
| `LOG_LEVEL` | `INFO` | logging level |

---

## 11. Security

* Authentication (who the user is): **Azure Entra ID**, the corporate identity provider (password, MFA, conditional access).
  SAP Cloud Identity Services (IAS) is the **proxy** between BTP and Entra ID: it keeps no passwords and federates the login.
* Authorization (what the user may do): roles / groups are assigned in **SAP Cloud Identity Services (IAS)** and mapped to the
  BTP role collection `AIChat_User`, which grants the XSUAA scope `$XSAPPNAME.User`. To give or remove access, change the
  assignment in IAS - not in the code and not in Entra ID.
* Managed approuter + XSUAA: the back end re-validates the JWT and the scope `$XSAPPNAME.User`
  (role collection `AIChat_User`). `AUTH_REQUIRED=true` fails closed when XSUAA is not bound on Cloud Foundry.
* No secrets in code: S/4HANA, AI Core and IAS credentials live in BTP destinations; local runs use `.env` / `default-env.json` (not deployed).
* Per-user isolation: `ChatbotService`, `SAPService` and the S/4HANA session (cookies, CSRF token) are created per request.
* Principal propagation (optional): destination `S4HANA` with `PrincipalPropagation` - the user's JWT goes to the Connectivity proxy, S/4HANA runs as the user.
* The browser-supplied `context` is validated before use.

## 12. Error handling

`service/error_messages.py` converts failures into plain sentences plus a "Technical detail" line: S/4HANA HTTP status
(401 / 403 / 404 / 400 / 5xx), inactive OData service (`No service found for namespace ...`), "Resource not found for
segment", AI Core errors (rate limit, auth, deployment), and unexpected errors. A failed quotation check keeps the order
open so "try again" works. The UI maps backend HTTP errors (401, 403, 502, 503, 504, 0) to plain language too.

## 13. Build and deploy

```
mbt build -t mta_archives --mtar sales-assist-dest-aicore_<version>.mtar
cf deploy mta_archives\sales-assist-dest-aicore_<version>.mtar
cf mtas ; cf app sales-assist-dest-aicore-srv ; cf logs sales-assist-dest-aicore-srv --recent
GET <srv-url>/health        ->  {"status": "healthy", "order_unit": "TON", ...}
```
After a UI change: update the HTML5 content in Work Zone (Channel Manager) and hard-refresh the browser (Ctrl+F5).
Raise the version in `mta.yaml` and `webapp/manifest.json` for every UI change so the HTML5 cache is replaced.

## 14. Known limitations / not verified against a live system

* The quotation reads (`API_SALES_QUOTATION_SRV`) and the field names used there come from the standard API; the service must be active.
* `ZZCDOFA` is a classic append field. It is exposed as a property of the API entity (confirmed by the project owner on 2026-12-10), so `SAP_OFA_FIELD` keeps its default `ZZCDOFA`. If a system does not expose it, the quotation read or the order creation fails with a "property not found" error; see `ENABLE_CUSTOM_FIELDS.md` to expose it, or set `SAP_OFA_FIELD` to empty to switch the OFA date off.
* "My orders" depends on the IAS `userName` equalling the S/4HANA user id.
* The direct (no quotation) order logic is kept but switched off.
* `pyproject.toml` still shows version 1.0.0; the deployed version is the MTA version.

### Greeting (1.3.9)

On launch the assistant greets the logged-in user by full name and time of day ("Good morning / afternoon / evening, <name>!"), asks "What can I help you with today?", lists what it can do, and writes the message live (typewriter effect). The name comes from `GET /me` (same XSUAA authentication as `/chat`; `given_name` + `family_name` of the JWT, else `name`, else made from the e-mail). The time of day is the browser's local time. If `/me` does not answer within 2.5 s the greeting is shown without a name. A message sent while the text is still being written shows the rest at once. The approuter route `^/me$` was added to `xs-app.json`.
