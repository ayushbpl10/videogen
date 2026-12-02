import os

import pytest

from videogen import settings


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    for s in settings.SPEC:
        monkeypatch.delenv(s.key, raising=False)


def test_validate_each_kind():
    assert settings.validate("FACT_CHECK", "YES") == "true" and settings.validate("FACT_CHECK", "0") == "false"
    assert settings.validate("YOUTUBE_PRIVACY", "unlisted") == "unlisted"
    assert settings.validate("MAX_RETRIES", " 3 ") == "3" and settings.validate("KAGGLE_WEEKLY_HOURS", "12.5") == "12.5"
    assert settings.validate("TZ", "Asia/Kolkata") == "Asia/Kolkata"
    assert settings.validate("SCHEDULE_CRON", "30 6 * * *") == "30 6 * * *"
    for key, bad, msg in (("FACT_CHECK", "maybe", "true/false"), ("YOUTUBE_PRIVACY", "hidden", "one of"),
                          ("MAX_RETRIES", "abc", "number"), ("MAX_RETRIES", "99", "between"), ("MAX_RETRIES", "-1", "between"),
                          ("TZ", "", "single-line"), ("TZ", "a\nb", "single-line"), ("TZ", "x" * 101, "single-line"),
                          ("SCHEDULE_CRON", "not cron", "invalid cron"), ("NOPE", "1", "unknown")):
        with pytest.raises(ValueError, match=msg):
            settings.validate(key, bad)


def test_save_apply_reset_and_atomicity(tmp_path):
    assert settings.load() == {}
    settings.save({"MAX_RETRIES": "4", "FACT_CHECK": "false"})
    assert os.environ["MAX_RETRIES"] == "4" and settings.load() == {"MAX_RETRIES": "4", "FACT_CHECK": "false"}
    with pytest.raises(ValueError):                                    # one bad value rejects the whole update
        settings.save({"MAX_RETRIES": "6", "FACT_CHECK": "perhaps"})
    assert settings.load()["MAX_RETRIES"] == "4"
    with pytest.raises(ValueError, match="unknown"):
        settings.save({"AWS_SECRET_ACCESS_KEY": "x"})                  # only whitelisted, non-secret keys can be written
    settings.save({"MAX_RETRIES": ""})                                 # empty resets to the default
    assert "MAX_RETRIES" not in settings.load() and "MAX_RETRIES" not in os.environ
    os.environ.pop("FACT_CHECK", None)
    settings.apply()
    assert os.environ["FACT_CHECK"] == "false"
    os.environ.pop("FACT_CHECK")


def test_load_ignores_garbage_and_unknown_keys(tmp_path):
    p = tmp_path / "settings.json"
    p.write_text("{broken")
    assert settings.load() == {}
    p.write_text("[1, 2]")
    assert settings.load() == {}
    p.write_text('{"MAX_RETRIES": 3, "SECRET_THING": "x"}')
    assert settings.load() == {"MAX_RETRIES": "3"}


def test_snapshot_reports_values_defaults_and_overrides(monkeypatch):
    snap = {s["key"]: s for s in settings.snapshot()}
    assert snap["SCHEDULE_CRON"]["value"] == "0 9 * * *" and snap["SCHEDULE_CRON"]["restart"] and not snap["MAX_RETRIES"]["overridden"]
    settings.save({"MAX_RETRIES": "5"})
    snap = {s["key"]: s for s in settings.snapshot()}
    assert snap["MAX_RETRIES"]["value"] == "5" and snap["MAX_RETRIES"]["overridden"]
    assert not any("KEY" in k or "TOKEN" in k or "SECRET" in k for k in snap)          # no secrets are editable
    os.environ.pop("MAX_RETRIES", None)
