from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

from langchain_core.documents import Document
from pydantic import SecretStr

from law_rag_api import index_snapshot
from law_rag_api.embedding_jobs import EmbeddingItem, EmbeddingReport
from law_rag_api.nvidia_embeddings import EmbeddingError
from law_rag_api.publication import Publication, SnapshotDocuments
from law_rag_api.settings import Settings


def setup(monkeypatch, *, stored=True):
    sid, vid = uuid4(), uuid4()
    doc = Document(id=str(uuid4()), page_content="구조 검사 예시")
    config = Settings(
        _env_file=None, database_url=SecretStr("postgresql://u:private@localhost/law_rag_test")
    )
    engine, publish = (
        MagicMock(),
        MagicMock(return_value=Publication(vid, sid, 1, datetime(2026, 11, 30, tzinfo=UTC), None)),
    )
    report = EmbeddingReport(
        (
            EmbeddingItem(
                doc.id,
                "fixture",
                "stored" if stored else "failed",
                error_code=None if stored else "embedding_timeout",
            ),
        ),
        1,
    )
    monkeypatch.setattr(index_snapshot, "Settings", lambda: config)
    monkeypatch.setattr(index_snapshot, "create_database_engine", lambda _: engine)
    monkeypatch.setattr(
        index_snapshot, "snapshot_documents", lambda *a: SnapshotDocuments(vid, sid, (doc,))
    )
    monkeypatch.setattr(index_snapshot, "embed_index_documents", AsyncMock(return_value=report))
    monkeypatch.setattr(index_snapshot, "publish_snapshot", publish)
    monkeypatch.setattr("sys.argv", ["index", "--snapshot", str(sid)])
    return config, engine, publish


def test_complete_snapshot_is_published_and_resources_closed(monkeypatch, capsys):
    _, engine, publish = setup(monkeypatch)
    assert index_snapshot.main() == 0
    publish.assert_called_once()
    engine.dispose.assert_called_once()
    output = capsys.readouterr().out
    assert '"status": "ready"' in output and "private" not in output


def test_partial_index_is_never_published(monkeypatch, capsys):
    _, engine, publish = setup(monkeypatch, stored=False)
    assert index_snapshot.main() == 1
    publish.assert_not_called()
    engine.dispose.assert_called_once()
    output = capsys.readouterr().out
    assert '"status": "incomplete"' in output and "embedding_timeout" in output


def test_remote_database_requires_explicit_flag_before_open(monkeypatch, capsys):
    config, _, publish = setup(monkeypatch)
    config.database_url = SecretStr("postgresql://u:private@db.example.invalid/db")
    factory = MagicMock()
    monkeypatch.setattr(index_snapshot, "create_database_engine", factory)
    assert index_snapshot.main() == 2
    assert "remote_indexing_requires_allow_remote" in capsys.readouterr().out
    factory.assert_not_called()
    publish.assert_not_called()


def test_disabled_ai_is_not_silently_enabled(monkeypatch, capsys):
    config, engine, publish = setup(monkeypatch)
    monkeypatch.setattr(
        index_snapshot,
        "embed_index_documents",
        AsyncMock(side_effect=EmbeddingError("embedding_not_configured")),
    )
    assert index_snapshot.main() == 1
    assert config.ai_mode == "disabled"
    publish.assert_not_called()
    engine.dispose.assert_called_once()
    assert "embedding_not_configured" in capsys.readouterr().out


def test_unexpected_failure_and_interrupt_do_not_echo_error_or_publish(monkeypatch, capsys):
    _, engine, publish = setup(monkeypatch)
    monkeypatch.setattr(
        index_snapshot, "embed_index_documents", AsyncMock(side_effect=RuntimeError("private"))
    )
    assert index_snapshot.main() == 1
    assert "private" not in capsys.readouterr().out
    publish.assert_not_called()
    engine.dispose.assert_called_once()


def test_keyboard_interrupt_has_cancelled_exit_code(monkeypatch, capsys):
    _, engine, publish = setup(monkeypatch)
    monkeypatch.setattr(
        index_snapshot, "embed_index_documents", AsyncMock(side_effect=KeyboardInterrupt)
    )
    assert index_snapshot.main() == 130
    assert "indexing_cancelled" in capsys.readouterr().out
    publish.assert_not_called()
    engine.dispose.assert_called_once()
