from app.orchestrator.json_blob import extract_json_object


def test_json_in_fenced_block():
    text = 'План:\n```json\n{"steps": [1, 2]}\n```\nГотово.'
    assert extract_json_object(text) == {"steps": [1, 2]}


def test_fence_without_language():
    assert extract_json_object('```\n{"ok": true}\n```') == {"ok": True}


def test_bare_object_inside_text():
    assert extract_json_object('Ответ модели: {"agent": "Сводка"} — конец') == {"agent": "Сводка"}


def test_broken_json_returns_none():
    assert extract_json_object('```json\n{"steps": [1, 2\n```') is None


def test_array_is_not_an_object():
    assert extract_json_object("```json\n[1, 2]\n```") is None


def test_empty_and_none():
    assert extract_json_object("") is None
    assert extract_json_object(None) is None
    assert extract_json_object("без json") is None
