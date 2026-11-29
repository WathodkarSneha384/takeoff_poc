from __future__ import annotations

from collections.abc import Iterator

from sqlmodel import Session, SQLModel, create_engine

from app.config import settings

settings.ensure_dirs()
engine = create_engine(settings.db_url, connect_args={"check_same_thread": False})


def init_db() -> None:
    from app import models  # noqa: F401  (register tables)

    SQLModel.metadata.create_all(engine)
    _add_missing_columns()


def _add_missing_columns() -> None:
    """New fields on an existing table (SQLite): add the columns, keep the data."""
    from sqlalchemy import inspect, text
    insp = inspect(engine)
    with engine.begin() as con:
        for table in SQLModel.metadata.sorted_tables:
            if not insp.has_table(table.name):
                continue
            have = {c["name"] for c in insp.get_columns(table.name)}
            for col in table.columns:
                if col.name in have:
                    continue
                typ = col.type.compile(dialect=engine.dialect)
                default = col.default.arg if col.default is not None and not callable(col.default.arg) else None
                dflt = "" if default is None else (f" DEFAULT {int(default)}" if isinstance(default, bool)
                                                   else f" DEFAULT {default}" if isinstance(default, (int, float))
                                                   else " DEFAULT '" + str(default).replace("'", "''") + "'")
                con.execute(text(f'ALTER TABLE "{table.name}" ADD COLUMN "{col.name}" {typ}{dflt}'))


def get_session() -> Iterator[Session]:
    with Session(engine) as session:
        yield session
