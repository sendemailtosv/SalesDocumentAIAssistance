from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel
from service.chatbot_service import ChatbotService  # moved: was "from reuse.chatbot_service import ChatbotService"
from model.entities import ChatbotResponse
from common.logger_utils import setup_logger  # moved: was "from utils.logger_utils import setup_logger"
from security.security_utils import require_auth  # moved: was "from utils.security_utils import require_auth"
import os
from typing import Any, Dict, List, Optional
import uvicorn
from fastapi.middleware.cors import CORSMiddleware

# Allowed origins (frontend URLs)
origins = [
    "http://localhost:8080"   # UI5 local dev server
]

# Setup logging
logger = setup_logger(__name__)

# Initialize FastAPI app
app = FastAPI(
    title="Nucor S/4HANA Sales Order Chatbot",
    description="NLP-powered chatbot for SAP Sales Order operations",
    version="1.0.0"
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,            # list of allowed origins
    allow_credentials=True,
    allow_methods=["*"],              # allow all HTTP methods
    allow_headers=["*"],              # allow all headers
)

# --- OLD: one global ChatbotService shared by all users ---
# chatbot = ChatbotService()
# --- NEW: a ChatbotService is created per request in /chat so each user's JWT / SAP session
#     is isolated (required for principal propagation) ---

class MessageRequest(BaseModel):
    message: str
    # NEW: state of an unfinished conversation flow (e.g. order being collected), echoed from the last response
    context: Optional[Dict[str, Any]] = None

class MessageResponse(BaseModel):
    response: str
    success: bool
    data: dict
    error: str
    # NEW: conversation state to send back with the next message, and quick-reply chips for the UI
    context: Dict[str, Any] = {}
    suggestions: List[str] = []
    form: Dict[str, Any] = {}   # NEW: optional input form (optional custom order fields)

# --- OLD: unauthenticated ---
# @app.post("/chat", response_model=MessageResponse)
# --- NEW: requires a valid XSUAA token with scope $XSAPPNAME.User ---
# --- NEWER: require_auth is a real parameter so we receive the user's JWT ---
# --- OLD (BUG): async def chat_endpoint(...)  - the body makes BLOCKING calls (AI Core, S/4HANA via requests).
#     Inside 'async def' they froze the whole event loop, so while one request waited for SAP (30+ s) the
#     /health check timed out and Cloud Foundry killed the app ("Liveness check unsuccessful" -> CRASHED). ---
# --- NEW (FIX): plain 'def' - FastAPI runs it in a worker thread, so /health and other users stay responsive ---
@app.post("/chat", response_model=MessageResponse)
def chat_endpoint(request: MessageRequest, user_token: Optional[str] = Depends(require_auth)):
    """Main chat endpoint"""
    try:
        logger.info(f"Received message: {request.message}")
        
        # Process the message
        # --- OLD: result = chatbot.process_message(request.message) ---
        # --- NEW: per-request service carrying the user's JWT ---
        chatbot = ChatbotService(user_token=user_token)
        # --- OLD: result = chatbot.process_message(request.message) ---
        # --- NEW: pass the conversation context along ---
        result = chatbot.process_message(request.message, request.context)

        return MessageResponse(
                    response=result.message or "",
                    success=result.success,
                    data=result.data or {},
                    error=result.error or "",
                    context=result.context or {},
                    suggestions=result.suggestions or [],
                    form=result.form or {}   # NEW
                )

        
    except Exception as e:
        logger.error(f"Error in chat endpoint: {str(e)}")
        raise HTTPException(
            status_code=500,
            detail=f"Internal server error: {str(e)}"
        )
   
# NEW (1.4.1): who is logged in, for the greeting ("Good morning, <full name>"). Same authentication as /chat.
@app.get("/me")
def me_endpoint(user_token: Optional[str] = Depends(require_auth)):
    from integration.identity_utils import token_display_name
    return {"name": token_display_name(user_token) or ""}


@app.get("/health")
async def health_check():
    """Health check endpoint"""
    # NEW: 'order_unit' shows which unit of measure the RUNNING app sends (to verify the deployed version)
    from common.config import Config  # moved: was "from utils.config import Config"
    return {"status": "healthy", "service": "SAP Sales Order Chatbot", "order_unit": Config.SAP_ORDER_UNIT}

@app.get("/")
async def root():
    """Root endpoint with API information"""
    return {
        "message": "<h4>Welcome to <a href='https://www.sap.com'>$Srini</a> SAP Sales Order Chatbot API<h4>",
        "version": "1.0.0",
        "endpoints": {
            "chat": "/chat",
            "health": "/health"
        },
        "usage": "Send POST request to /chat with {'message': 'your message here'}"
    }

if __name__ == "__main__":
    logger.info("Starting SAP Sales Order Chatbot...")
    # --- OLD: fixed port 8000 with reload ---
    # uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)
    # --- NEW: Cloud Foundry passes the port in $PORT; defaults to 8000 / reload locally ---
    _port = int(os.getenv("PORT", "8000"))
    uvicorn.run(
        "main:app",
        host="0.0.0.0",
        port=_port,
        reload="PORT" not in os.environ
    )

#http://localhost:8000/docs#    