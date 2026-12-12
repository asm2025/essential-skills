import json
from zoneinfo import ZoneInfo

import pytest
import tzlocal

from ws import config as wsconfig


@pytest.fixture
def cfg_file(tmp_path):
    return tmp_path / "home" / "config.json"


@pytest.fixture
def cfg(run_script):
    """Runs config.py; the shape of the first argument tells which command."""

    def run(*args, input=None):
        return run_script("config.py", *args, input=input)

    return run


def read(cfg_file):
    return json.loads(cfg_file.read_text(encoding="utf-8"))


def two_clients(cfg):
    assert cfg("init").returncode == 0
    assert cfg("client", "add", "vigilix", "--set", "timezone=America/Toronto",
               "--set", "domains=vigilix.com").returncode == 0
    assert cfg("client", "add", "flairstech", "--set", "timezone=Africa/Cairo",
               "--set", "domains=flairstech.com").returncode == 0


def test_init_creates_default(cfg, cfg_file):
    r = cfg("init")
    assert r.returncode == 0, r.stderr
    assert read(cfg_file) == wsconfig.default_config()
    again = cfg("init")
    assert again.returncode == 1
    assert "already exists" in again.stderr


def test_client_crud(cfg, cfg_file):
    assert cfg("init").returncode == 0
    r = cfg("client", "add", "vigilix", "--set", "timezone=America/Toronto",
            "--set", "domains=vigilix.com")
    assert r.returncode == 0, r.stderr
    r = cfg("client", "list")
    assert r.returncode == 0 and "vigilix" in r.stdout.split()
    r = cfg("client", "update", "vigilix", "--set", "work_week=sun,mon,tue,wed,thu")
    assert r.returncode == 0, r.stderr
    r = cfg("client", "show", "vigilix")
    assert r.returncode == 0
    shown = json.loads(r.stdout)
    assert shown["work_week"] == ["sun", "mon", "tue", "wed", "thu"]
    assert shown["domains"] == ["vigilix.com"]
    assert shown["timezone"] == "America/Toronto"
    r = cfg("client", "remove", "vigilix")
    assert r.returncode == 0, r.stderr
    assert read(cfg_file)["clients"] == {}
    assert "vigilix" not in cfg("client", "list").stdout


def test_scoped_requires_client(cfg):
    assert cfg("init").returncode == 0
    r = cfg("repo", "add", "portal", "--set", "path=X")
    assert r.returncode == 2
    assert "--client" in r.stderr


def test_scoped_entities_live_in_the_client(cfg, cfg_file):
    two_clients(cfg)
    assert cfg("repo", "add", "portal", "--client", "vigilix", "--set", "path=D:/Work/portal").returncode == 0
    assert cfg("author-email", "add", "ahmed.assem@vigilix.com", "--client", "vigilix").returncode == 0
    assert cfg("domain", "add", "vigilix.io", "--client", "vigilix").returncode == 0
    assert cfg("transcript-folder", "add", "D:/Notes/Meetings", "--client", "vigilix").returncode == 0
    assert cfg("jira", "add", "vigilix.atlassian.net", "--client", "vigilix",
               "--set", "projects=VGX,PMNV").returncode == 0
    assert cfg("bitbucket", "add", "vigilix", "--client", "vigilix",
               "--set", "email=ahmed.assem@vigilix.com").returncode == 0
    assert cfg("mailbox", "add", "vigilix-mail", "--client", "vigilix",
               "--set", "address=ahmed.assem@vigilix.com", "--set", "backend=outlook-desktop").returncode == 0
    c = read(cfg_file)["clients"]["vigilix"]
    assert c["repos"] == [{"name": "portal", "path": "D:/Work/portal"}]
    assert c["author_emails"] == ["ahmed.assem@vigilix.com"]
    assert c["domains"] == ["vigilix.com", "vigilix.io"]
    assert c["transcript_folders"] == ["D:/Notes/Meetings"]
    assert c["jira"] == [{"site": "vigilix.atlassian.net", "projects": ["VGX", "PMNV"]}]
    assert c["bitbucket"] == [{"workspace": "vigilix", "email": "ahmed.assem@vigilix.com"}]
    mb = c["mailboxes"][0]
    assert mb["folders"] == ["Sent Items", "Inbox", "Inbox/*"]
    assert (mb["teams"], mb["calendar"], mb["transcripts"], mb["client_id"]) == (True, True, False, None)
    # Other clients stay untouched.
    assert read(cfg_file)["clients"]["flairstech"]["repos"] == []
    # list and remove work on plain-string entries.
    assert cfg("transcript-folder", "list", "--client", "vigilix").stdout.split() == ["D:/Notes/Meetings"]
    assert cfg("domain", "remove", "vigilix.io", "--client", "vigilix").returncode == 0
    assert read(cfg_file)["clients"]["vigilix"]["domains"] == ["vigilix.com"]


