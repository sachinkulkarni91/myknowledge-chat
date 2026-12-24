"""Turn the voice agent's stream into the avatar's events (sentence by sentence).

The voice agent (craf4_MyKnowledgeAvatarVoice) writes answers for speech and
streams them as many small `typing` chunks. This module follows ZS's
integration guide (19 Dec 2026):

  - append `delta` chunks per streamId and release each complete sentence
  - ignore informative typing ("Searching...") and plan events; never speak
    the agent's internal thoughts
  - on DynamicPlanStepTriggered for an InvokeConnectedAgent step, announce the
    specialist and mute everything until that step's DynamicPlanStepFinished:
    the specialist's raw report (10-26k characters, written for a screen)
    arrives in that window; the next stream with text is the spoken summary
  - if nothing streamed, fall back to the last final message

Events (pure dicts, the API layer turns them into SSE):
  {"event": "specialist", "data": {"agent": str}}
  {"event": "sentence",   "data": {"text": str}}
  {"event": "done",       "data": {"text": str, "specialist": bool}}

The chunk format is not documented by Microsoft, so everything is read defensively.
"""
from __future__ import annotations

import re
from typing import Any, AsyncIterator

from microsoft_agents.activity import Activity

SPECIALIST_MARKER = "InvokeConnectedAgent"

# A sentence ends at . ! or ? (optionally followed by a closing quote or bracket),
# then whitespace, then something that starts a new sentence.
_SENTENCE_END = re.compile(r"(?:(?<=[.!?])|(?<=[.!?][\"'\u201d\u2019)\]]))\s+(?=[A-Z0-9\"'(\u201c\u2018])")


def clean_for_speech(text: str) -> str:
    """Strip anything a TTS engine should not read out (the agent rarely sends it)."""
    text = re.split(r"\n\s*\[\d+\]:", text or "")[0]  # trailing reference list
    text = re.sub(r"\[\d+\]|\[start_cite\]|\[end_cite\]", "", text)
    text = re.sub(r"\[([^\]]+)\]\(https?://[^)\s]+\)", r"\1", text)  # markdown link -> label
    text = re.sub(r"https?://\S+", "", text)
    text = re.sub(r"[*#_`>|]+", "", text)
    return re.sub(r"\s+", " ", text).strip()


def split_sentences(text: str) -> list[str]:
    return [p for p in _SENTENCE_END.split(text or "") if p.strip()]


def _as_dict(activity: Activity | dict) -> dict:
    if isinstance(activity, dict):
        return activity
    try:
        return activity.model_dump(by_alias=True, exclude_none=True, mode="json")
    except Exception:  # an entity we cannot serialise: keep the basics
        return {
            "type": getattr(activity.type, "value", activity.type),
            "name": activity.name,
            "text": activity.text,
            "value": activity.value,
            "channelData": activity.channel_data if isinstance(activity.channel_data, dict) else None,
        }


def _stream_info(d: dict) -> tuple[str, str]:
    """(streamId, streamType) from the streaminfo entity, else from channelData."""
    sid, stype = "", ""
    for entity in d.get("entities") or []:
        if isinstance(entity, dict) and entity.get("type") == "streaminfo":
            sid = entity.get("streamId") or ""
            stype = entity.get("streamType") or ""
            break
    channel = d.get("channelData") if isinstance(d.get("channelData"), dict) else {}
    return sid or channel.get("streamId") or "", stype or channel.get("streamType") or ""


class VoiceTurn:
    """State for one visitor question. Feed activities in order, then call finish()."""

    def __init__(self) -> None:
        self.specialist_used = False
        self._specialist_running = False
        self._live: str | None = None  # the stream being spoken
        self._buffers: dict[str, str] = {}
        self._released: dict[str, int] = {}  # sentences already sent, per stream
        self._spoken: list[str] = []
        self._answer: str = ""
        self._last_message: str = ""

    def _release(self, sid: str, final: bool = False) -> list[dict]:
        parts = split_sentences(self._buffers.get(sid, ""))
        ready = parts if final else parts[:-1]
        events = []
        for sentence in ready[self._released.get(sid, 0):]:
            text = clean_for_speech(sentence)
            if text:
                self._spoken.append(text)
                events.append({"event": "sentence", "data": {"text": text}})
        self._released[sid] = max(self._released.get(sid, 0), len(ready))
        return events

    def feed(self, activity: Activity | dict) -> list[dict]:
        d = _as_dict(activity)
        kind = str(d.get("type") or "").lower()
        value = d.get("value") if isinstance(d.get("value"), dict) else {}
        task = str(value.get("taskDialogId") or "")
        sid, stype = _stream_info(d)
        text = d.get("text") or ""

        if kind == "event" and SPECIALIST_MARKER in task:
            if d.get("name") == "DynamicPlanStepTriggered" and not self._specialist_running:
                self._specialist_running = True
                self.specialist_used = True
                return [{"event": "specialist", "data": {"agent": task.rsplit(".", 1)[-1]}}]
            if d.get("name") == "DynamicPlanStepFinished" and self._specialist_running:
                self._specialist_running = False
                self._live = None  # the next stream with text is the spoken summary
            return []

        if kind == "typing" and stype == "streaming" and sid:
            if self._specialist_running:
                return []  # the specialist's raw report: never speak it
            if self._live is None:
                if not text.strip():
                    return []  # empty placeholder chunks
                self._live = sid
            if sid != self._live:
                return []
            self._buffers[sid] = self._buffers.get(sid, "") + text
            return self._release(sid)

        if kind == "message":
            if self._specialist_running:
                return []  # the raw report's final message
            self._last_message = text
            if sid and sid == self._live:
                self._buffers[sid] = text or self._buffers.get(sid, "")
                self._answer = self._buffers[sid]
                return self._release(sid, final=True)
            if not sid and self._live is None and text.strip():
                # A plain, non-streamed message (for example a greeting or an error notice).
                self._live = "_plain"
                self._buffers["_plain"] = text
                self._answer = text
                return self._release("_plain", final=True)
        return []

    def finish(self) -> list[dict]:
        events: list[dict] = []
        if self._live and self._live in self._buffers:
            events += self._release(self._live, final=True)  # flush an unfinished last sentence
            self._answer = self._answer or self._buffers[self._live]
        if not self._spoken and self._last_message.strip():
            # Nothing streamed (Microsoft may change the format): speak the last final message.
            self._buffers["_fallback"] = self._last_message
            self._answer = self._last_message
            events += self._release("_fallback", final=True)
        answer = " ".join(self._spoken) if self._spoken else clean_for_speech(self._answer)
        events.append({"event": "done", "data": {"text": answer, "specialist": self.specialist_used}})
        return events


async def voice_events(activities: AsyncIterator[Any]) -> AsyncIterator[dict]:
    """Map a whole turn. Always ends with exactly one `done` event."""
    turn = VoiceTurn()
    async for activity in activities:
        for event in turn.feed(activity):
            yield event
    for event in turn.finish():
        yield event
