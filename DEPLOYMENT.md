# Deploying sales-assist-dest-aicore to SAP BTP (Cloud Foundry) and SAP Build Work Zone

## Architecture
```
Work Zone (managed approuter) --/chat--> destination sales-assist-dest-aicore-srv-api --> Python FastAPI (CF)
                                                                                   |  destination 'S4HANA'
                                                                                   v
                                                         Destination service -> S/4HANA OData (API_SALES_ORDER_SRV)
                                                         Destination service -> destination 'aicore' -> SAP AI Core (Gen AI Hub LLM)
                                                         (+ Connectivity service / Cloud Connector if OnPremise)
```

## 1. Create destination `S4HANA` (BTP cockpit > Connectivity > Destinations, subaccount level)
| Property | Value |
|---|---|
| Name | `S4HANA` |
| Type | HTTP |
| URL | S/4HANA host only, e.g. `https://my-s4.example.com:443` (virtual host `http://vhost:port` for Cloud Connector) |
| Proxy Type | `Internet` or `OnPremise` |
| Authentication | `BasicAuthentication` |
| User / Password | technical user |
| Additional property `sap-client` | e.g. `800` (defaults to 800 if omitted) |
| (OnPremise only) | optional `CloudConnectorLocationId` |

The app appends `/sap/opu/odata/sap/API_SALES_ORDER_SRV` itself.

### Principal propagation (run S/4HANA calls as the logged-in user)
Set **Authentication = `PrincipalPropagation`** (no User/Password) and **Proxy Type = `OnPremise`**.
The app then:
* sends **no** `Authorization` header to S/4HANA;
* forwards the user's JWT (from the approuter) to the Connectivity proxy in `SAP-Connectivity-Authentication`;
* creates a fresh SAP session / CSRF token per request, so users never share sessions.

