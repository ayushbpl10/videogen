import argparse
import runpy
import sys
import types
from unittest.mock import MagicMock

import pytest

from videogen import cli


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    (tmp_path / "t.yaml").write_text("categories:\n  a: {topics: [A1, {topic: A2}]}\n  b: {topics: [B1]}\n")
    monkeypatch.setenv("TOPICS_FILE", str(tmp_path / "t.yaml"))
    for k in ("ENV_FILE", "RUN_ON_START", "DASHBOARD_PORT", "MAX_RETRIES", "RETRY_DELAY_MINUTES"):
        monkeypatch.delenv(k, raising=False)


def test_load_dotenv_variants(tmp_path, monkeypatch):
    cli.load_dotenv()                                               # no ENV_FILE: no-op
    monkeypatch.setenv("ENV_FILE", str(tmp_path / "missing.env"))
    cli.load_dotenv()                                               # file absent: no-op
    f = tmp_path / ".env"
    f.write_text('\ufeff# comment\n\nNEW_A=1\nQUOTED="two words"\nSINGLE=\'x\'\nEMPTY=\nNOEQUALS\nKEEP=fromfile\n', encoding="utf-8")
    monkeypatch.setenv("KEEP", "fromenv")
    monkeypatch.setenv("ENV_FILE", str(f))
    cli.load_dotenv()
    import os
    assert os.environ["NEW_A"] == "1" and os.environ["QUOTED"] == "two words" and os.environ["SINGLE"] == "x"
    assert "EMPTY" not in os.environ and os.environ["KEEP"] == "fromenv"
    for k in ("NEW_A", "QUOTED", "SINGLE"):
        monkeypatch.delenv(k)


def test_topics_file_resolution(tmp_path, monkeypatch):
    monkeypatch.setenv("TOPICS_FILE", "/custom/topics.yaml")
    assert cli._topics_file() == "/custom/topics.yaml"
    monkeypatch.delenv("TOPICS_FILE")
    monkeypatch.chdir(tmp_path)
    (tmp_path / "topics.yaml").write_text("categories: {}\n")
    assert cli._topics_file() == str(tmp_path / "topics.yaml")
    (tmp_path / "topics.yaml").unlink()
    # when nothing exists
    monkeypatch.setattr(cli.Path, "exists", lambda self: False)
    assert cli._topics_file() == "/app/config/topics.yaml"


def test_run_with_retries(monkeypatch):
    calls, sleeps = [], []
    monkeypatch.setattr(cli.time, "sleep", sleeps.append)
    monkeypatch.setattr(cli.pipeline, "run_once", lambda f, profile="main": calls.append(f))
    cli._run_with_retries()
    assert len(calls) == 1 and sleeps == []
    seq = iter([RuntimeError("x"), None])

    def flaky(f, profile="main"):
        r = next(seq)
        if r:
            raise r
    monkeypatch.setattr(cli.pipeline, "run_once", flaky)
    monkeypatch.setenv("MAX_RETRIES", "2")
    monkeypatch.setenv("RETRY_DELAY_MINUTES", "1")
    cli._run_with_retries()
    assert sleeps == [60]
    sleeps.clear()
    monkeypatch.setattr(cli.pipeline, "run_once", lambda f, profile="main": (_ for _ in ()).throw(RuntimeError("always")))
    cli._run_with_retries()                                          # gives up quietly after the last attempt
    assert sleeps == [60, 60]


def fake_scheduler(monkeypatch):
    sched = MagicMock()
    mod = types.ModuleType("apscheduler.schedulers.blocking")
    mod.BlockingScheduler = MagicMock(return_value=sched)
    monkeypatch.setitem(sys.modules, "apscheduler.schedulers.blocking", mod)
    return sched


def test_serve_starts_dashboard_and_scheduler(monkeypatch):
    sched = fake_scheduler(monkeypatch)
    started = []
    monkeypatch.setattr("videogen.dashboard.start", lambda: started.append(1))
    ran = []
    monkeypatch.setattr(cli, "_run_with_retries", lambda: ran.append(1))
    cli.cmd_serve(argparse.Namespace())
    assert started == [1] and sched.add_job.call_count == 2 and sched.start.called and ran == []
    monkeypatch.setenv("DASHBOARD_PORT", "off")
    monkeypatch.setenv("RUN_ON_START", "true")
    cli.cmd_serve(argparse.Namespace())
    assert started == [1] and ran == [1]                             # dashboard disabled, immediate run requested


