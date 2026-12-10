"""Browser caching of the built dashboard files."""
import pytest


@pytest.fixture
def client(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from starlette.testclient import TestClient

    import janus_cli.web_server as web_server

    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<html><head></head></html>", encoding="utf-8")
    (tmp_path / "assets" / "index-abc123.js").write_text("1", encoding="utf-8")
    (tmp_path / "assets" / "index-abc123.css").write_text(
        "a{background:url(/fonts/x.woff2)}", encoding="utf-8"
    )
    monkeypatch.setattr(web_server, "WEB_DIST", tmp_path)
    app = FastAPI()
    web_server.mount_spa(app)
    return TestClient(app)


@pytest.mark.parametrize("name", ["index-abc123.js", "index-abc123.css"])
def test_built_assets_are_kept_by_the_browser(client, name):
    """Their names contain a content hash, so a new build has new names."""
    response = client.get(f"/assets/{name}")
    assert response.status_code == 200
    assert "immutable" in response.headers["cache-control"]


@pytest.mark.parametrize("name", ["gone.js", "gone.css"])
def test_a_missing_asset_is_not_remembered(client, name):
    response = client.get(f"/assets/{name}")
    assert response.status_code == 404
    assert "immutable" not in response.headers.get("cache-control", "")


def test_the_page_itself_is_never_cached(client):
    """It carries the session token and the names of the current assets."""
    assert "no-store" in client.get("/sessions").headers["cache-control"]


def test_css_for_different_proxy_prefixes_is_not_mixed_up(client):
    response = client.get("/assets/index-abc123.css", headers={"X-Forwarded-Prefix": "/janus"})
    assert "url(/janus/fonts/" in response.text
    assert "x-forwarded-prefix" in response.headers["vary"].lower()
