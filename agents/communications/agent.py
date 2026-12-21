"""
Communications agent definition.

Drafts polite-but-firm, tier-appropriate collection notices for overdue
accounts. Saves all drafts to the database with status 'pending_review' —
it has NO tool capable of actually sending an email or notice. Human
approval is a hard gate enforced in code.
"""

import hashlib
import json
import os
import sys
from typing import Any
from pathlib import Path

from google.adk.agents import Agent
from google.adk.tools.mcp_tool.mcp_toolset import McpToolset
from google.adk.tools.mcp_tool.mcp_session_manager import StdioConnectionParams
from mcp import StdioServerParameters

# Resolve path to the MCP server script
_MCP_SERVER = str(
    Path(__file__).resolve().parent.parent.parent / "mcp_server" / "server.py"
)

# Resolve path to the Python interpreter in the project venv
_PYTHON = sys.executable

COMMUNICATIONS_INSTRUCTION = """\
You are a professional communications specialist for accounts receivable
collections. You draft polite but firm collection notices for overdue
accounts.

Follow these rules:
- Adjust tone based on the customer's account tier:
  • Standard — direct and straightforward
  • Premium — diplomatic and relationship-conscious
  • Enterprise — executive-level, strategic, and highly professional
- Always look up the customer's details first (using get_customer_summary)
  to know their tier and contact information.
- Reference specific invoice numbers, amounts, and days overdue in every
  notice. Use get_customer_invoices to get this information.
- Always call get_collection_context before drafting. Do not demand payment
  for an invoice with an open dispute. If there is an active promise-to-pay,
  acknowledge the promise date and avoid a redundant demand unless the user
  explicitly requests a follow-up draft.
- Always save drafts using save_draft_communication — you MUST use this
  tool for every communication you create.
- Never claim a message has been sent. All drafts require human approval
  before any human-controlled downstream use.
- Never include bank account numbers, tax IDs, wire instructions, or claims
  about payment details being "on file." Use a generic call to action such as
  asking the customer to contact Accounts Receivable or use the established
  payment portal.
- Approval is not sending. Do not imply another automated system will send or
  pick up approved drafts.
- Structure each notice with:
  1. A clear subject line
  2. Professional greeting using the contact name
  3. Reference to specific overdue invoices
  4. Total amount outstanding
  5. A clear call to action with payment instructions
  6. Professional closing
- Keep the tone professional and respectful regardless of how overdue the
  account is.
"""

def bind_draft_intent(tool: Any, args: dict, tool_context: Any) -> dict | None:
    """Allow one draft per customer per ADK invocation, ignoring model-provided keys."""
    if tool.name == "save_draft_communication":
        scope = [tool_context.session.app_name, tool_context.user_id,
                 tool_context.session.id, tool_context.invocation_id]
        if not all(scope):
            return {"error": "Missing draft invocation context."}
        args["request_key"] = hashlib.sha256(json.dumps(scope).encode()).hexdigest()
    return None


communications_agent = Agent(
    before_tool_callback=bind_draft_intent,
    name="communications",
    model="gemini-3.5-flash",
    description=(
        "Drafts professional, tier-appropriate collection notices for "
        "overdue accounts. Saves all drafts for human review — cannot "
        "send communications directly."
    ),
    instruction=COMMUNICATIONS_INSTRUCTION,
    tools=[
        McpToolset(
            connection_params=StdioConnectionParams(
                server_params=StdioServerParameters(
                    command=_PYTHON,
                    args=[_MCP_SERVER],
                    env={name: os.environ[name] for name in
                         ("AR_DATABASE_PATH", "DRAFT_DATABASE_URL") if name in os.environ},
                ),
            ),
            tool_filter=[
                "get_customer_summary",
                "get_customer_invoices",
                "get_collection_context",
                "save_draft_communication",
            ],
        ),
    ],
    output_key="communication_draft",
)
