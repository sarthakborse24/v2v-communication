"""Local, dependency-free dashboard with streamed simulation snapshots."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from threading import BoundedSemaphore
from simulation.scenarios.fleet import scenario_config, build_engine


def stream(options, emit):
    name = options["scenario"]
    n = options["vehicles"]
    duration = options["duration"]
    seed = options["seed"]
    ratio = options["share"]
    if (
        name not in ("accident", "highway", "intersection", "braking", "outage", "congestion")
        or any(type(x) != int for x in [n, duration, seed, ratio])
        or not 2 <= n <= 60
        or not 1 <= duration <= 60
        or not 0 <= seed <= 2147483647
        or not 0 <= ratio <= 100
        or type(options["gateway"]) != bool
        or type(options["interference"]) != bool
    ):
        raise ValueError("Check simulation settings")
    cfg = scenario_config(name, n, duration, seed)
    cfg.num_dsrc_vehicles = round(n * ratio / 100)
    cfg.num_cv2x_vehicles = n - cfg.num_dsrc_vehicles
    cfg.channel.enable_interference = options["interference"]
    if name == "accident":
        from common.config_schema import SafetyConfig

        cfg.safety = SafetyConfig(
            mode=options.get("response", "cooperative"),
            impact_s=options.get("impact", 2),
            speed_kmh=options.get("speed", 90),
            spacing_m=options.get("spacing", 60),
        )
        if cfg.safety.impact_s is None or cfg.safety.impact_s >= duration:
            raise ValueError("Impact must occur before the run ends")
        options = dict(
            options,
            impact=cfg.safety.impact_s,
            speed=cfg.safety.speed_kmh,
            spacing=cfg.safety.spacing_m,
            response=cfg.safety.mode,
        )
    e = build_engine(cfg, options["gateway"])
    emit(
        dict(
            settings=options,
            origin=e.gateway_position,
            radius=e.gateway_range_m,
            fleet=[[v.vehicle_id, v.technology.value] for v in e.vehicle_manager],
        )
    )
    last = -1

    def snapshot(engine, final=False):
        nonlocal last
        now = max(engine.env.now, duration) if final else engine.env.now
        if not final and now - last < 0.095:
            return
        last = now
        m = engine.metrics
        t = m.totals
        rows = []
        for r in reversed(m.rx_records):
            if len(rows) >= 8 or now - r.rx_time_s > 0.2:
                break
            rows.append(
                [
                    r.sender_id,
                    r.receiver_id,
                    r.reason or "decoded",
                    int(r.is_gateway_bridged),
                    round(r.latency_ms, 3),
                    round(r.distance_m, 1),
                    round(r.rx_time_s, 4),
                ]
            )
        emit(
            dict(
                time=round(now, 5),
                positions=[
                    [
                        round(x, 2)
                        for x in (
                            *v.mobility_model.get_position(now)[:2],
                            v.mobility_model.get_speed_mps(now),
                            v.mobility_model.get_heading_deg(now),
                        )
                    ]
                    for v in e.vehicle_manager
                ],
                safety=(
                    dict(
                        cars=e.incident.rows(),
                        location=e.incident.location,
                        stats=e.incident.summary(),
                        impacts=list(e.incident.events),
                    )
                    if e.incident
                    else None
                ),
                events=rows,
                tx=t["tx"],
                ok=t["delivered"],
                attempts=t["attempts"],
                forwarded=t["forwarded"],
                cross=t["cross_ok"],
                delay=round(t["latency"] / max(1, t["delivered"]), 3),
                failures=dict(m.failures),
                done=final,
                summary=m.summary() if final else None,
            )
        )

    snapshot(e)
    e.progress = snapshot
    e.run(duration)
    snapshot(e, True)


def page(recording=None):
    template = Path(__file__).with_name("dashboard.html").read_text(encoding="utf8")
    template = template.replace(
        "/*SAFETY_VIEW*/", Path(__file__).with_name("safety-view.js").read_text(encoding="utf8")
    )
    return template.replace("/*RECORDING*/null", json.dumps(recording).replace("<", "\\u003c"))


class Handler(BaseHTTPRequestHandler):
    slots = BoundedSemaphore(1)

    def do_GET(self):
        if self.path != "/":
            return self.send_error(404)
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(page().encode())

    def do_POST(self):
        address = f"127.0.0.1:{self.server.server_port}"
        if (
            self.path != "/run"
            or self.headers.get("Host") != address
            or self.headers.get("Origin") != "http://" + address
            or self.headers.get("Content-Type") != "application/json"
        ):
            return self.send_error(403)
        if not self.slots.acquire(False):
            return self.send_error(409)
        try:
            value = self.headers.get("Content-Length", "0")
            if not value.isdecimal() or len(value) > 4:
                return self.send_error(400)
            length = int(value)
            if not 0 < length < 2048:
                return self.send_error(400)
            try:
                options = json.loads(self.rfile.read(length))
            except (ValueError, UnicodeError):
                return self.send_error(400)
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson")
            self.end_headers()

            def emit(data):
                self.wfile.write((json.dumps(data, allow_nan=False) + "\n").encode())
                self.wfile.flush()

            try:
                stream(options, emit)
            except (ValueError, KeyError, TypeError):
                emit({"error": "Invalid run settings"})
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass
        finally:
            self.slots.release()


def serve(port):
    with ThreadingHTTPServer(("127.0.0.1", port), Handler) as server:
        print(f"Dashboard at http://127.0.0.1:{server.server_port}/", flush=True)
        server.serve_forever()
