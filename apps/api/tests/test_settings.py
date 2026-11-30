import pytest
from pydantic import ValidationError

from law_rag_api.settings import Settings


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (*Settings.model_fields, "VERCEL_ENV"):
        monkeypatch.delenv(name.upper(), raising=False)


def test_safe_defaults_without_secrets() -> None:
    settings = Settings(_env_file=None)
    assert settings.ai_mode == "disabled"
    assert settings.database_url is None
    assert settings.nvidia_api_key is None
    assert settings.nvidia_embedding_model == "nvidia/nemotron-3.5-embed-8b"
    assert settings.nvidia_generation_model == "nvidia/nemotron-3-ultra-550b-a55b"


def test_process_environment_overrides_local_file(tmp_path, monkeypatch) -> None:
    config = tmp_path / ".env.local"
    config.write_text("ENVIRONMENT=test\nWEB_ORIGIN=http://localhost:5173\n")
    monkeypatch.setenv("ENVIRONMENT", "production")
    settings = Settings(_env_file=config)
    assert settings.environment == "production"


@pytest.mark.parametrize(
    "origin",
    ["*", "https://user:password@example.com", "https://example.com/path", "not-an-origin"],
)
def test_rejects_unsafe_cors_origins(origin: str) -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, web_origin=origin)


def test_multiple_explicit_origins() -> None:
    settings = Settings(
        _env_file=None, web_origin="http://localhost:5173/, https://web.example.com/"
    )
    assert settings.allowed_origins == ["http://localhost:5173", "https://web.example.com"]


@pytest.mark.parametrize(
    "field,value",
    [
        ("ai_mode", "live"),
        ("database_url", "private-test-value"),
        ("nvidia_api_key", "private-test-value"),
        ("law_api_oc", "private-test-value"),
        ("supabase_secret_key", "private-test-value"),
    ],
)
def test_preview_rejects_live_ai_and_private_credentials(field: str, value: str) -> None:
    with pytest.raises(ValidationError) as error:
        Settings(_env_file=None, vercel_env="preview", **{field: value})
    assert "private-test-value" not in str(error.value)


def test_preview_can_start_without_resources() -> None:
    assert Settings(_env_file=None, vercel_env="preview").ai_mode == "disabled"


@pytest.mark.parametrize("rpm", [0, -1, 41, 400, 2.5])
def test_unverified_nvidia_limits_are_rejected(rpm):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, nvidia_rpm=rpm)


def test_confirmed_account_limit_can_be_lowered_by_environment(monkeypatch):
    assert Settings(_env_file=None).nvidia_rpm == 40
    monkeypatch.setenv("NVIDIA_RPM", "20")
    assert Settings(_env_file=None).nvidia_rpm == 20
