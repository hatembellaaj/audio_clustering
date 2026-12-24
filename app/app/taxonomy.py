"""Intents, feedback categories and marketing axes (attitude, behavior), with their sub-categories.

The database is the live copy, edited in the "Administration" tab. config/labels.yml only fills
the lists that are empty when the app starts; it also holds the thresholds.
Labels are read from the database for each analysis, so an edit applies without a restart.
"""
import re
import unicodedata
from pathlib import Path

import yaml
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from .config import settings
from .db import Label, SessionLocal

INTENT, CATEGORY, SUBCATEGORY = "intent", "category", "subcategory"
AXES = ("attitude", "behavior")  # marketing axes: kind of their categories, and section of labels.yml
CHILD = {CATEGORY: SUBCATEGORY, **{axis: f"{axis}_sub" for axis in AXES}}  # category kind -> sub-category kind
PARENT = {child: parent for parent, child in CHILD.items()}
KINDS = (INTENT, *CHILD, *PARENT)
SECTIONS = {INTENT: "intents", CATEGORY: "feedback_categories", **{axis: axis for axis in AXES}}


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
    """Fill the empty lists from config/labels.yml. Returns the number of labels added.

    Intents and feedback categories count as one list, each marketing axis as another: an axis
    added by an update is filled without touching the lists already in use."""
    doc = _file()
    with SessionLocal() as s:
        present = set(s.scalars(select(Label.kind).distinct()))
        groups = [(INTENT, CATEGORY), *((axis,) for axis in AXES)]
        missing = [kind for group in groups if not present.intersection(group) for kind in group]

        def add(kind: str, item: dict, position: int, parent: Label | None = None) -> Label:
            label = Label(kind=kind, key=item["id"], name=item["name"], hypothesis=item["hypothesis"],
                          position=position, parent_id=parent.id if parent else None)
            s.add(label)
            s.flush()
            return label

        try:
            n = 0
            for kind in missing:
                for i, item in enumerate(doc.get(SECTIONS[kind], {}).get("labels") or []):
                    label = add(kind, item, i)
                    n += 1
                    for j, sub in enumerate(item.get("subcategories") or []):
                        add(CHILD[kind], sub, j, label)
                        n += 1
            s.commit()
        except IntegrityError:  # web and worker start together: the other one was faster
            s.rollback()
            return 0
    return n


def upgrade_descriptions() -> int:
    """Bring the descriptions of older databases up to date.

    Default ones become the current default, so a better wording reaches existing installations.
    In the oldest databases, descriptions were not full sentences ("une fuite d'eau"): edited ones are
    kept, inside the sentence that was previously built around them at each analysis.
    Returns the number of labels changed."""
    around = {INTENT: "Le client appelle pour {}.", CATEGORY: "Ce retour concerne {}.",
              SUBCATEGORY: "Ce retour concerne {}."}
    doc = _file()
    current = {INTENT: {x["id"]: x["hypothesis"] for x in doc["intents"]["labels"]},
               CATEGORY: {x["id"]: x["hypothesis"] for x in doc["feedback_categories"]["labels"]},
               **{child: {x["id"]: x["hypothesis"] for c in doc.get(SECTIONS[parent], {}).get("labels") or []
                          for x in c.get("subcategories") or []} for parent, child in CHILD.items()}}
    with open(Path(__file__).parent / "former_descriptions.yml", encoding="utf-8") as f:
        former = yaml.safe_load(f)
    with SessionLocal() as s:
        n = 0
        for x in s.scalars(select(Label)):
            if x.full_sentence and x.hypothesis != former.get(x.kind, {}).get(x.key):
                continue
            n += 1
            if x.kind in current:
                if x.hypothesis == former.get(x.kind, {}).get(x.key) and x.key in current[x.kind]:
                    x.hypothesis = current[x.kind][x.key]
                elif x.kind in around:
                    x.hypothesis = around[x.kind].replace("{}", x.hypothesis)
            x.full_sentence = True
        s.commit()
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
                | ({"subcategories": items(CHILD[kind], x.id)} if kind in CHILD else {})
                for x in rows if x.kind == kind and x.parent_id == parent_id]

    return {section: {**doc.get(section, {}), "labels": items(kind)} for kind, section in SECTIONS.items()}


class Names:
    """Current names of the labels stored on recordings, so that a rename shows everywhere at once.
    Deleted labels keep the name they had when the recording was analysed."""

    def __init__(self, session):
        rows = all_labels(session)
        by_id = {x.id: x for x in rows}
        self._names = {(x.kind, x.key): x.name for x in rows}
        self._parents = {(x.kind, x.key): by_id[x.parent_id].key for x in rows if x.kind in PARENT}

    def apply(self, kind: str, items: list[dict] | None) -> list[dict]:
        out = []
        for x in items or []:
            x = {**x, "name": self._names.get((kind, x["id"]), x["name"])}
            if kind in PARENT:
                x["category_id"] = self._parents.get((kind, x["id"]), x["category_id"])
                x["category_name"] = self._names.get((PARENT[kind], x["category_id"]), x["category_name"])
            out.append(x)
        return out

    def apply_axes(self, axes: dict | None) -> dict:
        axes = axes or {}  # recordings analysed before the axes existed
        return {axis: {"categories": self.apply(axis, axes.get(axis, {}).get("categories")),
                       "subcategories": self.apply(CHILD[axis], axes.get(axis, {}).get("subcategories"))}
                for axis in AXES}
