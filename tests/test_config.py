"""Tests for config loading and environment overrides."""


import pytest
from pydantic import ValidationError

from scripts.config import AppConfig, apply_env_overrides, load_config, load_language_config
from scripts.models import TranslationsConfig


def _base_alerts_dict():
    """Minimal alerts structure matching base.yaml."""
    return {
        "enabled": False,
        "email": "your@email.com",
        "cooldown_hours": 6,
        "email_config": {
            "from": "bot@briefberlin.de",
            "smtp": {
                "host": "smtp.gmail.com",
                "port": 587,
                "username": "",
                "password": "",
            },
        },
        "telegram": {
            "enabled": False,
            "bot_token": None,
            "chat_id": None,
        },
    }


def test_alert_email_override(monkeypatch):
    """ALERT_EMAIL sets alerts.email."""
    monkeypatch.setenv("ALERT_EMAIL", "alerts@example.com")
    try:
        config = {"alerts": _base_alerts_dict()}
        apply_env_overrides(config)
        assert config["alerts"]["email"] == "alerts@example.com"
    finally:
        monkeypatch.delenv("ALERT_EMAIL", raising=False)


def test_audio_env_overrides(monkeypatch):
    """Audio-related env vars populate the audio config subtree."""
    monkeypatch.setenv("AUDIO_ENABLED", "true")
    monkeypatch.setenv("AUDIO_PROVIDER", "elevenlabs")
    monkeypatch.setenv("AUDIO_VOICE", "newsreader")
    monkeypatch.setenv("AUDIO_FORMAT", "mp3")
    monkeypatch.setenv("AUDIO_UPLOAD_ENABLED", "false")
    monkeypatch.setenv("AUDIO_PUBLIC_BASE_URL", "https://media.briefberlin.de")
    monkeypatch.setenv("AUDIO_S3_BUCKET", "briefberlin-audio-prod")
    monkeypatch.setenv("AUDIO_S3_REGION", "eu-central-1")
    monkeypatch.setenv("AUDIO_S3_PREFIX", "articles")
    try:
        config = {}
        apply_env_overrides(config)
        assert config["audio"]["enabled"] is True
        assert config["audio"]["provider"] == "elevenlabs"
        assert config["audio"]["voice"] == "newsreader"
        assert config["audio"]["format"] == "mp3"
        assert config["audio"]["upload_enabled"] is False
        assert config["audio"]["public_base_url"] == "https://media.briefberlin.de"
        assert config["audio"]["s3"]["bucket"] == "briefberlin-audio-prod"
        assert config["audio"]["s3"]["region"] == "eu-central-1"
        assert config["audio"]["s3"]["prefix"] == "articles"
    finally:
        for key in (
            "AUDIO_ENABLED",
            "AUDIO_PROVIDER",
            "AUDIO_VOICE",
            "AUDIO_FORMAT",
            "AUDIO_UPLOAD_ENABLED",
            "AUDIO_PUBLIC_BASE_URL",
            "AUDIO_S3_BUCKET",
            "AUDIO_S3_REGION",
            "AUDIO_S3_PREFIX",
        ):
            monkeypatch.delenv(key, raising=False)


def test_glossary_env_overrides(monkeypatch):
    """Glossary-related env vars populate the glossary config subtree."""
    monkeypatch.setenv("GLOSSARY_RETRY_ON_EMPTY", "false")
    monkeypatch.setenv("GLOSSARY_DEBUG_DUMP", "true")
    try:
        config = {}
        apply_env_overrides(config)
        assert config["glossary"]["retry_on_empty"] is False
        assert config["glossary"]["debug_dump"] is True
    finally:
        monkeypatch.delenv("GLOSSARY_RETRY_ON_EMPTY", raising=False)
        monkeypatch.delenv("GLOSSARY_DEBUG_DUMP", raising=False)


def test_logging_env_overrides(monkeypatch):
    """LOG_NAME populates the logging config subtree."""
    monkeypatch.setenv("LOG_NAME", "briefitalia")
    try:
        config = {}
        apply_env_overrides(config)
        assert config["logging"]["name"] == "briefitalia"
    finally:
        monkeypatch.delenv("LOG_NAME", raising=False)


