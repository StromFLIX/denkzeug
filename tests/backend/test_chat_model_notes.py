from unittest.mock import Mock

from nautionette_backend import conversations
from nautionette_backend.agent import Timeline
from nautionette_backend.agent.runner import MAX_MODEL_NOTES, MODEL_NOTE_CHARS


async def test_chat_activity_lives_in_snapshots_not_answer_text(backend, monkeypatch):
    chat_id = backend.db.create_chat("Activity", "default")["id"]
    backend.db.accept_chat_message(chat_id, "Check staging", "turn")
    monkeypatch.setattr(conversations, "launch_next", Mock())

    def active():
        turn = backend.db.chat_snapshot(chat_id)["active_turn"]
        assert turn and turn["chat_activity"] is True
        return turn["steps"]

    async def agent(_job):
        assert active() == []
        yield {"type": "thinking", "text": "Never put raw reasoning in a snapshot"}
        assert active() == []
        yield {"type": "model_note", "id": "1:0", "text": "**Review staging**\n\nCheck"}
        assert active()[0]["text"].endswith("Check")
        yield {"type": "model_note", "id": "1:0", "text": " the report."}
        assert active()[0]["text"].endswith("Check the report.")
        yield {
            "type": "model_note",
            "id": "1:0",
            "text": "**Review staging**\n\nCheck the report.",
            "replace": True,
        }
        yield {"type": "tool", "name": "read", "id": "report"}
        yield {"type": "tool_update", "id": "report", "text": "Fetching…"}
        assert active()[1]["progress"] == "Fetching…"
        yield {"type": "tool_done", "name": "read", "id": "report", "result": "Passed"}
        assert "progress" not in active()[1]
        yield {"type": "delta", "text": "Smoke tests passed."}
        yield {"type": "result", "ok": True}

    monkeypatch.setattr(conversations, "stream_agent", agent)
    await conversations.run_turn("turn", chat_id, {})
    snapshot = backend.db.chat_snapshot(chat_id)
    assert snapshot["active_turn"] is None
    message = snapshot["messages"][-1]
    assert message["content"] == "Smoke tests passed."
    assert message["meta"]["chat_activity"] is True
    notes, tool, answer = message["meta"]["steps"]
    assert notes == {"kind": "model-note", "id": "1:0", "text": "**Review staging**\n\nCheck the report."}
    assert tool["result"] == "Passed"
    assert answer == {"kind": "text", "text": "Smoke tests passed."}


def test_model_notes_are_bounded_and_keep_their_order():
    timeline = Timeline()
    timeline.add_model_note("empty", "\n")
    timeline.add_model_note("first", "x" * (MODEL_NOTE_CHARS + 500))
    timeline.start_tool({"id": "tool", "name": "read"})
    timeline.add_model_note("first", "Final summary", replace=True)
    for index in range(MAX_MODEL_NOTES + 10):
        timeline.add_model_note(str(index), "More")
    assert len(timeline.steps) == MAX_MODEL_NOTES + 1
    assert timeline.steps[0] == {"kind": "model-note", "id": "first", "text": "Final summary"}
    timeline.add_model_note("first", "x" * MODEL_NOTE_CHARS)
    first = timeline.steps[0]
    assert first["kind"] == "model-note" and len(first["text"]) == MODEL_NOTE_CHARS
    assert timeline.steps[1]["kind"] == "tool"
    assert timeline.text == ""
