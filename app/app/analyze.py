"""Local text analysis of French transcripts.

* Appreciation / sentiment: a French sentiment model (1-5 stars), averaged over chunks.
* Intents and feedback categories: zero-shot NLI against the labels in config/labels.yml,
  so categories can be changed without retraining. Swap in a fine-tuned classifier later
  once Thermor transcripts have been labelled.
"""
import logging
import re
from functools import lru_cache

from .config import load_labels, settings

log = logging.getLogger(__name__)

CHUNK_WORDS = 200


def _chunks(text: str) -> list[str]:
    sentences = re.split(r"(?<=[.!?…])\s+", text.strip())
    chunks, cur = [], []
    for s in sentences:
        cur.append(s)
        if sum(len(x.split()) for x in cur) >= CHUNK_WORDS:
            chunks.append(" ".join(cur))
            cur = []
    if cur:
        chunks.append(" ".join(cur))
    return [c for c in chunks if c.strip()]


@lru_cache
def _sentiment_pipe():
    from transformers import pipeline

    log.info("Loading sentiment model %s", settings.sentiment_model)
    return pipeline("text-classification", model=settings.sentiment_model, top_k=None, truncation=True)


@lru_cache
def _zero_shot_pipe():
    from transformers import pipeline

    log.info("Loading zero-shot model %s", settings.zero_shot_model)
    return pipeline("zero-shot-classification", model=settings.zero_shot_model)


def _stars(label: str) -> int:
    m = re.search(r"\d", label)
    return int(m.group()) if m else 3


def sentiment(chunks: list[str]) -> dict:
    """Expected star rating (1-5), weighted by chunk length."""
    results = _sentiment_pipe()(chunks)
    total_w, total = 0, 0.0
    for chunk, scores in zip(chunks, results):
        expected = sum(_stars(s["label"]) * s["score"] for s in scores)
        w = len(chunk.split())
        total += expected * w
        total_w += w
    appreciation = total / total_w if total_w else 3.0
    if appreciation < 2.5:
        label = "negatif"
    elif appreciation > 3.5:
        label = "positif"
    else:
        label = "neutre"
    return {"appreciation": round(appreciation, 2), "sentiment": label}


def zero_shot(chunks: list[str], cfg: dict) -> list[dict]:
    """Multi-label scores; each label keeps its best score over all chunks."""
    labels = cfg["labels"]
    hyps = [l["hypothesis"] for l in labels]
    best = {l["id"]: 0.0 for l in labels}
    for chunk in chunks:
        out = _zero_shot_pipe()(
            chunk,
            candidate_labels=hyps,
            hypothesis_template=cfg.get("hypothesis_template", "{}"),
            multi_label=True,
        )
        for hyp, score in zip(out["labels"], out["scores"]):
            lid = labels[hyps.index(hyp)]["id"]
            best[lid] = max(best[lid], float(score))
    return sorted(
        ({"id": l["id"], "name": l["name"], "score": round(best[l["id"]], 3)} for l in labels),
        key=lambda x: -x["score"],
    )


def analyse(text: str) -> dict:
    labels = load_labels()
    if not text or not text.strip():
        return {"sentiment": None, "appreciation": None, "intents": [], "categories": [],
                "raw": {"intents": [], "categories": []}}

    if settings.pipeline_mode == "fake":
        return _fake(labels)

    chunks = _chunks(text)
    s = sentiment(chunks)
    intents_all = zero_shot(chunks, labels["intents"])
    cats_all = zero_shot(chunks, labels["feedback_categories"])
    return {
        **s,
        "intents": _keep(intents_all, labels["intents"]),
        "categories": _keep(cats_all, labels["feedback_categories"]),
        "raw": {"intents": intents_all, "categories": cats_all,
                "models": {"sentiment": settings.sentiment_model,
                           "zero_shot": settings.zero_shot_model}},
    }


def _keep(scored: list[dict], cfg: dict) -> list[dict]:
    th = float(cfg.get("threshold", 0.5))
    kept = [x for x in scored if x["score"] >= th]
    return kept or scored[:1]  # always report the top label


def _fake(labels: dict) -> dict:
    i, c = labels["intents"]["labels"], labels["feedback_categories"]["labels"]
    intents = [{"id": i[0]["id"], "name": i[0]["name"], "score": 0.91},
               {"id": i[1]["id"], "name": i[1]["name"], "score": 0.77}]
    cats = [{"id": c[5]["id"], "name": c[5]["name"], "score": 0.88}]
    return {"sentiment": "negatif", "appreciation": 1.8, "intents": intents,
            "categories": cats, "raw": {"intents": intents, "categories": cats}}
