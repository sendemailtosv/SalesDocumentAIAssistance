import re
from typing import Dict, Any, Optional
from service.nlp_processor import extract_sales_order_details  # moved: was "from reuse.nlp_processor import extract_sales_order_details"
from integration.odata_processor import SAPService  # moved: was "from reuse.odata_processor import SAPService"
from model.entities import ChatbotResponse
from integration.llm_utils import LLMExtractor  # was: utils.openai_utils.OpenAIExtractor  # moved: was "from utils.llm_utils import LLMExtractor"
from service import order_flow  # NEW: step-by-step order creation dialogue  # moved: was "from reuse import order_flow"
from service import recent_orders  # NEW: "recent orders" requests  # moved: was "from reuse import recent_orders"
from service import recent_quotes  # NEW: "latest / open / my quotations" requests  # moved: was "from reuse import recent_quotes"
from service.recent_orders import parse_recent_request  # moved: was "from reuse.recent_orders import parse_recent_request"
from common.config import Config  # moved: was "from utils.config import Config"
from common.logger_utils import setup_logger  # moved: was "from utils.logger_utils import setup_logger"
from service.error_messages import friendly_sap_error, friendly_ai_error, friendly_generic_error  # NEW: plain-language errors  # moved: was "from utils.error_messages import friendly_sap_error, friendly_ai_error, friendly_generic_error"

logger = setup_logger(__name__)

NL2 = chr(10) * 2   # blank line before a note under an answer
# NEW: "repeat" support (see ChatbotService.process_message)
LAST_FLOW = "last_query"
_LAST_MAX = 500
_REPEAT_RE = re.compile(r"\b(repeat|again|redo|retry|once more|one more time|the same)\b", re.I)


def _is_repeat(text: str) -> bool:
    """Short messages like 'repeat', 'again', 'do it again', 'try again', 'same again', 'repeat the last one'."""
    t = (text or "").strip()
    words = re.findall(r"[A-Za-z']+", t)
    return bool(_REPEAT_RE.search(t)) and len(words) <= 6 and not re.search(r"\d", t) \
        and not re.search(r"\b(create|place|new|order|orders|quotation)\b", t, re.I) \
        or bool(re.fullmatch(r"\W*(please\W+)?(repeat|again|redo|retry)( (it|that|please|the last one|last one))?\W*", t, re.I))


def _last_message(context: Any) -> Optional[str]:
    """The user's previous question, echoed by the browser (untrusted: must be a short string)."""
    if isinstance(context, dict):
        value = context.get("last_message")
        if isinstance(value, str) and value.strip():
            return value.strip()[:_LAST_MAX]
    return None


