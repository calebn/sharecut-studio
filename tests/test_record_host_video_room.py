from fastapi.testclient import TestClient

from podcast_mcp.gui.server import create_app


def _host_state(minimal_project, monkeypatch, *, with_video):
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    client = TestClient(create_app(), base_url="http://127.0.0.1", client=("127.0.0.1", 50000))
    path = str(minimal_project)
    created = client.post("/api/shares/record", json={"path": path, "with_video": with_video})
    assert created.status_code == 200, created.text
    res = client.get("/api/record/state", params={"path": path})
    assert res.status_code == 200, res.text
    return res.json()


def test_host_state_says_the_room_has_video(minimal_project, monkeypatch):
    assert _host_state(minimal_project, monkeypatch, with_video=True).get("video_enabled") is True


def test_host_state_of_an_audio_room_does_not(minimal_project, monkeypatch):
    assert (
        _host_state(minimal_project, monkeypatch, with_video=False).get("video_enabled") is not True
    )
