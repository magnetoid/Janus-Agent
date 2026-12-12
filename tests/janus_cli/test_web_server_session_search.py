"""Ordering/dedup contract for the dashboard session-search endpoint.

Driven through the mounted ``/api/sessions/search`` route rather than by
importing the handler coroutine: the handler has already moved once
(``janus_cli.web_server`` -> ``janus_cli.routers.sessions``) and the route plus
its response shape is what the desktop session picker actually consumes.
"""

import pytest


class _FakeSessionDB:
    """Fake backing the /api/sessions/search endpoint.

    The endpoint surfaces direct session-id matches first, then FTS message
    matches, deduping both by compression lineage root. This fake has no
    compression chains (get_session returns no parent), so each session is its
    own lineage root.
    """

    closed = False

    def search_sessions_by_id(self, query, limit=20, include_archived=True):
        assert query == "20260603"
        assert include_archived is True
        return [
            {
                "id": "20260603_090200_exact",
                "preview": "ID match preview",
                "source": "cli",
                "model": "claude",
                "started_at": 100,
            }
        ]

    def search_messages(self, query, limit=20):
        assert query == "20260603*"
        return [
            {
                "session_id": "20260603_090200_exact",
                "snippet": "duplicate content hit should not replace ID hit",
                "role": "user",
                "source": "cli",
                "model": "claude",
                "session_started": 100,
            },
            {
                "session_id": "content_session",
                "snippet": "content hit",
                "role": "assistant",
                "source": "desktop",
                "model": "gpt",
                "session_started": 200,
            },
        ]

    def get_session(self, session_id):
        # No compression chains in this fixture — every session is its own root.
        return {"id": session_id, "parent_session_id": None}

    def get_compression_tip(self, session_id):
        return session_id

    def _get_session_rich_row(self, session_id):
        return None

    def close(self):
        self.closed = True


@pytest.fixture()
def client():
    starlette_testclient = pytest.importorskip("starlette.testclient")

    from janus_cli.web_server import app, _SESSION_HEADER_NAME, _SESSION_TOKEN

    test_client = starlette_testclient.TestClient(app)
    test_client.headers[_SESSION_HEADER_NAME] = _SESSION_TOKEN
    return test_client


def test_desktop_session_search_merges_id_matches_before_content_matches(
    client, monkeypatch
):
    monkeypatch.setattr("janus_state.SessionDB", _FakeSessionDB)

    resp = client.get("/api/sessions/search", params={"q": "20260603", "limit": 2})
    assert resp.status_code == 200, resp.text

    # ID match surfaces first; the content hit on the SAME session is deduped
    # by lineage root (not double-listed); the unrelated content hit follows.
    assert resp.json() == {
        "results": [
            {
                "session_id": "20260603_090200_exact",
                "lineage_root": "20260603_090200_exact",
                "snippet": "ID match preview",
                "role": None,
                "source": "cli",
                "model": "claude",
                "session_started": 100,
            },
            {
                "session_id": "content_session",
                "lineage_root": "content_session",
                "snippet": "content hit",
                "role": "assistant",
                "source": "desktop",
                "model": "gpt",
                "session_started": 200,
            },
        ]
    }


def test_search_results_carry_the_session_for_the_list(client, monkeypatch, tmp_path):
    """The Sessions page draws a row per hit; a hit can be on any page of
    the list, so the result itself has to hold what a row shows."""
    import janus_state

    monkeypatch.setattr(janus_state, "DEFAULT_DB_PATH", tmp_path / "state.db")
    db = janus_state.SessionDB()
    try:
        db.create_session("s1", source="cli")
        db.append_message("s1", "user", "where is the zanzibar file")
    finally:
        db.close()

    (hit,) = client.get("/api/sessions/search", params={"q": "zanzibar"}).json()["results"]
    listed = client.get("/api/sessions").json()["sessions"][0]

    assert hit["session_id"] == "s1"
    assert hit["session"] == listed
