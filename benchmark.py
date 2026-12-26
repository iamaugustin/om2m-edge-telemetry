#!/usr/bin/env python3
"""Batch experiment runner for om2m_reporting.py 2.0-pilot (Linux / WSL2)."""
import argparse
import csv
import json
import os
import re
import statistics
import subprocess
import sys
import threading
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen
import uuid

STRATEGIES = ("full", "periodic", "hybrid")
COMPONENTS = ("in_cse_process", "mn_cse_container", "simulator_edge_process")


def csv_write(path, rows):
    if rows:
        with path.open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=list(dict.fromkeys(k for row in rows for k in row)))
            w.writeheader()
            w.writerows(rows)


def infer_pid(port):
    r = subprocess.run(["ss", "-ltnp", f"sport = :{port}"], text=True,
                       capture_output=True, check=True)
    pids = {int(p) for p in re.findall(r"pid=(\d+)", r.stdout)}
    if len(pids) != 1:
        raise RuntimeError(f"Cannot identify a unique IN-CSE process. Run 'ss -ltnp' and supply --in-pid. Found {pids}.")
    return pids.pop()


def proc_values(pid):
    # /proc/PID/stat fields following the process name: state (field 3) onward.
    fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    cpu_seconds = (int(fields[11]) + int(fields[12])) / os.sysconf("SC_CLK_TCK")
    rss_mib = int(fields[21]) * os.sysconf("SC_PAGE_SIZE") / (1024**2)
    return cpu_seconds, rss_mib


def memory_mib(s):
    match = re.fullmatch(r"\s*([\d.]+)\s*([A-Za-z]+)\s*", s.split("/")[0])
    if not match:
        raise ValueError(f"Unknown Docker memory format: {s}")
    value, unit = match.groups()
    factors = {"B": 1/1024**2, "kB": 1000/1024**2, "KB": 1000/1024**2,
               "MB": 1000**2/1024**2, "GB": 1000**3/1024**2,
               "KiB": 1/1024, "MiB": 1, "GiB": 1024, "TiB": 1024**2}
    return float(value)*factors[unit]


class Monitor:
    def __init__(self, in_pid, worker_pid, container, duration, period, docker_period):
        self.in_pid, self.worker_pid, self.container = in_pid, worker_pid, container
        self.duration, self.period, self.docker_period = duration, period, docker_period
        self.rows, self.threads = [], []
        self.stop_event = threading.Event()
        self.start = None

    def record(self, component, cpu, memory, error=""):
        elapsed = time.monotonic()-self.start
        if 0 <= elapsed <= self.duration:
            self.rows.append({"component": component, "elapsed_s": round(elapsed, 4),
                              "cpu_pct": round(cpu, 4) if cpu is not None else "",
                              "memory_mib": round(memory, 4) if memory is not None else "",
                              "error": error})

    def linux_loop(self):
        previous = {}
        while not self.stop_event.is_set() and time.monotonic()-self.start <= self.duration:
            for component, pid in [("in_cse_process", self.in_pid), ("simulator_edge_process", self.worker_pid)]:
                try:
                    now = time.monotonic()
                    cpu, mem = proc_values(pid)
                    old = previous.get(component)
                    pct = 100*(cpu-old[0])/(now-old[1]) if old and now>old[1] else None
                    previous[component] = (cpu, now)
                    self.record(component, pct, mem)
                except Exception as e:
                    self.record(component, None, None, str(e))
            self.stop_event.wait(self.period)

    def docker_loop(self):
        while not self.stop_event.is_set() and time.monotonic()-self.start <= self.duration:
            began = time.monotonic()
            try:
                r = subprocess.run(["docker", "stats", "--no-stream", "--format", "{{json .}}", self.container],
                                   text=True, capture_output=True, timeout=12, check=True)
                obj = json.loads(r.stdout.strip().splitlines()[-1])
                self.record("mn_cse_container", float(obj["CPUPerc"].rstrip("%")), memory_mib(obj["MemUsage"]))
            except Exception as e:
                self.record("mn_cse_container", None, None, str(e))
            self.stop_event.wait(max(0, self.docker_period-(time.monotonic()-began)))

    def begin(self):
        self.start = time.monotonic()
        for target in (self.linux_loop, self.docker_loop):
            t = threading.Thread(target=target, daemon=True)
            t.start()
            self.threads.append(t)

    def finish(self):
        self.stop_event.set()
        for t in self.threads:
            t.join(timeout=15)

    def summarize(self):
        out = {}
        for component in COMPONENTS:
            rs = [r for r in self.rows if r["component"] == component]
            cpu = [r["cpu_pct"] for r in rs if r["cpu_pct"] != ""]
            mem = [r["memory_mib"] for r in rs if r["memory_mib"] != ""]
            out.update({f"{component}_cpu_samples": len(cpu),
                        f"{component}_cpu_mean_pct": round(statistics.mean(cpu), 4) if cpu else None,
                        f"{component}_cpu_peak_pct": max(cpu) if cpu else None,
                        f"{component}_memory_samples": len(mem),
                        f"{component}_memory_mean_mib": round(statistics.mean(mem), 4) if mem else None,
                        f"{component}_memory_peak_mib": max(mem) if mem else None,
                        f"{component}_sample_errors": sum(bool(r["error"]) for r in rs)})
        return out


