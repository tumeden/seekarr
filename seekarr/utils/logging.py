import logging
import re
import sys

KEY_PATTERNS = [
    re.compile(r"(apikey=)([^&\s]+)", flags=re.IGNORECASE),
    re.compile(r"(X-Api-Key[:=]\s*)([A-Za-z0-9_\-]+)", flags=re.IGNORECASE),
]


def redact_secrets(message: str) -> str:
    redacted = message
    for pattern in KEY_PATTERNS:
        redacted = pattern.sub(r"\1***", redacted)
    return redacted


class RedactingFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        rendered = super().format(record)
        return redact_secrets(rendered)


def setup_logging(level: str) -> None:
    root = logging.getLogger()
    root.setLevel(level)
    root.handlers.clear()
    formatter = RedactingFormatter("%(asctime)s | %(levelname)s | %(name)s | %(message)s")
    stdout_handler = logging.StreamHandler(sys.stdout)
    stdout_handler.addFilter(lambda record: record.levelno < logging.WARNING)
    stdout_handler.setFormatter(formatter)
    stderr_handler = logging.StreamHandler(sys.stderr)
    stderr_handler.setLevel(logging.WARNING)
    stderr_handler.setFormatter(formatter)
    root.addHandler(stdout_handler)
    root.addHandler(stderr_handler)