class ChatbotService:
    # --- OLD: def __init__(self):  self.sap_service = SAPService() ---
    # --- NEW: user_token (logged-in user's JWT) is forwarded for principal propagation ---
    def __init__(self, user_token: Optional[str] = None):
        self.sap_service = SAPService(user_token)
        self.openai_utils = LLMExtractor()  # attribute name kept; now AI Core backed

    # --- OLD: def process_message(self, user_message: str)  (every message was handled on its own) ---
    # --- NEW: 'context' = state of an unfinished order flow (see reuse/order_flow.py); when present,
    #     the message is treated as the user's answer to the assistant's last question ---
    # --- NEW: "repeat" / "again" / "do it again" outside an order flow. The server keeps no memory, so every
    #     answer carries the user's last question in the context ('last_message', echoed back by the browser)
    #     and a repeat request runs that question again. Unknown/old contexts simply have no 'last_message'. ---
    def process_message(self, user_message: str, context: Optional[Dict[str, Any]] = None) -> ChatbotResponse:
        """Entry point: handles 'repeat', then delegates to _process_message and remembers the question."""
        in_flow = order_flow.clean_context(context) is not None
        target = user_message
        if not in_flow and _is_repeat(user_message):
            target = _last_message(context)
            if not target:
                return ChatbotResponse(
                    message="There is nothing to repeat yet. Ask me something first, for example "
                            "\"Show my recent orders\".",
                    success=True,
                    suggestions=["Show my recent orders", "Create a sales order", "Check order status"])
            logger.info("Repeating the previous question")

        result = self._process_message(target, context)

        # remember the question for a later "repeat" - not while an order is being collected (the flow
        # context carries its own state) and not for answers that belong to a running flow
        if in_flow or (result.context or {}).get("flow") == order_flow.FLOW:
            return result
        ctx = dict(result.context or {})
        ctx.setdefault("flow", LAST_FLOW)
        # --- OLD: ctx["last_message"] = target[:_LAST_MAX] ---
        # --- NEW: a handler can name the question to repeat ('_last'): the answer to the quotation-type question
        #     ("2", "ZQT1") must not become the thing 'repeat' runs ---
        ctx["last_message"] = (ctx.pop("_last", None) or target)[:_LAST_MAX]
        result.context = ctx
        return result

    def _process_message(self, user_message: str, context: Optional[Dict[str, Any]] = None) -> ChatbotResponse:
        """Main method to process user messages and return responses"""
        try:
            flow_ctx = order_flow.clean_context(context)
            if flow_ctx:
                return self._continue_create_flow(user_message, flow_ctx)

            # NEW: "latest quote", "5 quotes", "quotes created by me", "quotes whose sales order is not yet created"
            #      (checked BEFORE recent orders: such sentences also contain 'order'/'latest')
            # NEW: the user is answering "which type of quotation?" (it may also turn out to be a new question)
            if isinstance(context, dict) and context.get("flow") == recent_quotes.PICK_FLOW:
                answered = self._continue_quote_type_pick(user_message, context)
                if answered is not None:
                    return answered

            # NEW: the user is answering "Shall I create a sales order from quotation X?"
            offered = recent_quotes.offered_quote(context)
            if offered:
                if order_flow.is_yes(user_message):
                    return self.handle_create_sales_order({"quote_id": offered}, f"Create an order from quotation {offered}")
                if order_flow.is_no(user_message):
                    return ChatbotResponse(message="Okay, I won't create an order from that quotation.", success=True,
                                           suggestions=["Show open quotations", "Create a sales order"])

            # NEW: "fetch the recent open quote and create an order for it": fetch the quotation, then ask to confirm
            chained = recent_quotes.parse_chained(user_message)
            if chained:
                return self.handle_recent_quotations(chained, user_message)

            quote_req = recent_quotes.parse_quote_request(user_message)
            if quote_req:
                return self.handle_recent_quotations(quote_req, user_message)

            # NEW: "recent orders" / "orders from the past N days" are recognised directly (no AI Core call needed)
            recent = parse_recent_request(user_message)
            # NEW: a follow-up like "get the item details of each of the above orders" re-uses the scope
            #      (days / count / mine) of the list shown last, now with items
            if not recent and recent_orders.wants_items(user_message) and not any(
                    w in user_message.lower() for w in ("create", "place", "new order")) \
                    and not re.search(r"\b\d{6,}\b", user_message):
                recent = recent_orders.request_from_context(context)
            if recent:
                return self.handle_recent_orders(recent)

            # Step 1: Extract sales order details using SAP AI Core
            sales_order_details = extract_sales_order_details(user_message)

            # --- NEW: if the AI Core call failed, say so instead of the generic help text ---
            if sales_order_details.get("error"):
                # --- OLD: message=f"❌ AI service error: {sales_order_details['error']}", (raw technical text) ---
                # --- NEW: plain-language explanation + short technical detail line ---
                return ChatbotResponse(
                    message=friendly_ai_error(sales_order_details["error"]),
                    success=False,
                    error=sales_order_details["error"]
                )

            intent = sales_order_details.get("intent")
            entities = sales_order_details.get("entities", {})

            logger.info(f"Processing intent: {intent}")

            # Step 2: Route to appropriate handler based on intent
            # --- OLD: the routing was inline here; moved to _route() so a running order flow can reuse it ---
            # NEW: the model sometimes answers "unknown" when the message is only details (no 'create' word),
            #      e.g. "customer C1, material M1, quantity 5" -> treat that as an order request
            if intent not in ("create_sales_order", "check_order_status", "list_recent_orders"):
                given = [k for k in ("customer_id", "material_code", "quantity") if entities.get(k)]
                if entities.get("quote_id") or len(given) >= 2:
                    intent = "create_sales_order"
            return self._route(intent, entities, user_message)

        except Exception as e:
            logger.error(f"Error processing message: {str(e)}")
            return ChatbotResponse(
                # --- OLD: message="Sorry, I encountered an error. Please try again.", (hid the cause) ---
                # --- NEW: show the actual error ---
                # --- PREVIOUS: message=f"❌ Sorry, an error occurred: {type(e).__name__}: {e}", (raw text) ---
                # --- NEW: plain-language message, technical detail on a separate line ---
                message=friendly_generic_error(f"{type(e).__name__}: {e}"),
                success=False,
                error=str(e)
            )

    def _route(self, intent: Optional[str], entities: Dict[str, Any], user_message: str) -> ChatbotResponse:
        if intent == "create_sales_order":
            return self.handle_create_sales_order(entities, user_message)
        elif intent == "check_order_status":
            return self.handle_check_order_status(entities, user_message)
        elif intent == "list_quotations":
            # NEW: the model understood a wording the keyword rules did not (e.g. "what quotes are still waiting for me")
            days, count = entities.get("days"), entities.get("count")
            return self.handle_recent_quotations(recent_quotes.build_request(
                int(days) if str(days or "").isdigit() else None,
                int(count) if str(count or "").isdigit() else None,
                bool(entities.get("mine")), bool(entities.get("open"))))
        elif intent == "list_recent_orders":
            # the model understood a wording the keyword rules did not (e.g. "what did I order lately")
            days, count = entities.get("days"), entities.get("count")
            return self.handle_recent_orders(recent_orders.build_request(
                int(days) if str(days or "").isdigit() else None,
                int(count) if str(count or "").isdigit() else None,
                bool(entities.get("mine"))))
        else:
            return ChatbotResponse(
                # --- OLD: "I can help you with:\n- Creating sales orders\n- Checking order status\n- Getting material prices" ---
                message="Hi! I can help you with sales orders. What would you like to do?\n\n"
                        "• Create a sales order (from a quotation)\n"
                        "• Check the status of an order\n"
                        "• Show your recent orders, with item details if you like (e.g. \"orders from the past 10 days\")\n"
                        "• Show quotations: the latest ones, your own, or open ones with no sales order yet "
                        "(e.g. \"my open quotes\")",
                success=True,
                suggestions=["Create a sales order", "Show my recent orders", "Show open quotations", "Check order status"]
            )

    # ------------------------------------------------------------------ recent orders
    def handle_recent_orders(self, req: Dict[str, Any]) -> ChatbotResponse:
        """'my recent order', 'recent sales order details', 'orders from the past 10 days' ..."""
        created_by = self.sap_service.my_sap_user() if req["mine"] else None
        mine_unfiltered = bool(req["mine"] and not created_by)

        result = self.sap_service.get_recent_sales_orders(req["days"], req["count"], created_by, req.get("items", False))
        if not result["success"]:
            return ChatbotResponse(
                message=friendly_sap_error("read the recent sales orders", result.get("status_code"), result.get("error")),
                success=False, data=result, error=result.get("error"))

        orders = result["orders"]
        if not orders:
            return ChatbotResponse(message=recent_orders.empty_message(req, created_by), success=True, data=result,
                                   suggestions=["Create a sales order"])

        chips = [f"Status of order {o.get('SalesOrder')}" for o in orders[:3]] if len(orders) > 1 else []

        # the single latest order: show it in full (header + items)
        if req["details"]:
            full = self.sap_service.get_sales_order(orders[0]["SalesOrder"])
            if full.get("success"):
                detail = (full["data"] or {}).get("d", {})
                return ChatbotResponse(message=recent_orders.detail_message(detail, req["mine"]) +
                                       ("\n\nNote: I couldn't determine your SAP user id, so this is the newest "
                                        "order S/4HANA lets you see, not necessarily yours." if mine_unfiltered else ""),
                                       success=True, data=full, suggestions=["Show the last 5 orders", "Create a sales order"])
            # details not readable -> fall through to the one-line summary below

        return ChatbotResponse(
            message=recent_orders.list_message(orders, result["total"], req, created_by, mine_unfiltered),
            success=True, data=result, suggestions=(["Get the item details of each of these orders"] if not req.get("items") else []) + chips,
            context=recent_orders.list_context(req))   # NEW: lets a follow-up refer to "the above orders"

    # ------------------------------------------------------------------ quotations (NEW)
    def handle_recent_quotations(self, req: Dict[str, Any], user_message: str = "") -> ChatbotResponse:
        """'latest quote', '5 quotes', 'quotes created by me', 'quotes whose sales order is not yet created' ..."""
        # NEW: first ask WHICH TYPE of quotation (types starting with Z and their descriptions come from S/4HANA),
        #      unless the question already names a type, the system has only one, or none could be read
        type_note = ""
        if Config.SAP_QUOTE_ASK_TYPE and not req.get("type_chosen"):
            tr = self.sap_service.get_quotation_types()
            types = tr.get("types") or []
            if not tr["success"]:
                logger.warning(f"Quotation types could not be read, listing all types: {tr.get('error')}")
                type_note = ("\n\n(I couldn't read the quotation types from S/4HANA, so quotations of every type "
                             "are shown.)")
            elif not types:
                # NEW: say why the question is skipped (no Z type, wrong field name, empty entity ...)
                type_note = (NL2 + "(I could not offer a quotation type: " + (tr.get("reason") or "no type found") +
                             ". Quotations of every type are shown.)")
            elif types:
                chosen = recent_quotes.type_in_text(user_message, types) or (types[0] if len(types) == 1 else None)
                if chosen is None:
                    return ChatbotResponse(message=recent_quotes.type_question(types, req), success=True,
                                           suggestions=recent_quotes.type_chips(types),
                                           context=recent_quotes.pick_context(req, user_message))
                req = {**req, "type": chosen["code"], "type_label": recent_quotes.type_text(chosen), "type_chosen": True}

        created_by = self.sap_service.my_sap_user() if req["mine"] else None
        mine_unfiltered = bool(req["mine"] and not created_by)

        # --- OLD: result = self.sap_service.get_recent_quotations(req["days"], req["count"], created_by, req["open"]) ---
        result = self.sap_service.get_recent_quotations(req["days"], req["count"], created_by, req["open"],
                                                        quote_type=req.get("type"))
        if not result["success"]:
            return ChatbotResponse(
                message=friendly_sap_error("read the quotations", result.get("status_code"), result.get("error")),
                success=False, data=result, error=result.get("error"))

        quotes = result["quotations"]
        if not quotes:
            return ChatbotResponse(message=recent_quotes.empty_message(req, created_by), success=True, data=result,
                                   suggestions=["Show the latest quotations", "Create a sales order"])

        # chips: turn one of the listed quotations into an order (the create-order dialogue takes it from there)
        chips = [f"Create an order from quotation {q.get('SalesQuotation')}" for q in quotes[:3]]
        if len(quotes) == 1 or req["details"]:
            message = recent_quotes.detail_message(quotes[0], req, mine_unfiltered)
        else:
            message = recent_quotes.list_message(quotes, result["total"], req, created_by, mine_unfiltered)
        if not req["open"]:
            chips.append("Show open quotations")
        # NEW: chained request ("... and create an order for it"): ask the user to confirm the order for the newest quotation
        if req.get("then_order"):
            top = quotes[0]
            return ChatbotResponse(message=message + recent_quotes.offer_text(top) + type_note, success=True, data=result,
                                   suggestions=["Yes", "No", f"Create an order from quotation {top.get('SalesQuotation')}"][:2],
                                   context=recent_quotes.offer_context(req, top.get("SalesQuotation")))
        return ChatbotResponse(message=message + type_note, success=True, data=result, suggestions=chips,
                               context=recent_quotes.list_context(req))

    def _continue_quote_type_pick(self, text: str, context: Dict[str, Any]) -> Optional[ChatbotResponse]:
        """NEW: the answer to 'which type of quotation?'. Returns None when the message is a new question instead."""
        req = recent_quotes.request_from_pick_context(context)
        # the original question: '_last' while in transit, 'last_message' once the wrapper has stored it
        original = str(context.get("_last") or context.get("last_message") or "")[:_LAST_MAX]
        tr = self.sap_service.get_quotation_types()          # read again: the filter value must come from the system
        types = tr.get("types") or []
        answer = recent_quotes.parse_type_answer(text, types) if tr["success"] else ("all", None)
        if answer is None:
            if len(text.split()) > 3 or recent_quotes.parse_quote_request(text) or parse_recent_request(text):
                return None                                    # a new question: handle it normally
            return ChatbotResponse(message=recent_quotes.type_question(types, req, retry=True), success=True,
                                   suggestions=recent_quotes.type_chips(types),
                                   context=recent_quotes.pick_context(req, original))
        kind, chosen = answer
        req["type_chosen"] = True
        if kind == "type":
            req["type"], req["type_label"] = chosen["code"], recent_quotes.type_text(chosen)
        response = self.handle_recent_quotations(req)
        if response.context is not None and original:
            response.context["_last"] = original               # 'repeat' runs the original question, not "ZQT1"
        return response

    # ------------------------------------------------------------------ create order (conversational)
    def handle_create_sales_order(self, entities: Dict[str, Any], original_message: str) -> ChatbotResponse:
        """Start the create-order conversation: use whatever the user already told us and ask for the rest.

        - quotation number given            -> create WITH REFERENCE TO THAT QUOTATION
        - customer / material / quantity    -> DIRECT order
        - nothing (just "create an order")  -> ask which of the two the user wants
        """
        ctx = order_flow.new_context()
        # NEW: the model sometimes puts the number of "create order for 2002388467" into another field (customer, order
        #      id ...) or nowhere, and the assistant then asked for the quotation again. Orders are created from a
        #      quotation, so a quotation number is taken from the sentence by rules when the model gave none.
        entities = order_flow.fill_quote_id(entities, original_message)
        changed = order_flow.merge_entities(ctx, entities)
        ctx["mode"] = order_flow.infer_mode(ctx["draft"], original_message)
        invalid = self._check_quotation(ctx, changed)
        if invalid:
            return invalid
        # NEW: order type ZOR needs a quotation: say so when the user only gave customer / material / quantity
        preface = order_flow.START_PREFACE if not changed else ""
        if ctx["mode"] == "quote" and not ctx["draft"].get("quote_id") and \
                (ctx["draft"].get("material_code") or ctx["draft"].get("quantity")):
            preface = (f"Orders of type {order_flow.order_type(ctx)} are created from a quotation, "
                       "so the material and quantity come from the quotation. ")
        message, suggestions = order_flow.next_step(ctx, changed, preface)
        return ChatbotResponse(message=message, success=True, context=ctx, suggestions=suggestions,
                               form=self._extra_form(ctx))   # NEW: optional fields form (quotation given in the first message)

    def _continue_create_flow(self, user_message: str, ctx: Dict[str, Any]) -> ChatbotResponse:
        """Handle the user's reply while an order is being collected."""
        if order_flow.is_cancel(user_message):
            return ChatbotResponse(
                message="No problem, I've cancelled the order. Let me know if you need anything else.",
                success=True,
                suggestions=["Create a sales order", "Check order status"]
            )

        awaiting = ctx.get("awaiting")
        changed: list = []
        text = user_message.strip()

        # NEW: asking for recent orders mid-order -> answer it and leave the order flow
        recent = parse_recent_request(text)
        if recent:
            result = self.handle_recent_orders(recent)
            result.message = "Okay, I'll set the order aside for now.\n\n" + result.message
            return result

        if awaiting == "confirm":
            if order_flow.is_yes(text) or order_flow.is_retry(text):   # NEW: "try again" also repeats the step
                return self._submit_order(ctx)
            if order_flow.is_no(text):
                return ChatbotResponse(
                    message="Okay, what would you like to change? For example 'quantity 20' or "
                            "'sales organization 2000' – or say cancel.",
                    success=True, context=ctx, suggestions=["Cancel"],
                    form=self._extra_form(ctx)   # NEW: keep the optional fields form available
                )
        elif awaiting == "mode":
            ctx["mode"] = order_flow.detect_mode(text)
        elif awaiting in order_flow.LABELS:
            update = order_flow.parse_field(awaiting, text)
            if update:
                ctx["draft"].update(update)
                changed = [awaiting]

        # NEW: optional custom fields typed by the user (rules, no AI call) - at any step of a quotation order
        extras = order_flow.parse_extra_fields(text) if (ctx["mode"] == "quote" or awaiting == "confirm") else {}
        if extras:
            ctx["draft"].update(extras)
            changed = changed + [k for k in extras if k not in changed]

        # NEW (FIX): a clear NEW question while an order is being collected ("show me few open quotes", "my recent orders")
        #     leaves the order flow. OLD: only the model could end the flow, and only for status / recent orders, so at the
        #     confirm step such a sentence got "Sorry, I didn't catch that - say yes to create the order ...".
        if not changed and not extras:
            new_q = recent_quotes.parse_quote_request(text)
            new_o = None if new_q else parse_recent_request(text)
            if new_q or new_o:
                result = self.handle_recent_quotations(new_q, text) if new_q else self.handle_recent_orders(new_o)
                result.message = "Okay, I'll set the order aside for now.\n\n" + result.message
                return result

        # not a simple answer -> let the LLM pull values out of the sentence
        need_llm = (
            (awaiting == "confirm" and not extras)                  # (yes / no were handled above; --- OLD: awaiting == "confirm" ---)
            or (awaiting == "mode" and not ctx["mode"])             # no 'quote' / 'direct' keyword found
            or (awaiting in order_flow.LABELS and not changed)      # not a simple one-word answer
        )
        if need_llm:
            details = extract_sales_order_details(text, order_flow.llm_hint(ctx))
            if details.get("error"):
                return ChatbotResponse(
                    message=friendly_ai_error(details["error"]),
                    success=False, error=details["error"], context=ctx, suggestions=["Cancel"]
                )
            intent = details.get("intent")
            entities = details.get("entities", {})
            changed = order_flow.merge_entities(ctx, entities)
            # the user asked something else entirely -> leave the order flow
            # --- OLD: if not changed and intent in ("check_order_status", "list_recent_orders"):  (list_quotations missing) ---
            if not changed and intent in ("check_order_status", "list_recent_orders", "list_quotations"):
                result = self._route(intent, entities, text)
                result.message = "Okay, I'll set the order aside for now.\n\n" + result.message
                return result

        if ctx["mode"] is None:
            ctx["mode"] = order_flow.infer_mode(ctx["draft"], text if awaiting == "mode" else "")

        invalid = self._check_quotation(ctx, changed)   # NEW: bad quotation -> stop right here
        if invalid:
            return invalid

        if not changed and awaiting in order_flow.LABELS:
            preface = f"Sorry, I couldn't pick up the {order_flow.LABELS[awaiting]} from that. "
        elif not changed and awaiting == "mode" and ctx["mode"] is None:
            preface = "Sorry, I didn't catch that. "
        elif not changed and awaiting == "confirm":
            preface = "Sorry, I didn't catch that – say yes to create the order, tell me what to change, or cancel.\n\n"
        else:
            preface = ""
        message, suggestions = order_flow.next_step(ctx, changed, preface)
        return ChatbotResponse(message=message, success=True, context=ctx, suggestions=suggestions,
                               form=self._extra_form(ctx))   # NEW: optional fields form

    def _extra_form(self, ctx: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """NEW: the optional custom order fields as a form for the UI: the value is what the user typed, else the
        quotation's value (source 'quotation'), else empty. Only at the confirm step of an order from a quotation."""
        d = ctx["draft"]
        active = order_flow.extra_fields()
        if ctx.get("awaiting") != "confirm" or ctx.get("mode") != "quote" or not d.get("quote_id") or not active:
            return None
        quote_values = self.sap_service.get_quotation_fields(d["quote_id"], list(active))
        fields = []
        for api, label in active.items():
            typed = d.get("x_" + api)
            if typed:
                value, source = str(typed), "you"
            else:
                value = order_flow.display_value(quote_values.get(api))
                source = "quotation" if value else ""
            fields.append({"key": api, "label": label, "value": value, "source": source})
        have = sum(1 for f in fields if f["value"])
        return {"title": f"Optional order fields ({have} of {len(fields)} filled) - click to open",
                "note": "Values from the quotation are filled in. Change or add any, then press Apply. "
                        "Use the arrow to open or hide this list.",
                "fields": fields}

    def _check_quotation(self, ctx: Dict[str, Any], changed: list) -> Optional[ChatbotResponse]:
        """NEW: as soon as a quotation number is given, make sure S/4HANA can read it (service active, quotation
        exists, has items). If not, show why and END the order flow (no context) instead of collecting more
        answers for an order that cannot be created. Returns None when the quotation is fine / not relevant."""
        quote_id = ctx["draft"].get("quote_id")
        if ctx["mode"] != "quote" or not quote_id or "quote_id" not in changed:
            return None
        _, failure = self.sap_service.get_quotation_items(quote_id)
        if not failure:
            # NEW: remember the quotation's sold-to party - it is the customer unless the user names another one
            customer = self.sap_service.get_quotation_customer(quote_id)
            if customer:
                ctx["draft"]["quote_customer"] = customer
            else:
                ctx["draft"].pop("quote_customer", None)
            # NEW: customer reference (customer PO number) of the quotation: used for the order unless the user gives another
            cref = self.sap_service.get_quotation_fields(quote_id, ["PurchaseOrderByCustomer"]).get("PurchaseOrderByCustomer")
            if cref and str(cref).strip():
                ctx["draft"]["quote_cref"] = str(cref).strip()[:35]
            else:
                ctx["draft"].pop("quote_cref", None)
            # NEW: OFA committed date of the quotation; when it is empty the assistant asks the user for it
            if Config.SAP_OFA_FIELD:
                value = self.sap_service.get_quotation_fields(quote_id, [Config.SAP_OFA_FIELD]).get(Config.SAP_OFA_FIELD)
                iso = order_flow.from_odata_date(value) if value else None
                if iso:
                    ctx["draft"]["quote_ofa"] = iso
                else:
                    ctx["draft"].pop("quote_ofa", None)
            # NEW: BFA committed date of the quotation (asked from the user when empty)
            if Config.SAP_BFA_FIELD:
                value = self.sap_service.get_quotation_fields(quote_id, [Config.SAP_BFA_FIELD]).get(Config.SAP_BFA_FIELD)
                iso = order_flow.from_odata_date(value) if value else None
                if iso:
                    ctx["draft"]["quote_bfa"] = iso
                else:
                    ctx["draft"].pop("quote_bfa", None)
            # NEW: delivery committed date of the quotation (asked from the user when empty)
            if Config.SAP_DLV_FIELD:
                value = self.sap_service.get_quotation_fields(quote_id, [Config.SAP_DLV_FIELD]).get(Config.SAP_DLV_FIELD)
                iso = order_flow.from_odata_date(value) if value else None
                if iso:
                    ctx["draft"]["quote_dlv"] = iso
                else:
                    ctx["draft"].pop("quote_dlv", None)
            return None
        # --- OLD: the flow was ended here (no context), so "try again" was treated as a brand-new message and got
        #     the default help text. NEW: the order stays open at the confirm step, so "try again" re-checks the same
        #     quotation (e.g. after the service was activated) and a different quotation number can be given. ---
        ctx["awaiting"] = "confirm"
        return ChatbotResponse(
            message=friendly_sap_error("use quotation " + quote_id, failure.get("status_code"), failure.get("error"))
                    + "\n\nI haven't created anything. Say **try again** to check the quotation again, give me a "
                      "different quotation number, or cancel.",
            success=False, data=failure, error=failure.get("error"), context=ctx,
            suggestions=["Try again", "Cancel"])

    def _submit_order(self, ctx: Dict[str, Any]) -> ChatbotResponse:
        """All details collected and confirmed -> create the order in S/4HANA."""
        d = ctx["draft"]
        if ctx["mode"] == "quote":
            order_data = {
                "reference_quote": d["quote_id"],
                "sales_organization": order_flow.sales_org(ctx),   # OLD: d["sales_organization"] (always asked); now default 1000
                "po_type": order_flow.po_type(ctx),   # NEW: default DE
                # NEW: customer given by the user, else the sold-to party of the quotation
                "customer_id": d.get("customer_id") or d.get("quote_customer"),
                "order_type": order_flow.order_type(ctx),   # OLD: "OR" (was never used)
                "po_type": order_flow.po_type(ctx),
                # --- OLD: "customer_reference": d.get("customer_reference"), ---
                # NEW: the user's reference, else the quotation's
                "customer_reference": d.get("customer_reference") or d.get("quote_cref"),
                # NEW: OFA committed date typed by the user (OData format); otherwise copied from the quotation
                "ofa_date": order_flow.to_odata_date(d["ofa_date"]) if d.get("ofa_date") else None,
                # NEW: BFA committed date typed by the user; otherwise copied from the quotation
                "bfa_date": order_flow.to_odata_date(d["bfa_date"]) if d.get("bfa_date") else None,
                # NEW: delivery committed date typed by the user; otherwise copied from the quotation
                "dlv_date": order_flow.to_odata_date(d["dlv_date"]) if d.get("dlv_date") else None,
                # NEW: optional custom fields typed by the user (API property -> text)
                "extra_fields": order_flow.extra_values(d),
            }
        else:
            order_data = {
                "customer_id": d["customer_id"],
                "material_code": d["material_code"],
                "quantity": float(d["quantity"]),
                "unit": order_flow.UNIT,   # OLD: d.get("unit", "PC") - unit is always TON now
                "sales_organization": order_flow.sales_org(ctx),   # OLD: d["sales_organization"]; now default 1000
                "po_type": order_flow.po_type(ctx),   # NEW: default DE
                "order_type": order_flow.order_type(ctx),   # OLD: "OR" (was never used)
                "customer_reference": d.get("customer_reference"),
            }

        result = self.sap_service.create_sales_order(order_data)

        if result["success"]:
            order_id = result.get("sales_order_id")
            ref = (f" with reference to quotation {d['quote_id']}" if ctx["mode"] == "quote" else "")
            shown = f"**{order_id}**" if order_id and order_id not in ("Unknown", "Created") else "(number not returned)"
            # NEW: read the order back so the user sees what S/4HANA really saved (quantity + unit)
            saved = self._saved_items_text(order_id, ctx["mode"])
            return ChatbotResponse(
                message=f"✅ Done! Sales order {shown} has been created{ref}.\n\n{order_flow.summary(ctx)}\n\n"
                        f"{saved}Anything else I can help with?",
                success=True,
                data=result,
                suggestions=["Create a sales order", "Check order status"]
            )
        # failed: keep the draft so the user can retry or change something
        ctx["awaiting"] = "confirm"
        return ChatbotResponse(
            message=friendly_sap_error("create the sales order", result.get("status_code"), result.get("error"))
                    + "\n\nSay **yes** to try again, tell me what to change, or cancel.",
            success=False,
            data=result,
            error=result.get("error"),
            context=ctx,
            suggestions=["Yes, try again", "Cancel"]
        )

    def _saved_items_text(self, order_id: Optional[str], mode: Optional[str]) -> str:
        """'S/4HANA shows: item 10 - 10 TO ...' read back from the created order (empty text if unavailable)."""
        if not order_id or order_id in ("Unknown", "Created"):
            return ""
        try:
            back = self.sap_service.get_sales_order(order_id)
            if not back.get("success"):
                return ""
            items = ((back["data"].get("d") or {}).get("to_Item") or {}).get("results") or []
            lines, unit_differs = [], False
            for it in items[:5]:
                qty = str(it.get("RequestedQuantity", "")).strip()
                try:
                    qty = f"{float(qty):g}"
                except ValueError:
                    pass
                unit = it.get("RequestedQuantityUnit", "")
                lines.append(f"• item {it.get('SalesOrderItem')}: {it.get('Material', '')} – {qty} {unit}")
                unit_differs = unit_differs or (unit and unit.upper() != order_flow.UNIT.upper())
            if not lines:
                return ""
            text = "What S/4HANA saved:\n" + "\n".join(lines) + "\n"
            if mode == "direct" and unit_differs:
                text += (f"(I sent the unit {order_flow.UNIT}; S/4HANA shows a different unit code above - "
                         f"this can be SAP's own display format or a unit conversion for the material.)\n")
            return text + "\n"
        except Exception as e:  # the order IS created; the read-back is only informational
            logger.warning(f"Could not read back order {order_id}: {type(e).__name__}: {e}")
            return ""

    # --- OLD (replaced by the conversational flow above): asked for customer/material/quantity in ONE
    #     fixed error message, no sales organization, no quotation reference ---
    def _old_handle_create_sales_order(self, entities: Dict[str, Any], original_message: str) -> ChatbotResponse:
        """Handle sales order creation requests"""

        # Check required fields
        required_fields = ['customer_id', 'material_code', 'quantity']
        missing_fields = [field for field in required_fields if not entities.get(field)]

        if missing_fields:
            return ChatbotResponse(
                message=f"Missing information: {', '.join(missing_fields)}\n"
                       f"Example: 'Create order for customer CUST001, material MAT123, quantity 10'",
                success=False,
                error="Missing required fields"
            )

        # Prepare order data with defaults
        order_data = {
            "customer_id": entities.get("customer_id"),
            "material_code": entities.get("material_code"),
            "quantity": entities.get("quantity"),
            "unit": entities.get("unit", "PC"),
            "delivery_date": entities.get("delivery_date"),
            "order_type": "OR"
        }

        # Call SAP service
        result = self.sap_service.create_sales_order(order_data)

        if result["success"]:
            return ChatbotResponse(
                message=f"✅ Sales order created!\n"
                       f"Order ID: {result['sales_order_id']}\n"
                       f"Customer: {order_data['customer_id']}\n"
                       f"Material: {order_data['material_code']}\n"
                       f"Quantity: {order_data['quantity']}",
                success=True,
                data=result
            )
        else:
            return ChatbotResponse(
                # --- PREVIOUS: message=f"❌ Failed to create order: {result.get('error')}", ---
                # --- NEW: plain-language message ---
                message=friendly_sap_error("create the sales order", result.get("status_code"), result.get("error")),
                data=result,  # NEW: expose details (SAP response body) via /data
                success=False,
                error=result.get('error')
            )

    def handle_check_order_status(self, entities: Dict[str, Any], original_message: str) -> ChatbotResponse:
        """Handle order status check requests"""

        order_id = entities.get("order_id")
        if not order_id:
            return ChatbotResponse(
                message="Please provide order ID. Example: 'Check status of order SO12345'",
                success=False,
                error="Order ID not provided"
            )

        result = self.sap_service.get_sales_order(order_id)

        if result["success"]:
            order_data = result["data"].get("d", {})
            response = self.openai_utils.order_status_human_readable(order_data)
            # NEW: always state the referenced quotation (added here, not left to the model's wording)
            ref = recent_orders.reference_text(order_data)
            if ref:
                response = f"{response}\n\n{ref}"

            return ChatbotResponse(
                message=response,
                success=True,
                data=result
            )
        else:
            # --- OLD: always "Order <id> not found" (hid auth / connectivity / server errors) ---
            # return ChatbotResponse(message=f"❌ Order {order_id} not found", success=False,
            #                        error=result.get('error'))
            # --- NEW: only HTTP 404 means "not found"; everything else shows the real error ---
            # --- NEWEST: same logic, but worded in plain language (see utils/error_messages.py) ---
            # if result.get("status_code") == 404:
            #     headline = f"❌ Order {order_id} not found in S/4HANA"
            # else:
            #     headline = f"❌ Could not read order {order_id}"
            # message=f"{headline}\n{result.get('error')}",
            return ChatbotResponse(
                message=friendly_sap_error(f"find sales order {order_id}", result.get("status_code"), result.get("error")),
                success=False,
                data=result,
                error=result.get('error')
            )

    # --- REMOVED: handle_get_price (material price lookup was never implemented - it returned a fixed mock price) ---