Prerequisites: Cloud Connector principal propagation configured (trust to the BTP subaccount, certificate
mapping of the user's e-mail/ID to the S/4HANA user), S/4HANA ICM/`CERTRULE` set up, and `AUTH_REQUIRED=true`
(a user JWT is required; calls without one fail with a descriptive error). Other principal-propagation
flavours (OAuth2SAMLBearerAssertion, OAuth2UserTokenExchange) are not implemented.

## 1b. Create destination `aicore` (SAP AI Core / Generative AI Hub)
The LLM is consumed through `gen-ai-hub-sdk` (`srv/integration/aicore_utils.py`) - no third-party provider key and
**no `aicore` service binding**. The backend reads the connection details from the BTP destination named
`aicore` (same Destination service instance that serves `S4HANA`; name configurable in `Config.AICORE_DESTINATION_NAME`).

Create it in BTP cockpit > Connectivity > Destinations (subaccount level), values from your AI Core service key:

| Property | Value |
|---|---|
| Name | `aicore` |
| Type | HTTP |
| URL | AI Core API URL (`serviceurls.AI_API_URL`), e.g. `https://api.ai.prod.eu-central-1.aws.ml.hana.ondemand.com` (`/v2` is appended automatically) |
| Proxy Type | `Internet` |
| Authentication | `OAuth2ClientCredentials` |
| Client ID / Client Secret | `clientid` / `clientsecret` of the service key |
| Token Service URL | service key `url` + `/oauth/token` |
| Additional property `URL.headers.AICORE_MODEL_NAME` | model name, e.g. `gpt-4o-mini` (must be available in the resource group) |
| Additional property `URL.headers.AICORE_RESOURCE_GROUP` | resource group, e.g. `default` |
| Additional property `URL.headers.AICORE_DEPLOYMENT_ID` | optional - pins a specific deployment instead of resolving it by model name |

In the BTP cockpit these are entered under *Additional Properties* with the exact keys shown above
(`URL.headers.<NAME>`). If a key is missing, the app falls back to the env variable / default of the same name
(`AICORE_MODEL_NAME` = `gpt-4o-mini`, `AICORE_RESOURCE_GROUP` = `default`, `AICORE_DEPLOYMENT_ID` = none).
The previous key `URL.headers.AI-Resource-Group` is still honoured.

How it works: `get_destination("aicore")` -> URL / clientId / clientSecret / tokenServiceURL / resource group are exported
in-process as the `AICORE_*` variables the SDK reads, and the model name / deployment id are passed to the LLM client. Nothing is stored in the app, `mta.yaml` or env variables.
Rotating the AI Core key only requires editing the destination (cached for up to 5 minutes).

Precedence for model / resource group / deployment id: **destination URL header** > **environment variable of the same name** > built-in default.

Environment fallback: set `AICORE_MODEL_NAME`, `AICORE_RESOURCE_GROUP`, `AICORE_DEPLOYMENT_ID` via
`cf set-env sales-assist-dest-aicore-srv <NAME> <value>` + `cf restage`, the MTA extension file
(`mta-ext.example.mtaext`), or `srv/.env` for local runs. Each value is resolved independently
(e.g. model from the destination header, resource group from the environment).

## 2. Build & deploy
```bash
npm install -g mbt          # once
mbt build                   # -> mta_archives/sales-assist-dest-aicore_1.0.0.mtar
cf login
cp mta-ext.example.mtaext dev.mtaext    # optional env fallbacks only (no API key needed)
cf deploy mta_archives/sales-assist-dest-aicore_1.0.0.mtar -e dev.mtaext
```
(The extension file is optional now - model settings normally live on the `aicore` destination.)

Check: `https://<srv-route>/health` returns `{"status":"healthy",...}`.

## 3. Expose in SAP Build Work Zone
1. Work Zone **Channel Manager** > **HTML5 Apps** > *Update Content*.
2. **Content Manager** > *New* > *App*: pick **AI Assistant** (`sales.assistdestaicore`, semantic object `AIChat`, action `display`).
3. Add the app to a **Group**, create/extend a **Role** assigned to that group + app.
4. Add the role to the **Site**; assign the role/role collection to users.
5. **BTP cockpit > Security > Role Collections**: assign **`AIChat_User`** to every user who may use the assistant
   (it grants scope `$XSAPPNAME.User`, which the Python service requires).
6. Open the site and start the "AI Assistant" tile.

## Local development
* Backend: `cd srv && pip install .   # dependencies come from srv/pyproject.toml`, put a `default-env.json` with `VCAP_SERVICES`
  (destination, and connectivity if OnPremise) in `srv/` (or the project root), (the `destination` binding must be able to read both the `S4HANA` and the `aicore` destinations); `python main.py`.
* UI: `cd app/aichat && npm install && npm start` (proxies `/chat` to `localhost:8000`).

## Folder structure (CAP layout)
```
sales-assist-dest-aicore/
  app/aichat/        UI5 / Fiori app (webapp/, ui5*.yaml, package.json) -> HTML5 repo -> Work Zone
  srv/               Python FastAPI service (main.py, security/, service/, integration/, common/, model/, pyproject.toml, requirements.txt (-> "."))
  db/                (not needed - no persistence; S/4HANA is accessed via destination)
  mta.yaml           multitarget app descriptor
  xs-security.json   XSUAA scope / role template / role collection
  mta-ext.example.mtaext
  package.json       root scripts
```

## Security
* The Work Zone (managed) approuter authenticates the user (route `authenticationType: xsuaa`) and forwards the
  user's JWT to the Python service (`HTML5.ForwardAuthToken`).
* The Python service validates that JWT with `sap-xssec` against the bound XSUAA instance
  (`sales-assist-dest-aicore-xsuaa`, [xs-security.json](xs-security.json)) and requires scope `$XSAPPNAME.User`
  -> direct calls to the CF route without a valid token get `401`, without the scope `403`.
* `/health` and `/` stay open (health check). If XSUAA is not bound on CF the service refuses `/chat` (`503`);
  locally (no `VCAP_APPLICATION`) auth is skipped with a warning.
* Troubleshooting: if every call returns 401/403 after deployment, check the role collection assignment and the
  `srv` logs ("Token validation failed: ..."). `AUTH_REQUIRED=false` (`cf set-env sales-assist-dest-aicore-srv AUTH_REQUIRED false`)
  disables the check temporarily - do not leave it off in production.

## Notes
* `/health` works even if the destination is missing; chat calls return a descriptive error instead.
