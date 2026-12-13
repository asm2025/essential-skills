"""Fakes of the classic Outlook COM objects. A fake mail item raises if `Send` is ever called."""

from ws.sources import outlook_com

SIGNATURE_BODY = "<html><BODY lang=EN-US style='x'><p>-- Sig</p></BODY></html>"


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
