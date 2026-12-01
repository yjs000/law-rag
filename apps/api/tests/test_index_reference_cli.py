from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

from langchain_core.documents import Document
from pydantic import SecretStr

from law_rag_api import index_reference as command
from law_rag_api.embedding_jobs import EmbeddingItem, EmbeddingReport
from law_rag_api.nvidia_embeddings import EmbeddingError
from law_rag_api.reference_publication import ReferenceIndexSnapshot, ReferencePublication
from law_rag_api.settings import Settings


def setup(monkeypatch, *, complete=True):
    sid, vid = uuid4(), uuid4()
    key = "agency_notice:knrec:6323"
    doc = Document(id=str(uuid4()), page_content="합성 운영자 검사")
    config = Settings(
        _env_file=None, database_url=SecretStr("postgresql://u:private@localhost/law_rag_test")
    )
    engine = MagicMock()
    publish = MagicMock(
        return_value=ReferencePublication(key, vid, sid, 1, datetime(2026, 12, 1, tzinfo=UTC))
    )
    snapshot = ReferenceIndexSnapshot(
        vid,
        sid,
        key,
        "synthetic",
        (doc,),
        {"skipped_ranges": [], "source_paths": [], "unreviewed": ["attachments_unread"]},
    )
    report = EmbeddingReport(
        (
            EmbeddingItem(
                doc.id,
                "fixture",
                "stored" if complete else "failed",
                error_code=None if complete else "embedding_timeout",
            ),
        ),
        1,
    )
    embed = AsyncMock(return_value=report)
    monkeypatch.setattr(command, "Settings", lambda: config)
    monkeypatch.setattr(command, "create_database_engine", lambda _: engine)
    monkeypatch.setattr(command, "reference_snapshot_documents", lambda *a: snapshot)
    monkeypatch.setattr(command, "embed_index_documents", embed)
    monkeypatch.setattr(command, "publish_reference_snapshot", publish)
    monkeypatch.setattr("sys.argv", ["index_reference", "--snapshot", str(sid)])
    return config, engine, publish, embed


def test_reference_uses_shared_batch_in_reference_corpus_and_reports_only_index_readiness(
    monkeypatch, capsys
):
    config, engine, publish, embed = setup(monkeypatch)
    assert command.main() == 0
    assert embed.call_args.kwargs == {"corpus": "reference"}
    assert config.ai_mode == "disabled"  # This mocked provider boundary cannot enable it.
    publish.assert_called_once()
    engine.dispose.assert_called_once()
    out = capsys.readouterr().out
    assert '"status": "index_ready"' in out and "private" not in out and "raw_source" not in out


def test_incomplete_reference_never_changes_publication(monkeypatch, capsys):
    _, engine, publish, _ = setup(monkeypatch, complete=False)
    assert command.main() == 1
    publish.assert_not_called()
    engine.dispose.assert_called_once()
    assert '"status": "incomplete"' in capsys.readouterr().out


def test_remote_guard_runs_before_database_or_model(monkeypatch, capsys):
    config, _, publish, embed = setup(monkeypatch)
    config.database_url = SecretStr("postgresql://u:private@external.invalid/app")
    create = MagicMock()
    monkeypatch.setattr(command, "create_database_engine", create)
    assert command.main() == 1
    create.assert_not_called()
    embed.assert_not_called()
    publish.assert_not_called()
    assert "remote_reference_indexing_requires_allow_remote" in capsys.readouterr().out


def test_unconfigured_model_is_not_enabled_and_cannot_publish(monkeypatch, capsys):
    config, engine, publish, embed = setup(monkeypatch)
    embed.side_effect = EmbeddingError("embedding_not_configured")
    assert command.main() == 1 and config.ai_mode == "disabled"
    publish.assert_not_called()
    engine.dispose.assert_called_once()
    assert "embedding_not_configured" in capsys.readouterr().out


def test_cancel_closes_engine_without_publication(monkeypatch, capsys):
    _, engine, publish, embed = setup(monkeypatch)
    embed.side_effect = KeyboardInterrupt
    assert command.main() == 130
    publish.assert_not_called()
    engine.dispose.assert_called_once()
    assert "reference_indexing_cancelled" in capsys.readouterr().out
