import pytest

from tests.presentation.fastapi.test_portal_router import _client


@pytest.mark.parametrize(
    ("name", "media_type"),
    [("catalog.js", "text/javascript"), ("tiers.js", "text/javascript"), ("draft.js", "text/javascript"), ("settings_file.js", "text/javascript"), ("view.js", "text/javascript"), ("tiers_view.js", "text/javascript"), ("page.js", "text/javascript"), ("page.css", "text/css")],
)
def test_portal_serves_the_model_settings_files(tmp_path, name, media_type):
    client, _, _ = _client(tmp_path)
    response = client.get(f"/portal/static/model_settings/{name}")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith(media_type)
    # A page from before a deploy must not run with files from after it, or the reverse.
    assert response.headers["cache-control"] == "no-cache"


@pytest.mark.parametrize("name", ["portal.html", "nothing.js", "..%2Fportal.css"])
def test_portal_serves_only_the_files_of_the_model_settings(tmp_path, name):
    client, _, _ = _client(tmp_path)
    assert client.get(f"/portal/static/model_settings/{name}").status_code == 404
