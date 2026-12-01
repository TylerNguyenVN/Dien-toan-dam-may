from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import sessionmaker, declarative_base
from backend.app.config import settings

connect_args = {}
if settings.DATABASE_URL.startswith("sqlite"):
    connect_args = {"check_same_thread": False}

engine = create_engine(
    settings.DATABASE_URL,
    connect_args=connect_args,
    pool_pre_ping=True
)

if settings.DATABASE_URL.startswith("sqlite"):
    @event.listens_for(engine, "connect")
    def set_sqlite_pragma(dbapi_connection, connection_record):
        try:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON;")
            cursor.close()
        except Exception:
            pass

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


def ensure_schema() -> None:
    """Create tables and apply safe additive migrations for local SQLite databases."""
    Base.metadata.create_all(bind=engine)
    if settings.DATABASE_URL.startswith("sqlite"):
        with engine.begin() as conn:
            cols = {
                row[1]
                for row in conn.execute(text("PRAGMA table_info(ingestion_jobs);")).fetchall()
            }
            if cols:
                if "attempt_count" not in cols:
                    conn.execute(text("ALTER TABLE ingestion_jobs ADD COLUMN attempt_count INTEGER NOT NULL DEFAULT 0;"))
                if "dedup_key" not in cols:
                    conn.execute(text("ALTER TABLE ingestion_jobs ADD COLUMN dedup_key VARCHAR(128);"))
                if "created_at" not in cols:
                    conn.execute(text("ALTER TABLE ingestion_jobs ADD COLUMN created_at DATETIME;"))
                    conn.execute(text("UPDATE ingestion_jobs SET created_at = CURRENT_TIMESTAMP WHERE created_at IS NULL;"))


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
