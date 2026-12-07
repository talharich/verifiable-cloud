"""Tiny mock control plane: logs every POST /tasks/{task_id}/done it receives.

Usage: python3 -I mock_control.py <port> <jsonl log file>
Each received result is printed and appended as one JSON line to the log file.
Anything else gets 404. Stdlib only.
"""
import json
import re
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 18080
LOG = sys.argv[2] if len(sys.argv) > 2 else "mock_control.jsonl"
DONE = re.compile(r"^/tasks/([^/]+)/done$")


class H(BaseHTTPRequestHandler):
    def do_POST(self):
        m = DONE.match(self.path)
        body = self.rfile.read(int(self.headers.get("Content-Length", 0) or 0))
        if not m:
            self.send_response(404); self.end_headers(); return
        try:
            data = json.loads(body)
        except json.JSONDecodeError:
            self.send_response(400); self.end_headers(); return
        data["_path_task_id"] = m.group(1)
        data["_received_at"] = time.time()
        with open(LOG, "a") as f:
            f.write(json.dumps(data) + "\n")
        print(f"[mock] {self.path} status={data.get('status')} output={data.get('output_key')} err={data.get('error')}", flush=True)
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"ok":true}')

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    print(f"[mock] control plane on 127.0.0.1:{PORT}, logging to {LOG}", flush=True)
    ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