def delete_resource(url, origin):
    req = Request(url, method="DELETE", headers={"X-M2M-Origin": origin,
                   "X-M2M-RI": uuid.uuid4().hex, "Accept": "application/json"})
    try:
        with urlopen(req, timeout=15) as res:
            rsc = res.headers.get("X-M2M-RSC")
            if rsc and rsc not in ("2000", "2002"):
                raise RuntimeError(f"Unexpected RSC {rsc}")
            return f"OK HTTP {res.status}, RSC={rsc}"
    except HTTPError as e:
        if e.code == 404:
            return "Already absent"
        return f"ERROR HTTP {e.code}: {e.read()[:200]!r}"
    except Exception as e:
        return f"ERROR {e}"


def cleanup(args, metrics, path):
    # Only names generated by this particular trial; never delete a CSE base/Lab resource.
    rid = metrics["run_id"]
    strategy = metrics["strategy"]
    if not re.fullmatch(r"[0-9a-f]{8}", rid) or strategy not in STRATEGIES:
        raise RuntimeError("Unexpected run ID or strategy; refusing cleanup")
    edge = f"FP_EDGE_{strategy}_{rid}"
    mn, inf = args.mn.rstrip("/"), args.in_cse.rstrip("/")
    urls = [f"{mn}/FP_CNC_{i:03d}_{rid}" for i in range(1, metrics["devices"]+1)]
    urls += [f"{mn}/{edge}", f"{inf}/{edge}"]
    rows = []
    for url in urls:
        result = delete_resource(url, args.origin)
        rows.append({"url": url, "result": result})
        if result.startswith("ERROR"):
            print(f"[CLEANUP WARN] {url}: {result}", flush=True)
    csv_write(path/"cleanup.csv", rows)
    errors = sum(r["result"].startswith("ERROR") for r in rows)
    print(f"[CLEANUP] {len(rows)-errors}/{len(rows)} resources removed or absent", flush=True)
    return errors


