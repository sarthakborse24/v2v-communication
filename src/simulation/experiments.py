"""Reproducible experiment output. All exports are per-run or per-batch."""

import csv
from dataclasses import asdict
import json
from statistics import mean, stdev
import time
from scipy.stats import t
from simulation.metrics.reporter import SimulationReporter, plt
from simulation.scenarios.fleet import build_engine
from simulation.scenarios.mixed_stack import compare


def write_json(path, data):
    path.write_text(json.dumps(data, indent=2, allow_nan=False), encoding="utf8")


def table(path, rows):
    rows = iter(rows)
    first = next(rows, None)
    if first is None:
        return
    with path.open("w", newline="", encoding="utf8") as file:
        writer = csv.DictWriter(file, fieldnames=list(first))
        writer.writeheader()
        writer.writerow(first)
        writer.writerows(rows)


def diagnostics(folder, m):
    timeline = []
    for second, c in sorted(m.seconds.items()):
        timeline.append(
            dict(
                second=second,
                attempts=c["attempts"],
                delivered=c["delivered"],
                pdr=c["delivered"] / c["attempts"],
                mean_ms=c["latency"] / c["delivered"] if c["delivered"] else None,
                overlap=c["overlap"],
                mean_sinr=c["sinr"] / c["samples"] if c["samples"] else None,
            )
        )
    table(folder / "alerts.csv", m.alerts)
    table(folder / "timeline.csv", timeline)
    table(folder / "profile.csv", (dict(stage=k, total_host_ms=v) for k, v in m.profile.items()))
    table(folder / "recent_packets.csv", (asdict(row) for row in m.rx_records))
    table(folder / "recent_gateway.csv", (asdict(row) for row in m.gateway_records))
    return timeline


def plots(folder, m, timeline):
    fig, axes = plt.subplots(2, 2, figsize=(12, 8), layout="constrained")
    for ax, field, title in zip(
        axes.flat,
        ["pdr", "mean_ms", "mean_sinr"],
        ["Delivery ratio", "Mean delay (ms)", "Mean SINR (dB)"],
    ):
        ax.plot([r["second"] for r in timeline], [r[field] for r in timeline], "o-", color="#087f79")
        ax.set(title=title, xlabel="Transmit time (s)")
        ax.grid(alpha=0.2)
    axes[1, 1].barh(list(m.failures), list(m.failures.values()), color="#bd5931")
    axes[1, 1].set_title("Undelivered opportunities")
    fig.savefig(folder / "diagnostics.png", dpi=160)
    plt.close(fig)


def interval(values):
    avg = mean(values)
    if len(values) < 2:
        return dict(mean=avg, n=1, sd=None, low95=None, high95=None)
    sd = stdev(values)
    margin = float(t.ppf(0.975, len(values) - 1)) * sd / len(values) ** 0.5
    return dict(mean=avg, n=len(values), sd=sd, low95=avg - margin, high95=avg + margin)


def batch(configs, states, root, generate_plots):
    rows = []
    paired = []
    for index, cfg in enumerate(configs):
        summaries = []
        for enabled in states:
            folder = (
                root
                / f"{index+1:03d}-{cfg.scenario}-seed{cfg.simulation.seed}-{'on' if enabled else 'off'}"
            )
            folder.mkdir(parents=True)
            write_json(folder / "config.json", cfg.model_dump())
            engine = build_engine(cfg, enabled)
            begin = time.perf_counter()
            cpu = time.process_time()
            m = engine.run(cfg.simulation.duration_seconds)
            result = m.summary()
            if engine.incident:
                result["safety"] = engine.incident.summary()
                table(folder / "vehicles.csv", engine.incident.rows())
                table(folder / "speeds.csv", engine.incident.path)
                table(folder / "impacts.csv", engine.incident.events)
            result.update(
                gateway_enabled=enabled,
                wall_seconds=time.perf_counter() - begin,
                cpu_seconds=time.process_time() - cpu,
            )
            if result["delivered"] != sum(v.stats.rx_bsm_count for v in engine.vehicle_manager):
                raise RuntimeError("Receiver and delivery counts disagree")
            if result["attempts"] != result["transmitted"] * (len(engine.vehicle_manager) - 1):
                raise RuntimeError("Incomplete receiver accounting")
            summaries.append(result)
            write_json(folder / "summary.json", result)
            reporter = SimulationReporter(m, folder)
            timeline = diagnostics(reporter.reports_dir, m)
            if generate_plots:
                reporter.generate_all_reports()
                plots(reporter.plots_dir, m, timeline)
            else:
                reporter.export_pdr_csv()
                reporter.export_summary_json_or_csv()
            row = dict(
                scenario=cfg.scenario,
                vehicles=len(engine.vehicle_manager),
                seed=cfg.simulation.seed,
                gateway=enabled,
                **{k: v for k, v in result.items() if not isinstance(v, dict)},
                **result["gateway"],
                p95_ms=result["latency"]["p95_ms"] if result["delivered"] else None,
            )
            rows.append(row)
            ratio = f'{result["overall_pdr"]:.2%}' if result["attempts"] else "N/A"
            p95 = f"{row['p95_ms']:.3f} ms" if result["delivered"] else "N/A"
            print(
                f'{folder.name} | decoded {result["delivered"]}/{result["attempts"]} | PDR {ratio} | P95 {p95}'
            )
        if states == (False, True):
            pair = compare(*summaries)
            write_json(root / f"pair-{index+1:03d}.json", pair)
            paired.append(
                dict(
                    scenario=cfg.scenario,
                    vehicles=row["vehicles"],
                    seed=row["seed"],
                    gain_points=pair["pdr_gain_points"],
                    additional_deliveries=pair["additional_deliveries"],
                )
            )
            print(f'Paired PDR change {pair["pdr_gain_points"]:+.2f} percentage points')
    table(root / "runs.csv", rows)
    table(root / "paired.csv", paired)
    stats = []
    for source, fields in [
        (rows, ["overall_pdr", "direct_pdr", "cross_pdr", "p95_ms", "tx_kbps", "mean_processing_ms"]),
        (paired, ["gain_points", "additional_deliveries"]),
    ]:
        groups = {}
        for r in source:
            groups.setdefault((r["scenario"], r["vehicles"], r.get("gateway", "paired")), []).append(r)
        for (name, n, state), group in groups.items():
            for key in fields:
                values = [
                    r[key]
                    for r in group
                    if r[key] is not None
                    and (key != "mean_processing_ms" or r["total_ingress"])
                    and (key != "overall_pdr" or r["attempts"])
                ]
                if values:
                    stats.append(
                        dict(scenario=name, vehicles=n, gateway=state, metric=key, **interval(values))
                    )
    table(root / "statistics.csv", stats)
    if generate_plots and len(rows) > 1:
        fig, ax = plt.subplots(figsize=(8, 4), layout="constrained")
        for state in states:
            series = [r for r in stats if r["metric"] == "overall_pdr" and r["gateway"] == state]
            series.sort(key=lambda r: r["vehicles"])
            ax.errorbar(
                [r["vehicles"] for r in series],
                [r["mean"] for r in series],
                yerr=[r["high95"] - r["mean"] if r["n"] > 1 else 0 for r in series],
                marker="o",
                capsize=5,
                label="Gateway on" if state else "Gateway off",
            )
        ax.set(xlabel="Vehicles", ylabel="Delivery ratio", title="Fleet delivery by vehicle count")
        ax.legend()
        fig.savefig(root / "comparison.png", dpi=160)
        plt.close(fig)
    print("Results saved in", root.resolve())
