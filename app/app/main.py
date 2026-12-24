import csv
import hashlib
import io
import logging
import shutil
import tempfile
import time
import uuid
import zipfile
from collections import Counter
from pathlib import Path, PurePath
from typing import Literal

from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, PlainTextResponse, StreamingResponse
from pydantic import BaseModel, Field
from fastapi.staticfiles import StaticFiles
from sqlalchemy import delete, func, or_, select
from sqlalchemy.exc import OperationalError

import yaml

from . import auth, llm_verify, tasks, taxonomy, vocabulary
from .config import AUDIO_EXTENSIONS, settings
from .db import Batch, Label, Recording, SessionLocal, Term, init_db

logging.basicConfig(level=logging.INFO)
log = logging.getLogger(__name__)

app = FastAPI(title="Thermor – French audio feedback pipeline")
app.add_middleware(auth.AuthMiddleware)
app.include_router(auth.router)
STATIC = Path(__file__).parent / "static"


@app.on_event("startup")
def startup() -> None:
    auth.log_config()
    settings.audio_dir.mkdir(parents=True, exist_ok=True)
    for _ in range(30):
        try:
            init_db()
            break
        except OperationalError:
            time.sleep(2)
    else:
        init_db()
    n = vocabulary.seed_from_yaml()
    if n:
        log.info("Dictionary seeded with %s terms from %s", n, settings.vocabulary_file)
    n = taxonomy.seed_from_yaml()
    if n:
        log.info("%s analysis labels loaded from %s", n, settings.labels_file)
    n = taxonomy.upgrade_descriptions()
    if n:
        log.info("%s label descriptions turned into full sentences", n)


# ---------------------------------------------------------------- helpers
def _serialize(r: Recording, names: taxonomy.Names, full: bool = False) -> dict:
    d = {
        "id": r.id,
        "batch_id": r.batch_id,
        "batch_name": r.batch.name if r.batch else None,
        "filename": r.original_filename,
        "status": r.status,
        "error": r.error,
        "duration_s": r.duration_s,
        "sentiment": r.sentiment,
        "appreciation": r.appreciation,
        "intents": names.apply("intent", r.intents),
        "categories": names.apply("category", r.categories),
        "subcategories": names.apply("subcategory", r.subcategories),
        "axes": names.apply_axes(r.axes),
        "created_at": r.created_at.isoformat() if r.created_at else None,
        "excerpt": (r.transcript or "")[:180],
        "n_corrections": len(r.corrections or []),
        "n_llm_changes": len(r.llm_changes or []),
        "llm_status": r.llm_status,
    }
    if full:
        raw = r.analysis or {}
        d.update(
            transcript=r.transcript,
            segments=r.segments or [],
            language=r.language,
            transcription_model=r.transcription_model,
            transcribed_at=r.transcribed_at.isoformat() if r.transcribed_at else None,
            analysed_at=r.analysed_at.isoformat() if r.analysed_at else None,
            analysis={**raw, "intents": names.apply("intent", raw.get("intents")),
                      "categories": names.apply("category", raw.get("categories")),
                      "subcategories": names.apply("subcategory", raw.get("subcategories")),
                      "axes": names.apply_axes(raw.get("axes"))},
            transcript_raw=r.transcript_raw,
            corrections=r.corrections or [],
            llm_status=r.llm_status,
            llm_model=r.llm_model,
            llm_changes=r.llm_changes or [],
            llm_rejected=r.llm_rejected or [],
            llm_message=r.llm_message,
        )
    return d


def _path(sub: dict) -> str:
    return f"{sub['category_name']} › {sub['name']}"


def _axis_cells(found: dict) -> list[str]:
    """CSV cells of a marketing axis: categories, sub-categories, distinct quotes."""
    cats, subs = found["categories"], found["subcategories"]
    return [" | ".join(c["name"] for c in cats), " | ".join(_path(x) for x in subs),
            " | ".join(dict.fromkeys(x["quote"] for x in [*subs, *cats]))]


