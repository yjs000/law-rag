from unittest.mock import MagicMock
from uuid import uuid4

from pydantic import SecretStr

from law_rag_api import ingest
from law_rag_api.ingestion import RunReport
from law_rag_api.settings import Settings


def test_remote_database_needs_explicit_flag_without_revealing_url(monkeypatch, capsys) -> None:
    settings = Settings(
        _env_file=None,
        database_url=SecretStr("postgresql://user:private-value@db.example.com/db"),
        law_api_oc=SecretStr("private-value"),
    )
    factory = MagicMock()
    monkeypatch.setattr(ingest, "Settings", lambda: settings)
    monkeypatch.setattr(ingest, "create_database_engine", factory)
    monkeypatch.setattr("sys.argv", ["ingest", "--query", "태양광"])
    assert ingest.main() == 2
    output = capsys.readouterr().out
    assert "remote_collection_requires_allow_remote" in output
    assert "private-value" not in output
    factory.assert_not_called()


def test_missing_credentials_do_not_initialize_database(monkeypatch, capsys) -> None:
    monkeypatch.setattr(ingest, "Settings", lambda: Settings(_env_file=None))
    monkeypatch.setattr("sys.argv", ["ingest", "--query", "태양광"])
    assert ingest.main() == 2
    assert "database_and_law_credentials_required" in capsys.readouterr().out


def test_partial_collection_has_failure_exit_code_and_disposes_engine(monkeypatch, capsys) -> None:
    settings = Settings(
        _env_file=None,
        database_url=SecretStr("postgresql://user:private-value@localhost/law_rag_test"),
        law_api_oc=SecretStr("private-value"),
    )
    engine = MagicMock()
    monkeypatch.setattr(ingest, "Settings", lambda: settings)
    monkeypatch.setattr(ingest, "create_database_engine", lambda url: engine)
    monkeypatch.setattr(
        ingest, "run_collection", lambda *args: RunReport(uuid4(), "partial", 2, 1, 1)
    )
    monkeypatch.setattr("sys.argv", ["ingest", "--query", "태양광"])
    assert ingest.main() == 1
    assert '"status": "partial"' in capsys.readouterr().out
    engine.dispose.assert_called_once()


def test_retry_cli_uses_explicit_parent_identifier(monkeypatch, capsys) -> None:
    settings = Settings(
        _env_file=None,
        database_url=SecretStr("postgresql://user:private-value@localhost/law_rag_test"),
        law_api_oc=SecretStr("private-value"),
    )
    engine, parent = MagicMock(), uuid4()
    retried = MagicMock(return_value=RunReport(parent, "succeeded", 1, 1, 0))
    monkeypatch.setattr(ingest, "Settings", lambda: settings)
    monkeypatch.setattr(ingest, "create_database_engine", lambda url: engine)
    monkeypatch.setattr(ingest, "retry_collection", retried)
    monkeypatch.setattr("sys.argv", ["ingest", "--retry-run", str(parent)])
    assert ingest.main() == 0
    assert retried.call_args.args[0] == parent
    assert "private-value" not in capsys.readouterr().out
