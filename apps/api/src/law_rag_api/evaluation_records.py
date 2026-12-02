"""Private, bounded evaluation receipts and reproducible non-secret identity."""

import hashlib
import importlib.metadata
import json
import os
import platform
import subprocess
import tempfile
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any, Literal
from uuid import UUID

from pydantic import Field
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from .answering import AnswerDraft, GenerationOutputFailure
from .contracts import Contract
from .database import create_async_database_engine, schema_is_missing
from .evaluation_inputs import EvaluationError, EvaluationInputs
from .evidence_pack import PackedEvidence
from .execution import ExecutionLimits, Terminal
from .nvidia_generation import GENERATION_MODEL, SYSTEM_PROMPT, GenerationLimits
from .question_admission import QUESTION_START_INTERVAL_SECONDS
from .reference_retrieval import REFERENCE_SOURCE_KEYS
from .search_policy import SOLAR_SOURCE_IDS
from .settings import Settings
from .vector_store import EMBEDDING_SPEC

type EvaluationMode = Literal["retrieval", "answer"]


class CaseRecord(Contract):
    schema_version: Literal[1] = 1
    run_id: UUID
    case_id: str
    mode: EvaluationMode
    outcome: Literal["completed", "failed", "cancelled", "not_ready"]
    failure_code: str | None = Field(default=None, max_length=100, pattern=r"^[a-z0-9_]+$")
    phase: str | None = None
    answer_status: str | None = None
    search_status: str | None = None
    plan_result: str | None = None
    model_calls: int | None = Field(default=0, ge=0, le=2, strict=True)
    reserved_calls: int | None = Field(default=0, ge=0, le=2, strict=True)
    elapsed_ms: float = Field(ge=0, allow_inf_nan=False)
    retrieval_ms: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    generation_ms: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    input_tokens: int | None = Field(default=None, ge=0, strict=True)
    output_tokens: int | None = Field(default=None, ge=0, strict=True)
    monetary_cost: None = None
    source_check_code: str | None = None
    validation_code: str | None = None
    generation_output_failure: GenerationOutputFailure | None = None
    phase_ms: dict[str, float] = Field(default_factory=dict)
    retrieval_items: tuple[PackedEvidence, ...] = Field(default=(), max_length=30, repr=False)
    cited_items: tuple[PackedEvidence, ...] = Field(default=(), max_length=30, repr=False)
    terminal: Terminal | None = Field(default=None, repr=False)
    semantic_review: Literal["unreviewed"] = "unreviewed"


class RunRecord(Contract):
    schema_version: Literal[1] = 1
    run_id: UUID
    mode: EvaluationMode
    status: Literal["running", "completed", "failed", "cancelled", "dry_run"]
    reference_clock: datetime
    started_at: datetime
    finished_at: datetime | None = None
    dataset_id: str
    input_hashes: dict[str, str]
    identity: dict[str, Any] = Field(repr=False)
    planned_case_ids: tuple[str, ...]
    selected_case_ids: tuple[str, ...]
    recorded_case_ids: tuple[str, ...] = ()
    quality_acceptance: Literal["unreviewed"] = "unreviewed"


def private_directory(requested: Path | None) -> Path:
    repository = Path(__file__).resolve().parents[4]
    if requested is None:
        return Path(tempfile.mkdtemp(prefix="law-rag-evaluation-"))
    path = requested.resolve()
    if path.is_relative_to(repository) or path.exists():
        raise EvaluationError("evaluation_output_requires_new_directory_outside_repository")
    path.mkdir(mode=0o700, parents=True, exist_ok=False)
    return path


def write_record(directory: Path, name: str, record: Contract) -> None:
    if not (name == "run.json" or name.endswith(".json") and name[:-5].isalnum()):
        raise EvaluationError("invalid_evaluation_artifact_name")
    temporary = directory / (name + ".tmp")
    try:
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(record.model_dump_json(indent=2))
            stream.write("\n")
        os.replace(temporary, directory / name)
    except OSError:
        temporary.unlink(missing_ok=True)
        raise EvaluationError("evaluation_artifact_write_failed") from None


