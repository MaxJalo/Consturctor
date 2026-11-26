from pathlib import Path

from app.tools.ac.workers.outlook_signature import (
    SIGNATURE_LETTER,
    SIGNATURE_MEETING,
    append_outlook_signature,
    load_outlook_signature,
)


def _write_pair(root: Path, name: str, text: str, html: str, picture: bytes | None = None) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / f"{name}.txt").write_text(text, encoding="utf-8")
    (root / f"{name}.htm").write_text(html, encoding="utf-8")
    if picture is not None:
        files = root / f"{name}.files"
        files.mkdir()
        (files / "logo.png").write_bytes(picture)


def test_meeting_and_letter_signatures_are_different(tmp_path: Path) -> None:
    _write_pair(
        tmp_path,
        "совещания",
        "С уважением,\nПодпись для совещаний",
        "<html><body><p>С уважением,</p><p>Подпись для совещаний</p>"
        '<img src="совещания.files/logo.png"></body></html>',
        b"png-meeting",
    )
    _write_pair(
        tmp_path,
        "общая",
        "С уважением,\nПодпись для писем",
        "<html><body><p>Подпись для писем</p></body></html>",
    )
    meeting = load_outlook_signature(SIGNATURE_MEETING, root=tmp_path)
    letter = load_outlook_signature(SIGNATURE_LETTER, root=tmp_path)
    assert meeting is not None and letter is not None
    assert "совещаний" in meeting.text
    assert "писем" in letter.text
    assert meeting.text != letter.text
    fragment, images = meeting.inline_html()
    assert "совещания.files" not in fragment
    assert images and images[0][0].startswith("cid:") is False
    assert images[0][1].name == "logo.png"
    assert f"cid:{images[0][0]}" in fragment


def test_append_uses_the_named_file_once(tmp_path: Path) -> None:
    _write_pair(tmp_path, "совещания", "Блок подписи совещания", "<p>Блок подписи совещания</p>")
    once = append_outlook_signature("Участники", SIGNATURE_MEETING, root=tmp_path)
    twice = append_outlook_signature(once, SIGNATURE_MEETING, root=tmp_path)
    assert once == "Участники\n\nБлок подписи совещания"
    assert twice == once


def test_missing_signature_leaves_the_text(tmp_path: Path) -> None:
    assert load_outlook_signature(SIGNATURE_LETTER, root=tmp_path) is None
    assert append_outlook_signature("Текст", SIGNATURE_LETTER, root=tmp_path) == "Текст"


def test_utf16_signature_file_is_read(tmp_path: Path) -> None:
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "общая.txt").write_bytes("С уважением,\nИз UTF-16".encode("utf-16"))
    loaded = load_outlook_signature("Общая", root=tmp_path)
    assert loaded is not None
    assert "UTF-16" in loaded.text
