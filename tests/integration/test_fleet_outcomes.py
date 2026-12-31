"""End-to-end invariants for the experiment runner, radios and dashboard."""

import json
import pytest
from pydantic import ValidationError
from common.config_schema import V2XSimConfig
from simulation.cli import main
from simulation.dashboard import stream, page
from simulation.experiments import interval
from simulation.scenarios.fleet import build_engine, scenario_config
from simulation.scenarios.mixed_stack import compare
from vehicles.vehicle import Vehicle


def run(name="highway", n=6, d=0.4, seed=42, on=True):
    e = build_engine(scenario_config(name, n, d, seed), on)
    return e, e.run(d)


@pytest.mark.parametrize("name", ["highway", "intersection", "outage", "congestion", "braking"])
def test_conservation(name):
    e, m = run(name)
    result = m.summary()
    assert result["attempts"] == result["transmitted"] * 5 == 120
    assert result["delivered"] == sum(v.stats.rx_bsm_count for v in e.vehicle_manager)
    assert sum(m.failures.values()) + result["delivered"] == 120
    assert all(r.sender_id != r.receiver_id for r in m.rx_records)
    assert not e.gateway.forwarder.outbound_cv2x_queue and not e.gateway.forwarder.outbound_dsrc_queue
    assert all(
        not v.dsrc_stack or v.dsrc_stack.mac.dequeue_next_frame() is None for v in e.vehicle_manager
    )
    assert all(r.latency_ms == pytest.approx(1000 * (r.rx_time_s - r.tx_time_s)) for r in m.rx_records)
    assert all(r.latency_ms >= 3 for r in m.rx_records if r.delivered and r.is_gateway_bridged)
    if name == "outage":
        assert m.failures["outage"] > 0


def test_receiver_rejection_is_a_drop(monkeypatch):
    monkeypatch.setattr(Vehicle, "receive_frame", lambda *args, **kwargs: None)
    _, m = run()
    assert m.failures["rejected"] > 0
    assert not m.get_total_delivered_count()
    assert m.get_latency_percentiles()["count"] == 0


def test_comparable_pairs():
    _, a = run(on=False)
    _, b = run()
    result = compare(a.summary(), b.summary())
    assert result["additional_deliveries"] > 0
    assert a.failures["no_route"] == b.summary()["cross_attempts"] == 72
    assert a.summary()["cross_delivered"] == 0
    assert [r.prx_dbm for r in a.rx_records if not r.is_gateway_bridged] == [
        r.prx_dbm for r in b.rx_records if not r.is_gateway_bridged
    ]


def test_reproducible():
    def trace():
        _, m = run(n=12, d=1.6)
        return [(r.delivered, r.reason, r.latency_ms, r.sinr_db) for r in m.rx_records]

    assert trace() == trace()


def test_overlap():
    cfg = scenario_config("congestion", 20, 0.3, 10)
    cfg.simulation.bsm_rate_hz = 50
    cfg.cv2x.num_subchannels = 1
    cfg.channel.enable_interference = False
    off = build_engine(cfg, False).run(0.3)
    cfg.channel.enable_interference = True
    on = build_engine(cfg, False).run(0.3)
    assert off.totals["overlap"] == 0 < on.totals["overlap"]
    assert on.get_total_delivered_count() < off.get_total_delivered_count()


def test_sensitivity_not_security():
    cfg = scenario_config("highway", 4, 0.3, 1)
    cfg.dsrc.tx_power_dbm = cfg.cv2x.tx_power_dbm = -30
    e = build_engine(cfg)
    m = e.run(0.3)
    assert m.failures["sensitivity"] > 0
    assert not sum(v.stats.rx_security_failed for v in e.vehicle_manager)


def test_dual_radio_does_not_duplicate():
    cfg = scenario_config("highway", 4, 0.4, 11)
    cfg.num_dual_vehicles = 1
    e = build_engine(cfg)
    m = e.run(0.4)
    dual = next(v.vehicle_id for v in e.vehicle_manager if v.technology.value == "DUAL_STACK")
    assert {t.technology for t in m.tx_records if t.sender_id == dual} == {"DSRC", "CV2X"}
    keys = {(r.sender_id, r.receiver_id, r.tx_time_s) for r in m.rx_records}
    assert len(keys) == 80
    assert all(not r.is_gateway_bridged for r in m.rx_records if r.receiver_id == dual)


