# V2X Gateway Simulator

Simulate Basic Safety Messages between DSRC and LTE C-V2X vehicles. Inspect individual receptions in a local dashboard or run paired experiments with the roadside gateway enabled and disabled.

The simulator uses Python and SimPy. It models radio propagation statistically and uses a subset of the message formats. Results describe this software model. Independent interoperability, physical radio performance and standards compliance remain unverified.

## Run locally

Use Python 3.11 or newer. The following commands are for PowerShell.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe main.py --dashboard --port 8766
```

Open [Traffic lab](http://127.0.0.1:8766/). The first run starts automatically. On Windows, [Dashboard.ps1](Dashboard.ps1) can also locate a compatible interpreter and start the browser. Use the printed process ID to stop the background server. For the foreground CLI, press Ctrl+C.

Choose a scenario, fleet size, DSRC share, duration, seed and radio settings. Select a vehicle to inspect speed and coordinates. The simulation streams snapshots to the browser. Pause, rewind, scrub and speed changes control playback while computation continues. Export JSON saves the sampled timeline and final summary. The dashboard binds to IPv4 loopback, accepts one run at a time, and caps runs at 60 vehicles and 60 seconds.

For a packaged installation run `python -m pip install .` and use `v2x-gateway` in place of `python main.py`. The tested Windows Python 3.12 package versions are in [requirements-win-py312.lock](requirements-win-py312.lock).

## Watch vehicles react to an accident

The dashboard opens **Accident response** with six cars traveling at 90 km/h. At 2 s the lead vehicle hits a simulated obstacle. Select car 02 and use **Replay impact** at 0.25× to see its first warning, first brake and speed curve. The other car icons show their own speeds. The roster reports each car's current response. The chart highlights the selected car in green. The illustration expands spacing near stops. Use the reported gap for distance measurements.

Use **Compare 3 modes** after a run to simulate the other two policies with the same settings. The table summarizes completed runs, even during a replay. Changes to the form take effect on the next **Run simulation**.

```powershell
python main.py --config configs/accident.yaml
python main.py --config configs/accident.yaml --safety-study --repeats 5
python main.py --scenario accident --vehicles 6 --response warning --no-gateway
```

The [incident controller](src/simulation/safety.py) advances all cars together every 50 ms. A contact sets an impact flag and stops the affected car. Later contacts are secondary impacts. A braking car also broadcasts its own state, which can warn following vehicles beyond the first car's range. Cars do not blindly relay an instruction to brake.

The simulator adds a private five-byte trailer to the signed payload for impact or braking events. It travels through the existing DSRC and C-V2X stacks and gateway. Ordinary messages keep their original encoding. This is a simulator extension outside the J2735 subset. Each receiver builds a local table from successfully decoded messages, keyed by the temporary vehicle ID. The controller filters old, out-of-order, opposite-direction, adjacent-lane and behind-vehicle warnings. Records expire after 0.6 s by default.

| Response | Model assumption |
| --- | --- |
| Local sensing | The controller ignores radio messages. Local detection of a closing gap starts the simulated driver's reaction timer. Radio traffic continues for comparable channel conditions. |
| Driver warning | A fresh warning shortens the assumed local reaction delay to 65% of the configured driver delay. |
| V2X + auto brake | An in-path alert can initiate mild slowing. Stronger braking uses a local observation of the preceding vehicle. Confirmed braking can continue through lost messages. |

A study writes **safety.csv** for each mode and seed, **paired.csv** for within-seed differences, and **avoided.csv** for an interval on mean secondary impacts avoided. Per-run files include **vehicles.csv**, **speeds.csv**, and **impacts.csv** when contact occurs. Alert and brake times in vehicles.csv are absolute simulation seconds. Mean warning and brake delays in safety.csv are relative to the first impact. A warning can arrive after local braking. Set `safety.impact_s` to null in YAML to evaluate false braking without a crash.

This experiment uses one straight lane, fixed vehicle lengths, a simulated contact sensor, idealized local measurements, a persistent obstruction and an abrupt stop at contact. It does not simulate crash deformation, steering, emergency services, clearance by responders or a calibrated human driver. The response constants are experimental assumptions. Never connect this model to vehicle actuators.

## Run experiments

```powershell
python main.py --list-scenarios
python main.py --scenario highway --vehicles 10 --duration 5 --compare --repeats 5 --generate-plots
python main.py --scenario intersection --vehicles 10 --duration 5 --compare --repeats 5
python main.py --scenario congestion --sweep 6,12,24 --seed 100 --repeats 3 --compare --generate-plots
python main.py --scenario braking --vehicles 12 --duration 8 --dsrc-percent 25
python main.py --config configs/default.yaml --duration 2
python main.py --generate-pki --vehicles 10
python -m pytest
```

| Scenario | Behavior |
| --- | --- |
| accident | Closed-loop braking after a lead vehicle impact |
| highway | Three lanes with distinct eastbound speeds and Rician fading |
| intersection | Four approaches with a slowdown near the junction, urban NLOS and Rayleigh fading |
| congestion | Closely spaced vehicles traveling at 5 m/s |
| braking | Lead vehicles slow after one second, followed by staged deceleration in each row |
| outage | Gateway unavailable for broadcasts during the middle third of the experiment |
| mixed_stack | Paired highway runs with gateway off and on |

The CLI defaults to ten vehicles, five seconds, 10 Hz and seed 42. YAML settings override the defaults. Explicit CLI arguments override YAML. A fleet size override rebuilds a balanced single-radio fleet unless you specify `--dsrc-percent`. The supplied highway YAML intentionally uses ten DSRC vehicles. For a dual-radio fleet set `num_dual_vehicles` alongside the two single-radio counts in YAML. A dual-radio sender alternates technologies and accepts either radio directly.

The security configuration supports simulated pseudonym rotation, per-run certificates, an optional list of revoked vehicles and an optional position consistency flag. To revoke both pseudonyms for the first vehicle set `security.enable_revocation_check` to true and `security.revoked_vehicles` to `[1]`. The PKI export writes public CA and gateway certificates into a new run folder. Each simulation generates its own credentials in memory.

## What the numbers mean

Each original broadcast creates one delivery opportunity per other vehicle. A ten-vehicle run with 500 broadcasts has 4,500 opportunities regardless of gateway state. The simulator drains outstanding deliveries after the generation window. It checks the opportunity count and reconciles accepted messages with the vehicle counters during batch runs.

* **Fleet delivery ratio** divides successful application decodes by all opportunities. A missing route, failed gateway ingress, or receiver rejection counts as a loss. This differs from the channel-only figures in the legacy files under `results/plots` and `results/reports`.
* **Direct and cross-technology delivery ratios** use their own opportunity counts. A missing route type has a null ratio. Distance is original sender to intended receiver at transmission. Technology in the distance reports refers to the intended receiving radio.
* **Gateway ingress** counts packets presented to the translation pipeline after radio checks. Forwarding counts one outgoing broadcast. A broadcast can reach multiple peers or none.
* **Modeled latency** uses stack airtime, a FIFO gateway server with configurable service time (2 ms by default), and outgoing airtime. Successful messages contribute to the latency distribution. **Host processing** measures actual Python gateway calls with a monotonic timer and is logged separately. Stage totals cover completed stages.
* **Interference** uses overlapping transmissions on the same radio and subchannel. Each overlap contributes path-loss-adjusted power for the whole frame. This approximation omits partial overlap weighting, waveform simulation, full MAC scheduling, retransmissions and building geometry. The continuous DSRC control channel is fixed at 178. MAC interval fields do not introduce channel switching.
* **Awareness** includes unique directed pairs, mean inter-reception interval and mean peak information age for successive successful receptions. Close approaches are constant-velocity projections below 2.5 m within three seconds. Optional position checks flag jumps exceeding 3 m plus 90 m/s times elapsed time. These are exploratory simulation samples, unsuitable for driving decisions.

## Inspect the output

Every invocation creates a timestamped directory under `results/runs` or the chosen output directory's `runs` folder. Existing plots and reports remain untouched.

| File | What to inspect |
| --- | --- |
| runs.csv | Per-seed counts, delays, CPU time and wall time |
| paired.csv and pair-*.json | Within-seed changes for matched gateway states |
| statistics.csv | Sample means, standard deviations and two-sided Student t intervals across seeds |
| config.json and summary.json | Resolved inputs, failure counts, latency, alerts and measured processing |
| reports/ | Distance bins, time series, recent packets, gateway events, stage totals and any alerts |
| plots/ and comparison.png | Optional plots for delivery, latency, link quality and failure counts |

A single repeat has no confidence interval. The same seed fixes fleet assignment, broadcast phases and independent radio random streams. Gateway transmissions may still cause physical interference. Keys, certificate identities and host timings vary between executions.

The collector keeps full counters and distance bins while retaining the latest 100,000 raw records per type and 10,000 alerts. Delivery percentiles use a uniform reservoir of up to 100,000 samples. Gateway P95 uses recent events. Large experiments still require work proportional to vehicle pairs, and overload can create a long service backlog. Begin with a short run.

### Example paired experiment

Five seeds from 42 through 46, ten vehicles split evenly between radios, five seconds per run, default modeled service and interference enabled.

| Scenario | Gateway off | Gateway on | Mean paired change | 95% interval in percentage points |
| --- | ---: | ---: | ---: | ---: |
| Highway | 29.75% | 56.01% | +26.26 pp | +20.79 to +31.74 |
| Intersection | 5.64% | 6.34% | +0.71 pp | +0.47 to +0.94 |

The intersection experiment starts with vehicles still approaching the junction. The short observation window and NLOS assumption limit the interpretation of this result. Increase duration and repeat count before drawing broader conclusions.

## Implementation and validation

* [Simulation engine](src/simulation/engine.py) and [scenario construction](src/simulation/scenarios/fleet.py)
* [Fleet accounting tests](tests/integration/test_fleet_outcomes.py) and [gateway integration tests](tests/integration/test_gateway_end_to_end.py)
* [Architecture](docs/architecture.md), [security design](docs/security_design.md) and [model deviations](docs/deviations.md)
* [Standards traceability](docs/standards_traceability.md) and [hardware interface](docs/hardware_interface.md)

## License

MIT License — Copyright (c) 2026 Sarthak Borse.
