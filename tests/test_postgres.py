# ABOUTME: Postgres support: engine choice, values SQLite does not check, and the copy from SQLite.
# ABOUTME: Tests that need a server run only when TEST_DATABASE_URL is set.
import os
import sqlite3
from datetime import datetime, timedelta

import pytest
from sqlmodel import Session, SQLModel, create_engine, select

from src import config, database
from src.copy_to_postgres import copy_database
from src.db_models import AppointmentLog, PendingRetire, User, Watch
from src.repositories import BookingSessionRepository, UserRepository

URL = os.environ.get("TEST_DATABASE_URL")
needs_postgres = pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL is not set")

BIG_ID = 7_000_000_000
NOW = datetime(2026, 10, 22, 8, 0, 0, 123456)


@pytest.fixture
def fresh_engine(monkeypatch):
    monkeypatch.setattr(database, "_engine", None)
    monkeypatch.setattr(config, "_config", None)
    yield
    database.close_database()


def test_sqlite_is_used_without_database_url(fresh_engine, monkeypatch, tmp_path):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("DB_FILE", str(tmp_path / "a.db"))
    assert database.get_engine().dialect.name == "sqlite"


def test_database_url_selects_postgres(fresh_engine, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://bot:secret@db/termin_bot")
    engine = database.get_engine()
    assert (engine.dialect.name, engine.driver) == ("postgresql", "psycopg")


def test_password_is_not_logged(fresh_engine, monkeypatch, caplog):
    monkeypatch.setenv("DATABASE_URL", "postgresql://bot:secret@db/termin_bot")
    with caplog.at_level("INFO"):
        database.get_engine()
    assert "secret" not in caplog.text


def test_big_ids_and_long_captcha_tokens_are_stored(db_session):
    UserRepository(db_session).create_user(BIG_ID, "u", "ru")
    db_session.add(
        PendingRetire(
            user_id=BIG_ID, chat_id=BIG_ID, message_id=1, text="t", not_before=NOW
        )
    )
    db_session.add(
        Watch(user_id=BIG_ID, service_id=1, when_kind="asap", alert_chat_id=BIG_ID)
    )
    db_session.commit()
    row = BookingSessionRepository(db_session).create_session(
        BIG_ID, "SELECTING_TIME", 1, 2, "2026-11-01", "t" * 2000, NOW
    )
    assert row.captcha_token == "t" * 2000


@needs_postgres
def test_init_database_twice_keeps_rows(fresh_engine, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", URL)
    SQLModel.metadata.drop_all(database.get_engine())
    database.init_database()
    with database.get_session() as session:
        UserRepository(session).create_user(BIG_ID, "u", "ru")
    database.init_database()
    with database.get_session() as session:
        assert UserRepository(session).get_user(BIG_ID).language == "ru"


@pytest.fixture
def source(tmp_path):
    path = tmp_path / "bot.db"
    engine = create_engine(f"sqlite:///{path}")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(User(user_id=BIG_ID, username="ü", language="ru", ui_version=2))
        session.add(User(user_id=5, language=""))
        session.flush()
        session.add(
            Watch(
                id=110,
                user_id=BIG_ID,
                service_id=1,
                when_kind="asap",
                created_at=NOW,
                alert_chat_id=BIG_ID,
            )
        )
        session.add_all(
            AppointmentLog(
                id=i, found_at=NOW + timedelta(i), service_id=1, office_id=2, data="{}"
            )
            for i in range(1, 2501)
        )
        session.commit()
    engine.dispose()
    return path


@needs_postgres
def test_copy_keeps_rows_and_continues_ids(source, db_engine):
    counts = copy_database(str(source), URL)

    assert counts["users"] == 2
    assert counts["appointment_logs"] == 2500
    assert counts["pending_retires"] == 0
    with Session(db_engine) as session:
        assert session.get(User, BIG_ID).username == "ü"
        assert session.get(Watch, 110).created_at == NOW
        added = Watch(user_id=5, service_id=1, when_kind="asap")
        session.add(added)
        session.commit()
        assert added.id == 111


@needs_postgres
def test_copy_refuses_a_database_with_rows(source, db_engine):
    copy_database(str(source), URL)
    with pytest.raises(RuntimeError, match="is not empty"):
        copy_database(str(source), URL)
    with Session(db_engine) as session:
        assert len(session.exec(select(User)).all()) == 2


@needs_postgres
def test_failed_copy_leaves_nothing(source, db_engine):
    with sqlite3.connect(source) as conn:
        conn.execute("UPDATE watches SET user_id = 999")
    with pytest.raises(Exception, match="foreign key"):
        copy_database(str(source), URL)
    with Session(db_engine) as session:
        assert session.exec(select(User)).all() == []


@needs_postgres
def test_copy_does_not_create_a_missing_source(tmp_path, db_engine):
    with pytest.raises(FileNotFoundError):
        copy_database(str(tmp_path / "nope.db"), URL)
