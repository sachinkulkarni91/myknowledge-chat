"""Voice agent stream -> avatar events, and the /api/avatar endpoints (no network)."""
from __future__ import annotations

import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from app.agent_client import AgentError, MockAgent, MockVoiceAgent, StartResult
from app.config import Settings
from app.main import create_app
from app.voice import VoiceTurn, clean_for_speech, split_sentences

SPECIALIST = "craf4_MyKnowledgeAvatarVoice.InvokeConnectedAgentTaskAction.MyKnowledgeZSCompetitorMonitor"


def chunk(sid, text="", stype="streaming"):
    return {"type": "typing", "text": text, "channelData": {"streamType": stype, "streamId": sid},
            "entities": [{"type": "streaminfo", "streamType": stype, "streamId": sid}]}


def final(sid, text):
    return {"type": "message", "text": text, "entities": [{"type": "streaminfo", "streamType": "final", "streamId": sid}]}


def step(name, task):
    return {"type": "event", "name": name, "value": {"taskDialogId": task, "thought": "internal reasoning"}}


def sentences(events):
    return [e["data"]["text"] for e in events if e["event"] == "sentence"]


# ------------------------------------------------------------------ mapping


def test_sentences_are_released_while_the_answer_is_still_streaming():
    turn = VoiceTurn()
    assert turn.feed(chunk("A", "First point is ")) == []
    out = turn.feed(chunk("A", "clear. Second"))
    assert sentences(out) == ["First point is clear."]  # released before the final message
    out = turn.feed(chunk("A", " point too."))
    assert out == []  # the last sentence waits: more text may follow
    out = turn.feed(final("A", "First point is clear. Second point too."))
    assert sentences(out) == ["Second point too."]
    done = turn.finish()
    assert done[-1]["event"] == "done"
    assert done[-1]["data"]["text"] == "First point is clear. Second point too."


def test_empty_placeholder_streams_and_informative_notes_are_not_spoken():
    turn = VoiceTurn()
    events = []
    for a in [chunk(""), chunk("P"), chunk("I", "Searching through knowledge sources...", stype="informative"),
              step("DynamicPlanStepTriggered", "P:UniversalSearchTool"),
              chunk("A", "Answer here. "), final("A", "Answer here.")]:
        events += turn.feed(a)
    events += turn.finish()
    assert sentences(events) == ["Answer here."]
    assert all("thought" not in json.dumps(e) for e in events)


def test_specialist_raw_report_is_muted_and_summary_is_spoken():
    turn = VoiceTurn()
    events = []
    for a in [chunk("A"), step("DynamicPlanStepTriggered", SPECIALIST),
              chunk("A", "| table | RAW REPORT. Never speak this. |" * 50), final("A", "RAW REPORT. Never."),
              step("DynamicPlanStepFinished", SPECIALIST),
              chunk("B", "The specialist found two things. "), chunk("B", "Want details?"),
              final("B", "The specialist found two things. Want details?")]:
        events += turn.feed(a)
    events += turn.finish()
    assert events[0] == {"event": "specialist", "data": {"agent": "MyKnowledgeZSCompetitorMonitor"}}
    assert sentences(events) == ["The specialist found two things.", "Want details?"]
    assert "RAW" not in json.dumps(events)
    assert events[-1]["data"]["specialist"] is True


def test_plain_message_is_spoken():
    turn = VoiceTurn()
    events = turn.feed({"type": "message", "text": "Non-streamed answer. Second sentence."})
    events += turn.finish()
    assert sentences(events) == ["Non-streamed answer.", "Second sentence."]


def test_falls_back_to_last_message_when_its_stream_never_carried_text():
    turn = VoiceTurn()
    events = turn.feed(chunk("A"))  # only empty chunks
    events += turn.feed(final("A", "Only in the final. Really."))
    events += turn.finish()
    assert sentences(events) == ["Only in the final.", "Really."]


def test_unfinished_last_sentence_is_flushed_when_the_stream_ends_without_a_final():
    turn = VoiceTurn()
    turn.feed(chunk("A", "One. Two without a full stop"))
    assert sentences(turn.finish()) == ["Two without a full stop"]


