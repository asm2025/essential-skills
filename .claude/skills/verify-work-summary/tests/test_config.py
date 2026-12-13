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


VALIDATION_MESSAGES = {
    "unknown-timezone": "unknown time zone 'Mars/Base'",
    "bad-work-week-day": "unknown work_week day(s) 'funday'",
    "bad-backend": "backend must be one of outlook-desktop, graph, got 'imap'",
    "audience-unknown-client": "audience 'boss': unknown client 'ghost'",
    "audience-bad-level": "level for 'vigilix' must be one of full, summary, hours, got 'partial'",
    "rule-unknown-client": "rule 'r1': unknown client 'ghost'",
    "transcripts-on-outlook-desktop": "transcripts needs the graph backend, not 'outlook-desktop'",
    "bad-hours-value": "settings.hours.email_minutes must be a positive number, got 'lots'",
}


def test_every_validation_case_has_a_message():
    assert set(VALIDATION_MESSAGES) == set(validation_cases())


@pytest.mark.parametrize("case", sorted(validation_cases()))
def test_validation_rejects(cfg, cfg_file, case):
    two_clients(cfg)
    before = cfg_file.read_bytes()
    r = cfg(*validation_cases()[case])
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert r.stderr.startswith("ERROR:")
    assert VALIDATION_MESSAGES[case] in r.stderr
    assert cfg_file.read_bytes() == before


@pytest.mark.parametrize("target", [
    {"sheet": None, "header_row": 1, "row_per": "item", "section": "next_steps", "columns": {"T": "{text}"}},
    {"sheet": None, "header_row": 1, "row_per": "report", "section": None,
     "columns": {"Person": "{me.name}", "Next": "{next_steps}\n{requests}"}},
    {"sheet": None, "header_row": 1, "row_per": "report", "section": None, "columns": {"Next": "{next_steps:x}"}},
])
def test_check_flags_a_target_using_next_steps(cfg_file, target):
    hand_edited(cfg_file, "targets.old", target)
    errors = wsconfig.validate_config(json.loads(cfg_file.read_text(encoding="utf-8")))
    assert any("target 'old'" in e and "next_steps was replaced by action_items and focus" in e
               for e in errors), errors
    with pytest.raises(wsconfig.ConfigError, match="next_steps was replaced by action_items and focus"):
        wsconfig.load_valid_config()


def test_escaped_braces_in_a_column_are_not_placeholders(cfg_file):
    target = {"sheet": None, "header_row": 1, "row_per": "report", "section": None,
              "columns": {"A": "{{x}} {me.name}", "B": "literal {{next_steps}}", "C": "}} {{"}}
    hand_edited(cfg_file, "targets.esc", target)
    assert wsconfig.validate_config(json.loads(cfg_file.read_text(encoding="utf-8"))) == []
    assert wsconfig.load_valid_config()["targets"]["esc"] == target


def test_a_target_using_action_items_and_focus_is_valid(cfg_file):
    target = {"sheet": None, "header_row": 1, "row_per": "client", "section": None,
              "columns": {"A": "{action_items}", "F": "{focus}"}}
    hand_edited(cfg_file, "targets.new", target)
    assert wsconfig.validate_config(json.loads(cfg_file.read_text(encoding="utf-8"))) == []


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
        "clients": {"flairstech": "full", "vigilix": "summary"}, "draft_mailbox": None}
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


# --------------------------------------------------------------------------- names, duplicates, hand edits

@pytest.mark.parametrize("name", ["a b", "_x", ".x", "a/b", "caf\u00e9", "a:b"])
def test_client_and_mailbox_names_are_file_safe(cfg, cfg_file, name):
    two_clients(cfg)
    before = cfg_file.read_bytes()
    r = cfg("client", "add", name)
    assert r.returncode == 1 and "letters, digits" in r.stderr
    r = cfg("mailbox", "add", name, "--client", "vigilix", "--set", "address=a@vigilix.com", "--set", "backend=graph")
    assert r.returncode == 1 and "letters, digits" in r.stderr
    assert cfg_file.read_bytes() == before


def test_file_safe_names_are_accepted(cfg):
    two_clients(cfg)
    assert cfg("client", "add", "Acme_Corp-2.0").returncode == 0
    assert cfg("mailbox", "add", "work.mail-1", "--client", "vigilix", "--set", "address=a@vigilix.com",
               "--set", "backend=graph").returncode == 0


