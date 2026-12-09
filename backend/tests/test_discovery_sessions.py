"""论文搜索会话接口（Phase A）：会话 CRUD、/search 落库、标题自动生成。"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.db import db_session, init_db
from app.main import app


@pytest.fixture(scope="module", autouse=True)
def _setup_db():
    init_db()


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def no_job(monkeypatch):
    """不真正跑检索管线：POST /search 只需验证会话/消息落库。"""

    def _noop(*args, **kwargs):
        return None

    monkeypatch.setattr("app.api.discovery.start_discovery_job", _noop)


def _create_session(client: TestClient, title: str | None = None) -> dict:
    payload = {"title": title} if title else {}
    response = client.post("/api/discovery/sessions", json=payload)
    assert response.status_code == 201, response.text
    return response.json()


def _search(client: TestClient, query: str, session_id: str | None = None) -> dict:
    body: dict = {"query": query}
    if session_id:
        body["session_id"] = session_id
    response = client.post("/api/discovery/search", json=body)
    assert response.status_code == 200, response.text
    return response.json()


class TestSessionCrud:
    def test_create_defaults(self, client: TestClient):
        session = _create_session(client)
        assert session["id"].startswith("sess_")
        assert session["title"] == "新对话"
        assert session["created_at"] and session["updated_at"]

    def test_get_detail_empty(self, client: TestClient):
        session = _create_session(client)
        response = client.get(f"/api/discovery/sessions/{session['id']}")
        assert response.status_code == 200
        data = response.json()
        assert data["session"]["id"] == session["id"]
        assert data["messages"] == []

    def test_get_unknown_404(self, client: TestClient):
        assert client.get("/api/discovery/sessions/sess_missing").status_code == 404

    def test_rename(self, client: TestClient):
        session = _create_session(client)
        response = client.patch(
            f"/api/discovery/sessions/{session['id']}", json={"title": "改名后的会话"}
        )
        assert response.status_code == 200
        assert response.json()["title"] == "改名后的会话"
        detail = client.get(f"/api/discovery/sessions/{session['id']}").json()
        assert detail["session"]["title"] == "改名后的会话"

    def test_rename_strips_whitespace(self, client: TestClient):
        session = _create_session(client)
        renamed = client.patch(
            f"/api/discovery/sessions/{session['id']}", json={"title": "  标题两侧空格  "}
        ).json()
        assert renamed["title"] == "标题两侧空格"

    def test_rename_overlong_422(self, client: TestClient):
        session = _create_session(client)
        response = client.patch(
            f"/api/discovery/sessions/{session['id']}", json={"title": "很" * 80}
        )
        assert response.status_code == 422

    def test_rename_unknown_404(self, client: TestClient):
        response = client.patch(
            "/api/discovery/sessions/sess_missing", json={"title": "x"}
        )
        assert response.status_code == 404

    def test_delete_cascades_messages(self, client: TestClient, no_job):
        session = _create_session(client)
        _search(client, "删除级联测试", session["id"])
        response = client.delete(f"/api/discovery/sessions/{session['id']}")
        assert response.status_code == 200
        assert response.json() == {"deleted": True}
        assert client.get(f"/api/discovery/sessions/{session['id']}").status_code == 404
        with db_session() as conn:
            left = conn.execute(
                "SELECT COUNT(*) FROM discovery_messages WHERE session_id = ?",
                (session["id"],),
            ).fetchone()[0]
        assert left == 0

    def test_delete_unknown_404(self, client: TestClient):
        assert client.delete("/api/discovery/sessions/sess_missing").status_code == 404


class TestSearchWithSession:
    def test_appends_user_and_assistant_messages(self, client: TestClient, no_job):
        session = _create_session(client)
        result = _search(client, "从 ICSE 2025 找异常检测论文", session["id"])
        assert result["session_id"] == session["id"]
        assert result["job_id"].startswith("job_")

        detail = client.get(f"/api/discovery/sessions/{session['id']}").json()
        messages = detail["messages"]
        assert [m["role"] for m in messages] == ["user", "assistant"]
        assert messages[0]["content"] == "从 ICSE 2025 找异常检测论文"
        assert messages[1]["job_id"] == result["job_id"]
        assert messages[1]["job_status"] == "queued"
        assert messages[0]["job_id"] is None

    def test_auto_title_from_first_query(self, client: TestClient, no_job):
        session = _create_session(client)
        _search(client, "帮我找几篇大模型智能体方向的综述", session["id"])
        detail = client.get(f"/api/discovery/sessions/{session['id']}").json()
        assert detail["session"]["title"] == "帮我找几篇大模型智能体方向的综述"

    def test_auto_title_truncates_long_query(self, client: TestClient, no_job):
        session = _create_session(client)
        _search(client, "查" * 120, session["id"])
        detail = client.get(f"/api/discovery/sessions/{session['id']}").json()
        assert len(detail["session"]["title"]) == 60

    def test_renamed_session_keeps_title(self, client: TestClient, no_job):
        session = _create_session(client)
        client.patch(
            f"/api/discovery/sessions/{session['id']}", json={"title": "我的检索"}
        )
        _search(client, "这次查询不应覆盖标题", session["id"])
        detail = client.get(f"/api/discovery/sessions/{session['id']}").json()
        assert detail["session"]["title"] == "我的检索"

    def test_follow_up_messages_keep_order(self, client: TestClient, no_job):
        session = _create_session(client)
        first = _search(client, "第一个查询", session["id"])
        second = _search(client, "第二个查询", session["id"])
        assert first["job_id"] != second["job_id"]
        detail = client.get(f"/api/discovery/sessions/{session['id']}").json()
        messages = detail["messages"]
        assert [m["role"] for m in messages] == ["user", "assistant"] * 2
        assert messages[3]["job_id"] == second["job_id"]
        # 只有首次检索自动起标题，后续不动。
        assert detail["session"]["title"] == "第一个查询"

    def test_list_reports_count_and_running(self, client: TestClient, no_job):
        session = _create_session(client)
        _search(client, "列表统计测试", session["id"])
        sessions = client.get("/api/discovery/sessions").json()["sessions"]
        mine = next(s for s in sessions if s["id"] == session["id"])
        assert mine["message_count"] == 2
        assert mine["running"] is True  # 任务被 no_job 固定在 queued

    def test_unknown_session_404(self, client: TestClient, no_job):
        response = client.post(
            "/api/discovery/search", json={"query": "x", "session_id": "sess_missing"}
        )
        assert response.status_code == 404

    def test_blank_query_400(self, client: TestClient, no_job):
        session = _create_session(client)
        response = client.post(
            "/api/discovery/search", json={"query": "   ", "session_id": session["id"]}
        )
        assert response.status_code == 400


class TestSearchWithoutSession:
    def test_legacy_call_unchanged(self, client: TestClient, no_job):
        before = len(client.get("/api/discovery/sessions").json()["sessions"])
        result = _search(client, "无会话的旧调用")
        assert result["job_id"].startswith("job_")
        assert result["session_id"] is None
        after = client.get("/api/discovery/sessions").json()["sessions"]
        assert len(after) == before  # 不产生会话，也不进列表
