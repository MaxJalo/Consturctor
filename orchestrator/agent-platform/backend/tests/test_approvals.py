"""Разрешение всех операций до конца одного запуска агента."""

from app.platform.approvals import ApprovalBoard, classify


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
