# Making custom fields (e.g. OFA committed date) available to the Sales Order Assistant

**Goal:** the assistant creates sales orders through the OData service `API_SALES_ORDER_SRV` and reads quotations
through `API_SALES_QUOTATION_SRV`. A custom field in the *Additional Data B* tab can only be read or written by the
assistant if it is **exposed as a property in those two services**.

**Current need:** OFA committed date, technical name `ZZCDOFA` (S/4HANA error: *"OFA committed date in Add. Data B
must be populated for a detail job"*).

> Verify names and screens against your S/4HANA release. SAP renames and moves Fiori apps between releases; the
> steps below describe the standard approach, not a guarantee for every release.

---

## 1. Find out what kind of field `ZZCDOFA` is

| Prefix | How it was created | How it becomes available in the API |
|---|---|---|
| `YY1_...` | Key-user extensibility, app **Custom Fields and Logic** | Section 2 (this app) |
| `ZZ...` (yours) | Classic extension: append structure on the table (for example the customer include of the sales document header), shown on the "Additional Data B" screen | Section 3 (needs your ABAP / Gateway team) |

`ZZCDOFA` starts with `ZZ`, so it is most likely a classic field. **Do check this first** before spending time in
the app (see 1.1).

### 1.1 Check whether the field is already in the API
1. In S/4HANA open transaction `/IWFND/GW_CLIENT` (SAP Gateway Client).
2. Request: `/sap/opu/odata/sap/API_SALES_ORDER_SRV/$metadata` and **HTTP GET**.
3. Search the response for `ZZCDOFA` under the entity type `A_SalesOrderType`.
4. Repeat for `/sap/opu/odata/sap/API_SALES_QUOTATION_SRV/$metadata` (entity type `A_SalesQuotationType`).
5. Found in both: nothing to enable, the assistant already works with it. Missing in either: continue below.

---

## 2. Fields created with the Custom Fields and Logic app (`YY1_...`)

**Who:** a user with the *Extensibility Specialist* business role (or equivalent catalog) - ask your authorization team.

### 2.1 Create the field
1. Open the Fiori launchpad app **Custom Fields and Logic** (older releases: **Custom Fields**).
2. Tab **Custom Fields** -> **New** (+).
3. **Business Context:** choose **Sales Document: Header**
   (OFA committed date is on the header; use **Sales Document: Item** only for item fields).
4. Enter the **Label** (for example *OFA committed date*) and let the app propose the **Identifier**.
   It is prefixed `YY1_` and suffixed `_SDH` for the header, so the OData name looks like `YY1_OFACommittedDate_SDH`.
5. **Type:** *Date* for a date field.
6. Set the field properties you need (read-only, mandatory, value help) and **Save**.

### 2.2 Choose where the field may be used (this is what exposes it to the API)
1. In the same field open the **Usage** section.
2. Switch on the usages that apply, in particular:
   * **OData services / APIs** - makes the field a property of the released APIs for that business context.
   * **User interfaces** and **Forms** - only if you also want it on screens / print forms.
3. Check the list of **Related business scenarios** or services shown for the context. It must include both
   **Sales Order** and **Sales Quotation** (header). If the quotation service is not listed, the quotation read in
   the assistant will not return the value.
4. **Save**.

### 2.3 Publish
1. Choose **Publish**.
2. Wait until the status of the field becomes **Published** (the app shows progress; this can take a few minutes
   because S/4HANA regenerates the affected services and objects).
3. If publishing fails, open the **Message** log in the app and send it to your SAP support.

### 2.4 Make the service pick up the field
1. Transaction `/IWFND/CACHE_CLEANUP` (clean the Gateway cache), or wait for the automatic refresh.
2. Repeat check **1.1** - the property must now appear in both `$metadata` documents.

### 2.5 Put the field on the screen (so users can also see it)
Use **Adapt UI** in the sales order / quotation Fiori apps, or the classic screen enhancement of your release.

---

## 3. Classic `ZZ` fields (the OFA committed date case)
The Custom Fields and Logic app creates and manages `YY1_` fields. A field that already exists as a `ZZ` append
field on the sales document header is not created by it, and it is **not part of the standard API structure** by
itself. Typical options - please decide with your SAP team:

1. **Enable the existing field for key-user extensibility / API usage**
   Some releases let the extensibility specialist bring an existing custom field into the app (look for a
   migration or "Extensibility Explorer" function). Ask your SAP team if your release offers this for `ZZCDOFA`.
2. **Create a new `YY1_` field and migrate**
   Create the OFA committed date again with section 2 and move existing data / validation logic from `ZZCDOFA`.
   This gives a clean API property but changes the field name your validation depends on.
3. **Extend the API service in the backend (ABAP / Gateway)**
   An ABAP developer maps `ZZCDOFA` into the OData service (extension of the released service via the CDS view
   extension / the Gateway service extension of your release). This is a development task with transport.
4. **Use a custom OData service** that reads and writes the field, then change `SAP_QUOTATION_API_PATH` and the
   order API path in the assistant's `config.py`.

Whichever option is chosen, the end result must be the same: **`ZZCDOFA` (or its new name) is a property of
`A_SalesOrder` and `A_SalesQuotation`** - check with 1.1.

---

## 4. Tell the assistant the field name
The assistant reads the field name from the environment variable `SAP_OFA_FIELD` (default `ZZCDOFA`):

```
cf set-env sales-assist-dest-aicore-srv SAP_OFA_FIELD YY1_OFACommittedDate_SDH     # only if the name changed
cf restage sales-assist-dest-aicore-srv
```
Other mandatory custom fields that should simply be copied from the quotation to the order:
```
cf set-env sales-assist-dest-aicore-srv SAP_QUOTE_COPY_FIELDS "FIELD1,FIELD2"
cf restage sales-assist-dest-aicore-srv
```

## 5. Authorizations
The user in the `S4HANA` destination (or, with principal propagation, each end user) needs read access to
quotations and create access to sales orders, and the OData services must be **active** in `/IWFND/MAINT_SERVICE`
(`API_SALES_ORDER_SRV` and `API_SALES_QUOTATION_SRV`, version 0001).

## 6. Test checklist
- [ ] `$metadata` of `API_SALES_QUOTATION_SRV` shows the field.
- [ ] `$metadata` of `API_SALES_ORDER_SRV` shows the field.
- [ ] `GET .../A_SalesQuotation('<quotation>')?$select=<field>` returns the value (or empty) with HTTP 200.
- [ ] In the assistant: create an order from a quotation **with** an OFA date -> date is copied.
- [ ] In the assistant: create an order from a quotation **without** it -> the assistant asks for the date.
- [ ] Open the created order in S/4HANA and check the *Additional Data B* tab.

## 7. SAP references to read
Search these titles on help.sap.com / SAP Support Portal for your exact release:
* *Custom Fields and Logic* (app documentation, key-user extensibility)
* *Extensibility Guide* / *Key User Extensibility in SAP S/4HANA*
* *API_SALES_ORDER_SRV* and *API_SALES_QUOTATION_SRV* on SAP Business Accelerator Hub (api.sap.com)
* SAP Gateway: *Service Maintenance (`/IWFND/MAINT_SERVICE`)* and *Gateway Client (`/IWFND/GW_CLIENT`)*
