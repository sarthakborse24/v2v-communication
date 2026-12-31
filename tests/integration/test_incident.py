"""Checks for the signed event path, bounded awareness and closed-loop response."""

import csv
from types import SimpleNamespace
from common.bsm_codec import BasicSafetyMessage, encode_bsm_uper, decode_bsm_uper
from common.config_schema import SafetyConfig
from simulation.scenarios.fleet import build_engine, scenario_config
from simulation.safety import FollowingCar
from simulation.cli import main
from simulation.dashboard import stream
from vehicles.mobility_model import cartesian_to_wgs84


def experiment(mode="cooperative", gateway=True, n=6, seconds=5, **kwargs):
    cfg = scenario_config("accident", n, seconds, 42)
    cfg.safety = SafetyConfig(mode=mode, **kwargs)
    e = build_engine(cfg, gateway)
    m = e.run(seconds)
    assert m.totals["delivered"] == sum(v.stats.rx_bsm_count for v in e.vehicle_manager)
    return e.incident


def test_closed_loop():
    run = experiment()
    lead, first, *rear = run.cars
    assert lead.hit_at == 2
    assert first.first_route == "Gateway"
    assert 2 < first.warning_at <= first.brake_at < 2.5
    assert first.get_speed_mps(1.95) == 25
    assert first.get_speed_mps(4) < first.get_speed_mps(3) < 25
    assert rear[-1].speed < 25 and rear[-1].brake_reason == "V2X slowing"
    assert run.summary()["secondary"] == 0
    assert all(a.x >= b.x + 4.5 - 1e-6 for a, b in zip(run.cars, run.cars[1:]))


def test_no_impact_no_braking():
    run = experiment(impact_s=None, n=4, seconds=3)
    assert run.summary()["collisions"] == 0
    assert all(c.speed == 25 and c.brake_at is None for c in run.cars)


def test_disconnected_pair_falls_back_to_sensing():
    run = experiment(n=2, gateway=False)
    follower = run.cars[1]
    assert follower.warning_at is None
    assert follower.brake_reason == "Driver brake"
    assert follower.brake_at >= 2.85 - 1e-8
    assert run.summary()["secondary"] == 1


def test_no_decode_no_remote_action(monkeypatch):
    from vehicles.vehicle import Vehicle

    monkeypatch.setattr(Vehicle, "receive_frame", lambda *args, **kwargs: None)
    run = experiment(seconds=2.6)
    assert all(not c.tracks and c.brake_at is None for c in run.cars)


def test_alert_only_does_not_trigger_automatic_response():
    local = experiment("local", seconds=3)
    warning = experiment("warning", seconds=3)
    assert not local.cars[1].tracks
    assert warning.cars[1].warning_at < warning.cars[1].brake_at < local.cars[1].brake_at
    assert warning.cars[-1].brake_at is None


def test_dense_queue_counts_each_contact_once():
    run = experiment("local", spacing_m=14, seconds=5)
    assert run.summary()["secondary"] >= 2
    assert len(run.events) == len({r["vehicle"] for r in run.events})
    assert all(c.speed >= 0 for c in run.cars)


def test_simulation_trailer_and_expiry():
    cfg = SafetyConfig()
    car = FollowingCar(0, cfg)
    peer = SimpleNamespace(ref_lat=37.7749, ref_lon=-122.4194)
    lat, lon, _ = cartesian_to_wgs84(50, 4, 1.5)
    bsm = BasicSafetyMessage.create(
        msg_cnt=1, vehicle_id=b"test", lat_deg=lat, lon_deg=lon, heading_deg=90, sec_mark=0
    )
    normal = encode_bsm_uper(bsm)
    for event in ["braking", "impact"]:
        bsm.simulation_event = event
        raw = encode_bsm_uper(bsm)
        assert raw.startswith(normal)
        assert decode_bsm_uper(raw).simulation_event == event
    car.receive(peer, bsm, 1, 0, False)
    assert not car.tracks
    car.receive(peer, bsm, 1, 0.99, False)
    assert len(car.tracks) == 1
    car.decide(1, None)
    assert car.command < 0 and car.command >= -2.4
    car.decide(2, None)
    assert not car.tracks and car.command == 0
    bsm.heading = 0
    car.receive(peer, bsm, 3, 3, False)
    car.decide(3, None)
    assert car.command == 0


def test_study_files(tmp_path):
    main(["--safety-study", "--vehicles", "2", "-d", "3", "-o", str(tmp_path)])
    root = next((tmp_path / "runs").iterdir())
    with (root / "safety.csv").open() as f:
        assert [r["mode"] for r in csv.DictReader(f)] == ["local", "warning", "cooperative"]
    assert (root / "avoided.csv").exists()
    assert len(list(root.glob("*/speeds.csv"))) == 3


def test_dashboard_stream():
    rows = []
    stream(
        dict(
            scenario="accident",
            vehicles=4,
            seed=42,
            share=50,
            duration=4,
            gateway=True,
            interference=True,
        ),
        rows.append,
    )
    assert rows[0]["settings"]["response"] == "cooperative"
    assert rows[-1]["safety"]["stats"]["warned"] == 3
    assert rows[-1]["safety"]["cars"][1]["speed_kmh"] < 90
    assert rows[-1]["safety"]["impacts"][0]["time_s"] == 2
