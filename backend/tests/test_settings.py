import pytest
from pydantic import ValidationError

from evidence_rag.settings import ConfigurationError, Settings


def test_server_qdrant_mode_requires_url() -> None:
    with pytest.raises(ValidationError, match="EVIDENCE_RAG_QDRANT_URL"):
        Settings(qdrant_mode="server")


def test_llm_credentials_raise_clear_error_when_api_key_is_missing() -> None:
    settings = Settings(llm_base_url="https://api.example.com/v1", llm_api_key=None)

    with pytest.raises(ConfigurationError, match="EVIDENCE_RAG_LLM_API_KEY"):
        settings.require_llm_credentials()


def test_settings_do_not_print_keys_in_diagnostics():
    secret = "test-secret-for-diagnostics"
    settings = Settings(_env_file=None, llm_api_key=secret)
    assert secret not in repr(settings)
    assert secret not in settings.model_dump_json()
    with pytest.raises(ValidationError) as error:
        Settings(_env_file=None, qdrant_mode="server", qdrant_url=None, llm_api_key=secret)
    assert secret not in str(error.value)
