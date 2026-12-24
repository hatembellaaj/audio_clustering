"""Local text analysis of French transcripts.

* Appreciation / sentiment: a French sentiment model (1-5 stars), averaged over chunks.
* Intents, feedback categories, marketing axes (attitude, behavior) and their sub-categories: an NLI
  model tests the description of each label, managed in the "Administration" tab (see taxonomy.py),
  against short passages, so labels can be changed without retraining. The best passage is kept as a
  quote. Swap in a fine-tuned classifier later once Thermor transcripts have been labelled.
"""
import logging
import re
from functools import lru_cache

from . import taxonomy
from .config import settings

log = logging.getLogger(__name__)

CHUNK_WORDS = 200
PASSAGE_WORDS = 30
BATCH = 16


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


def _entailment(passages: list[str], statements: list[str]) -> list[list[float]]:
    """Probability that each passage implies each statement: one row per passage.

    Unlike calling the zero-shot pipeline, which only weighs "implied" against "contradicted", this counts
    the model's third answer, "unrelated". Without it, small talk matches nearly every statement.
    """
    import torch

    model, tokenizer = _zero_shot_pipe().model, _zero_shot_pipe().tokenizer
    implied = next(i for name, i in model.config.label2id.items() if name.lower().startswith("entail"))
    rows = []
    for passage in passages:
        row = []
        for i in range(0, len(statements), BATCH):
            batch = statements[i:i + BATCH]
            inputs = tokenizer([passage] * len(batch), batch, return_tensors="pt", padding=True,
                               truncation="only_first").to(model.device)
            with torch.inference_mode():
                row += model(**inputs).logits.softmax(-1)[:, implied].tolist()
        rows.append(row)
    return rows


def classify(passages: list[str], cfg: dict, axis: bool = False) -> tuple[dict, dict]:
    """Returns (kept, raw), each {"categories": [...], "subcategories": [...]}.

    A label is kept when one passage reaches the threshold; nothing is kept below it. A category is
    also kept through its sub-categories, whose statements are more precise.

    axis: marketing axes. Their categories are too broad to be tested, so they are only found through
    their sub-categories. These are often opposites (better / worse than a competitor), so a passage
    gives at most one per category.
    """
    th = float(cfg.get("threshold", 0.5))
    tests = [(c, x) for c in cfg["labels"]
             for x in ([] if axis and c.get("subcategories") else [c]) + (c.get("subcategories") or [])]
    if not tests:
        return {"categories": [], "subcategories": []}, {"categories": [], "subcategories": []}
    # A description may hold several wordings, separated by " / ": the best one counts
    wordings = [[w.strip() for w in x["hypothesis"].split(" / ") if w.strip()] or [x["name"]] for _, x in tests]
    rows = []
    for scores in _entailment(passages, [w for group in wordings for w in group]):
        it = iter(scores)
        rows.append([max(next(it) for _ in group) for group in wordings])

    cats, subs, kept_cats, kept_subs = [], [], set(), set()
    for c in cfg["labels"]:
        own = [n for n, (parent, _) in enumerate(tests) if parent is c]
        for row in rows:
            hits = [n for n in own if row[n] >= th]
            if axis and hits:
                hits = [max(hits, key=row.__getitem__)]
            if hits:
                kept_cats.add(c["id"])
                kept_subs.update(tests[n][1]["id"] for n in hits if tests[n][1] is not c)
        found = []
        for n in own:
            i = max(range(len(rows)), key=lambda k: rows[k][n])
            found.append({"id": tests[n][1]["id"], "name": tests[n][1]["name"],
                          "score": round(rows[i][n], 3), "quote": passages[i]})
        best = max(found, key=lambda x: x["score"])
        cats.append({**best, "id": c["id"], "name": c["name"]})
        subs += [{**x, "category_id": c["id"], "category_name": c["name"]}
                 for n, x in zip(own, found) if tests[n][1] is not c]
    cats.sort(key=lambda x: -x["score"])
    subs.sort(key=lambda x: -x["score"])
    kept = {"categories": [x for x in cats if x["id"] in kept_cats],
            "subcategories": [x for x in subs if x["id"] in kept_subs]}
    return kept, {"categories": cats, "subcategories": subs}


def analyse(text: str) -> dict:
    labels = taxonomy.load()
    if not text or not text.strip():
        return {"sentiment": None, "appreciation": None, "intents": [], "categories": [], "subcategories": [], "axes": {},
                "raw": {"intents": [], "categories": [], "subcategories": [], "axes": {}}}

    if settings.pipeline_mode == "fake":
        return _fake(labels, text)

    s = sentiment(_chunks(text))
    passages = _chunks(text, PASSAGE_WORDS)
    intents, intents_all = classify(passages, labels["intents"])
    cats, cats_all = classify(passages, labels["feedback_categories"])
    axes = {axis: classify(passages, labels[axis], axis=True) for axis in taxonomy.AXES}
    return {
        **s,
        "intents": intents["categories"],
        **cats,  # categories, subcategories
        "axes": {axis: kept for axis, (kept, _) in axes.items()},
        "raw": {"intents": intents_all["categories"], **cats_all,
                "axes": {axis: raw for axis, (_, raw) in axes.items()},
                "models": {"sentiment": settings.sentiment_model,
                           "zero_shot": settings.zero_shot_model}},
    }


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
