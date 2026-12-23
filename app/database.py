import os
from pathlib import Path
from sqlalchemy import create_engine
from sqlalchemy.orm import declarative_base, sessionmaker
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
# Load local settings before reading LIBRIX_DATABASE_URL. Render-provided
# environment variables take precedence over values in the local .env file.
load_dotenv(BASE_DIR / ".env")

DATABASE_URL = os.getenv("LIBRIX_DATABASE_URL", "").strip()
# Never silently fall back to local SQLite in production. Render local filesystems
# are not a reliable persistent database and can split catalogue data across instances.
if os.getenv("LIBRIX_ENV", "").lower() == "production" and not DATABASE_URL:
    raise RuntimeError("LIBRIX_DATABASE_URL is missing. Configure the production PostgreSQL database URL.")
if not DATABASE_URL:
    DATABASE_URL = f"sqlite:///{BASE_DIR / 'librix.db'}"
# Neon commonly supplies postgresql:// URLs. Use psycopg 3 explicitly so the
# deployment has a predictable driver rather than relying on psycopg2.
if DATABASE_URL.startswith("postgres://"):
    DATABASE_URL = "postgresql+psycopg://" + DATABASE_URL[len("postgres://"):]
elif DATABASE_URL.startswith("postgresql://"):
    DATABASE_URL = "postgresql+psycopg://" + DATABASE_URL[len("postgresql://"):]

connect_args = {"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {}
engine = create_engine(DATABASE_URL, connect_args=connect_args, pool_pre_ping=True, future=True)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)
Base = declarative_base()

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
