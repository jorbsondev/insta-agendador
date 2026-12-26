"""Motor de publicação.

Cada publicação avança em passos curtos. O estado e o próximo horário ficam no banco, e nenhuma transação
permanece aberta durante chamadas HTTP. Garantias contra duplicidade:

1. A reserva (FOR UPDATE SKIP LOCKED + locked_by/locked_until) dá a publicação a um worker por vez.
2. PUBLISHING é gravado antes de chamar media_publish. Quem encontra esse estado consulta a Meta.
3. Com resultado incerto, o contêiner nunca é trocado, e um contêiner gera no máximo uma publicação.
"""

import logging
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.database.models import EventType, PostStatus, ScheduledPost
from app.integrations.instagram import InstagramClient, containers, publishing
from app.integrations.instagram.containers import ContainerStatus
from app.integrations.instagram.exceptions import (
    AuthError,
    ContainerExpiredError,
    ContainerNotReadyError,
    InstagramError,
    PermissionDeniedError,
    PublishLimitError,
    RateLimitError,
)
from app.services import instagram_service
from app.services.history_service import record
from app.services.instagram_service import ClientFactory, Credentials
from app.services.storage_service import Storage, StorageError
from app.utils.datetime_utils import utcnow

logger = logging.getLogger(__name__)
S = PostStatus
MAX_STEPS_PER_RUN = 50
RETRY_BASE = timedelta(minutes=2)
LIMIT_WAIT = timedelta(hours=1)
# Tempo para a Meta concluir um media_publish cuja resposta se perdeu.
RECONCILE_GRACE = timedelta(minutes=3)


class LeaseLost(Exception):
    """A publicação foi cancelada ou assumida por outro worker."""