def _store(src: io.BufferedIOBase, filename: str) -> tuple[Path, str, int]:
    """Stream to disk while hashing. Returns (path, sha256, size)."""
    ext = PurePath(filename).suffix.lower()
    dest = settings.audio_dir / f"{uuid.uuid4().hex}{ext}"
    h, size = hashlib.sha256(), 0
    limit = settings.max_upload_mb * 1024 * 1024
    with open(dest, "wb") as out:
        while chunk := src.read(1024 * 1024):
            size += len(chunk)
            if size > limit:
                out.close()
                dest.unlink(missing_ok=True)
                raise HTTPException(413, f"{filename}: larger than {settings.max_upload_mb} MB")
            h.update(chunk)
            out.write(chunk)
    return dest, h.hexdigest(), size


def _add_file(session, src, filename: str, batch_id: int | None, report: dict) -> None:
    name = PurePath(filename).name
    if PurePath(name).suffix.lower() not in AUDIO_EXTENSIONS:
        report["skipped"].append({"filename": name, "reason": "unsupported format"})
        return
    path, sha, size = _store(src, name)
    existing = session.scalar(select(Recording).where(Recording.sha256 == sha))
    if existing:
        path.unlink(missing_ok=True)
        report["duplicates"].append({"filename": name, "existing_id": existing.id})
        return
    rec = Recording(original_filename=name, stored_path=str(path), sha256=sha,
                    size_bytes=size, batch_id=batch_id, status="queued")
    session.add(rec)
    session.flush()
    report["created"].append({"id": rec.id, "filename": name})


# ---------------------------------------------------------------- API
@app.get("/health")
def health():
    return {"ok": True, "mode": settings.pipeline_mode}


@app.get("/api/llm")
def llm_health():
    """Is the local LLM (Ollama) reachable and is the model downloaded?"""
    if settings.pipeline_mode == "fake":
        return {"enabled": settings.llm_verify, "reachable": True, "model": "fake", "model_present": True}
    return llm_verify.health()


@app.post("/api/recordings")
def upload(files: list[UploadFile] = File(...), batch_name: str | None = Form(None)):
    """Upload one or many audio files. A .zip of recordings is unpacked."""
    report = {"created": [], "duplicates": [], "skipped": [], "batch_id": None}
    with SessionLocal() as s:
        batch_id = None
        if len(files) > 1 or batch_name or any(f.filename.lower().endswith(".zip") for f in files):
            batch = Batch(name=batch_name or f"Lot du {time.strftime('%d/%m/%Y %H:%M')}")
            s.add(batch)
            s.flush()
            batch_id = batch.id
            report["batch_id"] = batch_id

        for f in files:
            if f.filename.lower().endswith(".zip"):
                with tempfile.TemporaryFile() as tmp:
                    shutil.copyfileobj(f.file, tmp)
                    tmp.seek(0)
                    try:
                        zf = zipfile.ZipFile(tmp)
                    except zipfile.BadZipFile:
                        report["skipped"].append({"filename": f.filename, "reason": "invalid zip"})
                        continue
                    for info in zf.infolist():
                        if info.is_dir() or PurePath(info.filename).name.startswith("."):
                            continue
                        with zf.open(info) as member:
                            _add_file(s, member, info.filename, batch_id, report)
            else:
                _add_file(s, f.file, f.filename, batch_id, report)
        s.commit()

    for c in report["created"]:
        tasks.enqueue(c["id"])
    return report


