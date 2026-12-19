sap.ui.define([
    "sap/ui/core/mvc/Controller",
    "sap/m/MessageToast",
    "sap/m/HBox",
    "sap/m/VBox",
    "sap/m/Text",
    "sap/m/Button",
    "sap/m/Avatar",
    "sap/m/FormattedText",
    "sap/ui/core/HTML",
    "sap/m/Panel",
    "sap/m/Input",
    "sap/m/Label"
], function (Controller, MessageToast, HBox, VBox, Text, Button, Avatar, FormattedText, HTML, Panel, Input, Label) {
    "use strict";

    // Plain-language sentence per HTTP status when the backend itself cannot be reached / refuses us
    var HTTP_MESSAGES = {
        0: "I couldn't reach the assistant service. Please check your connection and try again.",
        401: "Your session has expired or is not valid. Please refresh the page or sign in again.",
        403: "You don't have access to this assistant. Please ask your administrator for the AIChat_User role.",
        404: "The assistant service could not be found. Please contact support.",
        502: "The assistant service is temporarily unavailable. Please try again in a moment.",
        503: "The assistant service is temporarily unavailable. Please try again in a moment.",
        504: "The assistant took too long to respond. Please try again."
    };

    // OLD (see app/aichat/_backup_old_ui/): messages were sap.m.FeedListItem entries in a List, the list
    // grew below the prompt box and the whole page had to scroll. NEW: chat bubbles in a scroll container
    // above a fixed prompt box, a typing indicator, quick-reply chips and a conversation context that is
    // sent back to the backend so the assistant can ask follow-up questions (e.g. creating an order).
    return Controller.extend("sales.assistdestaicore.controller.Main", {

        onInit: function () {
            this._context = null;      // state of an unfinished flow, echoed back by the backend
            this._lastData = null;     // 'data' of the last response, shown by /data
            this._bBusy = false;

            // Enter sends, Shift+Enter inserts a new line
            this.byId("userInput").addEventDelegate({
                onkeydown: function (oEvent) {
                    if (oEvent.which === 13 && !oEvent.shiftKey) {
                        oEvent.preventDefault();
                        this.onSendRequest();
                    }
                }.bind(this)
            });

            // --- OLD: this._showWelcome(); ---
            // --- NEW (1.4.1): greeting with the logged-in user's full name and the time of day ---
            this._startWelcome();
            // let the user type right away
            setTimeout(function () { this.byId("userInput").focus(); }.bind(this), 300);
        },

        // ------------------------------------------------------------------ user actions
        onSendRequest: function () {
            var oInput = this.byId("userInput");
            var sText = (oInput.getValue() || "").trim();
            if (!sText) {
                return;
            }
            oInput.setValue("");
            this._send(sText);
        },

        // NEW: click on an example in the "What I can do" panel sends it as a message
        onExample: function (oEvent) {
            this._send(oEvent.getSource().getText());
        },

        // NEW: collapse / expand the right side panel
        onToggleHelp: function () {
            var oPanel = this.byId("helpPanel");
            var bCollapse = !oPanel.hasStyleClass("nucHelpCollapsed");
            oPanel.toggleStyleClass("nucHelpCollapsed", bCollapse);
            this.byId("helpBody").setVisible(!bCollapse);
            this.byId("helpTitle").setVisible(!bCollapse);
            var oBtn = this.byId("helpToggle");
            oBtn.setIcon(bCollapse ? "sap-icon://navigation-left-arrow" : "sap-icon://navigation-right-arrow");
            oBtn.setTooltip(bCollapse ? "Expand" : "Collapse");
        },

        onNewChat: function () {
            this._context = null;
            this._lastData = null;
            this._removeTyping();
            this._removeChips();
            this._removeForm();
            this._cancelTyping();
            this.byId("chatMessages").destroyItems();
            this._setBusy(false);
            // --- OLD: this._showWelcome(); ---
            this._showWelcome(this._userName);
        },

        // ------------------------------------------------------------------ sending
        _send: function (sText, sDisplayText) {
            if (this._bBusy) {
                return;
            }
            this._finishTyping();   // NEW: show the rest of a message that is still being written
            this._removeChips();
            this._removeForm();   // NEW: the form belongs to the last bot message
            this._addMessage("user", sDisplayText || sText);

            // Local command: show details of the last response
            if (sText === "/data") {
                this._addMessage("bot", this._formatLastData());
                return;
            }

            this._setBusy(true);
            this._showTyping();

            var that = this;
            $.ajax({
                // relative to the app: routed by the (managed) approuter (xs-app.json -> destination
                // sales-assist-dest-aicore-srv-api) in Work Zone, and still /chat locally (fiori-tools-proxy)
                url: sap.ui.require.toUrl("sales/assistdestaicore/chat"),
                method: "POST",
                contentType: "application/json",
                // NEW: 'context' carries an unfinished flow (e.g. order being collected) to the backend
                data: JSON.stringify({ message: sText, context: this._context }),
                success: function (oResponse) {
                    that._removeTyping();
                    that._setBusy(false);

                    var oCtx = oResponse.context;
                    that._context = (oCtx && Object.keys(oCtx).length) ? oCtx : null;
                    that._lastData = oResponse.data;

                    var aChips = (oResponse.suggestions || []).map(function (s) {
                        return { label: s, text: s };
                    });
                    // order details are available through /data - offer them as a quick reply
                    if (oResponse.data && oResponse.data.data && oResponse.data.data.d) {
                        aChips.push({ label: "Show order details", text: "/data" });
                    }
                    // NEW: optional input form (the optional custom order fields) under the message
                    var oForm = (oResponse.form && oResponse.form.fields && oResponse.form.fields.length) ? oResponse.form : null;
                    that._addMessage("bot", oResponse.response || "(empty response)", { chips: aChips, form: oForm });
                },
                error: function (oError) {
                    that._removeTyping();
                    that._setBusy(false);
                    console.error("Error in POST:", oError);
                    var sDetail = (oError.responseJSON && (oError.responseJSON.detail || oError.responseJSON.error)) ||
                                  oError.statusText || "no details";
                    if (typeof sDetail !== "string") {
                        sDetail = JSON.stringify(sDetail);
                    }
                    var sMsg = "❌ " + (HTTP_MESSAGES[oError.status] ||
                               "Something went wrong while contacting the assistant. Please try again.") +
                               "\n\nTechnical detail: HTTP " + oError.status + " - " + sDetail;
                    that._addMessage("bot", sMsg, { error: true });
                }
            });
        },

        _setBusy: function (bBusy) {
            this._bBusy = bBusy;
            this.byId("sendBtn").setEnabled(!bBusy);
        },

        // ------------------------------------------------------------------ rendering
        // NEW (1.4.1): ask the backend who is logged in (GET /me), then greet. If it does not answer within 2.5 s
        // (or fails) the greeting is shown without a name, so the app never waits on it.
        _startWelcome: function () {
            var that = this, bDone = false;
            var fnShow = function (sName) {
                if (bDone) { return; }
                bDone = true;
                that._userName = sName || "";
                that._showWelcome(that._userName);
            };
            setTimeout(function () { fnShow(""); }, 2500);
            $.ajax({
                url: sap.ui.require.toUrl("sales/assistdestaicore/me"),
                method: "GET",
                success: function (o) { fnShow(o && typeof o.name === "string" ? o.name : ""); },
                error: function () { fnShow(""); }
            });
        },

        _greeting: function () {
            var h = new Date().getHours();
            return h < 12 ? "Good morning" : (h < 17 ? "Good afternoon" : "Good evening");
        },

        _showWelcome: function (sName) {
            // --- OLD: "Hi! I'm your Sales Order assistant. I can **create sales orders** ... What would you like to do?" ---
            // --- NEW: "Good morning, <full name>!" + what can I help with + what the assistant can do, written live ---
            var sText = this._greeting() + (sName ? ", " + sName : "") + "! I'm your Sales Order assistant. " +
                "**What can I help you with today?**\n\n" +
                "Here is what I can do:\n" +
                "\u2022 **Create a sales order** from a quotation\n" +
                "\u2022 **Check the status** of an order\n" +
                "\u2022 **Show your recent orders**, with item details if you like (e.g. \"orders from the past 10 days\")\n" +
                "\u2022 **List quotations**: the latest, your own, or open ones with no sales order yet";
            this._typeMessage(sText, [
                { label: "Create a sales order", text: "Create a sales order" },
                { label: "Show my recent orders", text: "Show my recent orders" },
                { label: "Orders from the past 10 days", text: "Get me orders from the past 10 days" },
                { label: "Check order status", text: "Check order status" }
                // --- REMOVED chip: { label: "Get material price", ... } (feature never implemented) ---
            ]);
        },

        /** NEW: "live writing": a bot message that is typed out one character at a time, then gets its chips.
         *  SMOOTH: one character per step with a short natural pause after , . ! ? : and line breaks.
         *  (OLD: 3 characters every 20 ms - it came out far too fast.) Change TYPE_MS to make it faster / slower. */
        _typeMessage: function (sText, aChips) {
            this._cancelTyping();
            var TYPE_MS = 15;                      // delay per character (about 65 characters per second)
            var oFt = this._addMessage("bot", "");
            var that = this, i = 0;
            var oState = { ft: oFt, text: sText, chips: aChips, timer: null };
            this._typing = oState;
            var fnPause = function (c) {
                if (c === "\n") { return 90; }
                if (c === "." || c === "!" || c === "?" || c === ":") { return 110; }
                if (c === ",") { return 45; }
                return 0;
            };
            var fnStep = function () {
                if (that._typing !== oState) { return; }          // finished or cancelled meanwhile
                i += 1;
                if (i >= sText.length) {
                    that._finishTyping();
                    return;
                }
                var sPart = sText.slice(0, i);
                if ((sPart.match(/\*\*/g) || []).length % 2) {
                    sPart += "**";      // keep an unfinished **bold** from showing the asterisks
                }
                oFt.setHtmlText(that._toHtml(sPart + "\u258D"));   // block cursor at the end
                that._scrollToBottom();
                oState.timer = setTimeout(fnStep, TYPE_MS + fnPause(sText.charAt(i - 1)));
            };
            oState.timer = setTimeout(fnStep, 250);              // a short beat before the first character
        },

        /** Show the whole text at once (also used when the user sends something while it is still being written). */
        _finishTyping: function () {
            var o = this._typing;
            if (!o) { return; }
            clearTimeout(o.timer);
            this._typing = null;
            o.ft.setHtmlText(this._toHtml(o.text));
            if (o.chips && o.chips.length) { this._addChips(o.chips); }
            this._scrollToBottom();
        },

        _cancelTyping: function () {
            if (this._typing) {
                clearTimeout(this._typing.timer);
                this._typing = null;
            }
        },

        /** Adds a chat bubble (role 'bot' | 'user') and scrolls to it. */
        _addMessage: function (sRole, sText, mOptions) {
            mOptions = mOptions || {};
            var bBot = sRole === "bot";
            var oBox = this.byId("chatMessages");

            var oFt = new FormattedText({ htmlText: this._toHtml(sText), convertLinksToAnchorTags: "All" });
            var oBubble = new VBox({
                renderType: "Bare",
                items: [
                    oFt,
                    new Text({
                        text: new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }),
                        wrapping: false
                    }).addStyleClass("nucTime")
                ]
            }).addStyleClass("nucBubble " + (bBot ? "nucBubbleBot" : "nucBubbleUser") +
                             (mOptions.error ? " nucBubbleError" : ""));

            var oAvatar = new Avatar({
                displaySize: "XS",
                src: bBot ? "sap-icon://ai" : "sap-icon://person-placeholder"
            }).addStyleClass(bBot ? "nucAvatarBot" : "nucAvatarUser");

            oBox.addItem(new HBox({
                renderType: "Bare",
                alignItems: "End",
                justifyContent: bBot ? "Start" : "End",
                items: bBot ? [oAvatar, oBubble] : [oBubble, oAvatar]
            }).addStyleClass("nucRow"));

            this._removeForm();
            if (mOptions.form) {
                this._addForm(mOptions.form);
            }
            if (mOptions.chips && mOptions.chips.length) {
                this._addChips(mOptions.chips);
            }
            this._scrollToBottom();
            return oFt;   // NEW: the typewriter updates this text while it writes
        },

        /** NEW: a collapsible form under the last bot message. One input per optional field, filled with the value
         *  from the quotation when there is one. "Apply" sends only the values the user changed, as
         *  "API_FIELD=value; ..." (the backend understands that), and shows readable labels in the chat. */
        _addForm: function (oForm) {
            var that = this;
            var aInputs = [];
            var aRows = oForm.fields.map(function (f) {
                var oInput = new Input({
                    value: f.value || "",
                    placeholder: "optional",
                    width: "100%",
                    maxLength: 35,
                    description: f.source === "quotation" ? "from quotation" : (f.source === "you" ? "entered" : "")
                }).addStyleClass("nucFormInput");
                aInputs.push({ key: f.key, label: f.label, original: f.value || "", input: oInput });
                return new HBox({
                    renderType: "Bare",
                    alignItems: "Center",
                    items: [
                        new Label({ text: f.label, width: "14rem", wrapping: true }).addStyleClass("nucFormLabel"),
                        oInput
                    ]
                }).addStyleClass("nucFormRow");
            });
            var oApply = new Button({
                text: "Apply",
                type: "Emphasized",
                press: function () {
                    var aChanged = aInputs.filter(function (o) {
                        var sNew = (o.input.getValue() || "").trim();
                        return sNew && sNew !== o.original && !/[;,=]/.test(sNew);
                    });
                    if (!aChanged.length) {
                        MessageToast.show("Nothing changed - edit a value first.");
                        return;
                    }
                    that._send(
                        aChanged.map(function (o) { return o.key + "=" + o.input.getValue().trim(); }).join("; "),
                        "Set: " + aChanged.map(function (o) { return o.label + " " + o.input.getValue().trim(); }).join(", ")
                    );
                }
            });
            this._oForm = new Panel({
                headerText: oForm.title,
                expandable: true,
                // --- OLD: expanded: true ---
                // NEW: hidden by default; the user opens it with the arrow when they want to enter values
                expanded: false,
                width: "100%",
                content: [
                    new Text({ text: oForm.note }).addStyleClass("nucFormNote"),
                    new VBox({ renderType: "Bare", items: aRows }),
                    new HBox({ renderType: "Bare", justifyContent: "End", items: [oApply] }).addStyleClass("nucFormBtns")
                ]
            }).addStyleClass("nucForm");
            this.byId("chatMessages").addItem(this._oForm);
        },

        _removeForm: function () {
            if (this._oForm) {
                this._oForm.destroy();
                this._oForm = null;
            }
        },

        /** Quick-reply buttons below the last bot message. Clicking one sends it as the user's reply. */
        _addChips: function (aChips) {
            var that = this;
            this._removeChips();
            this._oChips = new HBox({
                renderType: "Bare",
                wrap: "Wrap",
                items: aChips.map(function (oChip) {
                    return new Button({
                        text: oChip.label,
                        press: function () {
                            that._send(oChip.text, oChip.label);
                        }
                    }).addStyleClass("nucChip");
                })
            }).addStyleClass("nucChips");
            this.byId("chatMessages").addItem(this._oChips);
        },

        _removeChips: function () {
            if (this._oChips) {
                this._oChips.destroy();
                this._oChips = null;
            }
        },

        _showTyping: function () {
            this._removeTyping();
            var oBubble = new VBox({
                renderType: "Bare",
                items: [new HTML({ content: "<div class='nucDots'><span></span><span></span><span></span></div>" })]
            }).addStyleClass("nucBubble nucBubbleBot");
            this._oTyping = new HBox({
                renderType: "Bare",
                alignItems: "End",
                items: [new Avatar({ displaySize: "XS", src: "sap-icon://ai" }).addStyleClass("nucAvatarBot"), oBubble]
            }).addStyleClass("nucRow");
            this.byId("chatMessages").addItem(this._oTyping);
            this._scrollToBottom();
        },

        _removeTyping: function () {
            if (this._oTyping) {
                this._oTyping.destroy();
                this._oTyping = null;
            }
        },

        _scrollToBottom: function () {
            var oScroll = this.byId("chatScroll");
            // wait until the new bubble is rendered, then scroll the conversation area (not the page)
            setTimeout(function () {
                oScroll.scrollTo(0, 1000000, 200);
            }, 80);
            // keep the cursor in the prompt box after a reply arrives, and make the box glow briefly
            setTimeout(function () {
                if (!this._bBusy) {
                    this.byId("userInput").focus();
                    var oCard = this.byId("composerCard");
                    oCard.removeStyleClass("nucPulse");
                    void (oCard.getDomRef() && oCard.getDomRef().offsetWidth);   // restart the CSS animation
                    oCard.addStyleClass("nucPulse");
                }
            }.bind(this), 350);
        },

        /** Escape HTML, then support **bold** and line breaks (FormattedText allows <strong> and <br>). */
        _toHtml: function (sText) {
            return String(sText === undefined || sText === null ? "" : sText)
                .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
                .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
                .replace(/\r?\n/g, "<br>");
        },

        /** Text for the /data command (order header of the last response). */
        _formatLastData: function () {
            var oD = this._lastData && this._lastData.data && this._lastData.data.d;
            if (!oD) {
                return "No data available";
            }
            return "Sales Order: " + oD.SalesOrder + "\n" +
                   "Sales Organization: " + oD.SalesOrganization + "\n" +
                   "Distribution Channel: " + oD.DistributionChannel + "\n" +
                   "Sold To Party: " + oD.SoldToParty + "\n" +
                   "Total Net Amount: " + oD.TotalNetAmount + "\n" +
                   "Overall Delivery Status: " + oD.OverallDeliveryStatus;
        }
    });
});