def test_cmd_run_builds_overrides(monkeypatch, capsys):
    got = {}
    monkeypatch.setattr(cli.pipeline, "run_once", lambda f, c, t, o, upload, profile="main": got.update(c=c, t=t, o=o, up=upload) or
                        {"video": "v.mp4", "archive": "lib/x", "done": {"youtube": "ID"}})
    a = argparse.Namespace(category="a", topic=None, format="long", visuals="ai", platform="youtube", archetype=None,
                           pacing=None, voice="v", no_music=True, direction="d", upload="youtube,instagram", no_upload=True, language=None)
    cli.cmd_run(a)
    assert got["o"]["music"] is False and got["o"]["upload"] == ["youtube", "instagram"] and got["up"] is False
    assert "video: v.mp4" in capsys.readouterr().out
    a.no_music, a.upload, a.no_upload = False, None, False
    cli.cmd_run(a)
    assert got["o"]["music"] is None and got["o"]["upload"] is None and got["up"] is True


def test_cmd_list_and_stats(monkeypatch, capsys):
    cli.cmd_list(argparse.Namespace())
    out = capsys.readouterr().out
    assert "[a] 2 topics, 0 used  <- next" in out and "next: a: A1" in out and "pending uploads: False" in out
    from videogen.topics import State
    st = State(cli.pipeline.data_dir() / "state.json")
    st.data["used"] = {"a": ["A1"]}
    st.data["cursor"] = 1
    st.save()
    cli.cmd_list(argparse.Namespace())
    assert "next: b: B1" in capsys.readouterr().out
    monkeypatch.setattr(cli.pipeline, "collect_metrics", lambda: 3)
    monkeypatch.setattr(cli.analytics, "report", lambda s: "REPORT")
    cli.cmd_stats(argparse.Namespace())
    assert "collected metrics for 3 video(s)" in capsys.readouterr().out


def test_cmd_list_with_dict_topic(capsys):
    from videogen.topics import State
    st = State(cli.pipeline.data_dir() / "state.json")
    st.data["used"] = {"a": ["A1"]}
    st.save()
    cli.cmd_list(argparse.Namespace())
    assert "next: a: A2" in capsys.readouterr().out


def test_cmd_dashboard_runs_until_interrupted(monkeypatch, capsys):
    server = MagicMock(server_address=("127.0.0.1", 9))
    monkeypatch.setattr("videogen.dashboard.start", lambda: server)
    monkeypatch.setattr(cli.time, "sleep", lambda s: (_ for _ in ()).throw(KeyboardInterrupt))
    cli.cmd_dashboard(argparse.Namespace())
    assert "http://127.0.0.1:9" in capsys.readouterr().out and server.shutdown.called


def test_cmd_check_outcomes(monkeypatch, capsys):
    yt = MagicMock(configured=lambda profile="": not profile, check=lambda profile="": "My Channel")
    ig = MagicMock(configured=lambda profile="": False)
    monkeypatch.setattr(cli, "youtube", yt)
    monkeypatch.setattr(cli, "instagram", ig)
    with pytest.raises(SystemExit) as e:
        cli.cmd_check(argparse.Namespace())
    assert e.value.code == 0
    out = capsys.readouterr().out
    assert "youtube: OK (My Channel)" in out and "instagram: NOT CONFIGURED" in out and "youtube-cartoon: NOT CONFIGURED" in out
    yt.check = MagicMock(side_effect=RuntimeError("bad token"))
    with pytest.raises(SystemExit) as e:
        cli.cmd_check(argparse.Namespace())
    assert e.value.code == 1 and "youtube: FAILED (bad token)" in capsys.readouterr().out


@pytest.mark.parametrize("argv,fn", [
    (["serve"], "cmd_serve"), (["list"], "cmd_list"), (["stats"], "cmd_stats"),
    (["dashboard"], "cmd_dashboard"), (["check"], "cmd_check"), (["failures"], "cmd_failures"),
    (["retry-uploads"], "cmd_retry_uploads"),
    (["run", "--category", "a", "--no-upload", "--visuals", "ai", "--format", "long"], "cmd_run"),
])
def test_main_dispatches_subcommands(monkeypatch, argv, fn):
    called = []
    monkeypatch.setattr(cli, fn, lambda a: called.append(a))
    monkeypatch.setattr(sys, "argv", ["videogen", *argv])
    cli.main()
    assert len(called) == 1


def test_main_auth_youtube_and_module_entrypoint(monkeypatch):
    auth = []
    monkeypatch.setattr(cli.youtube, "authorize", lambda: auth.append(1))
    monkeypatch.setattr(sys, "argv", ["videogen", "auth-youtube"])
    cli.main()
    assert auth == [1]
    monkeypatch.setattr(cli, "main", lambda: auth.append("main"))
    monkeypatch.setattr(sys, "argv", ["videogen"])
    runpy.run_module("videogen", run_name="__main__")
    assert auth[-1] == "main"
