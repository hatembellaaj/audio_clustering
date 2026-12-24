"""Local text analysis of French transcripts.

* Appreciation / sentiment: a French sentiment model (1-5 stars), averaged over chunks.
* Intents, feedback categories and sub-categories: zero-shot NLI against the labels managed in
  the "Administration" tab (see taxonomy.py), so they can be changed without retraining. Swap in a fine-tuned classifier later
  once Thermor transcripts have been labelled.
"""
import logging
import re
from functools import lru_cache

from . import taxonomy
from .config import settings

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
    if not labels:
        return []
    best = {l["hypothesis"]: 0.0 for l in labels}
    for chunk in chunks:
        out = _zero_shot_pipe()(
            chunk,
            candidate_labels=list(best),
            hypothesis_template=cfg.get("hypothesis_template", "{}"),
            multi_label=True,
        )
        for hyp, score in zip(out["labels"], out["scores"]):
            best[hyp] = max(best[hyp], float(score))
    return sorted(
        ({"id": l["id"], "name": l["name"], "score": round(best[l["hypothesis"]], 3)} for l in labels),
        key=lambda x: -x["score"],
    )


def subcategories(chunks: list[str], kept: list[dict], cfg: dict) -> list[dict]:
    """Scores the sub-categories of the categories kept for this recording, and only those."""
    kept_ids = {c["id"] for c in kept}
    subs = [{**sub, "category_id": c["id"], "category_name": c["name"]}
            for c in cfg["labels"] if c["id"] in kept_ids for sub in c["subcategories"]]
    parents = {x["id"]: {"category_id": x["category_id"], "category_name": x["category_name"]} for x in subs}
    return [{**x, **parents[x["id"]]} for x in zero_shot(chunks, {**cfg, "labels": subs})]


def analyse(text: str) -> dict:
    labels = taxonomy.load()
    if not text or not text.strip():
        return {"sentiment": None, "appreciation": None, "intents": [], "categories": [], "subcategories": [],
                "raw": {"intents": [], "categories": [], "subcategories": []}}

    if settings.pipeline_mode == "fake":
        return _fake(labels)

    chunks = _chunks(text)
    s = sentiment(chunks)
    intents_all = zero_shot(chunks, labels["intents"])
    cats_all = zero_shot(chunks, labels["feedback_categories"])
    cats = _keep(cats_all, labels["feedback_categories"])
    subs_all = subcategories(chunks, cats, labels["feedback_categories"])
    return {
        **s,
        "intents": _keep(intents_all, labels["intents"]),
        "categories": cats,
        # a category may have no matching sub-category, so nothing is reported below the threshold
        "subcategories": _above(subs_all, labels["feedback_categories"]),
        "raw": {"intents": intents_all, "categories": cats_all, "subcategories": subs_all,
                "models": {"sentiment": settings.sentiment_model,
                           "zero_shot": settings.zero_shot_model}},
    }


def _above(scored: list[dict], cfg: dict) -> list[dict]:
    th = float(cfg.get("threshold", 0.5))
    return [x for x in scored if x["score"] >= th]


def _keep(scored: list[dict], cfg: dict) -> list[dict]:
    return _above(scored, cfg) or scored[:1]  # always report the top label


def _fake(labels: dict) -> dict:
    """First two intents, and the SAV category (or the first one) with its first sub-category."""
    intents = [{"id": x["id"], "name": x["name"], "score": score}
               for x, score in zip(labels["intents"]["labels"], (0.91, 0.77))]
    all_cats = labels["feedback_categories"]["labels"]
    chosen = [c for c in all_cats if c["id"] == "sav_delai"] or all_cats[:1]
    cats = [{"id": c["id"], "name": c["name"], "score": 0.88} for c in chosen]
    subs = [{"id": x["id"], "name": x["name"], "score": 0.82, "category_id": c["id"], "category_name": c["name"]}
            for c in chosen for x in c["subcategories"][:1]]
    found = {"intents": intents, "categories": cats, "subcategories": subs}
    return {"sentiment": "negatif", "appreciation": 1.8, **found, "raw": found}
