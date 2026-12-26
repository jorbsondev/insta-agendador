import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.database.models import PostStatus, PublicationLog, ScheduledPost, Video
from app.services import history_service, scheduling_service, upload_service
from app.services.errors import Conflict, NotFound, ServiceError
from app.services.storage_service import get_storage
from app.utils.datetime_utils import utcnow

S = PostStatus


def soon(minutes=60):
    return utcnow() + timedelta(minutes=minutes)


def test_create_draft_and_scheduled(db, make_video):
    video = make_video()
    assert scheduling_service.create_post(db, video.id).status == S.DRAFT
    post = scheduling_service.create_post(db, video.id, "oi", soon())
    assert post.status == S.SCHEDULED and post.scheduled_at.utcoffset() == timedelta(0)
    assert [e.event for e in history_service.events(db, post.id)] == ["CREATED"]


def test_past_date_creates_nothing(db, make_video):
    with pytest.raises(ServiceError):
        scheduling_service.create_post(db, make_video().id, "", soon(-1))
    assert db.scalar(select(func.count()).select_from(ScheduledPost)) == 0


def test_double_submit_creates_one_post(sessions, db, make_video):
    video, key, when = make_video(), uuid.uuid4(), soon()

    def submit(_):
        with sessions() as session:
            return scheduling_service.create_post(session, video.id, "x", when, key).id

    with ThreadPoolExecutor(6) as pool:
        assert len(set(pool.map(submit, range(6)))) == 1
    assert db.scalar(select(func.count()).select_from(ScheduledPost)) == 1


def test_reschedule_records_change(db, make_post):
    post, when = make_post(minutes=60), soon(120)
    scheduling_service.update_post(db, post.id, "nova", when)
    event = history_service.events(db, post.id)[-1]
    assert post.scheduled_at == when and event.event == "RESCHEDULED"
    assert event.event_metadata["changes"]["caption"] == {"de": "Legenda", "para": "nova"}


def test_edit_without_change_records_nothing(db, make_post):
    post = make_post(minutes=60)
    scheduling_service.update_post(db, post.id, post.caption, post.scheduled_at)
    assert history_service.events(db, post.id) == []


@pytest.mark.parametrize("status", [S.PROCESSING, S.PUBLISHING, S.PUBLISHED, S.CANCELLED])
def test_locked_states_cannot_be_edited(db, make_post, status):
    with pytest.raises(Conflict):
        scheduling_service.update_post(db, make_post(status).id, "x", soon())


@pytest.mark.parametrize("status", [S.DRAFT, S.SCHEDULED, S.PROCESSING, S.RETRY_PENDING, S.FAILED])
def test_cancel(db, make_post, status):
    assert scheduling_service.cancel_post(db, make_post(status).id).status == S.CANCELLED


@pytest.mark.parametrize("status", [S.PUBLISHING, S.PUBLISHED])
def test_cannot_cancel_after_publish_request(db, make_post, status):
    with pytest.raises(Conflict):
        scheduling_service.cancel_post(db, make_post(status).id)


def test_retry_only_failed(db, make_post):
    assert scheduling_service.retry_post(db, make_post(S.FAILED).id).status == S.RETRY_PENDING
    for status in (S.PUBLISHED, S.PUBLISHING, S.SCHEDULED):
        with pytest.raises(Conflict):
            scheduling_service.retry_post(db, make_post(status).id)


def test_queue_order(db, make_post):
    late, early, draft = make_post(minutes=90), make_post(minutes=30), make_post(S.DRAFT, minutes=None)
    make_post(S.PUBLISHED)
    assert [p.id for p in scheduling_service.list_queue(db)] == [early.id, late.id, draft.id]


def test_reorder_swaps_content_and_keeps_slots(db, make_post):
    posts = [make_post(minutes=m) for m in (30, 60, 90)]
    slots = [p.scheduled_at for p in posts]
    scheduling_service.reorder(db, [posts[2].id, posts[0].id, posts[1].id])
    queue = scheduling_service.list_queue(db)
    assert [p.id for p in queue] == [posts[2].id, posts[0].id, posts[1].id]
    assert [p.scheduled_at for p in queue] == slots


def test_reorder_refuses_stale_list(db, make_post):
    first, _ = make_post(minutes=30), make_post(minutes=60)
    for ids in ([first.id], [first.id, first.id], [first.id, uuid.uuid4()]):
        with pytest.raises(Conflict):
            scheduling_service.reorder(db, ids)


def test_deleting_video_keeps_history(db, make_post, reload):
    post = make_post(S.PUBLISHED, published_media_id="m1")
    history_service.record(db, post, "PUBLISHED", "ok")
    db.commit()
    upload_service.delete_video(db, get_storage(), post.video_id)
    assert reload(post).video.deleted_at and history_service.search(db).total == 1
    assert len(history_service.events(db, post.id)) == 1
    with pytest.raises(NotFound):
        scheduling_service.create_post(db, post.video_id)


def test_video_in_queue_cannot_be_deleted(db, make_post):
    with pytest.raises(Conflict):
        upload_service.delete_video(db, get_storage(), make_post(minutes=60).video_id)


def test_database_refuses_deleting_history(db, make_post):
    post = make_post(S.PUBLISHED)
    history_service.record(db, post, "PUBLISHED", "ok")
    db.commit()
    for row in (post, db.get(Video, post.video_id)):
        with pytest.raises(IntegrityError):
            db.execute(type(row).__table__.delete().where(type(row).__table__.c.id == row.id))
        db.rollback()
    assert db.scalar(select(func.count()).select_from(PublicationLog)) == 1


def test_history_filters(db, make_post):
    make_post(S.PUBLISHED, published_at=utcnow() - timedelta(days=10))
    make_post(S.PUBLISHED), make_post(S.FAILED), make_post(S.CANCELLED), make_post(minutes=60)
    assert history_service.search(db).total == 4
    assert history_service.search(db, S.FAILED).total == 1
    assert history_service.search(db, S.PUBLISHED, start=utcnow() - timedelta(days=1)).total == 1
    assert history_service.search(db, end=utcnow() - timedelta(days=5)).total == 1
