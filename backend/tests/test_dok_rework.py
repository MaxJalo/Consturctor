from datetime import datetime
from xml.etree import ElementTree as ET

from app.tools.onec.dok_rework import apply_checkup_return, apply_task_due, shift_performer_due
from app.tools.onec.dok_soap import DM_NS, xml_text


def _checkup() -> ET.Element:
    checkup = ET.Element(f"{{{DM_NS}}}task")
    ET.SubElement(checkup, f"{{{DM_NS}}}checkResults")
    return checkup


def test_return_history_keeps_reviewer_comment():
    checkup = _checkup()
    apply_checkup_return(
        checkup,
        datetime(2026, 10, 28, 18, 0),
        comment="Нет подписи директора.\nПриложите скан.",
    )
    result = checkup.find(f"{{{DM_NS}}}checkResults")

    assert xml_text(result, "m:returned") == "true"
    assert xml_text(result, "m:checkComment") == "Нет подписи директора.\nПриложите скан."


def test_return_without_comment_keeps_due_note():
    checkup = _checkup()
    apply_checkup_return(checkup, datetime(2026, 10, 28, 18, 0), comment="  ")
    result = checkup.find(f"{{{DM_NS}}}checkResults")

    assert xml_text(result, "m:checkComment") == "Новый срок исполнения: 28.10.2026 18:00:00"


def test_shift_performer_due_replaces_duration_with_exact_date():
    performer = ET.fromstring(
        f'<m:performers xmlns:m="{DM_NS}">'
        "<m:dueDateDays>5</m:dueDateDays>"
        "<m:dueDateHours>0</m:dueDateHours>"
        "<m:dueDateMinutes>0</m:dueDateMinutes>"
        "<m:dueDateSpecificationOption><m:name>Длительность</m:name></m:dueDateSpecificationOption>"
        "</m:performers>"
    )
    shift_performer_due(performer, datetime(2026, 11, 13, 23, 59, 59))

    assert xml_text(performer, "m:dueDate") == "2026-11-13T23:59:59"
    assert xml_text(performer, "m:personalDueDate") == "2026-11-13T23:59:59"
    assert xml_text(performer, "m:dueDateDays") == "0"
    assert xml_text(performer, "m:dueDateSpecificationOption/m:name") == "Точный срок"
    assert xml_text(performer, "m:dueDateSpecificationOption/m:objectID/m:id") == "ТочныйСрок"


def test_apply_task_due_replaces_empty_1c_date():
    task = ET.fromstring(
        f'<m:task xmlns:m="{DM_NS}" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
        '<m:dueDate xsi:nil="true">0001-01-01T00:00:00</m:dueDate>'
        "</m:task>"
    )
    apply_task_due(task, datetime(2026, 11, 13, 23, 59, 59))
    due = task.find(f"{{{DM_NS}}}dueDate")

    assert due is not None
    assert due.text == "2026-11-13T23:59:59"
    assert "{http://www.w3.org/2001/XMLSchema-instance}nil" not in due.attrib