def test_names_that_differ_only_by_case_are_duplicates(cfg, cfg_file):
    two_clients(cfg)
    before = cfg_file.read_bytes()
    r = cfg("client", "add", "Vigilix")
    assert r.returncode == 1 and "differ only by case" in r.stderr
    assert cfg_file.read_bytes() == before
    args = ["--set", "address=a@x.com", "--set", "backend=graph"]
    assert cfg("mailbox", "add", "mail", "--client", "vigilix", *args).returncode == 0
    r = cfg("mailbox", "add", "MAIL", "--client", "flairstech", *args)
    assert r.returncode == 1 and "duplicate mailbox name" in r.stderr


def test_a_domain_belongs_to_one_client_but_an_author_email_may_be_shared(cfg, cfg_file):
    two_clients(cfg)
    assert cfg("author-email", "add", "Me@Example.com", "--client", "vigilix").returncode == 0
    before = cfg_file.read_bytes()
    r = cfg("domain", "add", "VIGILIX.com", "--client", "flairstech")
    assert r.returncode == 1 and "domain 'VIGILIX.com' is listed in clients 'vigilix' and 'flairstech'" in r.stderr
    r = cfg("domain", "add", "@Vigilix.com", "--client", "flairstech")
    assert r.returncode == 1 and "each belongs to one client" in r.stderr
    assert cfg_file.read_bytes() == before
    # one personal git address is the owner's on several clients
    assert cfg("author-email", "add", "me@example.COM", "--client", "flairstech").returncode == 0
    # but the same address twice in one client is still a mistake
    r = cfg("author-email", "add", "ME@example.com", "--client", "vigilix")
    assert r.returncode == 1 and "author email 'ME@example.com' is listed twice in 'vigilix'" in r.stderr
    assert "each belongs to one client" not in r.stderr


HAND_EDITS = {
    "empty-work-week": ("clients.acme.work_week", [], "work_week must be a non-empty list"),
    "repo-not-an-object": ("clients.acme.repos", ["portal"], "repos[0] needs a name"),
    "rule-client-a-list": ("rules", [{"name": "r", "match": {"meeting_title": "x"}, "client": ["acme"]}],
                           "rule 'r': unknown client ['acme']"),
    "domains-a-string": ("clients.acme.domains", "acme.com", "domains must be a list of strings"),
    "dangling-draft-mailbox": ("audiences.team", {"clients": {"acme": "full"}, "draft_mailbox": "gone"},
                               "audience 'team': draft_mailbox 'gone' is not a mailbox in the config"),
    "draft-mailbox-not-a-string": ("audiences.team", {"clients": {"acme": "full"}, "draft_mailbox": 5},
                                   "audience 'team': draft_mailbox must be a mailbox name or null, got 5"),
}


def hand_edited(cfg_file, path, value):
    cfg_file.parent.mkdir(parents=True, exist_ok=True)
    data = wsconfig.default_config()
    data["clients"]["acme"] = {"domains": ["acme.com"], "timezone": "UTC", "work_week": ["mon"],
                               "author_emails": [], "repos": [], "mailboxes": [], "jira": [],
                               "bitbucket": [], "transcript_folders": []}
    node, parts = data, path.split(".")
    for part in parts[:-1]:
        node = node[part]
    node[parts[-1]] = value
    cfg_file.write_text(json.dumps(data), encoding="utf-8")


def test_load_valid_config_lists_every_problem(cfg_file):
    hand_edited(cfg_file, "clients.acme.work_week", [])
    data = json.loads(cfg_file.read_text(encoding="utf-8"))
    data["clients"]["acme"]["domains"] = "acme.com"
    cfg_file.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(wsconfig.ConfigError) as info:
        wsconfig.load_valid_config()
    message = str(info.value)
    assert str(cfg_file) in message and "work_week must be a non-empty list" in message
    assert "domains must be a list of strings" in message


@pytest.mark.parametrize("case", sorted(HAND_EDITS))
def test_validate_config_survives_hand_edits(cfg_file, case):
    path, value, expected = HAND_EDITS[case]
    hand_edited(cfg_file, path, value)
    errors = wsconfig.validate_config(json.loads(cfg_file.read_text(encoding="utf-8")))
    assert any(expected in e for e in errors), errors


