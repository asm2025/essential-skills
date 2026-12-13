import re
from pathlib import Path

import pytest

from ws import draft
from ws.cli import RuntimeFailure
from ws.sources import outlook_com
from ws.sources.base import SourceUnavailable

SIGNATURE_BODY = "<html><BODY lang=EN-US style='x'><p>-- Sig</p></BODY></html>"
SCRIPTS = Path(__file__).resolve().parents[4] / "skills" / "work-summary" / "scripts"


class Fake:
    """A plain object with COM attribute names."""

    def __init__(self, **attrs):
        self.__dict__.update(attrs)


class FakeComError(Exception):
    pass


class FakeMail:
    """A mail item whose Display fills in the signature, and whose Send must never be called."""

    def __init__(self, display_error=None, save_error=None):
        self.calls = []
        self.HTMLBody = ""
        self.Subject = self.To = self.CC = ""
        self.SendUsingAccount = self.account_at_display = None
        self._display_error, self._save_error = display_error, save_error

    def Display(self, modal):
        self.calls.append(("Display", modal, self.HTMLBody))
        self.account_at_display = self.SendUsingAccount
        if self._display_error:
            raise self._display_error
        self.HTMLBody = SIGNATURE_BODY

    def Save(self):
        self.calls.append(("Save",))
        if self._save_error:
            raise self._save_error

    def Send(self):
        raise AssertionError("Send must never be called")


class FakeItems:
    def __init__(self, mail, error=None):
        self.added, self.mail, self.error = [], mail, error

    def Add(self, kind):
        if self.error:
            raise self.error
        self.added.append(kind)
        return self.mail


class FakeStore:
    def __init__(self, mail=None, items_error=None):
        self.items = FakeItems(mail or FakeMail(), items_error)
        self.folder_ids = []

    def GetDefaultFolder(self, folder_id):
        self.folder_ids.append(folder_id)
        return Fake(Items=self.items)


class FakeNamespace:
    def __init__(self, accounts):
        self.Accounts = accounts

    def GetDefaultFolder(self, folder_id):
        raise AssertionError("the profile's default store must never be used")


def account(address, store):
    return Fake(SmtpAddress=address, DeliveryStore=store)


def use(monkeypatch, *accounts):
    monkeypatch.setattr(outlook_com, "_open_namespace", lambda: FakeNamespace(list(accounts)))


def test_draft_saved_in_the_accounts_drafts_above_the_signature(monkeypatch):
    mine, other = FakeStore(), FakeStore()
    mail = mine.items.mail
    use(monkeypatch, account("other@x.com", other), account("ahmed@flairstech.com", mine))
    draft.save_draft("ahmed@flairstech.com", "S", ["m@f.com", "n@f.com"], ["c@f.com"], "<div>R</div>")
    assert mine.items.added == [0] and mine.folder_ids == [16]
    assert other.items.added == [] and other.folder_ids == []
    assert mail.SendUsingAccount.SmtpAddress == "ahmed@flairstech.com"
    assert mail.account_at_display is mail.SendUsingAccount  # chosen before Display
    assert mail.calls[0][:2] == ("Display", False)
    assert mail.calls[0][2] == ""  # the account was set, and nothing else filled in, before Display
    assert mail.HTMLBody == "<html><BODY lang=EN-US style='x'><div>R</div><p>-- Sig</p></BODY></html>"
    assert mail.HTMLBody.index("<div>R</div>") < mail.HTMLBody.index("-- Sig")
    assert (mail.Subject, mail.To, mail.CC) == ("S", "m@f.com; n@f.com", "c@f.com")
    assert [c[0] for c in mail.calls].count("Save") == 1 and mail.calls[-1] == ("Save",)


def test_insert_above_signature_after_the_full_body_tag():
    body = '<html><BoDy lang=EN-US link="#0563C1" style=\'a: b\'>\r\n<p>Sig</p></BODY></html>'
    out = draft.insert_above_signature(body, "<i>R</i>")
    assert out == '<html><BoDy lang=EN-US link="#0563C1" style=\'a: b\'><i>R</i>\r\n<p>Sig</p></BODY></html>'


