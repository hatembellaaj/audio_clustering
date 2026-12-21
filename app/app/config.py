import os
from functools import lru_cache
from pathlib import Path

import yaml


class Settings:
    database_url = os.getenv("DATABASE_URL", "sqlite:////data/app.db")
    redis_url = os.getenv("REDIS_URL", "redis://localhost:6379/0")
    data_dir = Path(os.getenv("DATA_DIR", "/data"))
    labels_file = Path(os.getenv("LABELS_FILE", "/config/labels.yml"))
    vocabulary_file = Path(os.getenv("VOCABULARY_FILE", "/config/vocabulary.yml"))

    # Authentication (see auth.py). Without a valid password, nobody can log in.
    auth_username = os.getenv("AUTH_USERNAME", "").strip()
    auth_password = os.getenv("AUTH_PASSWORD", "")
    api_token = os.getenv("API_TOKEN", "").strip()  # optional, for scripts
    session_hours = int(os.getenv("SESSION_HOURS", "12"))

    # Business dictionary
    use_hotwords = os.getenv("USE_HOTWORDS", "1") == "1"
    hotwords_max_chars = int(os.getenv("HOTWORDS_MAX_CHARS", "450"))  # ~150 tokens
    fuzzy_correction = os.getenv("FUZZY_CORRECTION", "1") == "1"
    fuzzy_threshold = float(os.getenv("FUZZY_THRESHOLD", "90"))

    # LLM verification layer, right after speech-to-text (local, via Ollama)
    llm_verify = os.getenv("LLM_VERIFY", "1") == "1"
    ollama_url = os.getenv("OLLAMA_URL", "http://ollama:11434")
    llm_model = os.getenv("LLM_MODEL", "qwen3.5:4b")
    llm_timeout = float(os.getenv("LLM_TIMEOUT", "600"))
    llm_chunk_segments = int(os.getenv("LLM_CHUNK_SEGMENTS", "15"))
    llm_min_similarity = float(os.getenv("LLM_MIN_SIMILARITY", "70"))  # reject rewrites below this
    llm_num_ctx = int(os.getenv("LLM_NUM_CTX", "8192"))
    llm_think = os.getenv("LLM_THINK", "")  # "", "false" or "true": sent only if set (thinking models)

    pipeline_mode = os.getenv("PIPELINE_MODE", "real")  # real | fake

    whisper_model = os.getenv("WHISPER_MODEL", "small")
    whisper_device = os.getenv("WHISPER_DEVICE", "cpu")
    whisper_compute_type = os.getenv("WHISPER_COMPUTE_TYPE", "int8")
    whisper_beam_size = int(os.getenv("WHISPER_BEAM_SIZE", "5"))
    language = os.getenv("TRANSCRIPTION_LANGUAGE", "fr")

    sentiment_model = os.getenv("SENTIMENT_MODEL", "cmarkea/distilcamembert-base-sentiment")
    zero_shot_model = os.getenv(
        "ZERO_SHOT_MODEL", "MoritzLaurer/mDeBERTa-v3-base-xnli-multilingual-nli-2mil7"
    )

    max_upload_mb = int(os.getenv("MAX_UPLOAD_MB", "500"))

    @property
    def audio_dir(self) -> Path:
        return self.data_dir / "audio"


settings = Settings()

AUDIO_EXTENSIONS = {".wav", ".mp3", ".m4a", ".ogg", ".oga", ".opus", ".flac", ".aac", ".wma", ".webm", ".mp4", ".amr", ".3gp"}


@lru_cache
def load_labels() -> dict:
    with open(settings.labels_file, encoding="utf-8") as f:
        return yaml.safe_load(f)
