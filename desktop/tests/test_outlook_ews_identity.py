import pytest

from app.tools.ac.workers import outlook_ews_user as ews
from app.tools.ac.workers.outlook_ews_user import OutlookEwsUserError, _pick_saved_identity

OFFICE_2013 = ("MicrosoftOffice15_Data:SSPI:turbo-don\\old.user", "", "pass-2013")
OFFICE_CLASSIC = ("MicrosoftOffice16_Data:SSPI:turbo-don\\d.mangasaryan", "", "pass-classic")
PLAIN = ("autodiscover.turbo-don.ru", "turbo-don\\d.mangasaryan", "pass-plain")
UNRELATED = ("gh:github.com:Turbodon018", "Turbodon018", "token")


def test_office_2013_comes_first():
    assert _pick_saved_identity([PLAIN, OFFICE_CLASSIC, OFFICE_2013]) == ("turbo-don\\old.user", "pass-2013")


def test_classic_outlook_when_office_2013_is_missing():
    assert _pick_saved_identity([UNRELATED, PLAIN, OFFICE_CLASSIC]) == (
        "turbo-don\\d.mangasaryan",
        "pass-classic",
    )


def test_plain_windows_credential_when_no_office_entry():
    assert _pick_saved_identity([UNRELATED, PLAIN]) == ("turbo-don\\d.mangasaryan", "pass-plain")


def test_mail_host_counts_as_plain_credential():
    mail = ("MAIL.turbo-don.ru", "turbo-don\\d.mangasaryan", "pass-mail")
    assert _pick_saved_identity([mail]) == ("turbo-don\\d.mangasaryan", "pass-mail")


def test_nothing_suitable():
    empty_user = ("autodiscover.turbo-don.ru", "", "pass")
    no_user_in_target = ("MicrosoftOffice16_Data:SSPI:", "", "pass")
    assert _pick_saved_identity([UNRELATED, empty_user, no_user_in_target]) is None


def _fake_exchange(monkeypatch, saved, accepted):
    sent = []

    def exchange_once(_host, _path, _body, identity):
        sent.append(identity)
        return (200, "<ok/>") if identity is not None and identity == accepted else (401, "")

    monkeypatch.setattr(ews, "_REJECTED_IDENTITY", None)
    monkeypatch.setattr(ews, "_exchange_once", exchange_once)
    monkeypatch.setattr(ews, "_office_sspi_identity", lambda: saved[0])
    return sent


def test_rejected_password_is_not_sent_again(monkeypatch):
    stale = ("turbo-don\\d.mangasaryan", "old")
    sent = _fake_exchange(monkeypatch, [stale], accepted=None)
    for _ in range(3):
        with pytest.raises(OutlookEwsUserError, match="не принял сохранённый вход"):
            ews._winhttp_post("mail", "/EWS", b"")
    assert sent.count(stale) == 1


def test_new_saved_password_is_tried_after_rejection(monkeypatch):
    stale = ("turbo-don\\d.mangasaryan", "old")
    fresh = ("turbo-don\\d.mangasaryan", "new")
    saved = [stale]
    sent = _fake_exchange(monkeypatch, saved, accepted=fresh)
    with pytest.raises(OutlookEwsUserError):
        ews._winhttp_post("mail", "/EWS", b"")
    saved[0] = fresh
    assert ews._winhttp_post("mail", "/EWS", b"") == "<ok/>"
    assert sent.count(fresh) == 1


def test_no_saved_login_explains_what_to_do(monkeypatch):
    _fake_exchange(monkeypatch, [None], accepted=None)
    with pytest.raises(OutlookEwsUserError, match="сохранённого входа Outlook на этом компьютере нет"):
        ews._winhttp_post("mail", "/EWS", b"")