def test_language_env_overrides(monkeypatch):
    """Language-related env vars populate the language config subtree."""
    monkeypatch.setenv("LANGUAGE_TARGET", "Italian")
    monkeypatch.setenv("LANGUAGE_CODE", "it")
    monkeypatch.setenv("LANGUAGE_LOCALE", "it-IT")
    monkeypatch.setenv("LANGUAGE_LEARNER_NATIVE", "English")
    monkeypatch.setenv("LANGUAGE_SPACY_MODEL", "it_core_news_sm")
    monkeypatch.setenv("LANGUAGE_GLOSSARY_HEADING", "Vocabolario")
    monkeypatch.setenv("LANGUAGE_PROMPT_PACK", "italian")
    monkeypatch.setenv("LANGUAGE_GLOSSARY_RULES", "italian")
    monkeypatch.setenv("LANGUAGE_SITE_NAME", "BriefItalia")
    try:
        config = {}
        apply_env_overrides(config)
        assert config["language"]["target_language"] == "Italian"
        assert config["language"]["target_language_code"] == "it"
        assert config["language"]["locale"] == "it-IT"
        assert config["language"]["learner_native_language"] == "English"
        assert config["language"]["spacy_model"] == "it_core_news_sm"
        assert config["language"]["glossary_heading"] == "Vocabolario"
        assert config["language"]["prompt_pack"] == "italian"
        assert config["language"]["glossary_rules"] == "italian"
        assert config["language"]["site_name"] == "BriefItalia"
    finally:
        for key in (
            "LANGUAGE_TARGET",
            "LANGUAGE_CODE",
            "LANGUAGE_LOCALE",
            "LANGUAGE_LEARNER_NATIVE",
            "LANGUAGE_SPACY_MODEL",
            "LANGUAGE_GLOSSARY_HEADING",
            "LANGUAGE_PROMPT_PACK",
            "LANGUAGE_GLOSSARY_RULES",
            "LANGUAGE_SITE_NAME",
        ):
            monkeypatch.delenv(key, raising=False)


def test_app_config_rejects_unsupported_prompt_pack(base_config):
    config_dict = base_config.model_dump()
    config_dict["language"]["prompt_pack"] = "italian"

    with pytest.raises(ValidationError, match="Unsupported language.prompt_pack"):
        AppConfig(**config_dict)


def test_app_config_rejects_unsupported_glossary_rules(base_config):
    config_dict = base_config.model_dump()
    config_dict["language"]["glossary_rules"] = "italian"

    with pytest.raises(ValidationError, match="Unsupported language.glossary_rules"):
        AppConfig(**config_dict)


