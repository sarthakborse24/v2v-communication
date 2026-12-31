"""Single-lane incident experiments. Toy kinematics for simulation only."""

import math
from bisect import bisect_right
from dataclasses import dataclass
from statistics import mean
from vehicles.mobility_model import wgs84_to_cartesian

STEP = 0.05
LENGTH = 4.5
MODES = ("local", "warning", "cooperative")


@dataclass
class Track:
    time: float
    x: float
    y: float
    speed: float
    heading: float
    event: str
    route: str


class FollowingCar:
    """Independent receiver state, controls and a trajectory for delayed queries."""

    def __init__(self, x, settings):
        self.settings = settings
        self.x = x
        self.speed = settings.speed_kmh / 3.6
        self.history = [(0.0, x, self.speed)]
        self.times = [0.0]
        self.command = 0.0
        self.event = "normal"
        self.state = "Cruising"
        self.tracks = {}
        self.warning_at = self.brake_at = self.seen_at = self.hit_at = None
        self.first_route = None
        self.brake_reason = None
        self.impact_speed = None
        self.min_gap = None
        self.detected = False
        self.braking_latched = False

    def get_heading_deg(self, t):
        return 90.0

    def sample(self, t):
        i = max(0, bisect_right(self.times, t) - 1)
        start, x, v = self.history[i]
        if i == len(self.times) - 1:
            return x, v
        # Do not interpolate the instantaneous impact velocity backwards in time.
        end, x2, v2 = self.history[i + 1]
        fraction = max(0, (t - start) / (end - start))
        return x + (x2 - x) * fraction, v if end == self.hit_at else v + (v2 - v) * fraction

    def get_position(self, t):
        return self.sample(t)[0], 4.0, 1.5

    def get_speed_mps(self, t):
        return self.sample(t)[1]

    def receive(self, peer, bsm, now, sent, bridge):
        if self.settings.mode == "local" or not 0 <= now - sent <= self.settings.freshness_s:
            return
        old = self.tracks.get(bsm.vehicle_id)
        if old and old.time >= sent:
            return
        x, y, _ = wgs84_to_cartesian(bsm.lat_degrees, bsm.lon_degrees, 0, peer.ref_lat, peer.ref_lon)
        track = Track(
            sent,
            x,
            y,
            bsm.speed_mps,
            bsm.heading_degrees,
            bsm.simulation_event,
            "Gateway" if bridge else "Direct",
        )
        self.tracks[bsm.vehicle_id] = track
        if self.relevant(track) and not self.detected and self.warning_at is None:
            self.warning_at = now
            self.first_route = track.route

    def relevant(self, track):
        if abs(track.y - 4) > 1.75 or abs(track.heading - 90) > 20 or track.x <= self.x:
            return False
        return (track.event == "impact" and track.speed < 1) or track.event == "braking"

    def impact(self, t):
        # Contact switch plus abrupt speed loss. Only the impacted car reads this sensor.
        self.hit_at = t
        self.impact_speed = self.speed * 3.6
        self.speed = 0.0
        self.detected = True
        self.command = 0.0
        self.event = "impact"
        self.state = "Impact"

    def decide(self, t, leader):
        cfg = self.settings
        self.tracks = {k: v for k, v in self.tracks.items() if t - v.time <= cfg.freshness_s}
        if self.detected:
            return
        hazards = [v for v in self.tracks.values() if self.relevant(v)]
        gap = math.inf
        closing = 0.0
        if leader:
            distance = leader.x - self.x - LENGTH
            if distance <= cfg.visibility_m:
                gap = distance
                closing = self.speed - leader.speed
        if gap < math.inf and (
            closing > 0.5 or (closing > 0 and self.braking_latched) or (gap < 6 and closing >= 0)
        ):
            if self.seen_at is None:
                self.seen_at = t
        else:
            self.seen_at = None
        automatic = cfg.mode == "cooperative" and bool(hazards)
        reaction = cfg.driver_delay_s
        if automatic:
            reaction = 0.1
        elif cfg.mode == "warning" and hazards:
            reaction = cfg.driver_delay_s * 0.65
        # Retain a confirmed local braking response through intermittent beacon loss.
        confirmed = self.seen_at is not None and (
            self.braking_latched or t - self.seen_at + 1e-8 >= reaction
        )
        self.braking_latched = confirmed
        accel = 0.0
        state = "Cruising"
        if confirmed:
            # Relative stopping distance with a residual following gap.
            need = max(0.0, closing) ** 2 / (2 * max(0.2, gap - 5))
            accel = -min(7.5, max(0.8, 1.12 * need))
            state = "Auto brake" if automatic else "Driver brake"
        elif automatic and self.speed > 12:
            # Early speed reduction is bounded. Strong braking requires a local track.
            accel = -2.4
            state = "V2X slowing"
        elif hazards:
            state = "Warned"
        elif self.seen_at is not None:
            state = "Sensing"
        elif self.speed < cfg.speed_kmh / 3.6 and gap > max(10, 1.8 * self.speed):
            accel = 1.4
            state = "Recovering"
        if self.speed < 0.05 and gap < math.inf and leader.speed < 0.05:
            accel = 0.0
            self.speed = 0.0
            state = "Stopped"
        if accel < 0 and self.speed > 0 and self.brake_at is None:
            self.brake_at = t
            self.brake_reason = state
        self.command = accel
        self.state = state
        self.event = "braking" if accel < 0 else "normal"

    def advance(self, dt):
        prior = self.speed
        self.speed = max(0, min(self.settings.speed_kmh / 3.6, prior + self.command * dt))
        self.x += (prior + self.speed) * dt / 2

    def save(self, t):
        self.times.append(t)
        self.history.append((t, self.x, self.speed))