@app.get("/api/recordings")
def list_recordings(
    status: str | None = None,
    sentiment: str | None = None,
    intent: str | None = None,
    category: str | None = None,
    subcategory: str | None = None,
    attitude: str | None = None,
    attitude_sub: str | None = None,
    behavior: str | None = None,
    behavior_sub: str | None = None,
    batch_id: int | None = None,
    q: str | None = None,
    limit: int = Query(100, le=1000),
    offset: int = 0,
):
    with SessionLocal() as s:
        stmt = select(Recording)
        if status:
            stmt = stmt.where(Recording.status == status)
        if sentiment:
            stmt = stmt.where(Recording.sentiment == sentiment)
        if batch_id:
            stmt = stmt.where(Recording.batch_id == batch_id)
        if q:
            like = f"%{q}%"
            stmt = stmt.where(or_(Recording.transcript.ilike(like),
                                  Recording.original_filename.ilike(like)))
        total = s.scalar(select(func.count()).select_from(stmt.subquery()))
        rows = s.scalars(stmt.order_by(Recording.id.desc())).all()
        # JSON filters done in Python to stay DB-agnostic
        if intent:
            rows = [r for r in rows if any(i["id"] == intent for i in (r.intents or []))]
        if category:
            rows = [r for r in rows if any(c["id"] == category for c in (r.categories or []))]
        if subcategory:
            rows = [r for r in rows if any(c["id"] == subcategory for c in (r.subcategories or []))]
        axis_filters = [("attitude", "categories", attitude), ("attitude", "subcategories", attitude_sub),
                        ("behavior", "categories", behavior), ("behavior", "subcategories", behavior_sub)]
        for axis, level, wanted in axis_filters:
            if wanted:
                rows = [r for r in rows
                        if any(x["id"] == wanted for x in (r.axes or {}).get(axis, {}).get(level, []))]
        if intent or category or subcategory or any(wanted for *_, wanted in axis_filters):
            total = len(rows)
        rows = rows[offset: offset + limit]
        names = taxonomy.Names(s)
        return {"total": total, "items": [_serialize(r, names) for r in rows]}


@app.get("/api/recordings/{rec_id}")
def get_recording(rec_id: int):
    with SessionLocal() as s:
        r = s.get(Recording, rec_id)
        if not r:
            raise HTTPException(404)
        return _serialize(r, taxonomy.Names(s), full=True)


@app.get("/api/recordings/{rec_id}/audio")
def get_audio(rec_id: int):
    with SessionLocal() as s:
        r = s.get(Recording, rec_id)
        if not r:
            raise HTTPException(404)
        return FileResponse(r.stored_path, filename=r.original_filename)


@app.post("/api/recordings/{rec_id}/reprocess")
def reprocess(rec_id: int, step: str = Query("all", pattern="^(all|correction|analysis)$")):
    with SessionLocal() as s:
        r = s.get(Recording, rec_id)
        if not r:
            raise HTTPException(404)
        r.status, r.error = "queued", None
        s.commit()
    tasks.enqueue(rec_id, step)
    return {"queued": rec_id, "step": step}


@app.post("/api/reanalyse")
def reanalyse_all():
    """Re-run analysis (not transcription) on every transcribed recording, e.g. after editing labels."""
    with SessionLocal() as s:
        ids = s.scalars(select(Recording.id).where(Recording.transcript.is_not(None))).all()
        for r in s.scalars(select(Recording).where(Recording.id.in_(ids))):
            r.status = "queued"
        s.commit()
    for i in ids:
        tasks.enqueue(i, "analysis")
    return {"queued": len(ids)}


@app.post("/api/recorrect")
def recorrect_all():
    """Re-apply the dictionary to every stored transcript (no re-transcription), then re-analyse."""
    with SessionLocal() as s:
        recs = list(s.scalars(select(Recording).where(Recording.transcript.is_not(None))))
        for r in recs:
            r.status = "queued"
        s.commit()
        ids = [r.id for r in recs]
    for i in ids:
        tasks.enqueue(i, "correction")
    return {"queued": len(ids)}


