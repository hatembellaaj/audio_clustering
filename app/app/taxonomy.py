"""Intents, feedback categories and sub-categories.

The database is the live copy, edited in the "Administration" tab. config/labels.yml only fills
an empty table on first start; it also holds the thresholds and hypothesis templates.
Labels are read from the database for each analysis, so an edit applies without a restart.
"""
import re
import unicodedata

import yaml
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from .config import settings
from .db import Label, SessionLocal

INTENT, CATEGORY, SUBCATEGORY = "intent", "category", "subcategory"
KINDS = (INTENT, CATEGORY, SUBCATEGORY)


def _file() -> dict:
    with open(settings.labels_file, encoding="utf-8") as f:
        return yaml.safe_load(f)


def slug(name: str) -> str:
    s = unicodedata.normalize("NFKD", name.lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", "_", s).strip("_")[:56] or "libelle"


def unique_key(session, kind: str, name: str) -> str:
    taken = set(session.scalars(select(Label.key).where(Label.kind == kind)))
    base = key = slug(name)
    n = 2
    while key in taken:
        key = f"{base}_{n}"
        n += 1
    return key


def seed_from_yaml() -> int:
    """Fill the table from config/labels.yml if it is empty. Returns the number of labels added."""
    doc = _file()
    with SessionLocal() as s:
        if s.scalar(select(Label.id).limit(1)):
            return 0

        def add(kind: str, item: dict, position: int, parent: Label | None = None) -> Label:
            label = Label(kind=kind, key=item["id"], name=item["name"], hypothesis=item["hypothesis"],
                          position=position, parent_id=parent.id if parent else None)
            s.add(label)
            s.flush()
            return label

        try:
            n = 0
            for i, item in enumerate(doc["intents"]["labels"]):
                add(INTENT, item, i)
                n += 1
            for i, item in enumerate(doc["feedback_categories"]["labels"]):
                category = add(CATEGORY, item, i)
                n += 1
                for j, sub in enumerate(item.get("subcategories") or []):
                    add(SUBCATEGORY, sub, j, category)
                    n += 1
            s.commit()
        except IntegrityError:  # web and worker start together: the other one was faster
            s.rollback()
            return 0
    return n


def all_labels(session) -> list[Label]:
    return list(session.scalars(select(Label).order_by(Label.position, Label.id)))


def load() -> dict:
    """Active labels, in the structure of config/labels.yml."""
    doc = _file()
    with SessionLocal() as s:
        rows = [x for x in all_labels(s) if x.active]

    def items(kind: str, parent_id: int | None = None) -> list[dict]:
        return [{"id": x.key, "name": x.name, "hypothesis": x.hypothesis}
                | ({"subcategories": items(SUBCATEGORY, x.id)} if kind == CATEGORY else {})
                for x in rows if x.kind == kind and x.parent_id == parent_id]

    return {"intents": {**doc["intents"], "labels": items(INTENT)},
            "feedback_categories": {**doc["feedback_categories"], "labels": items(CATEGORY)}}


class Names:
    """Current names of the labels stored on recordings, so that a rename shows everywhere at once.
    Deleted labels keep the name they had when the recording was analysed."""

    def __init__(self, session):
        rows = all_labels(session)
        by_id = {x.id: x for x in rows}
        self._names = {(x.kind, x.key): x.name for x in rows}
        self._parents = {x.key: by_id[x.parent_id].key for x in rows if x.kind == SUBCATEGORY}

    def apply(self, kind: str, items: list[dict] | None) -> list[dict]:
        out = []
        for x in items or []:
            x = {**x, "name": self._names.get((kind, x["id"]), x["name"])}
            if kind == SUBCATEGORY:
                x["category_id"] = self._parents.get(x["id"], x["category_id"])
                x["category_name"] = self._names.get((CATEGORY, x["category_id"]), x["category_name"])
            out.append(x)
        return out
