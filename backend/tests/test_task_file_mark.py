import base64

from app.services.docflow_document_create import _decode_files
from app.services.task_file_mark import split_task_mark, stamp_filename


def test_stamp_puts_the_task_id_before_the_extension():
    name = stamp_filename("Отчёт.pdf", "65d190fa-dc30-11f1-98c0-6cb31113810c")

    clean, task_id = split_task_mark(name.removesuffix(".pdf"))
    assert clean == "Отчёт"
    assert task_id == "65d190fa-dc30-11f1-98c0-6cb31113810c"
    assert name.endswith(".pdf")


def test_stamp_does_not_double_an_existing_mark():
    once = stamp_filename("Отчёт.pdf", "task-1")

    assert stamp_filename(once, "task-2") == "Отчёт [t:task-2].pdf"


def test_short_or_empty_task_id_is_left_unmarked():
    assert stamp_filename("Отчёт.pdf", "") == "Отчёт.pdf"
    assert stamp_filename("Отчёт.pdf", "bad id") == "Отчёт.pdf"


def test_long_name_keeps_the_mark_inside_the_description_limit():
    name = stamp_filename("я" * 200 + ".pdf", "task-1")
    stem = name.removesuffix(".pdf")

    assert len(stem) <= 150
    assert stem.endswith(" [t:task-1]")


def test_protocol_mark_lands_on_the_docflow_row_and_survives_the_register_merge():
    from app.services.docflow_protocols import _give_marked_files, _merge_listed_tasks

    register = [{"n": 1, "text": "Подготовить отчёт", "responsible": "Иванов", "files": [], "executed": False}]
    docflow = [{
        "n": 1,
        "text": "Подготовить отчёт",
        "responsible": "Иванов",
        "task_ids": ["task-1"],
        "files": [],
        "executed": True,
    }]
    files = {
        "file-1": {"id": "file-1", "name": "Отчёт.pdf", "task_id": "task-1"},
        "file-2": {"id": "file-2", "name": "Скан.pdf"},
    }

    _give_marked_files(docflow, files)
    fresh = _merge_listed_tasks(register, docflow)

    assert "task_ids" not in docflow[0]
    assert fresh == []
    assert [item["id"] for item in register[0]["files"]] == ["file-1"]


def test_decode_files_stamps_the_name_from_task_id():
    payload = [{"name": "Отчёт.pdf", "base64": base64.b64encode(b"hi").decode(), "task_id": "task-1"}]

    decoded = _decode_files(payload)

    assert decoded[0][0] == "Отчёт [t:task-1].pdf"
    assert decoded[0][1] == b"hi"