@app.delete("/api/recordings/{rec_id}")
def delete_recording(rec_id: int):
    with SessionLocal() as s:
        r = s.get(Recording, rec_id)
        if not r:
            raise HTTPException(404)
        Path(r.stored_path).unlink(missing_ok=True)
        s.delete(r)
        s.commit()
    return {"deleted": rec_id}


@app.get("/api/batches")
def batches():
    with SessionLocal() as s:
        rows = s.execute(
            select(Batch.id, Batch.name, Batch.created_at, func.count(Recording.id))
            .join(Recording, Recording.batch_id == Batch.id, isouter=True)
            .group_by(Batch.id).order_by(Batch.id.desc())
        ).all()
        return [{"id": i, "name": n, "created_at": c.isoformat(), "count": k} for i, n, c, k in rows]


@app.get("/api/labels")
def labels():
    """Labels currently assigned by the analysis (active ones)."""
    return taxonomy.load()


@app.get("/api/stats")
def stats():
    with SessionLocal() as s:
        by_status = dict(s.execute(select(Recording.status, func.count()).group_by(Recording.status)).all())
        by_sent = dict(s.execute(select(Recording.sentiment, func.count())
                                 .where(Recording.sentiment.is_not(None))
                                 .group_by(Recording.sentiment)).all())
        avg = s.scalar(select(func.avg(Recording.appreciation)))
        names = taxonomy.Names(s)
        intents, cats, subs = Counter(), Counter(), Counter()
        axes = {axis: {"categories": Counter(), "subcategories": Counter()} for axis in taxonomy.AXES}
        for ints, cs, ss, ax in s.execute(select(Recording.intents, Recording.categories, Recording.subcategories,
                                                 Recording.axes).where(Recording.status == "done")):
            intents.update(i["name"] for i in names.apply("intent", ints))
            cats.update(c["name"] for c in names.apply("category", cs))
            subs.update(_path(x) for x in names.apply("subcategory", ss))
            for axis, found in names.apply_axes(ax).items():
                axes[axis]["categories"].update(c["name"] for c in found["categories"])
                axes[axis]["subcategories"].update(_path(x) for x in found["subcategories"])
        return {
            "total": sum(by_status.values()),
            "by_status": by_status,
            "by_sentiment": by_sent,
            "avg_appreciation": round(avg, 2) if avg is not None else None,
            "intents": dict(intents.most_common()),
            "categories": dict(cats.most_common()),
            "subcategories": dict(subs.most_common()),
            "axes": {axis: {level: dict(c.most_common()) for level, c in levels.items()}
                     for axis, levels in axes.items()},
        }


@app.get("/api/export.csv")
def export_csv():
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow(["id", "fichier", "lot", "statut", "duree_s", "sentiment", "appreciation_1_5",
                "intentions", "categories", "sous_categories",
                "attitude", "attitude_sous_categories", "attitude_verbatims",
                "comportement", "comportement_sous_categories", "comportement_verbatims", "transcription"])
    with SessionLocal() as s:
        names = taxonomy.Names(s)
        for r in s.scalars(select(Recording).order_by(Recording.id)):
            w.writerow([r.id, r.original_filename, r.batch.name if r.batch else "", r.status,
                        r.duration_s, r.sentiment, r.appreciation,
                        " | ".join(i["name"] for i in names.apply("intent", r.intents)),
                        " | ".join(c["name"] for c in names.apply("category", r.categories)),
                        " | ".join(_path(x) for x in names.apply("subcategory", r.subcategories)),
                        *(cell for found in names.apply_axes(r.axes).values() for cell in _axis_cells(found)),
                        r.transcript or ""])
    data = "﻿" + buf.getvalue()  # BOM so Excel opens accents correctly
    return StreamingResponse(iter([data]), media_type="text/csv; charset=utf-8",
                             headers={"Content-Disposition": "attachment; filename=thermor_feedback.csv"})