@pytest.mark.parametrize("case", sorted(HAND_EDITS))
def test_scripts_report_a_bad_config_instead_of_a_traceback(run_script, cfg_file, tmp_path, case):
    path, value, expected = HAND_EDITS[case]
    hand_edited(cfg_file, path, value)
    run = tmp_path / "run"
    run.mkdir()
    (run / "run.json").write_text(json.dumps({"created": "2026-12-11T15:00:00+00:00"}), encoding="utf-8")
    (run / "hours-items.jsonl").write_text("", encoding="utf-8")
    calls = [
        ("collect.py", "run", "--period", "today", "--sources", "git", "--run", tmp_path / "new"),
        ("timesheet.py", "estimate", "--run", run),
        ("assign.py", "--run", run, "--client", "acme"),  # last of the two: it clears hours-items.jsonl
        ("auth.py", "status"),
        ("config.py", "check"),
    ]
    for call in calls:
        r = run_script(*call)
        assert r.returncode == 1, (call, r.stdout, r.stderr)
        assert r.stderr.startswith("ERROR:") and expected in r.stderr and "Traceback" not in r.stderr, (call, r.stderr)


def test_scripts_load_the_config_through_the_validating_loader():
    from pathlib import Path

    scripts = Path(wsconfig.__file__).resolve().parent.parent
    for name in ("collect.py", "assign.py", "timesheet.py", "render.py", "auth.py"):
        text = (scripts / name).read_text(encoding="utf-8")
        assert "load_valid_config" in text, name
        allowed = 1 if name == "auth.py" else 0  # auth.py's workspace spelling lookup is best effort
        assert text.count("load_config(") == allowed, name


def test_rule_cannot_go_before_itself(cfg):
    two_clients(cfg)
    r = cfg("rule", "add", "a", "--before", "a", "--set", 'match={"meeting_title":"a"}', "--set", "client=vigilix")
    assert r.returncode == 2 and "cannot be placed before itself" in r.stderr


def test_local_zone_falls_back_to_utc_with_a_warning(monkeypatch, capsys):
    def broken():
        raise RuntimeError("no zone")

    monkeypatch.setattr(tzlocal, "get_localzone_name", broken)
    assert wsconfig._local_zone() == "UTC"
    err = capsys.readouterr().err
    assert err.startswith("WARNING:") and "UTC" in err and "timezone=" in err


def test_client_add_prints_the_stored_zone(cfg):
    assert cfg("init").returncode == 0
    r = cfg("client", "add", "acme", "--set", "timezone=Africa/Cairo")
    assert r.stdout.strip() == "added client acme (time zone Africa/Cairo)"
    r = cfg("client", "add", "local")
    assert r.stdout.strip() == f"added client local (time zone {tzlocal.get_localzone_name()})"
    r = cfg("client", "add", "nozone", "--set", "timezone=null")
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "added client nozone (no time zone set: the machine's zone is used)"


def _client(*mailboxes, domain):
    return {"domains": [domain], "timezone": "UTC", "work_week": ["mon"], "author_emails": [], "repos": [],
            "mailboxes": [{"folders": ["Inbox"], "teams": False, "calendar": True, "transcripts": False,
                           **mb} for mb in mailboxes],
            "jira": [], "bitbucket": [], "transcript_folders": []}


def _mailbox(name, address, backend="graph"):
    return {"name": name, "address": address, "backend": backend}


def _problems(clients):
    data = wsconfig.default_config()
    data["clients"] = clients
    return wsconfig.validate_config(data)


@pytest.mark.parametrize("address", ['"Ahmed" <ahmed@vigilix.com>', "ahmed@vigilix.com>", "ahmed vigilix@x.com",
                                     "ahmed@vigilix", "@vigilix.com", "a@b@vigilix.com", "a@b.com\n"])
def test_mailbox_address_must_be_bare(address):
    problems = _problems({"vigilix": _client(_mailbox("m", address), domain="vigilix.com")})
    assert any("mailbox 'm': address must be a bare email address such as name@example.com" in p
               for p in problems), problems


def test_a_bare_mailbox_address_is_valid():
    assert _problems({"vigilix": _client(_mailbox("m", "ahmed.assem@vigilix.com"), domain="vigilix.com")}) == []


def test_mailbox_address_unique_across_clients():
    problems = _problems({
        "vigilix": _client(_mailbox("a", "Ahmed@Vigilix.com"), domain="vigilix.com"),
        "flairstech": _client(_mailbox("b", "ahmed@vigilix.com"), domain="flairstech.com"),
    })
    assert ["duplicate mailbox address 'ahmed@vigilix.com' (in clients 'vigilix' and 'flairstech')"] == [
        p for p in problems if "duplicate mailbox address" in p
    ]


def test_two_mailboxes_of_one_client_may_share_an_address():
    # vigilix-mail (outlook-desktop) and vigilix-graph (graph), one address, as in config.md
    client = _client(_mailbox("vigilix-mail", "ahmed.assem@vigilix.com", "outlook-desktop"),
                     _mailbox("vigilix-graph", "ahmed.assem@vigilix.com"), domain="vigilix.com")
    assert _problems({"vigilix": client}) == []