def test_revocation_and_rotation():
    cfg = scenario_config("congestion", 10, 0.4, 12)
    cfg.security.enable_revocation_check = True
    cfg.security.revoked_vehicles = [1]
    cfg.security.pseudonym_rotation_interval_s = 0.15
    e = build_engine(cfg)
    v = e.vehicle_manager.get_vehicle("veh_01")
    stack = v.dsrc_stack or v.cv2x_stack
    assert stack.cert_manager.num_pseudonyms == 2
    m = e.run(0.4)
    assert not any(r.delivered for r in m.rx_records if r.sender_id == "veh_01")
    assert any(r.delivered for r in m.rx_records if r.sender_id == "veh_10")
    assert m.failures["revoked"] > 0
    assert stack.cert_manager._last_rotation_time > e.base_epoch_s


def test_gateway_backlog_drains():
    cfg = scenario_config("congestion", 6, 0.2, 42)
    cfg.gateway.service_ms = 40
    e = build_engine(cfg)
    m = e.run(0.2)
    assert m.get_gateway_summary()["mean_queue_ms"] > 0
    assert m.get_total_rx_attempts() == 60
    assert e.env.now > 0.2


@pytest.mark.parametrize(
    "flag,value",
    [
        ("--duration", "nan"),
        ("--duration", "0"),
        ("--vehicles", "0"),
        ("--seed", "-1"),
        ("--repeats", "0"),
    ],
)
def test_invalid_cli(flag, value):
    with pytest.raises(SystemExit) as err:
        main([flag, value])
    assert err.value.code == 2


def test_configuration_and_reports(tmp_path):
    path = tmp_path / "case.yaml"
    path.write_text(
        "num_dsrc_vehicles: 4\nnum_cv2x_vehicles: 0\nsimulation: {bsm_rate_hz: 5, duration_seconds: 0.4}\n"
    )
    main(["--config", str(path), "-o", str(tmp_path), "--compare", "--repeats", "2"])
    results = [json.loads(p.read_text()) for p in tmp_path.rglob("summary.json")]
    assert len(results) == 4
    assert all(r["transmitted"] == 8 and r["cross_pdr"] is None for r in results)
    assert next(tmp_path.rglob("paired.csv")).exists()
    assert next(tmp_path.rglob("statistics.csv")).exists()
    with pytest.raises(ValidationError):
        V2XSimConfig(foo=True)


def test_pki_export(tmp_path):
    main(["--generate-pki", "-v", "2", "-o", str(tmp_path)])
    assert len(list(tmp_path.rglob("*.cert"))) == 3


def test_dashboard_and_statistics():
    frames = []
    stream(
        dict(
            scenario="braking",
            vehicles=4,
            share=50,
            duration=2,
            seed=42,
            gateway=True,
            interference=True,
        ),
        frames.append,
    )
    assert frames[-1]["done"] and frames[-1]["attempts"] == 240
    assert frames[-1]["time"] >= 2
    assert min(v[2] for v in frames[-1]["positions"]) < 25
    assert "/*RECORDING*/null" not in page(frames)
    assert interval([1])["high95"] is None
    assert interval([1, 2, 3])["low95"] < 2 < interval([1, 2, 3])["high95"]


def test_approach_metrics():
    from simulation.awareness import closest_approach

    assert closest_approach((20, 1), (-10, 0)) == (2, 1)
    assert closest_approach((20, 0), (5, 0)) is None
    assert closest_approach((20, 0), (0, 0)) is None
    _, m = run("congestion")
    assert all(m.profile[k] > 0 for k in ("parse", "validate", "verify", "sign", "translate"))


def test_summary_survives_eviction():
    from simulation.metrics.collector import MetricsCollector
    from collections import deque

    m = MetricsCollector()
    m.rx_records = deque(maxlen=2)
    for i in range(10):
        m.record_rx(i, "a", "b", "DSRC", 1200, -70, 12, 0.9, i % 2 == 0, 2)
    assert m.get_total_delivered_count() == 5
    assert m.get_overall_pdr() == 0.5
    assert m.compute_binned_pdr()[-1]["total_attempts"] == 10