class PublishingEngine:
    def __init__(self, sessions: sessionmaker[Session], settings: Settings, storage: Storage,
                 client_factory: ClientFactory, worker_id: str, clock: Callable[[], datetime] = utcnow) -> None:
        self.sessions, self.settings, self.storage = sessions, settings, storage
        self.client_factory, self.worker_id, self.now = client_factory, worker_id, clock

    # --- Reserva -------------------------------------------------------------------------------------------

    def run_once(self) -> int:
        """Executa todos os passos vencidos. Devolve quantos foram executados."""
        steps = 0
        while steps < MAX_STEPS_PER_RUN and (post_id := self.claim_next()):
            self._run_step(post_id)
            steps += 1
        return steps

    def claim_next(self) -> uuid.UUID | None:
        now = self.now()
        due = or_(
            and_(ScheduledPost.status == S.SCHEDULED, ScheduledPost.scheduled_at <= now),
            and_(ScheduledPost.status.in_((S.RETRY_PENDING, S.PROCESSING, S.PUBLISHING)),
                 or_(ScheduledPost.next_action_at.is_(None), ScheduledPost.next_action_at <= now)),
        )
        with self.sessions.begin() as db:
            post = db.scalar(
                select(ScheduledPost).where(due, or_(ScheduledPost.locked_until.is_(None),
                                                     ScheduledPost.locked_until < now))
                .order_by(ScheduledPost.scheduled_at, ScheduledPost.created_at).limit(1)
                .with_for_update(skip_locked=True, of=ScheduledPost))
            if not post:
                return None
            if post.locked_by:
                logger.warning("Assumindo execução interrompida",
                               extra={"post_id": str(post.id), "previous_worker": post.locked_by})
            post.locked_by = self.worker_id
            post.locked_until = now + timedelta(seconds=self.settings.scheduler_lease_seconds)
            if post.status in (S.SCHEDULED, S.RETRY_PENDING):
                self._begin_attempt(db, post, now)
            return post.id

    def _begin_attempt(self, db: Session, post: ScheduledPost, now: datetime) -> None:
        post.transition(S.PROCESSING)
        post.attempts += 1
        post.retry_count += 1
        # Se o contêiner anterior chegou a ter a publicação pedida, ele é conferido antes de criar outro.
        if post.publish_requested_at and post.container_id:
            post.previous_container_id = post.container_id
        post.container_id = post.publish_requested_at = post.next_action_at = None
        post.processing_started_at, post.poll_count = now, 0
        delay = int((now - post.scheduled_at).total_seconds())
        record(db, post, EventType.CLAIMED, f"Tentativa {post.attempts} iniciada",
               worker=self.worker_id, atraso_segundos=delay)

    @contextmanager
    def _own(self, post_id: uuid.UUID, *expected: PostStatus) -> Iterator[tuple[Session, ScheduledPost]]:
        """Bloqueia a linha e confirma que ela continua com este worker, no estado esperado."""
        with self.sessions.begin() as db:
            post = db.scalar(select(ScheduledPost).where(ScheduledPost.id == post_id)
                             .with_for_update(of=ScheduledPost))
            if not post or post.locked_by != self.worker_id or post.status not in expected:
                raise LeaseLost
            yield db, post

    def _release(self, post: ScheduledPost, wait: timedelta | None = None) -> None:
        post.locked_by = post.locked_until = None
        post.next_action_at = self.now() + wait if wait is not None else None

    # --- Passos --------------------------------------------------------------------------------------------

    def _run_step(self, post_id: uuid.UUID) -> None:
        with self.sessions() as db:
            post = db.get(ScheduledPost, post_id)
            if not post:
                return
            db.expunge_all()
        extra = {"post_id": str(post_id), "status": str(post.status), "worker_id": self.worker_id}
        logger.info("Executando passo", extra=extra)
        try:
            try:
                with self.sessions() as db:
                    credentials = instagram_service.get_credentials(db, self.settings)
                with self.client_factory() as client:
                    if post.status == S.PUBLISHING:
                        self._reconcile(client, credentials, post)
                    elif post.container_id is None:
                        self._create_container(client, credentials, post)
                    else:
                        self._poll(client, credentials, post)
            except InstagramError as exc:
                self._handle_error(post_id, exc)
        except LeaseLost:
            logger.info("Publicação cancelada ou assumida por outro worker", extra=extra)
        except Exception:
            logger.exception("Erro inesperado no passo", extra=extra)
            self._handle_unexpected(post_id)

    def _create_container(self, client: InstagramClient, cred: Credentials, post: ScheduledPost) -> None:
        if post.previous_container_id:
            try:
                state = containers.get_status(client, cred.token, post.previous_container_id)
            except (AuthError, PermissionDeniedError):
                raise
            except InstagramError as exc:
                if exc.retryable and not isinstance(exc, ContainerExpiredError):
                    # Sem conseguir conferir o contêiner anterior, não é seguro criar outro.
                    self._wait(post.id, timedelta(seconds=60), S.PROCESSING, error=exc.message)
                    return
                state = None  # o contêiner não existe mais
            if state and state.status == ContainerStatus.PUBLISHED:
                self._finish_published(client, cred, post.id, None)
                return
        if post.video.deleted_at:
            self._fail(post.id, "O vídeo foi excluído da biblioteca.")
            return
        try:
            url = self.storage.public_url(post.video_id, post.video.storage_path)
        except StorageError as exc:
            self._retry_or_fail(post.id, str(exc))
            return
        if not url.startswith("https://"):
            self._fail(post.id, "A Meta só baixa vídeos por HTTPS. Configure APP_BASE_URL com um domínio HTTPS "
                                "público ou use armazenamento S3.")
            return
        try:
            available = publishing.quota_available(client, cred.token, cred.user_id)
        except (AuthError, PermissionDeniedError):
            raise
        except InstagramError as exc:  # a consulta é só preventiva
            logger.warning("Limite de publicação não consultado", extra=exc.log_data)
            available = True
        if not available:
            raise PublishLimitError
        container_id = containers.create_reel(client, cred.token, cred.user_id, url, post.caption)
        with self._own(post.id, S.PROCESSING) as (db, row):
            row.container_id, row.previous_container_id = container_id, None
            row.last_error = None
            record(db, row, EventType.CONTAINER_CREATED, "Vídeo enviado para processamento na Meta",
                   container_id=container_id)
            self._release(row, timedelta(seconds=self.settings.instagram_poll_initial_seconds))

    def _poll(self, client: InstagramClient, cred: Credentials, post: ScheduledPost) -> None:
        assert post.container_id  # noqa: S101
        state = containers.get_status(client, cred.token, post.container_id)
        if state.status == ContainerStatus.FINISHED:
            self._publish(client, cred, post)
        elif state.status == ContainerStatus.PUBLISHED:
            self._finish_published(client, cred, post.id, None)
        elif state.status == ContainerStatus.IN_PROGRESS:
            started = post.processing_started_at or self.now()
            limit = timedelta(seconds=self.settings.instagram_processing_timeout_seconds)
            if self.now() - started > limit:
                self._retry_or_fail(post.id, "A Meta não terminou de processar o vídeo no tempo limite.")
                return
            seconds = min(self.settings.instagram_poll_initial_seconds * 1.5 ** (post.poll_count + 1),
                          self.settings.instagram_poll_max_seconds)
            self._wait(post.id, timedelta(seconds=seconds), S.PROCESSING, log="A Meta ainda está processando o vídeo")
        elif state.status == ContainerStatus.EXPIRED:
            self._retry_or_fail(post.id, "O contêiner de mídia expirou antes da publicação.")
        else:
            # `status` traz o subcódigo; 2207026 é formato incompatível, que não adianta repetir.
            message = f"A Meta não conseguiu processar o vídeo. {state.detail}".strip()
            if "2207026" in state.detail:
                self._fail(post.id, message)
            else:
                self._retry_or_fail(post.id, message)

    def _publish(self, client: InstagramClient, cred: Credentials, post: ScheduledPost) -> None:
        assert post.container_id  # noqa: S101
        # Confirmado no banco antes da chamada: daqui em diante, qualquer interrupção é resultado incerto.
        with self._own(post.id, S.PROCESSING) as (db, row):
            row.transition(S.PUBLISHING)
            row.publish_requested_at, row.poll_count = self.now(), 0
            row.locked_until = self.now() + timedelta(seconds=self.settings.scheduler_lease_seconds)
            record(db, row, EventType.PUBLISH_REQUESTED, "Publicação solicitada", container_id=post.container_id)
        try:
            media_id = publishing.publish(client, cred.token, cred.user_id, post.container_id)
        except InstagramError as exc:
            if exc.rejected:
                self._publish_rejected(post.id, exc)
                return
            with self._own(post.id, S.PUBLISHING) as (db, row):
                row.last_error = f"Resultado ainda desconhecido. {exc.message}"
                record(db, row, EventType.RESULT_UNKNOWN,
                       "Sem confirmação da Meta; o estado será consultado antes de qualquer nova tentativa",
                       **exc.log_data)
                self._release(row, timedelta(seconds=30))
            return
        self._finish_published(client, cred, post.id, media_id)

    def _reconcile(self, client: InstagramClient, cred: Credentials, post: ScheduledPost) -> None:
        """Descobre na Meta o que aconteceu com uma publicação sem confirmação."""
        assert post.container_id and post.publish_requested_at  # noqa: S101
        state = containers.get_status(client, cred.token, post.container_id)
        if state.status == ContainerStatus.PUBLISHED:
            self._finish_published(client, cred, post.id, None)
        elif state.status == ContainerStatus.EXPIRED:
            # Documentado como "não foi publicado em 24 horas".
            self._retry_or_fail(post.id, "A Meta confirmou que o contêiner expirou sem ser publicado.")
        elif state.status == ContainerStatus.ERROR:
            self._fail(post.id, f"A Meta informou erro na publicação. {state.detail}".strip())
        elif (state.status == ContainerStatus.FINISHED and post.poll_count >= 1
              and self.now() - post.publish_requested_at >= RECONCILE_GRACE):
            with self._own(post.id, S.PUBLISHING) as (db, row):
                # Mesmo contêiner: se o pedido antigo ainda for atendido, o novo é recusado pela Meta.
                row.transition(S.PROCESSING)
                row.processing_started_at = self.now()
                record(db, row, EventType.RECONCILED,
                       "A Meta confirmou que ainda não publicou; o mesmo contêiner será reenviado",
                       container_id=row.container_id)
                self._release(row, timedelta(0))
        else:
            self._wait(post.id, timedelta(seconds=60), S.PUBLISHING, log="Aguardando confirmação da Meta")

    # --- Resultados ----------------------------------------------------------------------------------------

    def _finish_published(self, client: InstagramClient, cred: Credentials, post_id: uuid.UUID,
                          media_id: str | None) -> None:
        with self._own(post_id, S.PROCESSING, S.PUBLISHING) as (db, row):
            row.transition(S.PUBLISHED)
            row.published_media_id, row.published_at = media_id, self.now()
            row.last_error = None
            if not row.container_id:  # confirmado pelo contêiner da tentativa anterior
                row.container_id, row.previous_container_id = row.previous_container_id, None
            message = "Publicado no Instagram" if media_id else "Publicação confirmada pelo estado do contêiner"
            record(db, row, EventType.PUBLISHED, message, media_id=media_id, container_id=row.container_id)
            self._release(row)
            caption, requested = row.caption, row.publish_requested_at
        logger.info("Reel publicado", extra={"post_id": str(post_id), "media_id": media_id})
        # Daqui em diante é complemento: uma falha não altera o resultado.
        try:
            if media_id:
                media = publishing.get_media(client, cred.token, media_id)
            else:
                media = self._find_media(client, cred, caption, requested)
        except InstagramError as exc:
            logger.warning("Link da publicação não obtido", extra={"post_id": str(post_id)} | exc.log_data)
            return
        if not media:
            return
        with self.sessions.begin() as db:
            row = db.get(ScheduledPost, post_id, with_for_update={"of": ScheduledPost})
            taken = db.scalar(select(ScheduledPost.id).where(
                ScheduledPost.published_media_id == media.id, ScheduledPost.id != post_id))
            if row and not taken:
                row.published_media_id, row.permalink = media.id, media.permalink
                if not media_id:
                    row.published_at = media.timestamp or row.published_at
                    record(db, row, EventType.RECONCILED, "Mídia localizada na conta", media_id=media.id)

    def _find_media(self, client: InstagramClient, cred: Credentials, caption: str,
                    requested: datetime | None) -> publishing.Media | None:
        """A Meta não documenta contêiner -> mídia. Só aceita um candidato único com a mesma legenda e período."""
        if not requested:
            return None
        matches = [m for m in publishing.list_recent(client, cred.token, cred.user_id)
                   if m.is_reel and m.caption.strip() == caption and m.timestamp
                   and m.timestamp >= requested - timedelta(minutes=2)]
        return matches[0] if len(matches) == 1 else None

    def _wait(self, post_id: uuid.UUID, wait: timedelta, expected: PostStatus, *, error: str | None = None,
              log: str | None = None) -> None:
        with self._own(post_id, expected) as (db, row):
            row.poll_count += 1
            row.last_error = error or row.last_error
            if log and row.poll_count == 1:  # evita uma linha no histórico a cada consulta
                record(db, row, EventType.CONTAINER_STATUS, log, container_id=row.container_id)
            self._release(row, wait)

    def _fail(self, post_id: uuid.UUID, message: str, **metadata: object) -> None:
        with self._own(post_id, S.PROCESSING, S.PUBLISHING) as (db, row):
            row.transition(S.FAILED)
            row.last_error = message
            record(db, row, EventType.FAILED, message, tentativa=row.attempts, **metadata)
            self._release(row)
        logger.error("Publicação falhou", extra={"post_id": str(post_id), "reason": message})

    def _retry_or_fail(self, post_id: uuid.UUID, message: str, wait: timedelta | None = None,
                       count: bool = True, **metadata: object) -> None:
        """Só pode ser chamado quando há certeza de que nada foi publicado."""
        with self._own(post_id, S.PROCESSING, S.PUBLISHING) as (db, row):
            if not count:
                row.retry_count -= 1
            if row.retry_count >= self.settings.publish_max_attempts:
                exhausted = True
            else:
                exhausted = False
                wait = wait or RETRY_BASE * 2 ** max(0, row.retry_count - 1)
                row.transition(S.RETRY_PENDING)
                row.last_error = message
                record(db, row, EventType.RETRY_SCHEDULED, message,
                       proxima_tentativa=(self.now() + wait).isoformat(), **metadata)
                self._release(row, wait)
        if exhausted:
            self._fail(post_id, message, **metadata)

    def _handle_error(self, post_id: uuid.UUID, exc: InstagramError) -> None:
        """Trata falhas de consulta e de preparação. Recusas do próprio media_publish vão para _publish_rejected."""
        self._mark_auth_failure(exc)
        with self.sessions() as db:
            post = db.get(ScheduledPost, post_id)
        if not post:
            return
        if post.status == S.PUBLISHING:
            # A consulta falhou, não a publicação: continua incerta até a Meta responder.
            with self._own(post_id, S.PUBLISHING) as (_, row):
                row.poll_count += 1
                row.last_error = f"Resultado ainda desconhecido. {exc.message}"
                self._release(row, timedelta(seconds=min(60 * 2 ** min(row.poll_count, 6), 3600)))
        elif isinstance(exc, (PublishLimitError, RateLimitError)) and not post.container_id:
            # Limite não é defeito da publicação: espera sem gastar tentativa.
            self._retry_or_fail(post_id, exc.message, LIMIT_WAIT, count=False, **exc.log_data)
        elif exc.retryable and post.container_id and not isinstance(exc, ContainerExpiredError):
            # Falha ao consultar o andamento: o contêiner continua válido.
            started = post.processing_started_at or self.now()
            if self.now() - started > timedelta(seconds=self.settings.instagram_processing_timeout_seconds):
                self._retry_or_fail(post_id, exc.message, **exc.log_data)
            else:
                self._wait(post_id, timedelta(seconds=60), S.PROCESSING, error=exc.message)
        elif exc.retryable:
            self._retry_or_fail(post_id, exc.message, **exc.log_data)
        else:
            self._fail(post_id, exc.message, **exc.log_data)

    def _publish_rejected(self, post_id: uuid.UUID, exc: InstagramError) -> None:
        """A Meta recusou media_publish de forma inequívoca: nada foi ao ar."""
        self._mark_auth_failure(exc)
        if isinstance(exc, ContainerNotReadyError):
            with self._own(post_id, S.PUBLISHING) as (db, row):
                row.transition(S.PROCESSING)
                record(db, row, EventType.CONTAINER_STATUS, exc.message)
                self._release(row, timedelta(seconds=self.settings.instagram_poll_initial_seconds))
        elif exc.retryable:
            self._retry_or_fail(post_id, exc.message, LIMIT_WAIT, count=False, **exc.log_data)
        else:
            self._fail(post_id, exc.message, **exc.log_data)

    def _mark_auth_failure(self, exc: InstagramError) -> None:
        if isinstance(exc, (AuthError, PermissionDeniedError)):
            with self.sessions() as db:
                instagram_service.mark_auth_failure(db, exc)

    def _handle_unexpected(self, post_id: uuid.UUID) -> None:
        message = "Erro interno ao processar a publicação. Consulte os logs do scheduler."
        try:
            with self.sessions() as db:
                post = db.get(ScheduledPost, post_id)
                status = post.status if post else None
            if status == S.PUBLISHING:
                with self._own(post_id, S.PUBLISHING) as (_, row):
                    row.last_error = f"Resultado ainda desconhecido. {message}"
                    self._release(row, timedelta(seconds=60))
            elif status == S.PROCESSING:
                self._retry_or_fail(post_id, message)
        except LeaseLost:
            pass
        except Exception:
            # Banco indisponível, por exemplo: a reserva vence e a publicação é retomada.
            logger.exception("Falha ao registrar erro", extra={"post_id": str(post_id)})
