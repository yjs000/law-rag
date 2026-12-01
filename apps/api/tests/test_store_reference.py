from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from pydantic import SecretStr

from law_rag_api import store_reference as command
from law_rag_api.reference_storage import StoredReference


@pytest.mark.parametrize(
    "url,environment",
    [
        ("postgresql://example.invalid/app", "development"),
        ("postgresql://localhost/app", "production"),
    ],
)
def test_remote_or_production_storage_requires_explicit_operator_flag(
    monkeypatch, capsys, url, environment
):
    monkeypatch.setattr("sys.argv", ["store_reference", "--kind", "housing_notice"])
    monkeypatch.setattr(
        command,
        "Settings",
        lambda: SimpleNamespace(database_url=SecretStr(url), environment=environment),
    )
    read = MagicMock()
    create = MagicMock()
    monkeypatch.setattr(command, "load_knrec_page", read)
    monkeypatch.setattr(command, "create_database_engine", create)
    assert command.main() == 1
    assert "remote_reference_storage_requires_allow_remote" in capsys.readouterr().out
    read.assert_not_called()
    create.assert_not_called()


def test_operator_fetch_finishes_before_database_work_and_receipt_omits_raw(monkeypatch, capsys):
    events = []
    document = object()
    engine = MagicMock()
    monkeypatch.setattr("sys.argv", ["store_reference", "--kind", "housing_notice"])
    monkeypatch.setattr(
        command,
        "Settings",
        lambda: SimpleNamespace(
            database_url=SecretStr("postgresql://localhost/local"), environment="development"
        ),
    )

    def read(**kwargs):
        events.append("read_closed")
        return document

    def create(url):
        events.append("engine")
        return engine

    def store(actual, doc):
        assert actual is engine and doc is document
        events.append("store")
        return StoredReference(uuid4(), "agency_notice:knrec:6323", True, True)

    engine.dispose.side_effect = lambda: events.append("dispose")
    monkeypatch.setattr(command, "load_knrec_page", read)
    monkeypatch.setattr(command, "create_database_engine", create)
    monkeypatch.setattr(command, "store_reference_document", store)
    assert command.main() == 0
    assert events == ["read_closed", "engine", "store", "dispose"]
    output = capsys.readouterr().out
    assert "raw_source" not in output and "postgresql" not in output


def test_cancelled_collection_never_opens_database_or_prints_success(monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["store_reference", "--kind", "housing_faq"])
    monkeypatch.setattr(
        command,
        "Settings",
        lambda: SimpleNamespace(
            database_url=SecretStr("postgresql://localhost/local"), environment="development"
        ),
    )
    read = MagicMock(side_effect=KeyboardInterrupt())
    create = MagicMock()
    monkeypatch.setattr(command, "load_knrec_page", read)
    monkeypatch.setattr(command, "create_database_engine", create)
    assert command.main() == 130
    create.assert_not_called()
    assert "reference_storage_cancelled" in capsys.readouterr().out
