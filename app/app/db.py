from datetime import datetime, timezone

from sqlalchemy import (
    JSON,
    Boolean,
    inspect,
    text,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    create_engine,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, sessionmaker

from .config import settings

engine = create_engine(settings.database_url, pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class Batch(Base):
    __tablename__ = "batches"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    recordings: Mapped[list["Recording"]] = relationship(back_populates="batch")


class Recording(Base):
    __tablename__ = "recordings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    batch_id: Mapped[int | None] = mapped_column(ForeignKey("batches.id"), index=True)
    original_filename: Mapped[str] = mapped_column(String(512))
    stored_path: Mapped[str] = mapped_column(String(1024))
    sha256: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    size_bytes: Mapped[int] = mapped_column(Integer)

    # queued -> transcribing -> verifying -> analysing -> done | error
    status: Mapped[str] = mapped_column(String(32), default="queued", index=True)
    error: Mapped[str | None] = mapped_column(Text)

    duration_s: Mapped[float | None] = mapped_column(Float)
    language: Mapped[str | None] = mapped_column(String(8))
    transcript: Mapped[str | None] = mapped_column(Text)  # after dictionary corrections
    segments: Mapped[list | None] = mapped_column(JSON)
    transcript_raw: Mapped[str | None] = mapped_column(Text)  # Whisper output, untouched
    segments_raw: Mapped[list | None] = mapped_column(JSON)
    corrections: Mapped[list | None] = mapped_column(JSON)  # dictionary: [{from,to,type,start}]
    llm_status: Mapped[str | None] = mapped_column(String(16))  # ok|partial|skipped|disabled|error
    llm_model: Mapped[str | None] = mapped_column(String(128))
    llm_changes: Mapped[list | None] = mapped_column(JSON)  # accepted [{from,to,start,segment}]
    llm_rejected: Mapped[list | None] = mapped_column(JSON)  # proposals refused by the guardrails
    llm_message: Mapped[str | None] = mapped_column(Text)
    transcription_model: Mapped[str | None] = mapped_column(String(128))
    transcribed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # analysis
    sentiment: Mapped[str | None] = mapped_column(String(16), index=True)  # negatif|neutre|positif
    appreciation: Mapped[float | None] = mapped_column(Float)  # 1..5 expected stars
    intents: Mapped[list | None] = mapped_column(JSON)  # [{id,name,score}]
    categories: Mapped[list | None] = mapped_column(JSON)  # [{id,name,score}]
    subcategories: Mapped[list | None] = mapped_column(JSON)  # [{id,name,score,category_id,category_name}]
    # {attitude|behavior: {categories: [{id,name,score,quote}], subcategories: [... + category_id,category_name]}}
    axes: Mapped[dict | None] = mapped_column(JSON)
    analysis: Mapped[dict | None] = mapped_column(JSON)  # full raw scores
    analysed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    batch: Mapped[Batch | None] = relationship(back_populates="recordings")


class Term(Base):
    """Business dictionary entry (brand, product, service, technical word)."""

    __tablename__ = "vocabulary"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    term: Mapped[str] = mapped_column(String(255), unique=True)
    kind: Mapped[str] = mapped_column(String(32), default="produit")  # marque|produit|gamme|service|technique
    brand: Mapped[str | None] = mapped_column(String(64), index=True)
    variants: Mapped[list] = mapped_column(JSON, default=list)  # known wrong transcriptions
    prompt: Mapped[bool] = mapped_column(Boolean, default=False)  # send to Whisper as hotword
    correct: Mapped[bool] = mapped_column(Boolean, default=True)  # normalise spelling / fuzzy-match
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    source: Mapped[str | None] = mapped_column(String(512))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Label(Base):
    """Intent, or category / sub-category of the feedback or of a marketing axis (see taxonomy.py)."""

    __tablename__ = "labels"
    __table_args__ = (UniqueConstraint("kind", "key"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(16))  # see taxonomy.KINDS
    key: Mapped[str] = mapped_column(String(64))  # stable id stored on recordings, never changes
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("labels.id"), index=True)  # sub-category -> category
    name: Mapped[str] = mapped_column(String(255))
    hypothesis: Mapped[str] = mapped_column(Text)  # what the NLI model tests against the transcript
    # empty on labels created before descriptions became full sentences (see taxonomy.upgrade_descriptions)
    full_sentence: Mapped[bool | None] = mapped_column(Boolean, default=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)  # inactive: no longer assigned to recordings
    position: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


def init_db() -> None:
    Base.metadata.create_all(engine)
    _add_missing_columns()


def _add_missing_columns() -> None:
    """Tiny forward-only migration: add columns introduced after a table was created."""
    insp = inspect(engine)
    # web and worker start together and may both see the column as missing
    guard = "IF NOT EXISTS " if engine.dialect.name == "postgresql" else ""
    with engine.begin() as conn:
        for table in Base.metadata.sorted_tables:
            if not insp.has_table(table.name):
                continue
            have = {c["name"] for c in insp.get_columns(table.name)}
            for col in table.columns:
                if col.name not in have:
                    ddl = col.type.compile(dialect=engine.dialect)
                    conn.execute(text(f'ALTER TABLE {table.name} ADD COLUMN {guard}"{col.name}" {ddl}'))
