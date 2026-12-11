from typing import Dict, Any
from integration.llm_utils import LLMExtractor  # was: utils.openai_utils.OpenAIExtractor  # moved: was "from utils.llm_utils import LLMExtractor"
from common.logger_utils import setup_logger  # moved: was "from utils.logger_utils import setup_logger"

logger = setup_logger(__name__)

# --- OLD: def extract_sales_order_details(user_query: str) ---
# --- NEW: optional context_hint (which question the user is answering in a multi-turn flow) ---
def extract_sales_order_details(user_query: str, context_hint: str = "") -> Dict[str, Any]:
    """Extract sales order details using SAP AI Core - main function"""
    extractor = LLMExtractor()
    result = extractor.extract_sales_order_details(user_query, context_hint)
    print("Extracted details:", result)
    return result
