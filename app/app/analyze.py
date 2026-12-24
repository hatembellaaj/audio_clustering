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


def _entailment(passages: list[str], statements: list[str]) -> list[list[float]]:
    """Probability that each passage implies each statement: one row per passage.

    Unlike the zero-shot pipeline, which only weighs "implied" against "contradicted", this counts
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


def marketing_axis(passages: list[str], cfg: dict) -> tuple[dict, dict]:
    """Returns (kept, raw), each {"categories": [...], "subcategories": [...]}.

    Sub-categories are tested directly, because precise statements work much better with the model
    than broad ones; a category is found through them (or through its own description if it has
    none). Nothing is kept below the threshold: most calls express no attitude or buying behavior.
    Sub-categories are often opposites (better / worse than a competitor), so a passage gives at
    most one per category.
    """
    th = float(cfg.get("threshold", 0.5))
    template = cfg.get("hypothesis_template", "{}")
    tests = [(c, x) for c in cfg["labels"] for x in c["subcategories"] or [c]]
    if not tests:
        return {"categories": [], "subcategories": []}, {"categories": [], "subcategories": []}
    rows = _entailment(passages, [template.replace("{}", x["hypothesis"]) for _, x in tests])

    cats, subs, kept_cats, kept_subs = [], [], set(), set()
    for c in cfg["labels"]:
        own = [n for n, (parent, _) in enumerate(tests) if parent is c]
        for row in rows:
            top = max(own, key=row.__getitem__)
            if row[top] >= th:
                kept_cats.add(c["id"])
                kept_subs.add(tests[top][1]["id"])
        found = []
        for n in own:
            score, i = max((row[n], -i) for i, row in enumerate(rows))
            found.append({"id": tests[n][1]["id"], "name": tests[n][1]["name"],
                          "score": round(score, 3), "quote": passages[-i]})
        best = max(found, key=lambda x: x["score"])
        cats.append({**best, "id": c["id"], "name": c["name"]})
        if c["subcategories"]:
            subs += [{**x, "category_id": c["id"], "category_name": c["name"]} for x in found]
    cats.sort(key=lambda x: -x["score"])
    subs.sort(key=lambda x: -x["score"])
    kept = {"categories": [x for x in cats if x["id"] in kept_cats],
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