def trial(args, root, index, devices, repeat, strategy, seed, warmup=False):
    name = "warmup" if warmup else f"{index:03d}_{devices}dev_r{repeat}_{strategy}"
    folder = root/name
    folder.mkdir()
    duration = args.window if warmup else args.duration
    port = args.port + index
    cmd = [sys.executable, "-u", str(args.reporting), "--strategy", strategy,
           "--nu-host", args.nu_host, "--port", str(port), "--devices", str(devices),
           "--duration", str(duration), "--interval", str(args.interval), "--window", str(args.window),
           "--seed", str(seed), "--spread", str(args.spread), "--source-workers", "1", "--edge-workers", "1",
           "--mn", args.mn, "--in-cse", args.in_cse, "--origin", args.origin,
           "--output", str(folder/"data")]
    (folder/"command.json").write_text(json.dumps(cmd, indent=2))
    print(f"\n[BATCH] {name} | callback port {port}", flush=True)
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, bufsize=1)
    monitor = Monitor(args.in_pid, proc.pid, args.docker_container, duration,
                      args.sample_interval, args.docker_interval)
    try:
        with (folder/"console.log").open("w", encoding="utf-8") as f:
            for line in proc.stdout:
                f.write(line)
                f.flush()
                if line.startswith("[READY]") and monitor.start is None:
                    monitor.begin()
                if line.startswith(("[PASS]", "[WARN]", "[FAIL]", "[RESULT]", "[READY]", "[DRAIN]", "[SETUP]")):
                    print(line.rstrip(), flush=True)
            rc = proc.wait()
    except BaseException:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
        raise
    finally:
        monitor.finish()
        csv_write(folder/"resource_samples.csv", sorted(monitor.rows, key=lambda x: (x["elapsed_s"], x["component"])))
    matches = list((folder/"data").glob("*/*/metrics.json"))
    if len(matches) != 1:
        print(f"[BATCH ERROR] No unique run metrics; inspect {folder}/console.log", flush=True)
        return {"trial": name, "status": "setup_or_execution_failure", "exit_code": rc,
                "devices": devices, "repeat": repeat, "strategy": strategy, "seed": seed, "duration_s": duration}
    metrics = json.loads(matches[0].read_text())
    summary = {"trial": name, "status": "pass" if metrics["pass"] else "warn",
               "exit_code": rc, "repeat": repeat, "metrics_path": str(matches[0].relative_to(root)),
               **metrics, **monitor.summarize()}
    if any(summary[f"{c}_cpu_samples"] < 1 or summary[f"{c}_memory_samples"] < 1 for c in COMPONENTS):
        print(f"[RESOURCE WARN] Some resource series have no valid samples; inspect {folder}/resource_samples.csv", flush=True)
    if args.cleanup:
        summary["cleanup_errors"] = cleanup(args, metrics, folder)
    (folder/"summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--nu-host", required=True)
    p.add_argument("--devices", nargs="+", type=int, default=[5,10,15])
    p.add_argument("--duration", type=int, default=180)
    p.add_argument("--repeats", type=int, default=3)
    p.add_argument("--window", type=int, default=10)
    p.add_argument("--interval", type=float, default=1)
    p.add_argument("--spread", type=float, default=.8)
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--port", type=int, default=9200, help="First callback port; increments per trial")
    p.add_argument("--in-pid", type=int, help="Native IN-CSE JVM PID; otherwise detect TCP 8080 listener")
    p.add_argument("--docker-container", default="om2m_mncse")
    p.add_argument("--sample-interval", type=float, default=1)
    p.add_argument("--docker-interval", type=float, default=5)
    p.add_argument("--pause", type=float, default=3)
    p.add_argument("--cleanup", action="store_true", help="Delete only this batch's generated FP AEs after metrics are saved")
    p.add_argument("--skip-warmup", action="store_true", help="Skip initial one-window CSE warmup")
    p.add_argument("--reporting", type=Path, default=Path(__file__).with_name("om2m_reporting.py"))
    p.add_argument("--mn", default="http://127.0.0.1:8282/~/mn-cse/mn-name")
    p.add_argument("--in-cse", default="http://127.0.0.1:8080/~/in-cse/in-name")
    p.add_argument("--origin", default="admin:admin")
    p.add_argument("--output", type=Path, default=Path("benchmark_results"))
    args = p.parse_args()
    args.reporting = args.reporting.resolve()
    if min(args.devices) < 1 or args.repeats < 1 or args.duration < args.window or args.duration%args.window:
        p.error("Use positive devices/repeats and duration as a multiple of window")
    if min(args.sample_interval,args.docker_interval,args.interval) <= 0:
        p.error("Sampling intervals must be positive")
    if not args.reporting.is_file():
        p.error(f"Cannot find {args.reporting}")
    count = len(args.devices)*args.repeats*3 + (not args.skip_warmup)
    if not 1 <= args.port <= 65536-count:
        p.error("Insufficient callback port range")
    if args.in_pid is None:
        args.in_pid = infer_pid(8080)
    proc_values(args.in_pid)
    r = subprocess.run(["docker", "inspect", "--format", "{{.State.Running}}", args.docker_container],
                       capture_output=True, text=True, check=True)
    if r.stdout.strip() != "true":
        raise RuntimeError(f"Container {args.docker_container} not running")
    root = args.output.resolve()/(time.strftime("%Y%m%d_%H%M%S")+"_"+uuid.uuid4().hex[:4])
    root.mkdir(parents=True)
    (root/"config.json").write_text(json.dumps({k:str(v) if isinstance(v,Path) else v for k,v in vars(args).items()}, indent=2))
    print(f"[BATCH READY] IN PID={args.in_pid}, MN container={args.docker_container}, "
          f"{len(args.devices)*args.repeats*3} trials, output={root}", flush=True)
    index = 0
    if not args.skip_warmup:
        result = trial(args, root, index, min(args.devices), 0, "full", args.seed, True)
        if result["status"] == "setup_or_execution_failure" or result.get("cleanup_errors"):
            print("[STOP] Warmup initialization or cleanup failed.", flush=True)
            return 1
        index += 1
        time.sleep(args.pause)
    rows = []
    # Rotate strategy order by repetition to reduce systematic order effects.
    # Within each device-count/repetition, all strategies share the same seed.
    for devices in args.devices:
        for repeat in range(1,args.repeats+1):
            order = STRATEGIES[(repeat-1)%3:] + STRATEGIES[:(repeat-1)%3]
            for strategy in order:
                result = trial(args, root, index, devices, repeat, strategy, args.seed+repeat-1)
                rows.append(result)
                csv_write(root/"all_trials.csv", rows)
                if result["status"] == "setup_or_execution_failure":
                    print("[STOP] Initialization failure; earlier trials retained.", flush=True)
                    return 1
                if result.get("cleanup_errors"):
                    print("[STOP] Cleanup failure; inspect cleanup.csv before continuing.", flush=True)
                    return 1
                index += 1
                time.sleep(args.pause)
    print(f"[BATCH COMPLETE] {len(rows)} trials; {sum(r['status']=='pass' for r in rows)} PASS; "
          f"{sum(r['status']=='warn' for r in rows)} WARN. Data: {root}/all_trials.csv", flush=True)
    return 0 if all(r["status"]=="pass" for r in rows) else 2


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as e:
        print(f"[BATCH FAIL] {e}", flush=True)
        raise SystemExit(1)
