"""Chat: conversations with a model through the Model Gateway, stored in SQLite.

Chat only talks. It has no tools and cannot run agents, write files or run
commands; to get work done, the user turns an idea into an execution.
"""

from .service import (
    CHAT_SYSTEM_PROMPT,
    ChatMessage,
    ChatService,
    Conversation,
    ConversationBusyError,
    ConversationNotFoundError,
    ConversationPage,
    ConversationSummary,
    MessageTooLongError,
)
from .store import ChatStore

__all__ = [
    "CHAT_SYSTEM_PROMPT",
    "ChatMessage",
    "ChatService",
    "ChatStore",
    "Conversation",
    "ConversationBusyError",
    "ConversationNotFoundError",
    "ConversationPage",
    "ConversationSummary",
    "MessageTooLongError",
]
