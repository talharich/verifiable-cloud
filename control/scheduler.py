"""Privacy-aware placement: a job may move UP to a safer pool, never down."""
from control.config import CFG

def saturated(p):
    return p["queue"] >= CFG["saturated_queue_per_worker"] * max(p["workers"], 1)

def place(sensitivity, state, mode):
    """state = {pool: {"queue": int, "workers": int, "idle": int}} from infra.cluster_state().
    Returns (pool, reason). The reason goes into the events table and the dashboard."""
    if mode == "all_public":
        return "public", "experiment mode all_public (ignores sensitivity)"
    if mode == "all_private":
        return "private", "experiment mode all_private"
    if sensitivity == "high":
        return "private", "high never leaves private"
    if sensitivity == "medium":
        c, pv = state["confidential"], state["private"]
        if saturated(c) and pv["idle"] > 0:
            return "private", f"confidential saturated (queue {c['queue']}, {c['workers']} workers) and private idle: upgraded"
        return "confidential", "medium default: confidential VM (encrypted memory)"
    pub = state["public"]               # low
    if pub["queue"] >= CFG["long_public_queue"]:
        for p in ("confidential", "private"):
            if state[p]["idle"] > 0:
                return p, f"public queue {pub['queue']} is long and {p} is idle: upgraded"
    return "public", "low default: Spot pool"
