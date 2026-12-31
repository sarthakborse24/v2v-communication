from simulation.scenarios.fleet import build_engine, scenario_config


def create_intersection_scenario(
    num_vehicles: int = 8,
    enable_gateway: bool = True,
    duration_s: float = 5.0,
    seed: int = 42,
):
    cfg = scenario_config("intersection", num_vehicles, duration_s, seed)
    engine = build_engine(cfg, enable_gateway)
    return engine, engine.run(duration_s)
