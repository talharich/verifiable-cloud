import json, time, uuid
from typing import Optional
from sqlalchemy import event, text
from sqlmodel import SQLModel, Field, Session, create_engine, select
from control.config import CFG

# timeout: wait up to 30 s for a lock instead of failing with "database is locked".
engine = create_engine(CFG["db_url"], connect_args={"check_same_thread": False, "timeout": 30})

@event.listens_for(engine, "connect")
def _sqlite_pragmas(dbapi_conn, _):
    # WAL lets the dashboard and status polls read while a worker callback writes.
    # Without it, concurrent requests hit "database is locked" (seen with Python 3.14 in WSL).
    cur = dbapi_conn.cursor()
    cur.execute("PRAGMA journal_mode=WAL")
    cur.execute("PRAGMA busy_timeout=30000")
    cur.close()

def new_id(prefix):
    return f"{prefix}_{uuid.uuid4().hex[:8]}"

class Job(SQLModel, table=True):
    id: str = Field(primary_key=True)
    program: str
    sensitivity: str                    # high | medium | low
    pool: str                           # private | confidential | public
    segment_po2: int = 19
    status: str = "queued"             # queued | running | done | failed | cancelled
    n_segments: Optional[int] = None
    cycles: Optional[int] = None
    receipt_key: Optional[str] = None
    journal_key: Optional[str] = None
    created_at: float = Field(default_factory=time.time)
    finished_at: Optional[float] = None
    error: Optional[str] = None
    dev_mode: Optional[bool] = None     # True if any task reported a dev-mode (FAKE) proof; None = not reported

class Task(SQLModel, table=True):
    id: str = Field(primary_key=True)
    job_id: str = Field(index=True)
    kind: str                           # execute | prove | join | finalize
    pool: str
    lo: Optional[int] = None            # segment range this task covers
    hi: Optional[int] = None
    message: str                        # the exact JSON pushed to Redis (without the key)
    status: str = "queued"             # queued | running | done | failed | cancelled
    attempt: int = 1
    worker_id: Optional[str] = None
    queued_at: float = Field(default_factory=time.time)
    started_at: Optional[float] = None
    ended_at: Optional[float] = None
    lease_deadline: Optional[float] = None
    output_key: Optional[str] = None
    cost_usd: Optional[float] = None
    dev_mode: Optional[bool] = None     # from the task result (contracts addition 9); None = worker did not say

class Worker(SQLModel, table=True):
    id: str = Field(primary_key=True)
    pool: str
    state: str
    task_id: Optional[str] = None
    last_seen: float

class Event(SQLModel, table=True):     # append-only; Talha's dashboard reads this
    id: Optional[int] = Field(default=None, primary_key=True)
    ts: float = Field(default_factory=time.time)
    kind: str                           # placement | task | job | lease | scaling | cancel
    job_id: Optional[str] = None
    task_id: Optional[str] = None
    message: str
    data: str = "{}"                   # JSON string

def init_db():
    SQLModel.metadata.create_all(engine)
    _add_missing_columns()

def _add_missing_columns():
    """create_all() never alters an existing table, so a vc.db made by an older version would lack
    new columns (e.g. dev_mode) and every query would fail. Add any missing column as nullable."""
    with engine.begin() as conn:
        for table in SQLModel.metadata.sorted_tables:
            have = {row[1] for row in conn.execute(text(f'PRAGMA table_info("{table.name}")'))}
            for column in table.columns:
                if column.name not in have:
                    ctype = column.type.compile(dialect=engine.dialect)
                    conn.execute(text(f'ALTER TABLE "{table.name}" ADD COLUMN "{column.name}" {ctype}'))

def log_event(s: Session, kind, message, job_id=None, task_id=None, ts=None, **data):
    """ts: when it happened (Unix seconds); default now. Lets a sender that re-sends later keep the real time."""
    s.add(Event(kind=kind, message=message, job_id=job_id, task_id=task_id, data=json.dumps(data),
                **({"ts": ts} if ts is not None else {})))
