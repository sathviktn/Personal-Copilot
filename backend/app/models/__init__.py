"""ORM model registry. Importing this package registers all models on Base.

Alembic's ``env.py`` and the drift test import this package for its side
effect, so every model module must be listed here or autogenerate and
``compare_metadata`` will not see its table.
"""

from app.models.answer_trace import AnswerTraceRecord
from app.models.chunk import ChunkRecord
from app.models.conversation import ConversationRecord, MessageRecord
from app.models.email_fact import EmailFactRecord
from app.models.gmail_sync_state import GmailSyncStateRecord
from app.models.reminder import ReminderRecord
from app.models.source import SourceRecord

__all__ = [
    "AnswerTraceRecord",
    "ChunkRecord",
    "ConversationRecord",
    "EmailFactRecord",
    "GmailSyncStateRecord",
    "MessageRecord",
    "ReminderRecord",
    "SourceRecord",
]