# ---------------------------------------------------------------- intents, categories, marketing axes
class LabelIn(BaseModel):
    name: str = Field(max_length=255)
    hypothesis: str = Field("", max_length=500)  # empty = use the name
    active: bool = True
    parent_id: int | None = None  # sub-categories only


class NewLabelIn(LabelIn):
    kind: Literal[taxonomy.KINDS]


def _label(x: Label) -> dict:
    return {"id": x.id, "key": x.key, "kind": x.kind, "parent_id": x.parent_id, "name": x.name,
            "hypothesis": x.hypothesis, "active": x.active}


def _set_label(s, x: Label, body: LabelIn) -> None:
    """Checks the values and copies them to x (not yet added to the session when it is new)."""
    name = " ".join(body.name.split())
    if not name:
        raise HTTPException(400, "Le nom est obligatoire")
    parent_id = None
    if x.kind in taxonomy.PARENT:
        parent = s.get(Label, body.parent_id) if body.parent_id else None
        if not parent or parent.kind != taxonomy.PARENT[x.kind]:
            raise HTTPException(400, "Choisissez la catégorie de cette sous-catégorie")
        parent_id = parent.id
    # Compared in Python: SQLite's lower() ignores accented letters
    for other in taxonomy.all_labels(s):
        if (other.kind, other.parent_id) == (x.kind, parent_id) and other.id != x.id \
                and other.name.lower() == name.lower():
            raise HTTPException(409, f"« {other.name} » existe déjà")
    x.name, x.parent_id, x.active = name, parent_id, body.active
    x.hypothesis = " ".join(body.hypothesis.split()) or name


@app.get("/api/admin/labels")
def list_labels():
    """Every label, inactive ones included, with the number of recordings that carry it."""
    with SessionLocal() as s:
        used = Counter()
        for ints, cats, subs, axes in s.execute(select(Recording.intents, Recording.categories,
                                                       Recording.subcategories, Recording.axes)):
            lists = {"intent": ints, "category": cats, "subcategory": subs}
            for axis, found in (axes or {}).items():
                lists |= {axis: found["categories"], taxonomy.CHILD[axis]: found["subcategories"]}
            for kind, items in lists.items():
                used.update((kind, i["id"]) for i in items or [])
        return [{**_label(x), "recordings": used[x.kind, x.key]} for x in taxonomy.all_labels(s)]


@app.post("/api/admin/labels")
def create_label(body: NewLabelIn):
    with SessionLocal() as s:
        x = Label(kind=body.kind)
        _set_label(s, x, body)
        x.key = taxonomy.unique_key(s, x.kind, x.name)
        x.position = (s.scalar(select(func.max(Label.position)).where(Label.kind == x.kind)) or 0) + 1
        s.add(x)
        s.commit()
        return _label(x)


@app.put("/api/admin/labels/{label_id}")
def update_label(label_id: int, body: LabelIn):
    with SessionLocal() as s:
        x = s.get(Label, label_id)
        if not x:
            raise HTTPException(404, "Cet élément n'existe plus")
        _set_label(s, x, body)
        s.commit()
        return _label(x)


@app.delete("/api/admin/labels/{label_id}")
def delete_label(label_id: int):
    """Deletes a label; a category goes with its sub-categories. Recordings keep it until re-analysed."""
    with SessionLocal() as s:
        x = s.get(Label, label_id)
        if not x:
            raise HTTPException(404, "Cet élément n'existe plus")
        s.execute(delete(Label).where(Label.parent_id == label_id))
        s.delete(x)
        s.commit()
    return {"deleted": label_id}


# ---------------------------------------------------------------- dictionary
class TermIn(BaseModel):
    term: str
    kind: str = "produit"
    brand: str | None = None
    variants: list[str] = []
    prompt: bool = False
    correct: bool = True
    active: bool = True
    source: str | None = None


def _term(t: Term) -> dict:
    return {"id": t.id, "term": t.term, "kind": t.kind, "brand": t.brand, "variants": t.variants or [],
            "prompt": t.prompt, "correct": t.correct, "active": t.active, "source": t.source}


