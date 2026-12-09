from app.config import Settings


def test_env_overrides_defaults(monkeypatch):
    monkeypatch.setenv("MONGO_URL", "mongodb://example:27017")
    monkeypatch.setenv("GEOAPIFY_KEY", "abc")
    settings = Settings(_env_file=None)
    assert settings.mongo_url == "mongodb://example:27017"
    assert settings.geoapify_key.get_secret_value() == "abc"


def test_secrets_are_masked_in_repr():
    settings = Settings(_env_file=None, anthropic_api_key="sk-secret")
    assert "sk-secret" not in repr(settings)
