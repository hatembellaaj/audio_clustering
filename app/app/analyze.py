"""Local text analysis of French transcripts.

* Appreciation / sentiment: a French sentiment model (1-5 stars), averaged over chunks.
* Intents, feedback categories and sub-categories: zero-shot NLI against the labels managed in
  the "Administration" tab (see taxonomy.py), so they can be changed without retraining. Swap in a fine-tuned classifier later
  once Thermor transcripts have been labelled.
* Marketing axes (attitude, behavior): same model and same tab, but on short passages, because one
  sentence is enough to express them. The passage that matched is kept as a quote.
"""
import logging
import re
from functools import lru_cache

from . import taxonomy
from .config import settings

log = logging.getLogger(__name__)

CHUNK_WORDS = 200
PASSAGE_WORDS = 30


def _chunks(text: str, words: int = CHUNK_WORDS) -> list[str]:
    sentences = re.split(r"(?<=[.!?…])\s+", text.strip())
    chunks, cur = [], []
    for s in sentences:
        cur.append(s)
        if sum(len(x.split()) for x in cur) >= words:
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


def _scores(text: str, labels: list[dict], cfg: dict) -> dict[str, float]:
    """Score of each label id on one text, independently of the other labels."""
    if not labels:
        return {}
    out = _zero_shot_pipe()(
        text,
        candidate_labels=list(dict.fromkeys(l["hypothesis"] for l in labels)),
        hypothesis_template=cfg.get("hypothesis_template", "{}"),
        multi_label=True,
    )
    by_hypothesis = dict(zip(out["labels"], map(float, out["scores"])))
    return {l["id"]: by_hypothesis[l["hypothesis"]] for l in labels}


def zero_shot(chunks: list[str], cfg: dict) -> list[dict]:
    """Multi-label scores; each label keeps its best score over all chunks."""
    labels = cfg["labels"]
    best = {l["id"]: 0.0 for l in labels}
    for chunk in chunks:
        for key, score in _scores(chunk, labels, cfg).items():
            best[key] = max(best[key], score)
    return sorted(
        ({"id": l["id"], "name": l["name"], "score": round(best[l["id"]], 3)} for l in labels),
        key=lambda x: -x["score"],
    )


def marketing_axis(passages: list[str], cfg: dict) -> tuple[dict, dict]:
    """Returns (kept, raw), each {"categories": [...], "subcategories": [...]}.

    A category is kept when one passage reaches the threshold: most calls express no attitude or
    buying behavior, so an empty result is normal. Sub-categories are only tested on the passages
    where their category matched. They are often opposites (better / worse than a competitor), so
    a passage gives its best one only.
    """
    th = float(cfg.get("threshold", 0.5))
    by_passage = [_scores(p, cfg["labels"], cfg) for p in passages]
    cats, subs, kept_subs = [], [], set()
    for c in cfg["labels"]:
        i = max(range(len(passages)), key=lambda n: by_passage[n][c["id"]])
        cats.append({"id": c["id"], "name": c["name"], "score": round(by_passage[i][c["id"]], 3), "quote": passages[i]})
        best: dict[str, tuple[float, str]] = {}
        for passage, scores in zip(passages, by_passage):
            if scores[c["id"]] < th or not c["subcategories"]:
                continue
            found = _scores(passage, c["subcategories"], cfg)
            for key, score in found.items():
                best[key] = max(best.get(key, (0.0, "")), (score, passage))
            top = max(found, key=found.get)
            if found[top] >= th:
                kept_subs.add(top)
        subs += [{"id": x["id"], "name": x["name"], "score": round(best[x["id"]][0], 3), "quote": best[x["id"]][1],
                  "category_id": c["id"], "category_name": c["name"]}
                 for x in c["subcategories"] if x["id"] in best]
    cats.sort(key=lambda x: -x["score"])
    subs.sort(key=lambda x: -x["score"])
    kept = {"categories": [x for x in cats if max(s[x["id"]] for s in by_passage) >= th],
            "subcategories": [x for x in subs if x["id"] in kept_subs]}
    return kept, {"categories": cats, "subcategories": subs}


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
        return {"sentiment": None, "appreciation": None, "intents": [], "categories": [], "subcategories": [], "axes": {},
                "raw": {"intents": [], "categories": [], "subcategories": [], "axes": {}}}

    if settings.pipeline_mode == "fake":
        return _fake(labels, text)

    chunks = _chunks(text)
    s = sentiment(chunks)
    intents_all = zero_shot(chunks, labels["intents"])
    cats_all = zero_shot(chunks, labels["feedback_categories"])
    cats = _keep(cats_all, labels["feedback_categories"])
    subs_all = subcategories(chunks, cats, labels["feedback_categories"])
    passages = _chunks(text, PASSAGE_WORDS)
    axes = {axis: marketing_axis(passages, labels[axis]) for axis in taxonomy.AXES}
    return {
        **s,
        "intents": _keep(intents_all, labels["intents"]),
        "categories": cats,
        # a category may have no matching sub-category, so nothing is reported below the threshold
        "subcategories": _above(subs_all, labels["feedback_categories"]),
        "axes": {axis: kept for axis, (kept, _) in axes.items()},
        "raw": {"intents": intents_all, "categories": cats_all, "subcategories": subs_all,
                "axes": {axis: raw for axis, (_, raw) in axes.items()},
                "models": {"sentiment": settings.sentiment_model,
                           "zero_shot": settings.zero_shot_model}},
    }


def _above(scored: list[dict], cfg: dict) -> list[dict]:
    th = float(cfg.get("threshold", 0.5))
    return [x for x in scored if x["score"] >= th]


def _keep(scored: list[dict], cfg: dict) -> list[dict]:
    return _above(scored, cfg) or scored[:1]  # always report the top label


def _fake(labels: dict, text: str) -> dict:
    """First two intents, the SAV category (or the first one) with its first sub-category, and the
    first category of each marketing axis with its first sub-category."""
    intents = [{"id": x["id"], "name": x["name"], "score": score}
               for x, score in zip(labels["intents"]["labels"], (0.91, 0.77))]
    all_cats = labels["feedback_categories"]["labels"]
    chosen = [c for c in all_cats if c["id"] == "sav_delai"] or all_cats[:1]
    cats = [{"id": c["id"], "name": c["name"], "score": 0.88} for c in chosen]
    subs = [{"id": x["id"], "name": x["name"], "score": 0.82, "category_id": c["id"], "category_name": c["name"]}
            for c in chosen for x in c["subcategories"][:1]]
    quote = _chunks(text, PASSAGE_WORDS)[0]
    axes = {axis: {"categories": [{"id": c["id"], "name": c["name"], "score": 0.9, "quote": quote}
                                  for c in labels[axis]["labels"][:1]],
                   "subcategories": [{"id": x["id"], "name": x["name"], "score": 0.85, "quote": quote,
                                      "category_id": c["id"], "category_name": c["name"]}
                                     for c in labels[axis]["labels"][:1] for x in c["subcategories"][:1]]}
            for axis in taxonomy.AXES}
    found = {"intents": intents, "categories": cats, "subcategories": subs, "axes": axes}
    return {"sentiment": "negatif", "appreciation": 1.8, **found, "raw": found}
