from unittest.mock import MagicMock

import pytest
from pydantic import SecretStr
from sqlalchemy.exc import OperationalError

from law_rag_api.database import check_database


def test_missing_database_url_does_not_connect(monkeypatch: pytest.MonkeyPatch) -> None:
    factory = MagicMock()
    monkeypatch.setattr("law_rag_api.database.create_engine", factory)
    assert check_database(None) is False
    factory.assert_not_called()


@pytest.mark.parametrize(
    "sslmode,expected", [("disable", "require"), ("verify-full", "verify-full")]
)
def test_tls_readonly_select_and_cleanup(
    monkeypatch: pytest.MonkeyPatch, sslmode: str, expected: str
) -> None:
    engine = MagicMock()
    connection = engine.connect.return_value.execution_options.return_value.__enter__.return_value
    connection.scalar.return_value = 1
    factory = MagicMock(return_value=engine)
    monkeypatch.setattr("law_rag_api.database.create_engine", factory)
    assert check_database(
        SecretStr(f"postgresql://user:placeholder@db.example.com/db?sslmode={sslmode}")
    )
    assert factory.call_args.args[0].drivername == "postgresql+psycopg"
    assert factory.call_args.args[0].query["sslmode"] == expected
    engine.connect.return_value.execution_options.assert_called_once_with(postgresql_readonly=True)
    assert str(connection.scalar.call_args.args[0]) == "SELECT 1"
    engine.dispose.assert_called_once()


def test_connection_failure_is_redacted_and_disposed(monkeypatch: pytest.MonkeyPatch) -> None:
    engine = MagicMock()
    engine.connect.side_effect = OperationalError("SELECT 1", {}, Exception("private-test-value"))
    monkeypatch.setattr("law_rag_api.database.create_engine", MagicMock(return_value=engine))
    assert check_database(SecretStr("postgresql://user:placeholder@db.example.com/db")) is False
    engine.dispose.assert_called_once()