def test_exactly_one_done_even_for_an_empty_turn():
    events = VoiceTurn().finish()
    assert events == [{"event": "done", "data": {"text": "", "specialist": False}}]


def test_clean_for_speech_strips_markup_citations_and_links():
    raw = "**Bold** [1] see [the deck](https://x.sharepoint.com/a) or https://y.com/z.\n[1]: cite:1 \"Doc.pptx\""
    assert clean_for_speech(raw) == "Bold see the deck or"


def test_split_sentences_keeps_closing_quotes():
    assert split_sentences('He said "yes." Then left. 3 more') == ['He said "yes."', "Then left.", "3 more"]


# ------------------------------------------------------------------ API


def parse(body: str) -> list[tuple[str, dict]]:
    out = []
    for block in body.split("\n\n"):
        lines = block.strip().splitlines()
        if lines and lines[0].startswith("event:"):
            out.append((lines[0][6:].strip(), json.loads(lines[1][5:])))
    return out


def make_client(voice=None, **settings):
    s = Settings(mock_agent=True, mock_delay_seconds=0, **settings)
    return TestClient(create_app(settings=s, agent=MockAgent(0), voice_agent=voice or MockVoiceAgent(0)))


@pytest.fixture
def client():
    with make_client() as c:
        yield c


def begin(c) -> str:
    r = c.post("/api/avatar/sessions")
    assert r.status_code == 200
    return r.json()["sessionId"]


def ask(c, sid, text):
    return c.post(f"/api/avatar/sessions/{sid}/ask", json={"text": text})


def test_ask_streams_status_sentences_then_done(client):
    r = ask(client, begin(client), "What are the key trends in obesity market access?")
    assert r.headers["content-type"].startswith("text/event-stream")
    events = parse(r.text)
    assert events[0] == ("status", {"state": "thinking"})
    assert [e for e, _ in events].count("sentence") >= 3
    name, done = events[-1]
    assert name == "done" and done["specialist"] is False and "seconds" in done


def test_specialist_flow_in_one_conversation(client):
    sid = begin(client)
    offer = parse(ask(client, sid, "What has Accenture announced recently?").text)
    assert "Want me to?" in offer[-1][1]["text"]
    events = parse(ask(client, sid, "Yes, please.").text)
    names = [e for e, _ in events]
    assert names[:2] == ["status", "specialist"]
    assert "NEVER SPEAK" not in json.dumps(events)
    assert events[-1][1]["specialist"] is True


def test_new_visitor_does_not_continue_previous_conversation(client):
    first = begin(client)
    ask(client, first, "What has Accenture announced recently?")
    events = parse(ask(client, begin(client), "Yes, please.").text)
    assert "specialist" not in [e for e, _ in events]


def test_deleted_or_unknown_session_is_404(client):
    sid = begin(client)
    assert client.delete(f"/api/avatar/sessions/{sid}").status_code == 204
    assert ask(client, sid, "hello").status_code == 404
    assert ask(client, "nope", "hello").status_code == 404


def test_empty_question_is_rejected(client):
    assert ask(client, begin(client), "   ").status_code == 422


def test_failed_turn_sends_error_event(client):
    events = parse(ask(client, begin(client), "error").text)
    assert events[-1][0] == "error"


class SlowVoice(MockVoiceAgent):
    async def ask(self, text, conversation_id):
        await asyncio.sleep(0.35)
        async for a in super().ask(text, conversation_id):
            yield a


def test_keepalive_comments_are_sent_during_long_waits():
    with make_client(voice=SlowVoice(0), keepalive_seconds=0.1) as c:
        r = ask(c, begin(c), "slow question")
    assert ": keep-alive" in r.text
    assert parse(r.text)[-1][0] == "done"


def test_avatar_endpoints_are_behind_the_password_gate():
    with make_client(app_password="pw") as c:
        assert c.post("/api/avatar/sessions").status_code == 401


def test_chat_page_still_uses_the_chat_agent(client):
    sid = client.post("/api/chat/start").json()["session_id"]
    body = client.post("/api/chat/message", json={"session_id": sid, "text": "hi"}).text
    assert "Request handling guide.docx" in body  # cited chat answer, not the voice agent
