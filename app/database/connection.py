from collections.abc import Iterator
from functools import lru_cache

from sqlalchemy import Engine, create_engine, text
from sqlalchemy.orm import Session, sessionmaker

from app.config import get_settings


@lru_cache
def get_engine() -> Engine:
    return create_engine(
        get_settings().database_url.get_secret_value(),
        pool_pre_ping=True,
        pool_size=5,
        max_overflow=10,
        # Timestamps saem do banco sempre em UTC; a conversão é feita na apresentação.
        # GMT é o nome embutido no servidor: funciona mesmo sem os arquivos de fuso instalados.
        connect_args={"options": "-c timezone=GMT", "connect_timeout": 5},
    )


@lru_cache
def get_session_factory() -> sessionmaker[Session]:
    return sessionmaker(get_engine(), expire_on_commit=False)


def get_db() -> Iterator[Session]:
    with get_session_factory()() as session:
        yield session


def ping(session: Session) -> None:
    session.execute(text("SELECT 1"))
