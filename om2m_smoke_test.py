#!/usr/bin/env python3
"""Phase 2: real OM2M MN notification -> Edge AE -> IN write/read verification."""
import argparse
import json
import queue
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen

def api(method, url, origin, ty=None, body=None):
    headers = {
        "X-M2M-Origin": origin,
        "X-M2M-RI": uuid.uuid4().hex,
        "Accept": "application/json",
    }
    data = None
    if body is not None:
        headers["Content-Type"] = f"application/json;ty={ty}"
        data = json.dumps(body).encode("utf-8")
    req = Request(url, data=data, headers=headers, method=method)
    try:
        with urlopen(req, timeout=15) as res:
            raw = res.read().decode("utf-8", errors="replace")
            rsc = res.headers.get("X-M2M-RSC")
            if rsc and rsc not in ("2000", "2001", "2002", "2004"):
                raise RuntimeError(f"{method} {url}: RSC={rsc}, {raw}")
            print(f"[OK] {method} {url} -> HTTP {res.status}, RSC={rsc}", flush=True)
            return json.loads(raw) if raw.strip() else {}
    except HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"{method} {url}: HTTP {exc.code}, RSC={exc.headers.get('X-M2M-RSC')}, {raw}") from exc

def create(url, origin, resource_type, key, fields):
    return api("POST", url, origin, resource_type, {f"m2m:{key}": fields})

def find_cin(value):
    if isinstance(value, dict):
        for key, child in value.items():
            if key in ("m2m:cin", "cin") and isinstance(child, dict) and "con" in child:
                return child
            found = find_cin(child)
            if found is not None:
                return found
        # Some notification representations contain the resource without a wrapper.
        if "con" in value and (value.get("ty") == 4 or "cnf" in value):
            return value
    elif isinstance(value, list):
        for child in value:
            found = find_cin(child)
            if found is not None:
                return found
    return None

def unpack_content(cin):
    content = cin["con"]
    return json.loads(content) if isinstance(content, str) else content

def run(args):
    events = queue.Queue()
    run_id = uuid.uuid4().hex[:8]
    mn = args.mn.rstrip("/")
    inf = args.in_cse.rstrip("/")
    origin = args.origin
    sim = f"FP_SIM_{run_id}"
    edge = f"FP_EDGE_{run_id}"
    source = f"{mn}/{sim}/telemetry"
    dest = f"{inf}/{edge}/reports"
    mn_ae = f"{mn}/{sim}"
    edge_mn = f"{mn}/{edge}"
    edge_in = f"{inf}/{edge}"
    callback = f"http://{args.nu_host}:{args.port}/notify"

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            if self.path.split("?")[0] != "/notify":
                self.send_error(404)
                return
            raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            try:
                payload = json.loads(raw)
            except (ValueError, UnicodeError):
                print(f"[ERROR] Non-JSON notification: {raw[:1000]!r}", flush=True)
                self.send_error(400)
                return
            print(f"[NOTIFY] {json.dumps(payload, ensure_ascii=False)}", flush=True)
            cin = find_cin(payload)
            if cin is not None:
                events.put(cin)
            self.send_response(200)
            self.send_header("X-M2M-RSC", "2000")
            if self.headers.get("X-M2M-RI"):
                self.send_header("X-M2M-RI", self.headers["X-M2M-RI"])
            self.send_header("Content-Length", "0")
            self.end_headers()
        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("0.0.0.0", args.port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    print(f"[READY] Receiver: {callback}", flush=True)
    print(f"[INFO] Run: {run_id}; creates unique resources, no deletion", flush=True)
    try:
        # Provision as the Lab administrator; the role-specific AE resources
        # are present, but per-AE access control is intentionally not tested.
        create(mn, origin, 2, "ae", {"rn": sim, "api": "N.final.sim", "rr": False})
        create(mn, origin, 2, "ae", {"rn": edge, "api": "N.final.edge", "rr": True, "poa": [callback]})
        create(inf, origin, 2, "ae", {"rn": edge, "api": "N.final.edge", "rr": False})
        create(mn_ae, origin, 3, "cnt", {"rn": "telemetry", "mni": 10})
        create(edge_in, origin, 3, "cnt", {"rn": "reports", "mni": 10})
        create(source, origin, 23, "sub", {"rn": "edge_subscription", "nu": [callback], "enc": {"net": [3]}, "nct": 2})

        sample = {"device_id": "CNC-001", "sequence": 1, "run_id": run_id,
                  "temperature": 91.2, "load": 82.0, "timestamp": time.time()}
        create(source, origin, 4, "cin", {"rn": "sample_001", "cnf": "application/json:0", "con": json.dumps(sample)})
        print("[WAIT] Waiting for actual CIN notification (25 s max)...", flush=True)
        deadline = time.monotonic() + 25
        received = None
        while time.monotonic() < deadline:
            try:
                cin = events.get(timeout=max(0.1, deadline-time.monotonic()))
            except queue.Empty:
                break
            candidate = unpack_content(cin)
            if isinstance(candidate, dict) and candidate.get("run_id") == run_id:
                received = candidate
                break
        if received != sample:
            raise RuntimeError(f"Expected CIN notification not received or content differs: {received!r}")
        print("[OK] Received original sample through MN-CSE notification", flush=True)

        report = {**received, "abnormal": received["temperature"] >= 80.0,
                  "processed_by": edge, "processed_at": time.time()}
        create(dest, origin, 4, "cin", {"rn": "report_001", "cnf": "application/json:0", "con": json.dumps(report)})
        stored = api("GET", f"{dest}/report_001", origin)
        stored_cin = find_cin(stored)
        if stored_cin is None or unpack_content(stored_cin) != report:
            raise RuntimeError(f"IN-CSE readback mismatch: {stored!r}")
        print("[PASS] Simulator -> MN-CSE -> Notification -> Edge -> IN-CSE -> Readback", flush=True)
        print(f"[INFO] IN resource: {dest}/report_001", flush=True)
        print(f"[INFO] Stored report: {json.dumps(report, ensure_ascii=False)}", flush=True)
    finally:
        server.shutdown()
        server.server_close()

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--nu-host", required=True, help="WSL IP reachable from Docker MN-CSE")
    parser.add_argument("--port", type=int, default=9090)
    parser.add_argument("--mn", default="http://127.0.0.1:8282/~/mn-cse/mn-name")
    parser.add_argument("--in-cse", default="http://127.0.0.1:8080/~/in-cse/in-name")
    parser.add_argument("--origin", default="admin:admin")
    try:
        run(parser.parse_args())
    except Exception as exc:
        print(f"[FAIL] {exc}", flush=True)
        raise SystemExit(1)
