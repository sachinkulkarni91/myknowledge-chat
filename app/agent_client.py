"""Talks to the MyKnowledge agent. A real client and a mock one share an interface.

Both yield `Activity` objects exactly as the Microsoft 365 Agents SDK does, so
everything downstream (mapping, API, UI) behaves the same in mock mode.
"""
from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from typing import AsyncIterator, Awaitable, Callable, Protocol

import aiohttp
from microsoft_agents.activity import Activity
from microsoft_agents.copilotstudio.client import ConnectionSettings, CopilotClient

from . import auth
from .config import Settings


class AgentError(RuntimeError):
    """The agent could not be reached or returned something unusable."""


@dataclass
class StartResult:
    conversation_id: str
    activities: list[Activity]  # usually just the greeting


class AgentClient(Protocol):
    async def start(self) -> StartResult: ...

    def ask(self, text: str, conversation_id: str) -> AsyncIterator[Activity]: ...


class CopilotStudioAgent:
    """Calls the published Copilot Studio agent as the signed-in service account."""

    def __init__(
        self,
        settings: Settings,
        token_provider: Callable[[], Awaitable[str]] | None = None,
        agent_schema_name: str | None = None,
    ) -> None:
        self._settings = settings
        self._agent = agent_schema_name or settings.agent_schema_name
        self._token_provider = token_provider or (lambda: auth.get_token_async(settings))
        self._client: CopilotClient | None = None
        self._client_token = ""

    async def _get_client(self) -> CopilotClient:
        # CopilotClient is bound to one token. The cached token stays the same
        # until it is refreshed (about hourly), so the client is reused until then.
        token = await self._token_provider()
        if self._client is None or token != self._client_token:
            connection = ConnectionSettings(
                environment_id=self._settings.environment_id,
                agent_identifier=self._agent,
                client_session_settings={
                    "timeout": aiohttp.ClientTimeout(total=self._settings.turn_timeout_seconds)
                },
            )
            self._client = CopilotClient(connection, token)
            self._client_token = token
        return self._client

    async def start(self) -> StartResult:
        client = await self._get_client()
        activities: list[Activity] = []
        conversation_id = ""
        async for activity in client.start_conversation(True):
            activities.append(activity)
            if activity.conversation and activity.conversation.id:
                conversation_id = activity.conversation.id
        if not conversation_id:
            raise AgentError("The agent did not return a conversation id.")
        return StartResult(conversation_id, activities)

    async def ask(self, text: str, conversation_id: str) -> AsyncIterator[Activity]:
        client = await self._get_client()
        async for activity in client.ask_question(text, conversation_id):
            yield activity


# --------------------------------------------------------------------------- mock

_MOCK_ANSWER = (
    "Here is what the knowledge base says about **{topic}**:\n\n"
    "- Requests are reviewed within five working days [1].\n"
    "- Exceptions need written approval from a manager [2].\n\n"
    "Full policy: [Policy document](https://example.sharepoint.com/sites/kb/policy.docx)\n\n"
    '[1]: cite:1 "Request handling guide.docx"\n'
    '[2]: cite:2 "Exceptions and approvals.docx"'
)

_MOCK_CITATIONS = [
    {
        "@type": "Claim",
        "position": 1,
        "appearance": {
            "@type": "DigitalDocument",
            "name": "Request handling guide.docx",
            "text": "All requests are logged on receipt and reviewed within five working days. "
            "Urgent requests are triaged the same day.",
            "url": "https://example.sharepoint.com/sites/kb/request-handling.docx",
        },
    },
    {
        "@type": "Claim",
        "position": 2,
        "appearance": {
            "@type": "DigitalDocument",
            "name": "Exceptions and approvals.docx",
            "text": "Any exception to the standard process must be approved in writing by the "
            "requester's line manager before work begins.",
            "url": "https://example.sharepoint.com/sites/kb/exceptions.docx",
        },
    },
]