def test_duplicate_and_unknown_are_usage_errors(cfg):
    two_clients(cfg)
    assert cfg("client", "add", "vigilix").returncode == 2
    assert cfg("client", "show", "nope").returncode == 2
    assert cfg("client", "update", "vigilix", "--set", "bogus=1").returncode == 2
    assert cfg("repo", "add", "p", "--client", "ghost", "--set", "path=X").returncode == 2


def validation_cases():
    mailbox = ["mailbox", "add", "m1", "--client", "vigilix", "--set", "address=a@vigilix.com"]
    return {
        "unknown-timezone": ["client", "add", "acme", "--set", "timezone=Mars/Base"],
        "bad-work-week-day": ["client", "update", "vigilix", "--set", "work_week=mon,funday"],
        "bad-backend": [*mailbox, "--set", "backend=imap"],
        "audience-unknown-client": ["audience", "add", "boss", "--set", 'clients={"ghost":"full"}'],
        "audience-bad-level": ["audience", "add", "boss", "--set", 'clients={"vigilix":"partial"}'],
        "rule-unknown-client": ["rule", "add", "r1", "--set", 'match={"meeting_title":"sync"}',
                                "--set", "client=ghost"],
        "transcripts-on-outlook-desktop": [*mailbox, "--set", "backend=outlook-desktop",
                                           "--set", "transcripts=true"],
        "bad-hours-value": ["settings", "set", "--set", "hours.email_minutes=lots"],
    }


@pytest.mark.parametrize("case", sorted(validation_cases()))
def test_validation_rejects(cfg, cfg_file, case):
    two_clients(cfg)
    before = cfg_file.read_bytes()
    r = cfg(*validation_cases()[case])
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert r.stderr.startswith("ERROR:")
    assert cfg_file.read_bytes() == before


def test_duplicate_mailbox_name_across_clients_rejected(cfg, cfg_file):
    two_clients(cfg)
    args = ["--set", "address=a@x.com", "--set", "backend=outlook-desktop"]
    assert cfg("mailbox", "add", "mail", "--client", "vigilix", *args).returncode == 0
    before = cfg_file.read_bytes()
    r = cfg("mailbox", "add", "mail", "--client", "flairstech", *args)
    assert r.returncode == 1
    assert "mail" in r.stderr and "duplicate" in r.stderr.lower()
    assert cfg_file.read_bytes() == before


def test_transcripts_allowed_on_graph_only(cfg, cfg_file):
    two_clients(cfg)
    r = cfg("mailbox", "add", "m", "--client", "vigilix", "--set", "address=a@vigilix.com",
            "--set", "backend=graph", "--set", "transcripts=true")
    assert r.returncode == 0, r.stderr
    assert read(cfg_file)["clients"]["vigilix"]["mailboxes"][0]["transcripts"] is True
    # Switching that mailbox to another backend is rejected while transcripts stay on.
    r = cfg("mailbox", "update", "m", "--client", "vigilix", "--set", "backend=outlook-desktop")
    assert r.returncode == 1


def test_all_errors_listed(cfg):
    two_clients(cfg)
    r = cfg("client", "update", "vigilix", "--set", "timezone=Mars/Base", "--set", "work_week=funday")
    assert r.returncode == 1
    assert "Mars/Base" in r.stderr and "funday" in r.stderr


def test_rule_order(cfg, cfg_file):
    two_clients(cfg)
    for name in ("a", "b"):
        r = cfg("rule", "add", name, "--set", f'match={{"meeting_title":"{name}"}}', "--set", "client=vigilix")
        assert r.returncode == 0, r.stderr
    r = cfg("rule", "add", "c", "--before", "a", "--set", 'match={"meeting_title":"c"}',
            "--set", "client=vigilix")
    assert r.returncode == 0, r.stderr
    assert [x["name"] for x in read(cfg_file)["rules"]] == ["c", "a", "b"]
    assert cfg("rule", "list").stdout.split() == ["c", "a", "b"]
    assert cfg("rule", "add", "d", "--before", "zzz", "--set", 'match={"meeting_title":"d"}',
               "--set", "client=vigilix").returncode == 2


