#!/usr/bin/env python3
"""Phase 4 pilot: paced oneM2M reporting strategies (Python standard library only)."""
import argparse
import csv
import json
import math
import queue
import random
import statistics
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

THRESHOLD = 80.0
STRATEGIES = ("full", "periodic", "hybrid")
VERSION = "2.0-pilot"


def request(method, url, origin, ty=None, body=None):
    data = json.dumps(body, separators=(",", ":")).encode() if body is not None else None
    headers = {"X-M2M-Origin": origin, "X-M2M-RI": uuid.uuid4().hex,
               "Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = f"application/json;ty={ty}"
    try:
        with urlopen(Request(url, data, headers, method=method), timeout=15) as res:
            raw = res.read()
            rsc = res.headers.get("X-M2M-RSC")
            if rsc and rsc not in ("2000", "2001", "2002", "2004"):
                raise RuntimeError(f"RSC={rsc}: {raw[:300]!r}")
            return (json.loads(raw) if raw.strip() else {}), len(data or b"")
    except HTTPError as e:
        raise RuntimeError(f"{method} {url}: HTTP {e.code} RSC={e.headers.get('X-M2M-RSC')} {e.read()[:350]!r}") from e
    except (TimeoutError, URLError, OSError) as e:
        raise RuntimeError(f"{method} {url}: {type(e).__name__}: {e}") from e


def create(url, origin, ty, kind, fields):
    return request("POST", url, origin, ty, {f"m2m:{kind}": fields})


def find_cin(x):
    if isinstance(x, dict):
        if "con" in x and (x.get("ty") == 4 or "cnf" in x):
            return x
        for k, v in x.items():
            if k in ("m2m:cin", "cin") and isinstance(v, dict) and "con" in v:
                return v
            hit = find_cin(v)
            if hit is not None:
                return hit
    elif isinstance(x, list):
        for v in x:
            hit = find_cin(v)
            if hit is not None:
                return hit
    return None


def workload(devices, ticks, window_ticks, seed):
    """Same values and event episodes for every strategy; no ground-truth IDs in CIN."""
    rng = random.Random(seed)
    trace = {}
    event_for_sample = {}
    event_starts = {}
    for i in range(devices):
        device = f"CNC-{i+1:03d}"
        for n in range(ticks):
            window, position = divmod(n, window_ticks)
            # One episode per selected window; alternate transient and sustained.
            active_window = window in (0, 1) or window % 4 == 1
            onset = min(2 + i % 3, max(0, window_ticks - 3))
            span = 1 if window % 2 == 0 else min(3, window_ticks - onset)
            abnormal = active_window and onset <= position < onset + span
            temperature = round(rng.uniform(88, 97) if abnormal else rng.uniform(40, 55), 2)
            sample = {"device_id": device, "sequence": n, "temperature": temperature,
                      "load": round(rng.uniform(65, 95) if abnormal else rng.uniform(30, 70), 2)}
            trace[(device, n)] = sample
            if abnormal:
                event = f"{device}:W{window}"
                event_for_sample[(device, n)] = event
                event_starts.setdefault(event, n)
    return trace, event_for_sample, event_starts


def receiver(inbox, port):
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            if self.path.split("?")[0] != "/notify":
                self.send_error(404)
                return
            try:
                obj = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))))
                cin = find_cin(obj)
                if cin is not None:
                    value = cin["con"]
                    inbox.put((time.monotonic(), json.loads(value) if isinstance(value, str) else value))
                else:
                    sgn = obj.get("m2m:sgn", {}) if isinstance(obj, dict) else {}
                    if sgn.get("m2m:vrq", sgn.get("vrq", False)):
                        print(f"[VERIFY] callback accepted on port {port}", flush=True)
            except (ValueError, TypeError, KeyError) as e:
                print(f"[CALLBACK ERROR] {e}", flush=True)
                self.send_error(400)
                return
            self.send_response(200)
            self.send_header("X-M2M-RSC", "2000")
            if self.headers.get("X-M2M-RI"):
                self.send_header("X-M2M-RI", self.headers["X-M2M-RI"])
            self.send_header("Content-Length", "0")
            self.end_headers()
        def log_message(self, *_):
            pass
    class CallbackServer(ThreadingHTTPServer):
        request_queue_size = 128
        daemon_threads = True
    server = CallbackServer(("0.0.0.0", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def percentile(values, p):
    if not values:
        return None
    return round(sorted(values)[max(0, math.ceil(p * len(values)) - 1)], 6)


def csv_write(path, rows):
    if not rows:
        return
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def run(args, strategy, inbox, root):
    run_id = uuid.uuid4().hex[:8]
    mn, inf = args.mn.rstrip("/"), args.in_cse.rstrip("/")
    origin = args.origin
    ticks = round(args.duration / args.interval)
    window_ticks = round(args.window / args.interval)
    trace, event_for_sample, event_starts = workload(args.devices, ticks, window_ticks, args.seed)
    names = sorted({device for device, _ in trace})
    offsets = {device: i * args.spread * args.interval / len(names)
               for i, device in enumerate(names)}
    schedule = [(n*args.interval+offsets[device], device, n)
                for n in range(ticks) for device in names]
    edge = f"FP_EDGE_{strategy}_{run_id}"
    callback = f"http://{args.nu_host}:{args.port}/notify"
    dest = f"{inf}/{edge}/reports"
    sources = {}
    print(f"\n[SETUP] {strategy.upper()} | {args.devices} devices | run={run_id} | callback={callback}", flush=True)
    create(mn, origin, 2, "ae", {"rn": edge, "api": "N.final.edge", "rr": True, "poa": [callback]})
    create(inf, origin, 2, "ae", {"rn": edge, "api": "N.final.edge", "rr": False})
    create(f"{inf}/{edge}", origin, 3, "cnt", {"rn": "reports", "mni": max(10, args.devices*ticks*2)})
    for device in names:
        print(f"[PROVISION] {device}: AE / CNT / SUB", flush=True)
        rn = f"FP_{device.replace('-', '_')}_{run_id}"
        create(mn, origin, 2, "ae", {"rn": rn, "api": "N.final.sim", "rr": False})
        ae = f"{mn}/{rn}"
        create(ae, origin, 3, "cnt", {"rn": "telemetry", "mni": max(10, ticks)})
        sources[device] = f"{ae}/telemetry"
        create(sources[device], origin, 23, "sub", {"rn": "edge_subscription",
               "nu": [callback], "enc": {"net": [3]}, "nct": 2})
    print(f"[READY] {len(sources)} device AEs, subscriptions, central reports", flush=True)

    source_jobs, report_jobs = [], []
    received, bins, closed = set(), {}, set()
    notification_times = {}
    duplicates = late = invalid = 0
    report_no = 0
    start = time.monotonic()
    start_wall = time.time()
    total_windows = math.ceil(ticks / window_ticks)

    def raw_send(sample):
        scheduled = sample["sequence"]*args.interval + offsets[sample["device_id"]]
        began = time.monotonic()-start
        try:
            _, size = create(sources[sample["device_id"]], origin, 4, "cin", {
                "rn": f"s_{sample['sequence']:06d}", "cnf": "application/json:0",
                "con": json.dumps(sample, separators=(",", ":"))})
            return {"device_id": sample["device_id"], "sequence": sample["sequence"],
                    "ok": True, "error": "", "body_bytes": size,
                    "scheduled_s": scheduled, "started_s": began, "completed_s": time.monotonic()-start,
                    "dispatch_lag_s": max(0, began-scheduled)}
        except Exception as e:
            return {"device_id": sample["device_id"], "sequence": sample["sequence"],
                    "ok": False, "error": str(e), "body_bytes": 0,
                    "scheduled_s": scheduled, "started_s": began, "completed_s": time.monotonic()-start,
                    "dispatch_lag_s": max(0, began-scheduled)}

    def report_send(report, rn, match_event):
        fields = {"rn": rn, "cnf": "application/json:0",
                  "con": json.dumps(report, separators=(",", ":"))}
        body_size = len(json.dumps({"m2m:cin": fields}, separators=(",", ":")).encode())
        try:
            _, size = create(dest, origin, 4, "cin", fields)
            return {"report_id": rn, "device_id": report["device_id"], "kind": report["kind"],
                    "window": report["window"], "matched_event": match_event or "",
                    "ok": True, "completed_s": time.monotonic()-start,
                    "body_bytes": size, "error": ""}
        except Exception as e:
            return {"report_id": rn, "device_id": report["device_id"], "kind": report["kind"],
                    "window": report["window"], "matched_event": match_event or "",
                    "ok": False, "completed_s": time.monotonic()-start,
                    "body_bytes": body_size, "error": str(e)}

    with ThreadPoolExecutor(max_workers=args.source_workers) as source_pool, ThreadPoolExecutor(max_workers=args.edge_workers) as edge_pool:
        def report(value, event=None):
            nonlocal report_no
            report_no += 1
            rn = f"r_{report_no:07d}"
            report_jobs.append(edge_pool.submit(report_send, value, rn, event))
            if args.verbose and value["kind"] == "alert":
                print(f"[ALERT] {value['device_id']} seq={value['sequence']} -> IN-CSE", flush=True)

        def handle(message):
            nonlocal duplicates, late, invalid
            arrived, sample = message
            if not isinstance(sample, dict) or sample.get("run_id") != run_id:
                return
            key = (sample.get("device_id"), sample.get("sequence"))
            if key not in trace or any(sample.get(k) != v for k, v in trace[key].items()):
                invalid += 1
                return
            if key in received:
                duplicates += 1
                return
            received.add(key)
            notification_times[key] = arrived-start
            device, n = key
            window = n // window_ticks
            abnormal = sample["temperature"] >= THRESHOLD
            if strategy == "full" or (strategy == "hybrid" and abnormal):
                kind = "raw" if strategy == "full" else "alert"
                report({**sample, "kind": kind, "window": window,
                        "abnormal": abnormal}, event_for_sample.get(key) if abnormal else None)
            if strategy != "full":
                if window in closed or arrived-start > (window+1)*args.window:
                    late += 1
                else:
                    bins.setdefault((device, window), []).append(sample)

        def flush_window(window):
            closed.add(window)
            for device in names:
                values = bins.pop((device, window), [])
                if not values:
                    continue
                peak = max(values, key=lambda r: r["temperature"])
                temps = [v["temperature"] for v in values]
                loads = [v["load"] for v in values]
                abnormal = peak["temperature"] >= THRESHOLD
                report({"run_id": run_id, "device_id": device, "kind": "summary", "window": window,
                        "sample_count": len(values), "temperature_min": min(temps),
                        "temperature_max": max(temps), "temperature_mean": round(statistics.mean(temps), 3),
                        "load_min": min(loads), "load_max": max(loads), "load_mean": round(statistics.mean(loads), 3),
                        "peak_sequence": peak["sequence"], "abnormal": abnormal},
                       event_for_sample.get((device, peak["sequence"])) if abnormal else None)

        next_sample = next_window = 0
        raw_done_at = None
        # Sampling and time-window boundaries follow one monotonic clock.
        # At an overloaded boundary, late notifications are counted, not silently
        # added retroactively to a previously published summary.
        while True:
            elapsed = time.monotonic() - start
            while next_sample < len(schedule) and elapsed >= schedule[next_sample][0]:
                due, device, n = schedule[next_sample]
                sample = {**trace[(device, n)], "run_id": run_id,
                          "timestamp": start_wall + due}
                source_jobs.append(source_pool.submit(raw_send, sample))
                next_sample += 1
            for _ in range(1000):
                try:
                    handle(inbox.get_nowait())
                except queue.Empty:
                    break
            if strategy != "full":
                while next_window < total_windows and elapsed >= min((next_window+1)*args.window, args.duration):
                    flush_window(next_window)
                    next_window += 1
            if elapsed >= args.duration and next_sample == len(schedule):
                if all(f.done() for f in source_jobs):
                    if len(received) >= len(trace):
                        break
                    if raw_done_at is None:
                        raw_done_at = time.monotonic()
                        print(f"[DRAIN] received {len(received)}/{len(trace)}; waiting up to {args.drain_timeout}s", flush=True)
                    elif time.monotonic()-raw_done_at >= args.drain_timeout:
                        break
            time.sleep(0.003)
        # Consume the remaining queue before exiting.
        while True:
            try:
                handle(inbox.get_nowait())
            except queue.Empty:
                break

    raw_rows = [f.result() for f in source_jobs]
    report_rows = [f.result() for f in report_jobs]
    ok_reports = [r for r in report_rows if r["ok"]]
    event_times = {}
    for row in ok_reports:
        event = row["matched_event"]
        if event:
            event_times[event] = min(event_times.get(event, math.inf), row["completed_s"])
    event_rows = []
    for event, tick in event_starts.items():
        arrival = event_times.get(event)
        onset = tick*args.interval + offsets[event.split(":")[0]]
        event_rows.append({"event": event, "onset_s": onset,
                           "detected": arrival is not None,
                           "latency_s": round(arrival-onset, 6) if arrival is not None else ""})
    latencies = [r["latency_s"] for r in event_rows if r["detected"]]
    expected = len(trace) if strategy == "full" else args.devices*total_windows
    if strategy == "hybrid":
        expected += len(event_for_sample)
    cni = None
    try:
        obj, _ = request("GET", dest, origin)
        cnt = obj.get("m2m:cnt", obj.get("cnt", {}))
        if "cni" in cnt:
            cni = int(cnt["cni"])
    except Exception as e:
        print(f"[WARN] Readback count unavailable: {e}", flush=True)
    metrics = {
        "run_id": run_id, "strategy": strategy, "devices": args.devices,
        "duration_s": args.duration, "interval_s": args.interval,
        "window_s": args.window, "seed": args.seed, "version": VERSION,
        "spread": args.spread, "callback_port": args.port,
        "source_workers": args.source_workers, "edge_workers": args.edge_workers,
        "source_dispatch_lag_p95_s": percentile([r["dispatch_lag_s"] for r in raw_rows], .95),
        "source_dispatch_lag_max_s": max((r["dispatch_lag_s"] for r in raw_rows), default=0),
        "expected_samples": len(trace), "raw_writes_ok": sum(r["ok"] for r in raw_rows),
        "unique_notifications": len(received), "duplicate_notifications": duplicates,
        "invalid_notifications": invalid, "late_for_summary": late,
        "expected_reports": expected, "report_attempts": len(report_rows),
        "report_writes_ok": len(ok_reports), "in_retained_cin": cni,
        "report_body_bytes_ok": sum(r["body_bytes"] for r in ok_reports),
        "report_body_bytes_attempted": sum(r["body_bytes"] for r in report_rows),
        "expected_events": len(event_starts), "detected_events": len(event_times),
        "event_detection_ratio": len(event_times)/len(event_starts) if event_starts else None,
        "event_latency_p95_s": percentile(latencies, .95),
        "event_latency_p99_s": percentile(latencies, .99),
        "source_write_errors": sum(not r["ok"] for r in raw_rows),
        "report_write_errors": len(report_rows)-len(ok_reports),
        "central_resource": dest,
    }
    metrics["pass"] = (metrics["raw_writes_ok"] == len(trace) == len(received)
                       and len(ok_reports) == expected == len(report_rows) == cni
                       and len(event_times) == len(event_starts) and not late and not invalid)
    out = root / f"{strategy}_{run_id}"
    out.mkdir(parents=True, exist_ok=True)
    csv_write(out/"raw_writes.csv", raw_rows)
    csv_write(out/"notifications.csv", [
        {"device_id": device, "sequence": n, "received": (device,n) in received,
         "arrival_s": notification_times.get((device,n), "")}
        for device,n in trace])
    csv_write(out/"reports.csv", report_rows)
    csv_write(out/"events.csv", event_rows)
    (out/"metrics.json").write_text(json.dumps(metrics, indent=2), encoding="utf-8")
    print(f"[{'PASS' if metrics['pass'] else 'WARN'}] {strategy}: raw={metrics['raw_writes_ok']}/{len(trace)}, "
          f"notifications={len(received)}, reports={len(ok_reports)}/{expected}, retained={cni}, "
          f"events={len(event_times)}/{len(event_starts)}, late={late}, errors={metrics['source_write_errors']+metrics['report_write_errors']}", flush=True)
    print(f"[RESULT] {out}/metrics.json", flush=True)
    return metrics


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--nu-host", required=True)
    p.add_argument("--port", type=int, default=9090)
    p.add_argument("--mn", default="http://127.0.0.1:8282/~/mn-cse/mn-name")
    p.add_argument("--in-cse", default="http://127.0.0.1:8080/~/in-cse/in-name")
    p.add_argument("--origin", default="admin:admin")
    p.add_argument("--strategy", choices=(*STRATEGIES, "all"), default="all")
    p.add_argument("--devices", type=int, default=5)
    p.add_argument("--duration", type=float, default=20)
    p.add_argument("--interval", type=float, default=1)
    p.add_argument("--window", type=float, default=10)
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--source-workers", type=int, default=1)
    p.add_argument("--edge-workers", type=int, default=1)
    p.add_argument("--drain-timeout", type=float, default=20)
    p.add_argument("--spread", type=float, default=0.8,
                   help="Fraction of the sampling interval over which device starts are staggered (0 = burst)")
    p.add_argument("--version", action="version", version=VERSION)
    p.add_argument("--output", default="results")
    p.add_argument("--verbose", action="store_true")
    args = p.parse_args()
    if min(args.duration, args.interval, args.window) <= 0 or args.devices < 1:
        p.error("devices, duration, interval and window must be positive")
    if any(not math.isclose(v/args.interval, round(v/args.interval)) for v in (args.duration, args.window)):
        p.error("duration and window must be integer multiples of interval")
    if args.window < 3*args.interval or args.duration < args.window:
        p.error("window must contain at least 3 samples and duration at least one window")
    if not math.isclose(args.duration/args.window, round(args.duration/args.window)):
        p.error("duration must be an integer multiple of window")
    if not 0 <= args.spread < 1:
        p.error("spread must be in [0, 1)")
    strategies = STRATEGIES if args.strategy=="all" else (args.strategy,)
    if not 1 <= args.port <= 65536-len(strategies):
        p.error("callback port range invalid")
    root = Path(args.output) / (time.strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:4])
    root.mkdir(parents=True, exist_ok=True)
    results = []
    for i, strategy in enumerate(strategies):
        run_args = argparse.Namespace(**{**vars(args), "port": args.port+i})
        inbox = queue.Queue()
        server = receiver(inbox, run_args.port)
        print(f"[RECEIVER] {VERSION} port={run_args.port}, spread={args.spread}", flush=True)
        try:
            results.append(run(run_args, strategy, inbox, root))
            csv_write(root/"comparison.csv", results)
        finally:
            server.shutdown()
            server.server_close()
    print(f"\n[SUMMARY] {root}/comparison.csv", flush=True)
    for m in results:
        print(f"{m['strategy']:8} reports={m['report_writes_ok']:5} bytes={m['report_body_bytes_ok']:8} "
              f"events={m['detected_events']}/{m['expected_events']} p95={m['event_latency_p95_s']} s "
              f"p99={m['event_latency_p99_s']} s dispatch_p95={m['source_dispatch_lag_p95_s']} s", flush=True)
    return 0 if all(r["pass"] for r in results) else 2


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"[FAIL] {exc}", flush=True)
        raise SystemExit(1)
