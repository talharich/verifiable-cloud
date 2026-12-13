"""Test config: a throwaway SQLite file, blob folder and Redis database 15, set before any control module
is imported (control.config reads VC_CONFIG at import). The DB starts with OLD-schema tables (no dev_mode
columns), as a vc.db from before the column existed would, so the API tests also prove the migration."""
import os, sqlite3, tempfile
import yaml

_tmp = tempfile.mkdtemp(prefix="vc-test-")
_db = os.path.join(_tmp, "vc.db")
_cfg = yaml.safe_load(open(os.path.join(os.path.dirname(__file__), "..", "config.yaml")))
_cfg.update({"db_url": f"sqlite:///{_db}", "blob_backend": "local", "blob_dir": os.path.join(_tmp, "blobs"),
             "redis_url": os.environ.get("VC_TEST_REDIS_URL", "redis://localhost:6379/15"),
             "api_url": "http://testserver",
             "watchdog": False})        # tests call leases.check_once() with their own clock
with open(os.path.join(_tmp, "config.yaml"), "w") as f:
    yaml.safe_dump(_cfg, f)
os.environ["VC_CONFIG"] = os.path.join(_tmp, "config.yaml")
for _v in ("VC_API_URL", "VC_REDIS_URL"):   # the test config must win
    os.environ.pop(_v, None)

# Old schema: job and task exactly as before dev_mode was added.
_con = sqlite3.connect(_db)
_con.executescript("""
CREATE TABLE job (id VARCHAR PRIMARY KEY, program VARCHAR NOT NULL, sensitivity VARCHAR NOT NULL,
  pool VARCHAR NOT NULL, segment_po2 INTEGER NOT NULL, status VARCHAR NOT NULL, n_segments INTEGER,
  cycles INTEGER, receipt_key VARCHAR, journal_key VARCHAR, created_at FLOAT NOT NULL, finished_at FLOAT,
  error VARCHAR);
CREATE TABLE task (id VARCHAR PRIMARY KEY, job_id VARCHAR NOT NULL, kind VARCHAR NOT NULL, pool VARCHAR NOT NULL,
  lo INTEGER, hi INTEGER, message VARCHAR NOT NULL, status VARCHAR NOT NULL, attempt INTEGER NOT NULL,
  worker_id VARCHAR, queued_at FLOAT NOT NULL, started_at FLOAT, ended_at FLOAT, lease_deadline FLOAT,
  output_key VARCHAR, cost_usd FLOAT);
""")
_con.close()
