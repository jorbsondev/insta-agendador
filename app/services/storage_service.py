import os
import shutil
import tempfile
import time
import uuid
from collections.abc import Iterator
from functools import lru_cache
from pathlib import Path
from typing import Protocol

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from app.config import Settings, get_settings
from app.utils.security import sign_media


class StorageError(Exception):
    pass


class Storage(Protocol):
    def save(self, source: Path, key: str, content_type: str) -> None: ...
    def delete(self, key: str) -> None: ...
    def read(self, key: str) -> Iterator[bytes]: ...
    def local_path(self, key: str) -> Path | None:
        """Caminho no disco, ou None quando o arquivo é remoto."""
    def public_url(self, video_id: uuid.UUID, key: str) -> str:
        """Endereço temporário que a Meta usa para baixar o vídeo."""
    def check(self) -> None:
        """Levanta StorageError se não for possível usar o armazenamento."""


class LocalStorage:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.root = settings.storage_path.resolve()

    def _path(self, key: str) -> Path:
        path = (self.root / key).resolve()
        if not path.is_relative_to(self.root):
            raise StorageError("Caminho fora do armazenamento")
        return path

    def save(self, source: Path, key: str, content_type: str) -> None:
        target = self._path(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        partial = target.with_name(target.name + ".part")
        try:
            shutil.move(source, partial)
            os.replace(partial, target)
        except OSError as exc:
            partial.unlink(missing_ok=True)
            raise StorageError(f"Não foi possível gravar o arquivo: {exc.strerror}") from exc

    def delete(self, key: str) -> None:
        try:
            self._path(key).unlink(missing_ok=True)
        except OSError as exc:
            raise StorageError(f"Não foi possível apagar o arquivo: {exc.strerror}") from exc

    def read(self, key: str) -> Iterator[bytes]:
        try:
            with self._path(key).open("rb") as file:
                while chunk := file.read(1024 * 256):
                    yield chunk
        except OSError as exc:
            raise StorageError("Arquivo não encontrado") from exc

    def local_path(self, key: str) -> Path | None:
        return self._path(key)

    def public_url(self, video_id: uuid.UUID, key: str) -> str:
        expires = int(time.time()) + self.settings.media_url_ttl_seconds
        signature = sign_media(video_id, expires, self.settings)
        return f"{self.settings.app_base_url}/media/{video_id}?expires={expires}&sig={signature}"

    def check(self) -> None:
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=self.root):
                pass
        except OSError as exc:
            raise StorageError(f"Sem acesso de escrita em {self.root}") from exc


class S3Storage:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.bucket = settings.s3_bucket
        secret = lambda v: v.get_secret_value() if v else None  # noqa: E731
        self.client = boto3.client(
            "s3", endpoint_url=settings.s3_endpoint, region_name=settings.s3_region,
            aws_access_key_id=secret(settings.s3_access_key),
            aws_secret_access_key=secret(settings.s3_secret_key),
            config=Config(signature_version="s3v4", connect_timeout=5, read_timeout=60,
                          retries={"max_attempts": 3, "mode": "standard"}),
        )

    def save(self, source: Path, key: str, content_type: str) -> None:
        try:
            # upload_file envia em partes, sem carregar o arquivo em memória.
            self.client.upload_file(str(source), self.bucket, key, ExtraArgs={"ContentType": content_type})
        except (BotoCoreError, ClientError, boto3.exceptions.S3UploadFailedError) as exc:
            raise StorageError("Não foi possível enviar o arquivo ao S3") from exc
        source.unlink(missing_ok=True)

    def delete(self, key: str) -> None:
        try:
            self.client.delete_object(Bucket=self.bucket, Key=key)
        except (BotoCoreError, ClientError) as exc:
            raise StorageError("Não foi possível apagar o arquivo no S3") from exc

    def read(self, key: str) -> Iterator[bytes]:
        try:
            body = self.client.get_object(Bucket=self.bucket, Key=key)["Body"]
        except (BotoCoreError, ClientError) as exc:
            raise StorageError("Arquivo não encontrado no S3") from exc
        yield from body.iter_chunks(1024 * 256)

    def local_path(self, key: str) -> Path | None:
        return None

    def public_url(self, video_id: uuid.UUID, key: str) -> str:
        return self.client.generate_presigned_url(
            "get_object", Params={"Bucket": self.bucket, "Key": key},
            ExpiresIn=self.settings.media_url_ttl_seconds)

    def check(self) -> None:
        try:
            self.client.head_bucket(Bucket=self.bucket)
        except (BotoCoreError, ClientError) as exc:
            raise StorageError("O bucket S3 não respondeu") from exc


@lru_cache
def get_storage() -> Storage:
    settings = get_settings()
    return S3Storage(settings) if settings.storage_type == "s3" else LocalStorage(settings)
