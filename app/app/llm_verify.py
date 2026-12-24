"""Verification layer right after speech-to-text, with a local LLM (Ollama).

The LLM proofreads the transcript segment by segment and fixes speech-recognition errors
only (misheard words, brand / product names, homophones, obvious agreement errors).
It must not rephrase, summarise or add content. Guardrails enforce that:

* the model answers in a strict JSON schema, one entry per segment index;
* a proposal is refused when it differs too much from the original (similarity below
  LLM_MIN_SIMILARITY) or changes the length a lot: the original segment is kept;
* a proposal that adds or removes more than MAX_WORD_GAP words in one place is refused too;
* every accepted / refused change is stored, so reviewers can audit what the LLM did.

If Ollama is unreachable the pipeline continues without verification (status "skipped").
"""
from __future__ import annotations

import difflib
import json
import logging
import re

import httpx
from rapidfuzz import fuzz

from .config import settings
from .db import Term

log = logging.getLogger(__name__)

SYSTEM = """Tu es correcteur de transcriptions automatiques (speech-to-text) d'appels au service client de Thermor, \
fabricant français de chauffe-eau, radiateurs, sèche-serviettes et pompes à chaleur.

Ta seule mission : corriger les ERREURS DE RECONNAISSANCE VOCALE.
- Mots mal entendus ou homophones qui n'ont pas de sens dans le contexte (ex. « terre mort » -> « Thermor »).
- Noms de marques, de produits et de services : utilise l'orthographe exacte de la liste fournie.
- Accords et orthographe manifestement faux, ponctuation minimale si elle aide la lecture.

Interdictions :
- Ne reformule pas, ne résume pas, ne traduis pas, n'ajoute ni ne supprime d'information.
- Garde le style oral : hésitations, répétitions, « euh », phrases incomplètes restent.
- Ne change pas les nombres, dates, noms de personnes ou adresses sauf erreur évidente.
- En cas de doute, laisse le segment exactement tel quel.

Réponds uniquement en JSON : {"segments": [{"i": <index>, "text": "<segment corrigé>"}]}, \
un élément par segment reçu, dans le même ordre."""

SCHEMA = {
    "type": "object",
    "properties": {
        "segments": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"i": {"type": "integer"}, "text": {"type": "string"}},
                "required": ["i", "text"],
            },
        }
    },
    "required": ["segments"],
}


MAX_WORD_GAP = 2  # words one correction may add or remove ("mes contents" -> "mécontent" removes 1)


class LLMUnavailable(Exception):
    pass


def _glossary(terms: list[Term], text: str) -> str:
    """Thermor names + key terms + every dictionary term that (roughly) appears in this text."""
    from .vocabulary import norm

    ntext = norm(text)
    picked = []
    for t in terms:
        if t.brand == "Thermor" or t.prompt or (len(norm(t.term)) >= 4 and norm(t.term) in ntext):
            picked.append(t.term)
    return ", ".join(dict.fromkeys(picked))[:2500]


def _chat(messages: list[dict]) -> str:
    body = {
        "model": settings.llm_model,
        "messages": messages,
        "stream": False,
        "format": SCHEMA,
        "options": {"temperature": 0, "num_ctx": settings.llm_num_ctx},
        "keep_alive": "30m",
    }
    if settings.llm_think in ("true", "false"):
        body["think"] = settings.llm_think == "true"
    try:
        r = httpx.post(f"{settings.ollama_url}/api/chat", json=body, timeout=settings.llm_timeout)
    except httpx.HTTPError as e:
        raise LLMUnavailable(f"Ollama injoignable ({settings.ollama_url}) : {e}") from e
    if r.status_code == 404:
        raise LLMUnavailable(f"Modèle {settings.llm_model} absent : lancez `docker compose run --rm ollama-pull`")
    r.raise_for_status()
    return r.json()["message"]["content"]


def _word_diff(a: str, b: str) -> list[tuple[str, str]]:
    aw, bw = a.split(), b.split()
    out = []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(a=aw, b=bw, autojunk=False).get_opcodes():
        if op != "equal":
            out.append((" ".join(aw[i1:i2]), " ".join(bw[j1:j2])))
    return out


