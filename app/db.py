from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from .config import settings

engine = create_engine(settings.database_url, pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def get_db():
    """A session for one request. It only takes a connection when first used.

    Rule: dependencies don't touch the database, only the endpoint does. Each
    sync dependency and the endpoint run as separate steps in the thread pool.
    A dependency that ran a query would hold a pooled connection while the
    request waits for a thread for its next step, and under load all threads
    can end up waiting for connections held that way: the app stops answering.
    """
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
