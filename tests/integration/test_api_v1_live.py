"""Step 5 end to end on the real stack: /api/v1/chat → retrieval on the sample index → qwen3 →
checked citations → saved in the real database; signed file link opens the cited file.
Needs `make up`, `make ingest`, `make seed-users` and Ollama. Cleans up its conversations."""

import json

import pytest
from fastapi.testclient import TestClient

from app.core.security import create_access_token
from app.main import create_app

pytestmark = pytest.mark.integration


def auth(user: str) -> dict:
    return {"Authorization": f"Bearer {create_access_token(user)}"}


@pytest.fixture(scope="module")
def api():
    with TestClient(create_app()) as client:
        client.conversations = []
        yield client
        for user, conv in client.conversations:
            client.delete(f"/api/v1/conversations/{conv}", headers=auth(user))


def chat(api, user, question, conversation_id=None) -> list[dict]:
    resp = api.post("/api/v1/chat", headers=auth(user),
                    json={"question": question, "conversation_id": conversation_id})  # fmt: skip
    assert resp.status_code == 200, resp.text
    events = [json.loads(ln[6:]) for ln in resp.text.splitlines() if ln.startswith("data: ")]
    api.conversations.append((user, events[0]["conversation_id"]))
    return events


def test_hr_manager_gets_a_cited_streamed_answer_with_a_working_file_link(live_settings, api):
    question = "How long is parental leave at full pay for the primary carer?"
    events = chat(api, "hr_manager", question)
    tokens = [e["text"] for e in events if e["type"] == "token"]
    done = events[-1]
    assert done["type"] == "done" and len(tokens) > 3
    answer = done["answer"]
    assert not answer["refused"] and "16 weeks" in answer["answer"]
    assert "".join(tokens) == answer["answer"]
    source = next(s for s in answer["sources"] if s["source"] == "hr_leave_policy.pdf")
    assert "16 weeks" in source["text"]
    path = source["url"].removeprefix("http://localhost:8000")
    resp = api.get(path)  # a browser tab: no Bearer header, only the signed link
    assert resp.status_code == 200 and resp.content.startswith(b"%PDF")

    # Follow-up in the same conversation is rewritten using the saved history.
    follow = chat(api, "hr_manager", "And how many days of annual leave do employees get?",
                  done["conversation_id"])[-1]  # fmt: skip
    assert "25" in follow["answer"]["answer"]


def test_staff_member_is_refused_salary_data(live_settings, api):
    question = "What is the salary range for grade G4 Software Engineer II?"
    done = chat(api, "staff_member", question)[-1]
    assert done["answer"]["refused"] and not done["answer"]["sources"]
    assert "52,000" not in done["answer"]["answer"]