def _clean_variants(v: list[str]) -> list[str]:
    seen, out = set(), []
    for x in v:
        x = x.strip()
        if x and vocabulary.norm(x) and vocabulary.norm(x) not in seen:
            seen.add(vocabulary.norm(x))
            out.append(x)
    return out


@app.get("/api/vocabulary")
def list_terms(q: str | None = None, brand: str | None = None, kind: str | None = None):
    with SessionLocal() as s:
        stmt = select(Term).order_by(Term.brand != "Thermor", Term.brand, Term.kind, Term.term)
        if brand:
            stmt = stmt.where(Term.brand == brand)
        if kind:
            stmt = stmt.where(Term.kind == kind)
        rows = [_term(t) for t in s.scalars(stmt)]
    if q:
        nq = vocabulary.norm(q)
        rows = [r for r in rows if nq in vocabulary.norm(r["term"]) or any(nq in vocabulary.norm(v) for v in r["variants"])]
    return rows


@app.post("/api/vocabulary")
def create_term(body: TermIn):
    with SessionLocal() as s:
        if s.scalar(select(Term).where(func.lower(Term.term) == body.term.strip().lower())):
            raise HTTPException(409, "Ce terme existe déjà")
        t = Term(**{**body.model_dump(), "term": body.term.strip(), "variants": _clean_variants(body.variants)})
        s.add(t)
        s.commit()
        return _term(t)


@app.put("/api/vocabulary/{term_id}")
def update_term(term_id: int, body: TermIn):
    with SessionLocal() as s:
        t = s.get(Term, term_id)
        if not t:
            raise HTTPException(404)
        for k, v in body.model_dump().items():
            setattr(t, k, v)
        t.term = body.term.strip()
        t.variants = _clean_variants(body.variants)
        s.commit()
        return _term(t)


class VariantIn(BaseModel):
    variant: str


@app.post("/api/vocabulary/{term_id}/variants")
def add_variant(term_id: int, body: VariantIn):
    """Quick add from a transcript: 'this wrong text should become that term'."""
    with SessionLocal() as s:
        t = s.get(Term, term_id)
        if not t:
            raise HTTPException(404)
        t.variants = _clean_variants([*(t.variants or []), body.variant])
        s.commit()
        return _term(t)


@app.delete("/api/vocabulary/{term_id}")
def delete_term(term_id: int):
    with SessionLocal() as s:
        t = s.get(Term, term_id)
        if not t:
            raise HTTPException(404)
        s.delete(t)
        s.commit()
    return {"deleted": term_id}


class TestIn(BaseModel):
    text: str


@app.post("/api/vocabulary/test")
def test_dictionary(body: TestIn):
    text_out, changes = vocabulary.build_matcher().correct(body.text)
    return {"text": text_out, "corrections": changes}


@app.get("/api/vocabulary/hotwords")
def preview_hotwords():
    return {"enabled": settings.use_hotwords, "hotwords": vocabulary.hotwords()}


@app.post("/api/vocabulary/import")
def import_yaml():
    """Merge terms from config/vocabulary.yml that are not yet in the database (e.g. after running tools/build_vocabulary.py)."""
    return {"added": vocabulary.seed_from_yaml(force=True)}


@app.get("/api/vocabulary/export.yml")
def export_yaml():
    with SessionLocal() as s:
        terms = [{k: v for k, v in _term(t).items() if k != "id" and v not in (None, [])}
                 for t in s.scalars(select(Term).order_by(Term.id))]
    return PlainTextResponse(yaml.safe_dump({"terms": terms}, allow_unicode=True, sort_keys=False),
                             media_type="text/yaml",
                             headers={"Content-Disposition": "attachment; filename=vocabulary.yml"})


app.mount("/", StaticFiles(directory=STATIC, html=True), name="static")
