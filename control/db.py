import json, time, uuid
from typing import Optional
from sqlalchemy import event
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
    status: str = "queued"             # queued | running | done | failed
    n_segments: Optional[int] = None
    cycles: Optional[int] = None
    receipt_key: Optional[str] = None
    journal_key: Optional[str] = None
    created_at: float = Field(default_factory=time.time)
    finished_at: Optional[float] = None
    error: Optional[str] = None

class Task(SQLModel, table=True):
    id: str = Field(primary_key=True)
    job_id: str = Field(index=True)
    kind: str                           # execute | prove | join | finalize
    pool: str
    lo: Optional[int] = None            # segment range this task covers
    hi: Optional[int] = None
    message: str                        # the exact JSON pushed to Redis (without the key)
    status: str = "queued"             # queued | running | done | failed
    attempt: int = 1
    worker_id: Optional[str] = None
    queued_at: float = Field(default_factory=time.time)
    started_at: Optional[float] = None
    ended_at: Optional[float] = None
    lease_deadline: Optional[float] = None
    output_key: Optional[str] = None
    cost_usd: Optional[float] = None

class Worker(SQLModel, table=True):
    id: str = Field(primary_key=True)
    pool: str
    state: str
    task_id: Optional[str] = None
    last_seen: float

class Event(SQLModel, table=True):     # append-only; Talha's dashboard reads this
    id: Optional[int] = Field(default=None, primary_key=True)
    ts: float = Field(default_factory=time.time)
    kind: str                           # placement | task | job | lease | scaling
    job_id: Optional[str] = None
    task_id: Optional[str] = None
    message: str
    data: str = "{}"                   # JSON string

def init_db():
    SQLModel.metadata.create_all(engine)

def log_event(s: Session, kind, message, job_id=None, task_id=None, **data):
    s.add(Event(kind=kind, message=message, job_id=job_id, task_id=task_id, data=json.dumps(data)))