def _activity(conversation_id: str, **fields) -> Activity:
    return Activity.model_validate({"conversation": {"id": conversation_id}, **fields})


def _progress(conversation_id: str, final: bool = False) -> Activity:
    return _activity(
        conversation_id,
        type="event",
        name="DynamicPlanFinished" if final else "DynamicPlanStepTriggered",
        value={"planIdentifier": "mock-plan", "isFinalPlan": final},
    )


class MockAgent:
    """Fake agent for building and testing the UI before sign-in is set up.

    Try these messages:
      anything         -> a cited answer
      "follow up"      -> a yes/no question (then answer "yes" or "no")
      "error"          -> a failed turn
    """

    def __init__(self, delay_seconds: float = 0.5) -> None:
        self._delay = delay_seconds
        self._awaiting_yes_no: set[str] = set()

    async def _pause(self) -> None:
        if self._delay:
            await asyncio.sleep(self._delay)

    async def start(self) -> StartResult:
        conversation_id = "mock-" + uuid.uuid4().hex[:12]
        greeting = _activity(
            conversation_id,
            type="message",
            text="Hi, I'm the MyKnowledge assistant (running in **mock mode**). Ask me anything.",
        )
        return StartResult(conversation_id, [greeting])

    async def ask(self, text: str, conversation_id: str) -> AsyncIterator[Activity]:
        query = text.strip().lower()
        yield _progress(conversation_id)
        await self._pause()

        if query == "error":
            raise AgentError("mock failure")

        if conversation_id in self._awaiting_yes_no and query in {"yes", "no"}:
            self._awaiting_yes_no.discard(conversation_id)
            reply = "Continuing with the extra detail." if query == "yes" else "Okay, I'll stop here."
            yield _activity(conversation_id, type="message", text=reply)
            yield _progress(conversation_id, final=True)
            return

        if "follow" in query:
            self._awaiting_yes_no.add(conversation_id)
            yield _activity(
                conversation_id,
                type="message",
                text="I found related material in another agent. Would you like me to continue?",
                suggestedActions={
                    "actions": [
                        {"type": "imBack", "title": "Yes", "value": "Yes"},
                        {"type": "imBack", "title": "No", "value": "No"},
                    ]
                },
            )
            return  # no final-plan event: the stream just ends

        yield _progress(conversation_id)
        await self._pause()
        yield _activity(
            conversation_id,
            type="message",
            text=_MOCK_ANSWER.format(topic=text.strip()[:60] or "your question"),
            entities=[
                {
                    "type": "https://schema.org/Message",
                    "@type": "Message",
                    "@context": "https://schema.org",
                    "citation": _MOCK_CITATIONS,
                }
            ],
        )
        yield _progress(conversation_id, final=True)


# --------------------------------------------------------------------------- mock voice agent

_MOCK_SPOKEN_ANSWER = (
    "Here is what ZS's knowledge base says. Requests are reviewed within five working days, "
    "and urgent ones are triaged the same day. Exceptions need written approval from a manager "
    "before work begins. Would you like me to go deeper on any of that?"
)
_MOCK_OFFER = (
    "Our knowledge base has a few notes on that. One of ZS's specialist agents can look at "
    "recent announcements in more depth. It takes about two minutes. Want me to?"
)
_MOCK_RAW_REPORT = "| Date | Announcement |\n|---|---|\n| 2026-12-01 | RAW SPECIALIST REPORT, NEVER SPEAK |\n" * 3
_MOCK_SUMMARY = (
    "The specialist found three recent announcements. The biggest is a new partnership in life "
    "sciences analytics. The other two are smaller product updates. Want the details on any of them?"
)
_MOCK_SPECIALIST_TASK = (
    "craf4_MyKnowledgeAvatarVoice.InvokeConnectedAgentTaskAction.MyKnowledgeZSCompetitorMonitor"
)


