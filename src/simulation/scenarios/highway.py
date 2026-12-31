from simulation.scenarios.fleet import build_engine, scenario_config


def create_highway_scenario(
    num_vehicles: int = 12,
    highway_length_m: float = 1200.0,
    enable_gateway: bool = True,
    duration_s: float = 5.0,
    seed: int = 42,
):
    cfg = scenario_config("highway", num_vehicles, duration_s, seed)
    engine = build_engine(cfg, enable_gateway, highway_length_m)
    return engine, engine.run(duration_s)
