"""Command line interface for simulations, paired studies and live monitoring."""

import argparse
from datetime import datetime
from pathlib import Path
import yaml
from common.config_schema import V2XSimConfig
from monitoring.logger import configure_logging

SCENARIOS = {
    "highway": "Three eastbound lanes",
    "intersection": "Four approaches, urban NLOS",
    "congestion": "Dense, slow highway traffic",
    "braking": "Staggered emergency braking",
    "accident": "Connected incident response in a single lane",
    "outage": "Gateway offline during middle third",
    "mixed_stack": "Paired highway benchmark",
}


def main(argv=None):
    p = argparse.ArgumentParser(prog="v2x-gateway")
    p.add_argument("-s", "--scenario", choices=SCENARIOS)
    p.add_argument("--config", type=Path)
    p.add_argument("-d", "--duration", type=float)
    p.add_argument(
        "-v", "--vehicles", type=int, help="Total fleet, balanced single-stack split by default"
    )
    p.add_argument("--dsrc-percent", type=float)
    p.add_argument("--seed", type=int)
    p.add_argument("--repeats", type=int, default=1)
    p.add_argument("--sweep", type=str, help="Comma-separated vehicle counts")
    group = p.add_mutually_exclusive_group()
    group.add_argument("--no-gateway", action="store_true")
    group.add_argument("--compare", action="store_true")
    p.add_argument(
        "--safety-study", action="store_true", help="Compare all three accident response policies"
    )
    p.add_argument("--response", choices=["local", "warning", "cooperative"])
    p.add_argument("--impact", type=float, help="Simulated crash time in seconds")
    p.add_argument("-o", "--output-dir", type=Path)
    p.add_argument("-l", "--log-level", choices=["DEBUG", "INFO", "WARNING", "ERROR"])
    p.add_argument("--generate-plots", action="store_true")
    p.add_argument("--generate-pki", action="store_true")
    p.add_argument("--list-scenarios", action="store_true")
    p.add_argument("--dashboard", action="store_true")
    p.add_argument("--port", type=int, default=8765)
    a = p.parse_args(argv)
    if a.list_scenarios:
        for k, v in SCENARIOS.items():
            print(f"{k:16} {v}")
        return
    configure_logging(a.log_level or "WARNING", enable_file=False)
    if a.dashboard:
        from simulation.dashboard import serve

        serve(a.port)
        return
    try:
        raw = (
            yaml.safe_load(a.config.read_text(encoding="utf8"))
            if a.config
            else {"simulation": {"duration_seconds": 5}, "log_level": "WARNING"}
        )
        cfg = V2XSimConfig.model_validate(raw)
        if a.safety_study or a.response or a.impact is not None:
            if a.scenario and a.scenario != "accident":
                p.error("Safety controls require --scenario accident")
            a.scenario = "accident"
        if a.scenario:
            cfg.scenario = a.scenario
            cfg.channel.environment = "urban_intersection" if a.scenario == "intersection" else "highway"
        elif cfg.scenario == "intersection" and "environment" not in raw.get("channel", {}):
            cfg.channel.environment = "urban_intersection"
        if cfg.scenario == "accident" and not a.config:
            cfg.simulation.duration_seconds = 27
        if a.response:
            cfg.safety.mode = a.response
        if a.impact is not None:
            cfg.safety.impact_s = a.impact
        if a.duration is not None:
            cfg.simulation.duration_seconds = a.duration
        if a.seed is not None:
            cfg.simulation.seed = a.seed
        if a.log_level:
            cfg.log_level = a.log_level
        if (
            cfg.scenario == "accident"
            and cfg.safety.impact_s is not None
            and cfg.safety.impact_s >= cfg.simulation.duration_seconds
        ):
            p.error("Impact must occur before the simulation ends")
        if a.no_gateway and cfg.scenario == "mixed_stack":
            p.error("mixed_stack requires both gateway states")
        if a.repeats < 1 or (a.sweep and a.vehicles is not None):
            p.error("Use positive repeats and either --sweep or --vehicles")
        sizes = list(dict.fromkeys(map(int, a.sweep.split(",")))) if a.sweep else [a.vehicles]
        configs = []
        for n in sizes:
            c = cfg.model_copy(deep=True)
            if n is not None or a.dsrc_percent is not None:
                if n is None:
                    n = c.num_dsrc_vehicles + c.num_cv2x_vehicles + c.num_dual_vehicles
                if not 1 <= n <= 400 or a.dsrc_percent is not None and not 0 <= a.dsrc_percent <= 100:
                    p.error("Invalid vehicle count or DSRC percentage")
                c.num_dsrc_vehicles = (
                    (n + 1) // 2 if a.dsrc_percent is None else round(n * a.dsrc_percent / 100)
                )
                c.num_cv2x_vehicles = n - c.num_dsrc_vehicles
                c.num_dual_vehicles = 0
            for repeat in range(a.repeats):
                c.simulation.seed = cfg.simulation.seed + repeat
                configs.append(V2XSimConfig.model_validate(c.model_dump()))
    except (OSError, ValueError, yaml.YAMLError) as exc:
        p.error(str(exc))
    root = (a.output_dir or Path(cfg.results_dir)) / "runs" / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    root.mkdir(parents=True)
    configure_logging(cfg.log_level, root / "logs", enable_file=cfg.log_level == "DEBUG")
    if a.generate_pki:
        from certificates.generate_pki import build_simulated_pki

        c = configs[0]
        build_simulated_pki(
            c.num_dsrc_vehicles + c.num_cv2x_vehicles + c.num_dual_vehicles,
            certs_per_vehicle=c.security.pseudonym_pool_size,
            save_dir=root / "certificates",
        )
        print("Saved simulated public CA and gateway certificates in", root / "certificates")
        return
    from simulation.experiments import batch

    states = (False, True) if a.compare or cfg.scenario == "mixed_stack" else (not a.no_gateway,)
    if a.safety_study:
        if a.compare or a.response:
            p.error("Use --safety-study independently of --compare and --response")
        from simulation.safety import study

        study(configs, states[0], root)
    else:
        batch(configs, states, root, a.generate_plots)
