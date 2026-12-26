"""Motor de publicação contra a Meta simulada. A garantia central: `meta.published` nunca passa de 1."""

import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import httpx
import pytest

from app.database.models import ConnectionStatus, InstagramAccount, PostStatus
from app.integrations.instagram import publishing
from app.services import history_service, scheduling_service
from tests.fake_meta import api_error

S = PostStatus
pytestmark = pytest.mark.usefixtures("account")


def run(engine, clock, times=1, minutes=2):
    for _ in range(times):
        engine.run_once()
        clock.advance(minutes=minutes)


def events(db, post):
    return [e.event for e in history_service.events(db, post.id)]


def test_happy_path(make_engine, make_post, meta, clock, reload, db, settings):
    post, engine = make_post(), make_engine()
    run(engine, clock)
    row = reload(post)
    assert (row.status, row.container_id, row.attempts, row.locked_by) == (S.PROCESSING, "c1", 1, None)
    assert meta.published == 0
    run(engine, clock)
    row = reload(post)
    assert (row.status, row.published_media_id) == (S.PUBLISHED, "m1")
    assert row.permalink == "https://www.instagram.com/reel/m1/" and row.published_at
    assert events(db, post) == ["CLAIMED", "CONTAINER_CREATED", "PUBLISH_REQUESTED", "PUBLISHED"]
    created = next(p for name, _, p in meta.calls if name == "create")
    assert created["media_type"] == "REELS" and created["video_url"].startswith("https://reels.test/media/")
    run(engine, clock, 3)
    assert meta.published == 1 and meta.count("publish") == 1


def test_future_post_waits(make_engine, make_post, meta):
    make_post(minutes=5)
    assert make_engine().run_once() == 0 and not meta.calls


def test_polls_until_ready_with_backoff(make_engine, make_post, meta, clock, reload):
    meta.new_container_status = "IN_PROGRESS"
    post, engine = make_post(), make_engine()
    engine.run_once()
    gaps = []
    for _ in range(4):
        row = reload(post)
        gaps.append((row.next_action_at - clock()).total_seconds())
        assert engine.run_once() == 0  # respeita o intervalo
        clock.offset += timedelta(seconds=gaps[-1] + 1)
        engine.run_once()
    assert gaps == sorted(gaps) and gaps[0] == pytest.approx(60, abs=3) and max(gaps) <= 300
    meta.containers["c1"]["status"] = "FINISHED"
    run(engine, clock, 2, 6)
    assert reload(post).status == S.PUBLISHED and meta.count("create") == 1


def test_processing_timeout_retries_then_fails(make_engine, make_post, meta, clock, reload):
    meta.new_container_status = "IN_PROGRESS"
    post, engine = make_post(), make_engine()
    run(engine, clock, 60, 6)
    row = reload(post)
    assert row.status == S.FAILED and row.attempts == 3 and "tempo limite" in row.last_error
    assert meta.published == 0


def test_lost_publish_response_does_not_duplicate(make_engine, make_post, meta, clock, reload, db):
    post, engine = make_post(), make_engine()
    meta.next("publish", "lost")
    run(engine, clock, 2)
    row = reload(post)
    assert row.status == S.PUBLISHING and "desconhecido" in row.last_error and meta.published == 1
    run(engine, clock, 3)
    row = reload(post)
    assert row.status == S.PUBLISHED and row.published_media_id == "m1" and row.last_error is None
    assert meta.count("publish") == 1 and meta.published == 1
    assert "RESULT_UNKNOWN" in events(db, post)


def test_request_never_arrived_reuses_same_container(make_engine, make_post, meta, clock, reload):
    post, engine = make_post(), make_engine()
    meta.next("publish", httpx.ConnectError("sem rede"))
    run(engine, clock, 8)
    assert reload(post).status == S.PUBLISHED
    assert meta.published == 1 and meta.count("create") == 1 and meta.count("publish") == 2


def test_ambiguous_match_does_not_invent_media_id(make_engine, make_post, meta, clock, reload):
    post, engine = make_post(), make_engine()
    meta.next("publish", "lost")
    run(engine, clock, 2)
    meta.media.append(dict(meta.media[0], id="outro"))
    run(engine, clock, 2)
    row = reload(post)
    assert row.status == S.PUBLISHED and row.published_media_id is None and row.permalink is None


