import logging
import traceback

from redis import Redis
from rq import Queue

from . import analyze, llm_verify, transcribe, vocabulary
from .config import settings
from .db import Recording, SessionLocal, utcnow

log = logging.getLogger(__name__)

JOB_TIMEOUT = 60 * 60 * 3  # long calls on CPU can take a while
STEPS = ("all", "correction", "analysis")


def queue() -> Queue:
    return Queue("audio", connection=Redis.from_url(settings.redis_url))


def enqueue(recording_id: int, step: str = "all") -> None:
    queue().enqueue(process_recording, recording_id, step, job_timeout=JOB_TIMEOUT)


def _set(rec_id: int, **fields) -> None:
    with SessionLocal() as s:
        rec = s.get(Recording, rec_id)
        for k, v in fields.items():
            setattr(rec, k, v)
        s.commit()


def process_recording(recording_id: int, step: str = "all") -> None:
    """
    step = all         transcribe (with dictionary hotwords) -> dictionary -> LLM verification -> analysis
         | correction  re-run dictionary + LLM verification on the stored raw transcript, then analysis
         | analysis    re-run analysis only
    """
    with SessionLocal() as s:
        rec = s.get(Recording, recording_id)
        if rec is None:
            return
        path = rec.stored_path
        raw_segments = rec.segments_raw or rec.segments  # recordings made before the dictionary existed
        transcript = rec.transcript

    try:
        terms = vocabulary.load_terms()
        if step == "all" or raw_segments is None:
            _set(recording_id, status="transcribing", error=None)
            hw = vocabulary.hotwords(terms) if settings.use_hotwords else None
            t = transcribe.transcribe(path, hotwords=hw)
            raw_segments = t["segments"]
            _set(recording_id, segments_raw=raw_segments, transcript_raw=t["text"],
                 language=t["language"], duration_s=t["duration"],
                 transcription_model=transcribe.model_name(), transcribed_at=utcnow())
            step = "correction"

        if step == "correction":
            # 1) business dictionary (deterministic)
            matcher = vocabulary.build_matcher(terms)
            segs, transcript, changes = vocabulary.correct_segments(raw_segments, matcher)
            _set(recording_id, segments=segs, transcript=transcript, corrections=changes,
                 segments_raw=raw_segments,
                 transcript_raw=" ".join(s["text"] for s in raw_segments).strip(),
                 status="verifying")
            # 2) local LLM proofreading, with guardrails; then dictionary again to
            #    normalise any brand spelling the LLM may have introduced
            v = llm_verify.verify(segs, terms)
            segs, transcript, changes2 = vocabulary.correct_segments(v["segments"], matcher)
            _set(recording_id, segments=segs, transcript=transcript,
                 corrections=changes + changes2,
                 llm_status=v["status"], llm_model=v["model"], llm_changes=v["changes"],
                 llm_rejected=v["rejected"], llm_message=v["message"])

        _set(recording_id, status="analysing", error=None)
        a = analyze.analyse(transcript)
        _set(recording_id, sentiment=a["sentiment"], appreciation=a["appreciation"],
             intents=a["intents"], categories=a["categories"],
             subcategories=a["subcategories"], axes=a["axes"], analysis=a["raw"],
             analysed_at=utcnow(), status="done")
    except Exception as e:  # noqa: BLE001
        log.exception("Recording %s failed", recording_id)
        _set(recording_id, status="error", error=f"{e}\n{traceback.format_exc()[-2000:]}")
        raise
