"""Local French speech-to-text with faster-whisper (no audio leaves the machine)."""
import logging
from functools import lru_cache

from .config import settings

log = logging.getLogger(__name__)


@lru_cache
def _model():
    from faster_whisper import WhisperModel

    log.info("Loading Whisper model %s on %s (%s)", settings.whisper_model,
             settings.whisper_device, settings.whisper_compute_type)
    return WhisperModel(
        settings.whisper_model,
        device=settings.whisper_device,
        compute_type=settings.whisper_compute_type,
    )


def model_name() -> str:
    if settings.pipeline_mode == "fake":
        return "fake"
    return f"faster-whisper/{settings.whisper_model}"


def transcribe(path: str, hotwords: str | None = None) -> dict:
    if settings.pipeline_mode == "fake":
        return _fake(path)

    segments_iter, info = _model().transcribe(
        path,
        language=settings.language,
        beam_size=settings.whisper_beam_size,
        vad_filter=True,  # skip silences / hold music
        vad_parameters={"min_silence_duration_ms": 500},
        condition_on_previous_text=False,  # fewer hallucination loops on long calls
        hotwords=hotwords,  # business dictionary: Thermor, Aéromax, Cozytouch...
    )
    segments = [
        {"start": round(s.start, 2), "end": round(s.end, 2), "text": s.text.strip()}
        for s in segments_iter
    ]
    return {
        "language": info.language,
        "duration": info.duration,
        "segments": segments,
        "text": " ".join(s["text"] for s in segments).strip(),
    }


def _fake(path: str) -> dict:
    segs = [
        {"start": 0.0, "end": 5.0, "text": "Bonjour, j'appelle parce que mon chauffe-eau terre mort aéro max ne chauffe plus depuis trois jours."},
        {"start": 5.0, "end": 9.5, "text": "Le technicien n'est toujours pas venu, je suis vraiment mes contents du délai."},
        {"start": 9.5, "end": 12.0, "text": "Pouvez-vous m'envoyer quelqu'un rapidement ?"},
    ]
    return {"language": "fr", "duration": 12.0, "segments": segs, "text": " ".join(s["text"] for s in segs)}