def code_identity(
    inputs: EvaluationInputs, settings: Settings, mode: EvaluationMode
) -> dict[str, Any]:
    repository = Path(__file__).resolve().parents[4]

    def git(*arguments: str) -> str | None:
        result = subprocess.run(
            ["git", *arguments], cwd=repository, capture_output=True, text=True, check=False
        )
        return result.stdout.strip() if result.returncode == 0 else None

    versions = {
        name: importlib.metadata.version(name)
        for name in (
            "fastapi",
            "pydantic",
            "sqlalchemy",
            "psycopg",
            "langchain-core",
            "langgraph",
            "langchain-postgres",
            "langchain-nvidia-ai-endpoints",
        )
    }
    prompt = SYSTEM_PROMPT + json.dumps(AnswerDraft.model_json_schema(), sort_keys=True)
    lock = repository / "apps/api/uv.lock"
    return {
        "git_sha": git("rev-parse", "HEAD"),
        "working_tree_dirty": bool(git("status", "--porcelain")),
        "python_and_dependency_versions": {
            "python": platform.python_version(),
            "packages": versions,
            "uv_lock_sha256": hashlib.sha256(lock.read_bytes()).hexdigest(),
        },
        "embedding_model_spec": EMBEDDING_SPEC,
        "generation_model_and_settings": {
            "model": GENERATION_MODEL,
            **asdict(GenerationLimits()),
            "temperature": 0.1,
            "transport": "nonstream_sdk",
        },
        "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest(),
        "search_k": inputs.policy["k"],
        "collected_reference_day": None,
        "execution_limits": {
            **asdict(ExecutionLimits()),
            "max_model_calls": 1 if mode == "retrieval" else 2,
        },
        "question_spacing_after_case_seconds": max(
            QUESTION_START_INTERVAL_SECONDS, 120 / settings.nvidia_rpm
        )
        if mode == "answer"
        else 0,
        "provider_rpm": settings.nvidia_rpm,
    }


async def corpus_identity(settings: Settings) -> dict[str, Any]:
    if settings.database_url is None:
        return {"state": "not_ready", "sources": []}
    engine = create_async_database_engine(settings.database_url)
    try:
        async with engine.connect() as connection:
            rows = (
                (
                    await connection.execute(
                        text("""
                SELECT jsonb_build_object('source_kind','national_law','source_id',v.source_id,
                    'version_key',v.version_key,'version_id',p.version_id,'snapshot_id',p.snapshot_id,
                    'manifest_sha256',p.manifest_sha256,'chunk_schema',p.chunk_schema,
                    'max_chars',p.max_chars,'overlap',p.overlap,'embedding_spec',p.embedding_spec,
                    'chunk_count',p.chunk_count) item
                FROM retrieval.published_snapshots p JOIN legal.law_versions v USING(version_id)
                WHERE v.source_id=ANY(CAST(:laws AS text[]))
                UNION ALL
                SELECT jsonb_build_object('source_kind',split_part(p.source_key,':',1),
                    'source_id',p.source_key,'version_key',p.version_key,
                    'version_id',p.version_id,'snapshot_id',p.snapshot_id,
                    'manifest_sha256',p.manifest_sha256,'chunk_schema',p.chunk_schema,
                    'max_chars',p.max_chars,'overlap',p.overlap,'embedding_spec',p.embedding_spec,
                    'chunk_count',p.chunk_count)
                FROM retrieval.published_references p
                WHERE p.source_key=ANY(CAST(:references AS text[])) LIMIT 1000
            """),
                        {"laws": list(SOLAR_SOURCE_IDS), "references": list(REFERENCE_SOURCE_KEYS)},
                    )
                )
                .scalars()
                .all()
            )
        if len(rows) >= 1000:
            raise EvaluationError("evaluation_corpus_identity_too_large")
        return {
            "state": "observed_not_date_approved",
            "sources": sorted(rows, key=lambda row: (row["source_id"], row["version_key"])),
        }
    except SQLAlchemyError as error:
        return {"state": "not_ready" if schema_is_missing(error) else "unavailable", "sources": []}
    finally:
        await engine.dispose()
