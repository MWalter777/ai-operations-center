import asyncio
import time

import pytest
from fastapi.testclient import TestClient

from core.batch import BatchManager, BatchStatus, BatchStore, CreateBatch, split_text
from core.batch.text import plan_chunk_chars
from core.model_gateway import ProviderUnavailableError
from main import app
from routers.models import get_model_gateway

PARAGRAPHS = [f"Paragraph {i}. " + " ".join(["word"] * 60) for i in range(12)]  # ~370 chars each
TEXT = "\n\n".join(PARAGRAPHS)


def body(**overrides) -> CreateBatch:
    data = {"provider": "scripted", "model": "m", "task": "translate", "language": "Spanish", "text": TEXT}
    data.update(overrides)
    return CreateBatch(**data)


@pytest.fixture
def manager() -> BatchManager:
    return BatchManager(BatchStore(":memory:"))


def windowed(gateway, scripted, tokens):
    async def window(model):
        return tokens
    scripted.context_window = window
    return gateway


def test_split_text_keeps_everything_and_respects_the_size():
    parts = split_text(TEXT, 1000)
    assert all(len(p) <= 1000 for p in parts) and len(parts) > 1
    assert "\n\n".join(parts) == TEXT  # paragraph boundaries kept, nothing lost
    long_sentence = "x" * 2500
    assert [len(p) for p in split_text(long_sentence, 1000)] == [1000, 1000, 500]
    assert split_text("One. Two. " * 300, 1000)[0].endswith(".")  # cut at a sentence end


def test_chunk_size_follows_the_window():
    assert plan_chunk_chars("translate", 1200) == 1000  # floor
    assert plan_chunk_chars("summarize", 16_384) > plan_chunk_chars("translate", 16_384)
    assert plan_chunk_chars("translate", None) == 24_000


async def test_translate_job_runs_every_part_in_order(manager, gateway, scripted):
    windowed(gateway, scripted, 1200)  # -> 1000-char parts (the floor)
    scripted.responses = [f"parte {i}" for i in range(20)]
    job = await manager.create(body(), gateway)
    assert len(job.chunks) > 3
    await manager.wait(job.job_id)
    done = manager.get(job.job_id)
    assert done.status == BatchStatus.COMPLETED and done.progress() == 1.0
    assert done.result == "\n\n".join(f"parte {i}" for i in range(len(job.chunks)))
    first, second = scripted.requests[0], scripted.requests[1]
    assert "into Spanish" in first.messages[1].content and "Paragraph 0." in first.messages[1].content
    assert "<text_part>" in first.messages[1].content and "previous_result_end" not in first.messages[1].content
    assert "parte 0" in second.messages[1].content  # continuity from the previous part
    assert done.usage.input_tokens == 10 * len(job.chunks)


async def test_summaries_are_merged(manager, gateway, scripted):
    windowed(gateway, scripted, 1200)
    scripted.content = "short summary"
    job = await manager.create(body(task="summarize", language=""), gateway)
    await manager.wait(job.job_id)
    done = manager.get(job.job_id)
    assert done.combine_status == "completed" and done.status == BatchStatus.COMPLETED
    assert "summaries of consecutive parts" in scripted.requests[-1].messages[1].content
    assert len(scripted.requests) == len(job.chunks) + 1


async def test_failed_part_is_retried_then_reported_and_resumable(manager, gateway, scripted):
    windowed(gateway, scripted, 1200)
    down = ProviderUnavailableError("down", provider="scripted")
    scripted.content = "ok"
    scripted.responses = ["ok", down, down]  # part 2 fails twice (1 retry)
    job = await manager.create(body(), gateway)
    await manager.wait(job.job_id)
    done = manager.get(job.job_id)
    assert done.status == BatchStatus.COMPLETED_WITH_ERRORS
    assert done.chunks[1].status == "failed" and done.chunks[1].attempts == 2
    assert "[Part 2 failed" in done.result

    calls = len(scripted.requests)
    manager.resume(job.job_id, gateway)
    await manager.wait(job.job_id)
    resumed = manager.get(job.job_id)
    assert resumed.status == BatchStatus.COMPLETED and "failed" not in resumed.result
    assert len(scripted.requests) == calls + 1  # only the failed part ran again


async def test_cancel_interrupt_and_delete(manager, gateway, scripted):
    windowed(gateway, scripted, 1200)
    started = asyncio.Event()
    original = scripted.generate

    async def slow(request):
        started.set()
        await asyncio.sleep(10)
        return await original(request)
    scripted.generate = slow
    job = await manager.create(body(), gateway)
    await started.wait()
    with pytest.raises(Exception, match="Stop the job"):
        manager.delete(job.job_id)
    manager.cancel(job.job_id)
    await manager.wait(job.job_id)
    stopped = manager.get(job.job_id)
    assert stopped.status == BatchStatus.CANCELLED and stopped.chunks[0].status == "pending"

    # A job left "running" by a dead process is marked interrupted on startup.
    stale = manager.store.get(job.job_id)
    stale.status = BatchStatus.RUNNING
    manager.store.save(stale)
    assert manager.recover_interrupted() == 1
    assert manager.get(job.job_id).status == BatchStatus.INTERRUPTED

    manager.delete(job.job_id)
    assert manager.list(10, 0)[1] == 0
    assert manager.store.source(job.job_id) == ""  # parts deleted too


def test_create_validation():
    with pytest.raises(ValueError, match="target language"):
        body(language="")
    with pytest.raises(ValueError, match="instruction"):
        body(task="custom", language="")


def test_batch_api_end_to_end(gateway, scripted):
    scripted.content = "processed"
    app.dependency_overrides[get_model_gateway] = lambda: gateway
    try:
        with TestClient(app) as client:
            assert client.post("/api/v1/batch/jobs", json={"provider": "nope", "model": "m", "task": "rewrite",
                                                           "text": "hi"}).status_code == 404
            created = client.post("/api/v1/batch/jobs", json={"provider": "scripted", "model": "m",
                                                              "task": "rewrite", "text": TEXT})
            assert created.status_code == 202
            jid = created.json()["job_id"]
            deadline = time.time() + 10
            while client.get(f"/api/v1/batch/jobs/{jid}").json()["status"] in ("pending", "running"):
                assert time.time() < deadline
                time.sleep(0.05)
            job = client.get(f"/api/v1/batch/jobs/{jid}").json()
            assert job["status"] == "completed" and job["result"] == "processed"  # 24k-char parts: one part
            listing = client.get("/api/v1/batch/jobs").json()
            assert listing["total"] >= 1 and "result" not in listing["items"][0]
            result = client.get(f"/api/v1/batch/jobs/{jid}/result")
            assert result.text == "processed" and "attachment" in result.headers["content-disposition"]
            assert client.get(f"/api/v1/batch/jobs/{jid}/source").text == TEXT
            assert client.post(f"/api/v1/batch/jobs/{jid}/cancel").status_code == 409
            assert client.post(f"/api/v1/batch/jobs/{jid}/resume").status_code == 409
            assert client.delete(f"/api/v1/batch/jobs/{jid}").status_code == 204
            assert client.get(f"/api/v1/batch/jobs/{jid}").status_code == 404
            assert client.delete("/api/v1/batch/jobs").json() == {"deleted": listing["total"] - 1, "skipped_active": 0}
    finally:
        app.dependency_overrides.pop(get_model_gateway, None)
