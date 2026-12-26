"""Logs em JSON, uma linha por evento, com credenciais mascaradas."""

import json
import logging
import re
import sys
from datetime import UTC, datetime

_SECRET = re.compile(
    r"(?i)((?:access_token|client_secret|fb_exchange_token|password|authorization|code|sig|"
    r"X-Amz-Signature|X-Amz-Credential)[\"']?\s*[=:]\s*[\"']?(?:bearer\s+|oauth\s+)?)[^&\s\"',}]+"
)
_TOKEN = re.compile(r"\b(?:IG|EAA)[A-Za-z0-9_-]{30,}")
_STANDARD = set(logging.makeLogRecord({}).__dict__) | {"message", "asctime", "taskName", "color_message"}


def redact(text: str) -> str:
    return _TOKEN.sub("[oculto]", _SECRET.sub(r"\1[oculto]", text))


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        entry = {
            "time": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        entry |= {k: v for k, v in record.__dict__.items() if k not in _STANDARD}
        if record.exc_info:
            entry["exception"] = self.formatException(record.exc_info)
        # Mascara valor a valor, para não quebrar o JSON.
        return json.dumps({k: redact(v) if isinstance(v, str) else v for k, v in entry.items()},
                          ensure_ascii=False, default=lambda o: redact(str(o)))


def configure_logging(level: str) -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(level)
    # Estes registram a URL completa, que nas chamadas GET da Meta inclui o token.
    for name in ("httpx", "httpcore", "botocore", "boto3", "urllib3"):
        logging.getLogger(name).setLevel(logging.WARNING)
    logging.getLogger("apscheduler").setLevel(logging.WARNING)
    for name in ("uvicorn", "uvicorn.error"):
        logging.getLogger(name).handlers = []
        logging.getLogger(name).propagate = True
    # Substituído pelo log próprio, que não grava query string.
    logging.getLogger("uvicorn.access").disabled = True
