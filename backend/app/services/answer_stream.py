"""Streaming building blocks: the event type and the refusal gate (#167).

``POST /query/stream`` sends an answer as Server-Sent Events while the local
model writes it. This module holds the two pieces that are independent of
routing, so ``rag_service`` stays about *which* context answers and this
file stays about *how* an answer is released to the user.

Event protocol (one JSON object per ``data:`` line):

* ``status`` ``{"stage": "searching" | "searching_again" | "answering"}``:
  what the server is doing before the first token, so the UI can say so.
  ``searching_again`` is sent before each agentic search with a rewritten
  query (#171), only when that loop is on. ``answering`` is sent before
  every answer call; a silently-discarded wiki refusal means it can repeat,
  which the UI treats as idempotent.
* ``token`` ``{"text": "..."}``: a text delta to append.
* ``done`` ``{"answer": "...", "sources": [...]}``: exactly the body
  ``POST /query`` would return. It is authoritative: the client replaces
  the streamed text with ``answer`` and attaches ``sources``. Citations
  arrive here, at the end, because they are only shown for an answer that
  turned out not to be the refusal.
* ``error`` ``{"message": "..."}``: the answer failed; the stream ends.
  Tokens already sent stay on screen.

Refusal gate. The refusal contract (#13) says a refusal is the exact
sentence ``REFUSAL`` with no citations. A streaming UI could break it in
two ways: show "I don't have that..." and then swap it for an answer (when
the wiki tier refuses and the raw tier answers), or show the start of an
answer that turns out to be the refusal. :class:`RefusalGate` prevents both
by holding text back while the normalised text so far is still a prefix of
the normalised refusal. The refusal is one short sentence, so the hold costs
a handful of tokens; the moment the text diverges everything held is
flushed in one piece and later deltas pass straight through. A tier whose
whole answer is the refusal therefore emits nothing and the next tier runs.
"""

import json
from typing import Any, Literal

from pydantic import BaseModel

StreamEventName = Literal["status", "token", "done", "error"]


def normalise_refusal_text(text: str) -> str:
    """Fold cosmetic differences local models introduce into the refusal.

    Lower-cases, maps the curly apostrophe to ``'``, and strips whitespace,
    surrounding quotes/backticks, and trailing full stops.
    """
    unwrapped = text.strip().strip("\"'`“”").strip().rstrip(".")
    return unwrapped.replace("’", "'").casefold()


def is_refusal(answer: str, refusal: str) -> bool:
    """True when ``answer`` is the refusal sentence modulo cosmetic drift (#13).

    Whole-sentence comparison (not substring), so a real answer that merely
    mentions "your documents" is never mistaken for a refusal.
    """
    return normalise_refusal_text(answer) == normalise_refusal_text(refusal)


class StreamEvent(BaseModel):
    """One Server-Sent Event of a streamed answer (protocol above)."""

    event: StreamEventName
    data: dict[str, Any]

    def to_sse(self) -> str:
        """Encode as ``event:`` + one-line JSON ``data:`` + blank line.

        ``json.dumps`` escapes newlines inside the payload, so a multi-line
        answer can never be mistaken for the end of the event.
        """
        return f"event: {self.event}\ndata: {json.dumps(self.data)}\n\n"


#: ``searching_again``: the agentic check found the passages lacking and the
#: tier is being searched with a rewritten query (#171).
StreamStage = Literal["searching", "searching_again", "answering"]


def status_event(stage: StreamStage) -> StreamEvent:
    """What the server is doing before the first token."""
    return StreamEvent(event="status", data={"stage": stage})


def token_event(text: str) -> StreamEvent:
    """A text delta for the pending assistant message."""
    return StreamEvent(event="token", data={"text": text})


def done_event(response: BaseModel) -> StreamEvent:
    """The authoritative final answer: the ``QueryResponse`` body."""
    return StreamEvent(event="done", data=response.model_dump())


def error_event(message: str) -> StreamEvent:
    """A readable failure that ends the stream."""
    return StreamEvent(event="error", data={"message": message})


class RefusalGate:
    """Hold an answer's opening back until it can no longer be the refusal.

    Feed it model deltas; each call returns the text that may be shown now
    (possibly empty). Once the text diverges from the refusal the gate opens
    for good: the held text is flushed, minus leading whitespace, and every
    later delta passes through unchanged.
    """

    def __init__(self, refusal: str) -> None:
        self._target = normalise_refusal_text(refusal)
        self._refusal = refusal
        self.text = ""  # everything the model wrote, held or not
        self.opened = False

    def feed(self, delta: str) -> str:
        """Add a delta; return what can be released to the user now."""
        self.text += delta
        if self.opened:
            return delta
        if self._target.startswith(normalise_refusal_text(self.text)):
            return ""  # still could be the refusal: keep holding
        self.opened = True
        return self.text.lstrip()

    def finish(self) -> str:
        """Release whatever is still held, unless the whole text refuses.

        Covers an answer that ended while it still looked like the start of
        the refusal (for example a one-word answer "I").
        """
        if self.opened or self.is_refusal:
            return ""
        self.opened = True
        return self.text.strip()

    @property
    def is_refusal(self) -> bool:
        """Whether the text so far is the refusal (same rule as ``/query``)."""
        return is_refusal(self.text, self._refusal)
