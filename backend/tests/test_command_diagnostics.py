"""CLI error boundaries redact configuration and driver diagnostics."""

import sys
from traceback import format_exception

import pytest

from app.commands import bootstrap, media_worker


MARKER = "SEC02-SYNTHETIC-CREDENTIAL-FROM-DRIVER"


def fail(*_args):
    raise RuntimeError(MARKER)


def test_worker_startup_failure_uses_fixed_code(monkeypatch, caplog):
    monkeypatch.setattr(sys, "argv", ["media_worker"])
    monkeypatch.setattr(media_worker, "run", fail)

    with pytest.raises(SystemExit) as failure:
        media_worker.main()

    assert failure.value.code == 1
    assert caplog.messages == ["MEDIA_WORKER_FATAL"]
    assert MARKER not in "".join(format_exception(failure.value))


def test_bootstrap_unexpected_failure_does_not_report_exception(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["bootstrap", "--check-empty"])
    monkeypatch.setattr(bootstrap, "DatabaseSettings", fail)

    with pytest.raises(SystemExit) as failure:
        bootstrap.main()

    assert failure.value.code == "Bootstrap configuration, manifest, or database is unavailable"
    assert MARKER not in "".join(format_exception(failure.value))
