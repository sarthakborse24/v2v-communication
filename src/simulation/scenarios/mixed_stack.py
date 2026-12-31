"""Paired comparison over the same ordered source and receiver population."""

from simulation.scenarios.fleet import build_engine, scenario_config


def compare(off, on):
    if off["attempts"] != on["attempts"] or off["transmitted"] != on["transmitted"]:
        raise ValueError("Paired scenarios must share the same opportunities")
    delta = on["delivered"] - off["delivered"]
    return dict(
        without_gateway=off,
        with_gateway=dict(
            on,
            gateway_forwarded=on["gateway"]["forwarded"],
            gateway_dropped=on["gateway"]["dropped"],
            mean_transit_ms=on["gateway"]["mean_transit_ms"],
        ),
        additional_deliveries=delta,
        pdr_gain_points=100 * (on["overall_pdr"] - off["overall_pdr"]),
        interoperability_gain_percent=100 * delta / off["delivered"] if off["delivered"] else None,
    )


def run_comparative_benchmark(num_vehicles=10, duration_s=4.0, seed=42):
    cfg = scenario_config("highway", num_vehicles, duration_s, seed)
    return compare(*(build_engine(cfg, state).run(duration_s).summary() for state in (False, True)))