def test_llm_env_overrides(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.setenv("LLM_BASE_URL", "http://localhost:11434/v1")
    monkeypatch.setenv("LLM_GENERATION_MODEL", "local-generation")
    monkeypatch.setenv("LLM_ADAPTATION_MODEL", "local-adaptation")
    monkeypatch.setenv("LLM_QUALITY_CHECK_MODEL", "local-quality")
    monkeypatch.setenv("LLM_TOPIC_EXTRACTION_MODEL", "local-topic")
    try:
        config = {}
        apply_env_overrides(config)
        assert config["llm"]["provider"] == "openai"
        assert config["llm"]["base_url"] == "http://localhost:11434/v1"
        assert config["llm"]["models"]["generation"] == "local-generation"
        assert config["llm"]["models"]["adaptation"] == "local-adaptation"
        assert config["llm"]["models"]["quality_check"] == "local-quality"
        assert config["llm"]["models"]["topic_extraction"] == "local-topic"
    finally:
        for key in (
            "LLM_PROVIDER",
            "LLM_BASE_URL",
            "LLM_GENERATION_MODEL",
            "LLM_ADAPTATION_MODEL",
            "LLM_QUALITY_CHECK_MODEL",
            "LLM_TOPIC_EXTRACTION_MODEL",
        ):
            monkeypatch.delenv(key, raising=False)


def test_audio_model_env_override(monkeypatch):
    monkeypatch.setenv("AUDIO_MODEL", "custom-tts-model")
    try:
        config = {}
        apply_env_overrides(config)
        assert config["audio"]["model"] == "custom-tts-model"
    finally:
        monkeypatch.delenv("AUDIO_MODEL", raising=False)


def test_elevenlabs_and_highlight_env_overrides(monkeypatch):
    monkeypatch.setenv("ELEVENLABS_API_KEY", "secret-key")
    monkeypatch.setenv("ELEVENLABS_TTS_MODEL", "custom-eleven-model")
    monkeypatch.setenv("ELEVENLABS_VOICE_ID", "voice-id")
    monkeypatch.setenv("AUDIO_HIGHLIGHTING_ENABLED", "true")
    monkeypatch.setenv("AUDIO_HIGHLIGHT_CONTEXT", "paragraph")
    try:
        config = {}
        apply_env_overrides(config)
        elevenlabs = config["audio"]["providers"]["elevenlabs"]
        assert elevenlabs["api_key"] == "secret-key"
        assert elevenlabs["model"] == "custom-eleven-model"
        assert elevenlabs["voice"] == "voice-id"
        assert config["audio"]["website"] == {
            "highlighting_enabled": True,
            "highlight_context": "paragraph",
        }
    finally:
        for key in (
            "ELEVENLABS_API_KEY",
            "ELEVENLABS_TTS_MODEL",
            "ELEVENLABS_VOICE_ID",
            "AUDIO_HIGHLIGHTING_ENABLED",
            "AUDIO_HIGHLIGHT_CONTEXT",
        ):
            monkeypatch.delenv(key, raising=False)


def test_usage_reporting_enabled_env_override(monkeypatch):
    monkeypatch.setenv("USAGE_REPORTING_ENABLED", "false")
    try:
        config = {}
        apply_env_overrides(config)
        assert config["llm"]["usage_reporting"]["enabled"] is False
    finally:
        monkeypatch.delenv("USAGE_REPORTING_ENABLED", raising=False)


def test_load_language_config_without_llm_keys(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    monkeypatch.setenv("LANGUAGE_GLOSSARY_HEADING", "Vocabolario")
    try:
        language_config = load_language_config("local")
        assert language_config.glossary_heading == "Vocabolario"
    finally:
        monkeypatch.delenv("LANGUAGE_GLOSSARY_HEADING", raising=False)


def test_load_config_allows_openai_base_url_without_api_key(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.setenv("LLM_BASE_URL", "http://localhost:11434/v1")
    monkeypatch.setenv("LLM_ADAPTATION_MODEL", "local-model")
    try:
        config = load_config("local")
        assert config.llm.provider == "openai"
        assert config.llm.base_url == "http://localhost:11434/v1"
        assert config.llm.models.adaptation == "local-model"
        assert config.llm.openai_api_key is None
    finally:
        for key in (
            "LLM_PROVIDER",
            "LLM_BASE_URL",
            "LLM_ADAPTATION_MODEL",
        ):
            monkeypatch.delenv(key, raising=False)


def test_alerts_enabled_true(monkeypatch):
    """ALERTS_ENABLED=true sets alerts.enabled to True."""
    monkeypatch.setenv("ALERTS_ENABLED", "true")
    try:
        config = {"alerts": _base_alerts_dict()}
        apply_env_overrides(config)
        assert config["alerts"]["enabled"] is True
    finally:
        monkeypatch.delenv("ALERTS_ENABLED", raising=False)


def test_alerts_enabled_true_case_insensitive(monkeypatch):
    """ALERTS_ENABLED=True (capitalized) still enables alerts."""
    monkeypatch.setenv("ALERTS_ENABLED", "True")
    try:
        config = {"alerts": _base_alerts_dict()}
        apply_env_overrides(config)
        assert config["alerts"]["enabled"] is True
    finally:
        monkeypatch.delenv("ALERTS_ENABLED", raising=False)


def test_alerts_enabled_false_overrides_yaml(monkeypatch):
    """ALERTS_ENABLED=false sets alerts.enabled to False, overriding YAML that had enabled: true."""
    monkeypatch.setenv("ALERTS_ENABLED", "false")
    try:
        config = {"alerts": {**_base_alerts_dict(), "enabled": True}}
        apply_env_overrides(config)
        assert config["alerts"]["enabled"] is False
    finally:
        monkeypatch.delenv("ALERTS_ENABLED", raising=False)


def test_alerts_enabled_unset_unchanged(monkeypatch):
    """When ALERTS_ENABLED is unset, alerts.enabled is unchanged."""
    monkeypatch.delenv("ALERTS_ENABLED", raising=False)
    config = {"alerts": _base_alerts_dict()}
    apply_env_overrides(config)
    assert config["alerts"]["enabled"] is False


def test_smtp_env_overrides(monkeypatch):
    """ALERT_SMTP_* and fallbacks set email_config.smtp."""
    monkeypatch.setenv("ALERT_SMTP_HOST", "smtp.sendgrid.net")
    monkeypatch.setenv("ALERT_SMTP_PORT", "2525")
    monkeypatch.setenv("ALERT_SMTP_USERNAME", "apikey")
    monkeypatch.setenv("ALERT_SMTP_PASSWORD", "secret")
    try:
        config = {"alerts": _base_alerts_dict()}
        apply_env_overrides(config)
        smtp = config["alerts"]["email_config"]["smtp"]
        assert smtp["host"] == "smtp.sendgrid.net"
        assert smtp["port"] == 2525
        assert smtp["username"] == "apikey"
        assert smtp["password"] == "secret"
    finally:
        for key in ("ALERT_SMTP_HOST", "ALERT_SMTP_PORT", "ALERT_SMTP_USERNAME", "ALERT_SMTP_PASSWORD"):
            monkeypatch.delenv(key, raising=False)


def test_smtp_fallback_username_password(monkeypatch):
    """EMAIL_USERNAME and EMAIL_PASSWORD used when ALERT_SMTP_* not set."""
    monkeypatch.setenv("EMAIL_USERNAME", "user@gmail.com")
    monkeypatch.setenv("EMAIL_PASSWORD", "app-pass")
    try:
        config = {"alerts": _base_alerts_dict()}
        apply_env_overrides(config)
        smtp = config["alerts"]["email_config"]["smtp"]
        assert smtp["username"] == "user@gmail.com"
        assert smtp["password"] == "app-pass"
    finally:
        monkeypatch.delenv("EMAIL_USERNAME", raising=False)
        monkeypatch.delenv("EMAIL_PASSWORD", raising=False)


def test_alert_sender_override(monkeypatch):
    """ALERT_SENDER sets email_config.from."""
    monkeypatch.setenv("ALERT_SENDER", "Bot <noreply@example.com>")
    try:
        config = {"alerts": _base_alerts_dict()}
        apply_env_overrides(config)
        assert config["alerts"]["email_config"]["from"] == "Bot <noreply@example.com>"
    finally:
        monkeypatch.delenv("ALERT_SENDER", raising=False)


def test_smtp_unset_preserves_yaml(monkeypatch):
    """When SMTP env vars are unset, existing email_config from YAML is unchanged."""
    monkeypatch.delenv("ALERT_SMTP_HOST", raising=False)
    monkeypatch.delenv("ALERT_SMTP_PORT", raising=False)
    monkeypatch.delenv("ALERT_SMTP_USERNAME", raising=False)
    monkeypatch.delenv("ALERT_SMTP_PASSWORD", raising=False)
    monkeypatch.delenv("EMAIL_USERNAME", raising=False)
    monkeypatch.delenv("EMAIL_PASSWORD", raising=False)
    config = {"alerts": _base_alerts_dict()}
    apply_env_overrides(config)
    smtp = config["alerts"]["email_config"]["smtp"]
    assert smtp["host"] == "smtp.gmail.com"
    assert smtp["port"] == 587
    assert smtp["username"] == ""
    assert smtp["password"] == ""


def test_smtp_port_invalid_skipped(monkeypatch):
    """Invalid ALERT_SMTP_PORT does not crash; port override is skipped."""
    monkeypatch.setenv("ALERT_SMTP_PORT", "not_a_number")
    try:
        config = {"alerts": _base_alerts_dict()}
        apply_env_overrides(config)
        # Port remains YAML default
        assert config["alerts"]["email_config"]["smtp"]["port"] == 587
    finally:
        monkeypatch.delenv("ALERT_SMTP_PORT", raising=False)


def test_alerts_section_created_when_missing(monkeypatch):
    """When only ALERT_EMAIL is set, alerts dict is created if missing."""
    monkeypatch.setenv("ALERT_EMAIL", "new@example.com")
    try:
        config = {}
        apply_env_overrides(config)
        assert "alerts" in config
        assert config["alerts"]["email"] == "new@example.com"
    finally:
        monkeypatch.delenv("ALERT_EMAIL", raising=False)


def test_email_config_null_normalized_when_smtp_env_set(monkeypatch):
    """When alerts.email_config is null but an SMTP env var is set, it is normalized to a dict so overrides do not raise."""
    monkeypatch.setenv("ALERT_SMTP_HOST", "smtp.example.com")
    try:
        config = {
            "alerts": {
                "enabled": False,
                "email": "you@example.com",
                "cooldown_hours": 6,
                "email_config": None,
            },
        }
        apply_env_overrides(config)
        assert config["alerts"]["email_config"] is not None
        assert config["alerts"]["email_config"]["smtp"]["host"] == "smtp.example.com"
    finally:
        monkeypatch.delenv("ALERT_SMTP_HOST", raising=False)


def test_email_config_unchanged_when_no_smtp_env(monkeypatch):
    """When no SMTP-related env vars are set, email_config is not created or overwritten (guard in alerts.py preserved)."""
    monkeypatch.delenv("ALERT_SENDER", raising=False)
    monkeypatch.delenv("ALERT_SMTP_HOST", raising=False)
    monkeypatch.delenv("ALERT_SMTP_PORT", raising=False)
    monkeypatch.delenv("ALERT_SMTP_USERNAME", raising=False)
    monkeypatch.delenv("ALERT_SMTP_PASSWORD", raising=False)
    monkeypatch.delenv("EMAIL_USERNAME", raising=False)
    monkeypatch.delenv("EMAIL_PASSWORD", raising=False)
    config = {"alerts": {"enabled": False, "email": "y@example.com", "cooldown_hours": 6}}
    apply_env_overrides(config)
    assert "email_config" not in config["alerts"]


def test_telegram_env_overrides_enable_telegram_and_alerts(monkeypatch):
    """Telegram secrets enable Telegram delivery and global alerts by default."""
    monkeypatch.setenv("ALERT_TELEGRAM_BOT_TOKEN", "bot-token")
    monkeypatch.setenv("ALERT_TELEGRAM_CHAT_ID", "-1001234567890")
    try:
        config = {"alerts": _base_alerts_dict()}
        apply_env_overrides(config)
        telegram = config["alerts"]["telegram"]
        assert telegram["bot_token"] == "bot-token"
        assert telegram["chat_id"] == "-1001234567890"
        assert telegram["enabled"] is True
        assert config["alerts"]["enabled"] is True
    finally:
        monkeypatch.delenv("ALERT_TELEGRAM_BOT_TOKEN", raising=False)
        monkeypatch.delenv("ALERT_TELEGRAM_CHAT_ID", raising=False)


def test_telegram_env_does_not_enable_when_incomplete(monkeypatch):
    """A partial Telegram secret set should not auto-enable Telegram delivery."""
    monkeypatch.setenv("ALERT_TELEGRAM_BOT_TOKEN", "bot-token")
    try:
        config = {"alerts": _base_alerts_dict()}
        apply_env_overrides(config)
        telegram = config["alerts"]["telegram"]
        assert telegram["bot_token"] == "bot-token"
        assert telegram["enabled"] is False
        assert config["alerts"]["enabled"] is False
    finally:
        monkeypatch.delenv("ALERT_TELEGRAM_BOT_TOKEN", raising=False)


def test_telegram_env_respects_explicit_alerts_disabled(monkeypatch):
    """ALERTS_ENABLED=false should still suppress all alert delivery."""
    monkeypatch.setenv("ALERTS_ENABLED", "false")
    monkeypatch.setenv("ALERT_TELEGRAM_BOT_TOKEN", "bot-token")
    monkeypatch.setenv("ALERT_TELEGRAM_CHAT_ID", "chat-id")
    try:
        config = {"alerts": _base_alerts_dict()}
        apply_env_overrides(config)
        telegram = config["alerts"]["telegram"]
        assert telegram["enabled"] is True
        assert config["alerts"]["enabled"] is False
    finally:
        monkeypatch.delenv("ALERTS_ENABLED", raising=False)
        monkeypatch.delenv("ALERT_TELEGRAM_BOT_TOKEN", raising=False)
        monkeypatch.delenv("ALERT_TELEGRAM_CHAT_ID", raising=False)


class TestTranslationsConfig:
    """Reader-language translation settings (config `translations:`)."""

    def test_base_yaml_defines_the_translation_languages(self):
        import yaml

        with open("config/base.yaml", encoding="utf-8") as handle:
            raw = yaml.safe_load(handle)

        config = TranslationsConfig(**raw["translations"])
        assert config.enabled is True
        assert [lang.code for lang in config.languages] == ["en", "tr", "ru", "ar", "uk", "pl", "es", "fr", "it"]
        # Headings are per-language, never language.glossary_heading.
        assert {lang.glossary_heading for lang in config.languages} != {"Vokabeln"}

    def test_defaults_are_off_so_existing_environments_are_unaffected(self):
        assert TranslationsConfig().enabled is False
        assert TranslationsConfig().languages == []

    def test_duplicate_codes_are_rejected(self):
        with pytest.raises(ValidationError):
            TranslationsConfig(languages=[
                {"code": "en", "name": "English", "glossary_heading": "Vocabulary"},
                {"code": "en", "name": "English", "glossary_heading": "Vocabulary"},
            ])

    def test_for_level_applies_the_optional_level_restriction(self):
        config = TranslationsConfig(languages=[
            {"code": "en", "name": "English", "glossary_heading": "Vocabulary"},
            {"code": "ru", "name": "Russian", "glossary_heading": "Словарь", "levels": ["A2"]},
        ])
        assert [lang.code for lang in config.for_level("A2")] == ["en", "ru"]
        assert [lang.code for lang in config.for_level("B1")] == ["en"]

    def test_env_languages_filters_but_never_invents_entries(self, monkeypatch):
        config_dict = {
            "translations": {
                "enabled": True,
                "languages": [
                    {"code": "en", "name": "English", "glossary_heading": "Vocabulary"},
                    {"code": "ar", "name": "Arabic", "glossary_heading": "المفردات"},
                ],
            }
        }
        monkeypatch.setenv("TRANSLATIONS_LANGUAGES", "ar,zz")
        result = apply_env_overrides(config_dict)

        # 'zz' is not configured, so it must not appear: headings and level
        # restrictions stay authoritative in YAML.
        assert [lang["code"] for lang in result["translations"]["languages"]] == ["ar"]

    def test_env_can_disable_translations(self, monkeypatch):
        monkeypatch.setenv("TRANSLATIONS_ENABLED", "false")
        result = apply_env_overrides({"translations": {"enabled": True}})
        assert result["translations"]["enabled"] is False


def test_load_config_requires_text_model_keys_by_default(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "")
    monkeypatch.delenv("LLM_BASE_URL", raising=False)

    with pytest.raises(ValidationError, match="OPENAI_API_KEY"):
        load_config("local")


def test_load_config_without_text_model_keys_for_audio_only_commands(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "")
    monkeypatch.delenv("LLM_BASE_URL", raising=False)

    config = load_config("local", require_llm_keys=False)

    assert config.audio.provider == "elevenlabs"
    # The other checks still run.
    monkeypatch.setenv("LANGUAGE_PROMPT_PACK", "italian")
    with pytest.raises(ValidationError, match="Unsupported language.prompt_pack"):
        load_config("local", require_llm_keys=False)