def test_insert_above_signature_after_a_body_tag_with_a_gt_in_a_value():
    body = "<html><body data-x='a>b' title=\"c>d\" lang=EN-US><p>Sig</p></body></html>"
    out = draft.insert_above_signature(body, "<i>R</i>")
    assert out == "<html><body data-x='a>b' title=\"c>d\" lang=EN-US><i>R</i><p>Sig</p></body></html>"


def test_insert_above_signature_without_body_tag():
    assert draft.insert_above_signature("", "<div>R</div>") == "<div>R</div>"
    assert draft.insert_above_signature("<p>x</p>", "<div>R</div>") == "<div>R</div>"


def test_unknown_account(monkeypatch):
    use(monkeypatch, account("a@y.com", FakeStore()))
    with pytest.raises(RuntimeFailure, match="add ahmed@x.com to classic Outlook"):
        draft.save_draft("ahmed@x.com", "S", [], [], "<div>R</div>")


def test_outlook_unavailable(monkeypatch):
    def unavailable():
        raise SourceUnavailable("not Windows")

    monkeypatch.setattr(outlook_com, "_open_namespace", unavailable)
    with pytest.raises(RuntimeFailure, match="drafts need classic Outlook on Windows: not Windows"):
        draft.save_draft("ahmed@x.com", "S", [], [], "<div>R</div>")


def test_com_error_is_one_line(monkeypatch):
    monkeypatch.setattr(outlook_com, "_com_errors", lambda: (FakeComError,))
    save_fails = FakeStore(FakeMail(save_error=FakeComError("refused")))
    use(monkeypatch, account("a@x.com", save_fails))
    with pytest.raises(RuntimeFailure) as info:
        draft.save_draft("a@x.com", "S", [], [], "<div>R</div>")
    assert str(info.value).startswith("Outlook error:") and "\n" not in str(info.value)
    add_fails = FakeStore(items_error=FakeComError("no Drafts folder"))
    use(monkeypatch, account("a@x.com", add_fails))
    with pytest.raises(RuntimeFailure) as info:
        draft.save_draft("a@x.com", "S", [], [], "<div>R</div>")
    assert str(info.value).startswith("Outlook error:") and "no Drafts folder" in str(info.value)


def test_com_error_while_listing_accounts_is_one_line(monkeypatch):
    class Broken:
        def __iter__(self):
            raise FakeComError("accounts unavailable")

    monkeypatch.setattr(outlook_com, "_com_errors", lambda: (FakeComError,))
    monkeypatch.setattr(outlook_com, "_open_namespace", lambda: FakeNamespace(Broken()))
    with pytest.raises(RuntimeFailure, match="^Outlook error: accounts unavailable$"):
        draft.save_draft("a@x.com", "S", [], [], "<div>R</div>")


def test_error_without_a_message_names_its_type(monkeypatch):
    use(monkeypatch, account("a@x.com", FakeStore(FakeMail(display_error=OSError()))))
    with pytest.raises(RuntimeFailure) as info:
        draft.save_draft("a@x.com", "S", [], [], "<div>R</div>")
    assert str(info.value) == "Outlook error: OSError"


def test_odd_com_objects_are_one_line(monkeypatch):
    use(monkeypatch, Fake(SmtpAddress="a@x.com"))  # no DeliveryStore
    with pytest.raises(RuntimeFailure) as info:
        draft.save_draft("a@x.com", "S", [], [], "<div>R</div>")
    assert str(info.value).startswith("Outlook error:") and "\n" not in str(info.value)
    use(monkeypatch, account("a@x.com", FakeStore(FakeMail(display_error=OSError("busy")))))
    with pytest.raises(RuntimeFailure, match="^Outlook error: .*busy"):
        draft.save_draft("a@x.com", "S", [], [], "<div>R</div>")


def test_send_never_appears():
    for name in ("ws/draft.py", "render.py"):
        source = (SCRIPTS / name).read_text(encoding="utf-8")
        assert ".Send(" not in source
        assert not re.search(r"""["']Send["']""", source), "getattr route to Send"