class Incident:
    def __init__(self, engine):
        self.engine = engine
        self.cfg = engine.config.safety
        self.vehicles = list(engine.vehicle_manager)
        self.cars = [v.mobility_model for v in self.vehicles]
        self.events = []
        self.location = None
        self.path = []

    def tick(self):
        env = self.engine.env
        limit = self.engine.duration
        impact = self.cfg.impact_s
        while env.now < limit:
            start = env.now
            end = min(limit, round(start + STEP, 9))
            if impact is not None and start < impact < end:
                end = impact
            if end <= start:
                break
            for i, car in enumerate(self.cars):
                car.decide(start, self.cars[i - 1] if i else None)
            yield env.timeout(end - start)
            for i, car in enumerate(self.cars):
                car.advance(end - start)
                if not i and impact is not None and end == impact:
                    car.impact(end)
                    self.location = car.x
                if i:
                    front = self.cars[i - 1]
                    gap = front.x - car.x - LENGTH
                    car.min_gap = min(car.min_gap if car.min_gap is not None else math.inf, max(0, gap))
                    if gap <= 0 and not car.detected:
                        car.x = front.x - LENGTH
                        car.impact(end)
                if car.hit_at == end:
                    self.events.append(
                        dict(
                            time_s=end,
                            vehicle=self.vehicles[i].vehicle_id,
                            kind="secondary" if i else "primary",
                            speed_kmh=car.impact_speed,
                            x_m=car.x,
                        )
                    )
                car.save(end)
            if round(end * 1000) % 100 == 0 or end == limit:
                self.path.append(
                    dict(
                        time_s=end,
                        **{
                            v.vehicle_id + "_kmh": round(c.speed * 3.6, 3)
                            for v, c in zip(self.vehicles, self.cars)
                        },
                    )
                )
            if self.engine.progress:
                self.engine.progress(self.engine)

    def rows(self):
        return [
            dict(
                vehicle=v.vehicle_id,
                state=c.state,
                radio=v.technology.value,
                first_warning_s=c.warning_at,
                route=c.first_route,
                first_brake_s=c.brake_at,
                cause=c.brake_reason,
                impact_s=c.hit_at,
                impact_kmh=c.impact_speed,
                min_gap_m=c.min_gap,
                speed_kmh=c.speed * 3.6,
                neighbors=len(c.tracks),
            )
            for v, c in zip(self.vehicles, self.cars)
        ]

    def summary(self):
        followers = self.cars[1:]

        def times(attr):
            return [
                getattr(c, attr) - self.cfg.impact_s
                for c in followers
                if getattr(c, attr) is not None and self.location is not None
            ]

        brakes = times("brake_at")
        warnings = times("warning_at")
        impacts = [c.impact_speed for c in followers if c.detected]
        return dict(
            mode=self.cfg.mode,
            primary=int(self.location is not None),
            secondary=len(impacts),
            collisions=len(self.events),
            warned=len(warnings),
            late_warnings=sum(
                c.warning_at is not None and c.brake_at is not None and c.warning_at > c.brake_at
                for c in followers
            ),
            unwarned=(
                len(followers) - len(warnings)
                if self.location is not None and self.cfg.mode != "local"
                else None
            ),
            mean_warning_s=mean(warnings) if warnings else None,
            mean_brake_s=mean(brakes) if brakes else None,
            max_secondary_kmh=max(impacts, default=0.0),
            min_gap_m=min((c.min_gap for c in followers if c.min_gap is not None), default=None),
            false_brakes=sum(
                c.brake_at is not None and (self.location is None or c.brake_at < self.cfg.impact_s)
                for c in followers
            ),
            stopped=sum(c.speed < 0.05 and not c.detected for c in followers),
        )


def study(configs, enabled, root):
    from simulation.experiments import table, write_json, interval
    from simulation.scenarios.fleet import build_engine

    rows = []
    pairs = []
    for i, cfg in enumerate(configs):
        n = cfg.num_dsrc_vehicles + cfg.num_cv2x_vehicles + cfg.num_dual_vehicles
        outcomes = {}
        for mode in MODES:
            case = cfg.model_copy(deep=True)
            case.safety.mode = mode
            e = build_engine(case, enabled)
            e.run(case.simulation.duration_seconds)
            folder = root / f"{i+1:03d}-{mode}"
            folder.mkdir()
            write_json(folder / "config.json", case.model_dump())
            table(folder / "vehicles.csv", e.incident.rows())
            table(folder / "speeds.csv", e.incident.path)
            table(folder / "impacts.csv", e.incident.events)
            result = e.incident.summary()
            rows.append(dict(vehicles=n, seed=case.simulation.seed, gateway=enabled, **result))
            outcomes[mode] = result["secondary"]
            print(f"{mode} | {result['secondary']} secondary impacts | {result['warned']} warned")
        pairs.append(
            dict(
                vehicles=n,
                seed=cfg.simulation.seed,
                **outcomes,
                avoided=outcomes["local"] - outcomes["cooperative"],
            )
        )
    table(root / "safety.csv", rows)
    table(root / "paired.csv", pairs)
    stats = []
    for n in sorted({r["vehicles"] for r in pairs}):
        group = [r for r in pairs if r["vehicles"] == n]
        baseline = sum(r["local"] for r in group)
        stats.append(
            dict(
                vehicles=n,
                reduction_percent=(
                    100 * sum(r["avoided"] for r in group) / baseline if baseline else None
                ),
                **interval([r["avoided"] for r in group]),
            )
        )
    table(root / "avoided.csv", stats)
    print(root.resolve())