def _chunk(conversation_id: str, stream_id: str, seq: int, text: str = "", stype: str = "streaming") -> Activity:
    return _activity(
        conversation_id,
        type="typing",
        text=text or None,
        channelData={"streamType": stype, "streamId": stream_id, "chunkType": "delta", "streamSequence": seq},
        entities=[{"type": "streaminfo", "streamType": stype, "streamSequence": seq, "streamId": stream_id}],
    )


def _final(conversation_id: str, stream_id: str, text: str) -> Activity:
    return _activity(
        conversation_id,
        type="message",
        text=text,
        channelData={"streamType": "final", "streamId": stream_id},
        entities=[{"type": "streaminfo", "streamType": "final", "streamId": stream_id}],
    )


def _plan(conversation_id: str, name: str, task: str = "", final: bool = False) -> Activity:
    value: dict = {"planIdentifier": "mock-plan"}
    if task:
        value["taskDialogId"] = task
    if final:
        value.update(steps=[], isFinalPlan=True)
    return _activity(conversation_id, type="event", name=name, value=value)


class MockVoiceAgent:
    """Fake voice agent that streams like craf4_MyKnowledgeAvatarVoice (shape taken from ZS's captures).

      anything                       -> a streamed spoken answer
      "... announced ..."            -> the specialist offer; then "yes" runs the specialist
      "error"                        -> a failed turn
    """

    def __init__(self, delay_seconds: float = 0.5) -> None:
        self._delay = delay_seconds
        self._offered: set[str] = set()

    async def _pause(self, factor: float = 1.0) -> None:
        if self._delay:
            await asyncio.sleep(self._delay * factor)

    async def start(self) -> StartResult:
        conversation_id = "mockvoice-" + uuid.uuid4().hex[:12]
        return StartResult(conversation_id, [])

    async def _stream(self, cid: str, sid: str, text: str, start_seq: int = 1) -> AsyncIterator[Activity]:
        words = text.split(" ")
        for i, word in enumerate(words):
            yield _chunk(cid, sid, start_seq + i, word + (" " if i < len(words) - 1 else ""))
            await self._pause(0.05)
        yield _final(cid, sid, text)

    async def ask(self, text: str, conversation_id: str) -> AsyncIterator[Activity]:
        cid, query = conversation_id, text.strip().lower()
        stream_a = uuid.uuid4().hex
        yield _activity(cid, type="typing")
        yield _chunk(cid, "", 1)  # placeholder chunks with no text
        yield _chunk(cid, stream_a, 2)
        await self._pause()
        if query == "error":
            raise AgentError("mock failure")

        if cid in self._offered and query.startswith("yes"):
            self._offered.discard(cid)
            yield _plan(cid, "DynamicPlanStepTriggered", _MOCK_SPECIALIST_TASK)
            await self._pause(4)
            yield _chunk(cid, stream_a, 3, _MOCK_RAW_REPORT)  # raw report: must be muted
            yield _final(cid, stream_a, _MOCK_RAW_REPORT)
            yield _plan(cid, "DynamicPlanStepFinished", _MOCK_SPECIALIST_TASK)
            async for a in self._stream(cid, uuid.uuid4().hex, _MOCK_SUMMARY):
                yield a
        else:
            yield _plan(cid, "DynamicPlanStepTriggered", "P:UniversalSearchTool")
            yield _chunk(cid, uuid.uuid4().hex, 1, "Searching through knowledge sources...", stype="informative")
            await self._pause()
            yield _plan(cid, "DynamicPlanStepFinished", "P:UniversalSearchTool")
            if "announce" in query:
                self._offered.add(cid)
                answer = _MOCK_OFFER
            else:
                answer = _MOCK_SPOKEN_ANSWER
            async for a in self._stream(cid, stream_a, answer, start_seq=3):
                yield a
        yield _plan(cid, "DynamicPlanReceived", final=True)