def _accept(orig: str, new: str) -> tuple[bool, str]:
    if not new.strip():
        return False, "vide"
    sim = fuzz.ratio(orig, new)
    if sim < settings.llm_min_similarity:
        return False, f"trop différent ({sim:.0f} %)"
    if len(orig) > 20 and not 0.7 <= len(new) / len(orig) <= 1.4:
        return False, "longueur trop modifiée"
    # In a long segment, a whole clause can go missing while the text stays similar overall
    for before, after in _word_diff(orig, new):
        gap = len(after.split()) - len(before.split())
        if abs(gap) > MAX_WORD_GAP:
            return False, f"{abs(gap)} mots {'ajoutés' if gap > 0 else 'supprimés'} d'affilée"
    return True, ""


def verify(segments: list[dict], terms: list[Term]) -> dict:
    """Returns {segments, status, changes, rejected, message, model}."""
    base = {"segments": segments, "changes": [], "rejected": [], "model": settings.llm_model}
    if not settings.llm_verify:
        return {**base, "status": "disabled", "message": "LLM_VERIFY=0"}
    if not segments:
        return {**base, "status": "ok", "message": "transcription vide"}

    if settings.pipeline_mode == "fake":
        call = _fake_chat
    else:
        call = _chat

    out = [dict(s) for s in segments]
    changes, rejected, failed_chunks = [], [], 0
    size = max(1, settings.llm_chunk_segments)
    glossary = _glossary(terms, " ".join(s["text"] for s in segments))

    for c0 in range(0, len(segments), size):
        chunk = segments[c0:c0 + size]
        context = " ".join(s["text"] for s in segments[max(0, c0 - 2):c0])
        user = (
            f"Vocabulaire Thermor et concurrents (orthographe de référence) :\n{glossary}\n\n"
            + (f"Contexte précédent (ne pas corriger) : {context}\n\n" if context else "")
            + "Segments à vérifier :\n"
            + json.dumps([{"i": c0 + k, "text": s["text"]} for k, s in enumerate(chunk)], ensure_ascii=False)
        )
        try:
            raw = call([{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}])
            proposed = {int(x["i"]): str(x["text"]).strip() for x in json.loads(raw)["segments"]}
        except LLMUnavailable as e:
            return {**base, "status": "skipped", "message": str(e)}
        except (ValueError, KeyError, TypeError, httpx.HTTPError) as e:
            log.warning("LLM chunk %s failed: %s", c0, e)
            failed_chunks += 1
            continue

        for k, seg in enumerate(chunk):
            i = c0 + k
            new = proposed.get(i)
            orig = seg["text"]
            if new is None or new == orig:
                continue
            ok, why = _accept(orig, new)
            if not ok:
                rejected.append({"segment": i, "start": seg.get("start"), "from": orig, "to": new, "reason": why})
                continue
            out[i] = {**seg, "text": new}
            for a, b in _word_diff(orig, new):
                changes.append({"segment": i, "start": seg.get("start"), "from": a, "to": b})

    status = "ok" if not failed_chunks else "partial"
    msg = f"{len(changes)} correction(s), {len(rejected)} proposition(s) refusée(s)"
    if failed_chunks:
        msg += f", {failed_chunks} bloc(s) non vérifié(s)"
    return {"segments": out, "status": status, "changes": changes, "rejected": rejected,
            "message": msg, "model": settings.llm_model}


def health() -> dict:
    if not settings.llm_verify:
        return {"enabled": False, "model": settings.llm_model}
    try:
        r = httpx.get(f"{settings.ollama_url}/api/tags", timeout=5)
        models = [m["name"] for m in r.json().get("models", [])]
        present = any(m == settings.llm_model or m.split(":")[0] == settings.llm_model for m in models)
        return {"enabled": True, "reachable": True, "model": settings.llm_model, "model_present": present}
    except Exception as e:  # noqa: BLE001
        return {"enabled": True, "reachable": False, "model": settings.llm_model, "error": str(e)}


def _fake_chat(messages: list[dict]) -> str:
    """Test stand-in: fixes one homophone, and makes one wild rewrite the guardrails must refuse."""
    segs = json.loads(messages[-1]["content"].split("Segments à vérifier :\n", 1)[1])
    out = []
    for s in segs:
        t = s["text"].replace("mes contents", "mécontent")
        if "Pouvez-vous" in t:
            t = "Le client demande une intervention urgente."
        out.append({"i": s["i"], "text": t})
    return json.dumps({"segments": out}, ensure_ascii=False)
