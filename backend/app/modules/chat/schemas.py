from __future__ import annotations

from pydantic import BaseModel, Field


class ChatCommandIn(BaseModel):
    type: str
    client_id: str = ""
    thread_id: str = ""
    message_id: str = ""
    peer_id: str = ""
    kind: str = ""
    category: str = ""
    origin: str = ""
    subject: str = ""
    text: str = ""
    file_ids: list[str] = Field(default_factory=list)
    reply_label: str = ""
    reply_text: str = ""
    reply_kind: str = ""
    private: bool = False
    status: str = ""
    ticket_id: str = ""
    assigned_to: str = ""
    priority: str = ""
    due_on: str = ""


class ActivityIn(BaseModel):
    status: str


class ChatTaskDueIn(BaseModel):
    due: str = ""
    fio: str = ""
    session_login: str = ""
    username: str = ""
    password: str = ""
    erp_login: str = ""
    erp_password: str = ""
