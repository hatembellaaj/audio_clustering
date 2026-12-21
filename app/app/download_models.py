"""Pre-download every model into the `models` volume, so the stack can then run offline.

    docker compose run --rm worker python -m app.download_models
"""
from .config import settings


def main() -> None:
    from faster_whisper import WhisperModel
    from transformers import pipeline

    print(f"Whisper {settings.whisper_model} ...")
    WhisperModel(settings.whisper_model, device="cpu", compute_type="int8")
    print(f"Sentiment {settings.sentiment_model} ...")
    pipeline("text-classification", model=settings.sentiment_model)
    print(f"Zero-shot {settings.zero_shot_model} ...")
    pipeline("zero-shot-classification", model=settings.zero_shot_model)
    print("All models cached. You can now set HF_HUB_OFFLINE=1 in .env.")


if __name__ == "__main__":
    main()