def test_audience_and_target(cfg, cfg_file):
    two_clients(cfg)
    r = cfg("audience", "add", "flairstech-manager", "--set", 'clients={"flairstech":"full","vigilix":"summary"}')
    assert r.returncode == 0, r.stderr
    assert read(cfg_file)["audiences"]["flairstech-manager"] == {
        "clients": {"flairstech": "full", "vigilix": "summary"}}
    r = cfg("target", "add", "weekly", "--set", "sheet=Weekly Notes", "--set", "row_per=report",
            "--set", 'columns={"Person":"{me.name}"}')
    assert r.returncode == 0, r.stderr
    t = read(cfg_file)["targets"]["weekly"]
    assert t == {"sheet": "Weekly Notes", "header_row": 1, "row_per": "report", "section": None,
                 "columns": {"Person": "{me.name}"}}
    assert cfg("target", "add", "bad", "--set", "row_per=item").returncode == 1  # item needs a section


def test_me_and_settings(cfg, cfg_file):
    assert cfg("init").returncode == 0
    assert cfg("me", "set", "--set", "name=Ahmed Assem").returncode == 0
    assert cfg("settings", "set", "--set", "hours.email_minutes=10", "--set", "default_client=null").returncode == 0
    c = read(cfg_file)
    assert c["me"]["name"] == "Ahmed Assem"
    assert c["settings"]["hours"]["email_minutes"] == 10
    assert c["settings"]["hours"]["session_gap_minutes"] == 120
    assert cfg("settings", "set", "--set", "hours.nope=1").returncode == 2
    assert cfg("settings", "set", "--set", "default_client=ghost").returncode == 1


def test_path_and_show(cfg, cfg_file):
    assert cfg("init").returncode == 0
    assert cfg("path").stdout.strip() == str(cfg_file)
    assert json.loads(cfg("show").stdout) == wsconfig.default_config()


def test_defaults_filled(cfg_file):
    cfg_file.parent.mkdir(parents=True)
    cfg_file.write_text(json.dumps({
        "version": 1,
        "clients": {"acme": {"domains": ["acme.com"],
                             "mailboxes": [{"name": "m", "address": "a@acme.com", "backend": "graph"}]}},
    }), encoding="utf-8")
    loaded = wsconfig.load_config()
    c = loaded["clients"]["acme"]
    assert c["work_week"] == ["mon", "tue", "wed", "thu", "fri"]
    assert c["timezone"] is None
    assert c["mailboxes"][0]["folders"] == ["Sent Items", "Inbox", "Inbox/*"]
    assert c["repos"] == [] and c["author_emails"] == []
    assert loaded["settings"]["hours"]["round_to_hours"] == 0.25
    assert loaded["audiences"] == {} and loaded["rules"] == [] and loaded["targets"] == {}
    assert loaded["me"] == {"name": None}
    assert wsconfig.validate_config(loaded) == []


def test_add_stores_local_zone(cfg, cfg_file):
    assert cfg("init").returncode == 0
    r = cfg("client", "add", "acme", "--set", "domains=acme.com")
    assert r.returncode == 0, r.stderr
    tz = read(cfg_file)["clients"]["acme"]["timezone"]
    assert tz == tzlocal.get_localzone_name()
    ZoneInfo(tz)


def test_no_config(cfg):
    r = cfg("client", "list")
    assert r.returncode == 1
    assert "ERROR: no config at" in r.stderr


def test_save_is_atomic_and_indented(cfg_file):
    wsconfig.save_config(wsconfig.default_config(), cfg_file)
    text = cfg_file.read_text(encoding="utf-8")
    assert text.startswith('{\n  "version": 1')
    assert [p.name for p in cfg_file.parent.iterdir()] == ["config.json"]


def test_config_env_override(cfg, tmp_path, monkeypatch):
    other = tmp_path / "elsewhere" / "c.json"
    monkeypatch.setenv("WORK_SUMMARY_CONFIG", str(other))
    assert cfg("init").returncode == 0
    assert other.exists()
