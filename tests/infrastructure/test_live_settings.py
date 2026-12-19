from pathlib import Path

import pytest

from src.infrastructure.config import apply_runtime_settings, load_router_settings

CONFIG_DIR = Path(__file__).resolve().parents[2] / "config"


@pytest.fixture(autouse=True)
def _no_limits_from_this_machine(monkeypatch):
    monkeypatch.delenv("LIVE_MONTHLY_MINUTES_PER_USER", raising=False)
    monkeypatch.delenv("LIVE_MONTHLY_MINUTES_SITE", raising=False)


def _config(tmp_path: Path, text: str) -> str:
    path = tmp_path / "router.yaml"
    path.write_text(text, encoding="utf-8")
    return str(path)


def test_the_limits_have_no_default_and_video_counts_1_4(tmp_path):
    live = load_router_settings(_config(tmp_path, "{}")).live
    assert (live.monthly_minutes_per_user, live.monthly_minutes_site, live.video_minute_rate) == (None, None, 1.4)


def test_the_limits_come_from_the_config_and_the_environment_wins(tmp_path, monkeypatch):
    path = _config(
        tmp_path, "live:\n  monthly_minutes_per_user: 30\n  monthly_minutes_site: 200\n  video_minute_rate: 2\n"
    )
    live = load_router_settings(path).live
    assert (live.monthly_minutes_per_user, live.monthly_minutes_site, live.video_minute_rate) == (30, 200, 2)

    monkeypatch.setenv("LIVE_MONTHLY_MINUTES_PER_USER", "12.5")
    monkeypatch.setenv("LIVE_MONTHLY_MINUTES_SITE", "50")
    settings = apply_runtime_settings(load_router_settings(path), {"archive_after_days": "3"})
    assert (settings.live.monthly_minutes_per_user, settings.live.monthly_minutes_site) == (12.5, 50)


@pytest.mark.parametrize("value", ["many", "-1", "nan", "inf"])
def test_a_limit_that_is_not_a_number_stops_the_start(tmp_path, monkeypatch, value):
    monkeypatch.setenv("LIVE_MONTHLY_MINUTES_SITE", value)
    with pytest.raises(ValueError, match="LIVE_MONTHLY_MINUTES_SITE"):
        load_router_settings(_config(tmp_path, "{}"))


@pytest.mark.parametrize("name", ["router.example.yaml", "router.prod.yaml", "router.stg.example.yaml"])
def test_shipped_configs_name_the_live_key_and_set_no_limit(name):
    settings = load_router_settings(str(CONFIG_DIR / name))
    assert settings.providers["openai"].live_api_key_env == "OPENAI_LIVE_API_KEY"
    assert settings.live.monthly_minutes_per_user is None
    assert settings.live.monthly_minutes_site is None