def test_unknown_result_survives_long_outage(make_engine, make_post, meta, clock, reload):
    post, engine = make_post(), make_engine()
    meta.next("publish", "lost")
    run(engine, clock, 2)
    meta.next("status", *[httpx.ConnectError("fora") for _ in range(5)])
    run(engine, clock, 5, 120)
    assert reload(post).status == S.PUBLISHING  # nunca vira FAILED por falta de resposta
    run(engine, clock, 1, 120)
    assert reload(post).status == S.PUBLISHED and meta.published == 1


def test_server_error_on_publish_is_reconciled(make_engine, make_post, meta, clock, reload):
    post, engine = make_post(), make_engine()
    meta.next("publish", httpx.Response(502, text="<html>"))
    run(engine, clock, 8)
    assert reload(post).status == S.PUBLISHED and meta.published == 1


@pytest.mark.parametrize("crash_after_meta", [True, False])
def test_crash_during_publish(make_engine, make_post, meta, clock, reload, monkeypatch, crash_after_meta):
    post, engine = make_post(), make_engine("worker-1")
    run(engine, clock)
    original = publishing.publish

    def crash(*args):
        if crash_after_meta:
            original(*args)
        raise KeyboardInterrupt  # o processo morre: nada é gravado

    monkeypatch.setattr(publishing, "publish", crash)
    with pytest.raises(KeyboardInterrupt):
        engine.run_once()
    monkeypatch.undo()
    row = reload(post)
    assert row.status == S.PUBLISHING and row.locked_by == "worker-1"
    other = make_engine("worker-2")
    assert other.run_once() == 0  # a reserva ainda vale
    clock.advance(minutes=11)
    run(other, clock, 6)
    assert reload(post).status == S.PUBLISHED and meta.published == 1


def test_restart_resumes_processing(make_engine, make_post, meta, clock, reload):
    post = make_post()
    run(make_engine("antigo"), clock)
    run(make_engine("novo"), clock)
    assert reload(post).status == S.PUBLISHED and meta.count("create") == 1


def test_concurrent_workers_publish_once(make_engine, make_post, meta, clock, reload):
    posts = [make_post() for _ in range(6)]
    for _ in range(3):
        barrier = threading.Barrier(4)

        def work(n, barrier=barrier):
            engine = make_engine(f"worker-{n}")
            barrier.wait()
            return engine.run_once()

        with ThreadPoolExecutor(4) as pool:
            list(pool.map(work, range(4)))
        clock.advance(minutes=2)
    assert all(reload(p).status == S.PUBLISHED and reload(p).attempts == 1 for p in posts)
    assert meta.published == 6 and meta.count("create") == 6


def test_cancel_while_processing(make_engine, make_post, meta, clock, reload, db):
    post, engine = make_post(), make_engine()
    run(engine, clock)
    scheduling_service.cancel_post(db, post.id)
    run(engine, clock, 3)
    assert reload(post).status == S.CANCELLED and meta.published == 0


def test_cancel_in_the_middle_of_a_step(make_engine, make_post, meta, clock, reload, sessions, monkeypatch):
    from app.integrations.instagram import containers

    post, engine = make_post(), make_engine()
    run(engine, clock)
    original = containers.get_status

    def cancel_meanwhile(*args):
        with sessions() as session:
            scheduling_service.cancel_post(session, post.id)
        return original(*args)

    monkeypatch.setattr(containers, "get_status", cancel_meanwhile)
    run(engine, clock)
    assert reload(post).status == S.CANCELLED and meta.count("publish") == 0


def test_expired_token_fails_and_marks_account(make_engine, make_post, meta, clock, reload, db):
    post, engine = make_post(), make_engine()
    meta.next("limit", api_error(190, 463, 401))
    run(engine, clock)
    row = reload(post)
    assert row.status == S.FAILED and "expirou" in row.last_error
    assert db.query(InstagramAccount).one().connection_status == ConnectionStatus.EXPIRED


def test_token_expired_by_date_does_not_call_meta(make_engine, make_post, meta, clock, reload, db, account):
    account.token_expires_at = clock() - timedelta(minutes=1)
    db.commit()
    post = make_post()
    run(make_engine(), clock)
    assert reload(post).status == S.FAILED and not meta.calls