def draft_mailbox_config(cfg):
    """flairstech has an outlook-desktop and a graph mailbox; vigilix has none; the audience covers vigilix only."""
    two_clients(cfg)
    desktop = ["--set", "address=me@flairstech.com", "--set", "backend=outlook-desktop"]
    assert cfg("mailbox", "add", "flairstech-mail", "--client", "flairstech", *desktop).returncode == 0
    graph = ["--set", "address=me@flairstech.com", "--set", "backend=graph"]
    assert cfg("mailbox", "add", "flairstech-graph", "--client", "flairstech", *graph).returncode == 0
    r = cfg("audience", "add", "vigilix-only", "--set", 'clients={"vigilix":"full"}')
    assert r.returncode == 0, r.stderr


def test_draft_mailbox_any_client(cfg, cfg_file):
    draft_mailbox_config(cfg)
    assert read(cfg_file)["audiences"]["vigilix-only"]["draft_mailbox"] is None
    r = cfg("audience", "update", "vigilix-only", "--set", "draft_mailbox=flairstech-mail")
    assert r.returncode == 0, r.stderr
    assert read(cfg_file)["audiences"]["vigilix-only"]["draft_mailbox"] == "flairstech-mail"


def test_draft_mailbox_unknown_or_graph_refused(cfg, cfg_file):
    draft_mailbox_config(cfg)
    before = cfg_file.read_bytes()
    r = cfg("audience", "update", "vigilix-only", "--set", "draft_mailbox=nope")
    assert r.returncode != 0
    assert "audience 'vigilix-only': draft_mailbox 'nope' is not a mailbox in the config" in r.stderr
    r = cfg("audience", "update", "vigilix-only", "--set", "draft_mailbox=flairstech-graph")
    assert r.returncode != 0
    assert ("audience 'vigilix-only': draft_mailbox 'flairstech-graph' needs the outlook-desktop backend, "
            "not 'graph'") in r.stderr
    assert cfg_file.read_bytes() == before


def test_removing_a_draft_mailbox_is_refused(cfg, cfg_file):
    draft_mailbox_config(cfg)
    assert cfg("audience", "update", "vigilix-only", "--set", "draft_mailbox=flairstech-mail").returncode == 0
    before = cfg_file.read_bytes()
    r = cfg("mailbox", "remove", "flairstech-mail", "--client", "flairstech")
    assert r.returncode != 0 and "vigilix-only" in r.stderr and "is not a mailbox in the config" in r.stderr
    assert cfg_file.read_bytes() == before
    r = cfg("mailbox", "update", "flairstech-mail", "--client", "flairstech", "--set", "backend=graph")
    assert r.returncode != 0 and "vigilix-only" in r.stderr and "needs the outlook-desktop backend" in r.stderr
    assert cfg_file.read_bytes() == before


def test_hand_edited_dangling_draft_mailbox(cfg_file):
    hand_edited(cfg_file, "audiences.team", {"clients": {"acme": "full"}, "draft_mailbox": "gone"})
    with pytest.raises(wsconfig.ConfigError) as info:
        wsconfig.load_valid_config()
    assert "audience 'team': draft_mailbox 'gone' is not a mailbox in the config" in str(info.value)


def test_draft_mailbox_without_a_backend_reports_the_mailbox_not_a_backend_message(cfg_file):
    hand_edited(cfg_file, "audiences.team", {"clients": {"acme": "full"}, "draft_mailbox": "m"})
    data = json.loads(cfg_file.read_text(encoding="utf-8"))
    data["clients"]["acme"]["mailboxes"] = [{"name": "m", "address": "a@acme.com", "folders": [],
                                              "teams": True, "calendar": True, "transcripts": False}]
    errors = wsconfig.validate_config(data)
    assert any("mailbox 'm': backend must be one of" in e for e in errors), errors
    assert not any("draft_mailbox" in e for e in errors), errors


def test_a_draft_mailbox_can_be_set_and_cleared(cfg, cfg_file):
    draft_mailbox_config(cfg)
    assert cfg("audience", "update", "vigilix-only", "--set", "draft_mailbox=flairstech-mail").returncode == 0
    assert read(cfg_file)["audiences"]["vigilix-only"]["draft_mailbox"] == "flairstech-mail"
    r = cfg("audience", "update", "vigilix-only", "--set", "draft_mailbox=null")
    assert r.returncode == 0, r.stderr
    assert read(cfg_file)["audiences"]["vigilix-only"]["draft_mailbox"] is None
