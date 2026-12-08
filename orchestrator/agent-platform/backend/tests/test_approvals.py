"""Разрешение всех операций до конца одного запуска агента."""

from types import SimpleNamespace
from unittest.mock import patch

from app.platform.approvals import ApprovalBoard, classify


def test_export_document_create_draft_skips_approval() -> None:
    """Черновик Word без requires_approval не должен упираться в preToolUse."""
    spec = SimpleNamespace(
        name="report.export_document",
        title="Экспорт отчёта в файл",
        side_effect="create_draft",
        requires_approval=False,
    )
    with patch("app.platform.approvals._catalog_tool", return_value=spec):
        assert classify("MCP", {"toolName": "report__export_document", "arguments": {"filename": "Календарь-2026-12-07"}}) is None
        assert classify("MCP:report__export_document", {"filename": "Календарь-2026-12-07"}) is None


def test_write_mcp_still_asks_even_without_requires_approval_flag() -> None:
    spec = SimpleNamespace(
        name="onec.odata_post",
        title="Запись в 1С",
        side_effect="write",
        requires_approval=False,
    )
    with patch("app.platform.approvals._catalog_tool", return_value=spec):
        asked = classify("MCP", {"toolName": "onec__odata_post", "arguments": {"entity": "x"}})
    assert asked is not None
    assert asked.kind == "mcp"
    assert asked.subject == "onec.odata_post"


def test_create_draft_with_requires_approval_still_asks() -> None:
    spec = SimpleNamespace(
        name="outlook.create_event",
        title="Встреча",
        side_effect="create_draft",
        requires_approval=True,
    )
    with patch("app.platform.approvals._catalog_tool", return_value=spec):
        asked = classify("MCP", {"toolName": "outlook__create_event", "arguments": {}})
    assert asked is not None
    assert asked.subject == "outlook.create_event"


def test_allow_all_covers_later_operations_until_the_run_ends() -> None:
    board = ApprovalBoard()
    shell = classify("Shell", {"command": "Remove-Item x"})
    assert shell is not None
    board.ask("session", shell)
    board.decide("session", shell.id, allow=True, allow_all=True)

    other = classify("Shell", {"command": "git push"})
    write = classify("Write", {"path": "a.txt", "contents": "hi"})
    assert other is not None and write is not None
    assert board.allows_all("session")
    assert board.remembered("session", other)
    assert board.remembered("session", write)

    board.cancel("session")
    assert not board.allows_all("session")
    assert not board.remembered("session", other)


def test_remember_one_command_does_not_allow_other_operations() -> None:
    board = ApprovalBoard()
    first = classify("Shell", {"command": "Remove-Item x"})
    assert first is not None
    board.ask("session", first)
    board.decide("session", first.id, allow=True, remember=True)

    same = classify("Shell", {"command": "Remove-Item y"})
    other = classify("Shell", {"command": "git push"})
    write = classify("Write", {"path": "a.txt", "contents": "hi"})
    assert same is not None and other is not None and write is not None
    assert board.remembered("session", same)
    assert not board.remembered("session", other)
    assert not board.remembered("session", write)
    assert not board.allows_all("session")