def test_disconnected_account(make_engine, make_post, meta, clock, reload, db, account):
    db.delete(account)
    db.commit()
    post = make_post()
    run(make_engine(), clock)
    assert reload(post).status == S.FAILED and "conectada" in reload(post).last_error


def test_token_rejected_while_result_unknown_stays_unknown(make_engine, make_post, meta, clock, reload):
    post, engine = make_post(), make_engine()
    meta.next("publish", "lost")
    run(engine, clock, 2)
    meta.next("status", api_error(190, 463, 401))
    run(engine, clock)
    assert reload(post).status == S.PUBLISHING


@pytest.mark.parametrize("detail,status,attempts", [("Error: 2207026", S.FAILED, 1), ("Error: 2207053", S.RETRY_PENDING, 1)])
def test_processing_error(make_engine, make_post, meta, clock, reload, detail, status, attempts):
    post, engine = make_post(), make_engine()
    run(engine, clock)
    meta.containers["c1"] |= {"status": "ERROR", "detail": detail}
    run(engine, clock)
    row = reload(post)
    assert row.status == status and row.attempts == attempts and detail in row.last_error


def test_expired_container_creates_new_one(make_engine, make_post, meta, clock, reload):
    post, engine = make_post(), make_engine()
    run(engine, clock)
    meta.containers["c1"]["status"] = "EXPIRED"
    run(engine, clock, 5)
    row = reload(post)
    assert row.status == S.PUBLISHED and row.container_id == "c2" and row.attempts == 2


def test_definitive_publish_refusal(make_engine, make_post, meta, clock, reload):
    post, engine = make_post(), make_engine()
    meta.next("publish", api_error(4, 2207051))
    run(engine, clock, 4)
    assert reload(post).status == S.FAILED and meta.count("publish") == 1


def test_not_ready_returns_to_processing(make_engine, make_post, meta, clock, reload):
    post, engine = make_post(), make_engine()
    meta.next("publish", api_error(9007, 2207027))
    run(engine, clock, 2)
    assert reload(post).status == S.PROCESSING
    run(engine, clock, 2)
    assert reload(post).status == S.PUBLISHED and meta.count("create") == 1


def test_quota_waits_without_spending_attempts(make_engine, make_post, meta, clock, reload):
    post, engine = make_post(), make_engine()
    meta.quota = (50, 50)
    run(engine, clock, 5, 61)
    row = reload(post)
    assert row.status == S.RETRY_PENDING and row.retry_count == 0 and meta.count("create") == 0
    meta.quota = (0, 50)
    clock.advance(minutes=61)
    run(engine, clock, 2)
    assert reload(post).status == S.PUBLISHED


def test_manual_retry_checks_previous_container(make_engine, make_post, meta, clock, reload, db):
    """Uma falha registrada por engano não pode gerar uma segunda publicação."""
    post, engine = make_post(), make_engine()
    meta.next("publish", "lost")
    run(engine, clock, 2)
    meta.next("status", httpx.Response(200, json={"status_code": "ERROR", "status": "x"}))
    run(engine, clock)
    assert reload(post).status == S.FAILED and meta.published == 1
    scheduling_service.retry_post(db, post.id)
    run(engine, clock, 3)
    row = reload(post)
    assert row.status == S.PUBLISHED and row.container_id == "c1"
    assert meta.published == 1 and meta.count("create") == 1


def test_deleted_video_fails(make_engine, make_post, clock, reload, db):
    post = make_post()
    post.video.deleted_at = clock()
    db.commit()
    run(make_engine(), clock)
    assert reload(post).status == S.FAILED


def test_requires_https(make_engine, make_post, meta, clock, reload):
    from app.services.storage_service import LocalStorage

    engine = make_engine()
    engine.storage = LocalStorage(engine.settings.model_copy(update={"app_base_url": "http://localhost:8000"}))
    post = make_post()
    run(engine, clock)
    assert "HTTPS" in reload(post).last_error and not meta.calls


def test_unexpected_error_is_recorded_and_retried(make_engine, make_post, meta, clock, reload, monkeypatch):
    post, engine = make_post(), make_engine()
    monkeypatch.setattr(engine.storage, "public_url", lambda *a: 1 / 0, raising=False)
    run(engine, clock)
    assert reload(post).status == S.RETRY_PENDING and "interno" in reload(post).last_error
    monkeypatch.undo()
    run(engine, clock, 3, 5)
    assert reload(post).status == S.PUBLISHED
