"""Shared scenario builder. Fleet membership is independent of road geometry."""

import random
from simulation.safety import FollowingCar
from certificates.generate_pki import build_simulated_pki
from common.config_schema import V2XSimConfig
from cv2x.stack import CV2XStack, LTE_V2X_MCS_TABLE
from dsrc.stack import DSRCStack
from gateway.gateway import V2XGateway
from simulation.channel.fading import FadingType
from simulation.channel.path_loss import PathLossType
from simulation.engine import SimulationEngine
from vehicles.mobility_model import LinearMobilityModel, IntersectionMobilityModel
from vehicles.vehicle import Vehicle
from vehicles.vehicle_manager import VehicleManager


class BrakingModel(LinearMobilityModel):
    """Constant deceleration after a reaction delay, stopping without reversing."""

    def __init__(self, delay, **kwargs):
        super().__init__(**kwargs)
        self.delay = delay

    def get_speed_mps(self, t):
        return max(0, self.initial_speed_mps - 6 * max(0, t - self.delay))

    def get_position(self, t):
        braking = min(max(0, t - self.delay), self.initial_speed_mps / 6)
        return (
            self.start_x + self.initial_speed_mps * (min(t, self.delay) + braking) - 3 * braking**2,
            self.start_y,
            self.start_z,
        )


def scenario_config(name, n, duration, seed):
    return V2XSimConfig(
        scenario=name,
        num_dsrc_vehicles=(n + 1) // 2,
        num_cv2x_vehicles=n // 2,
        simulation=dict(duration_seconds=duration, seed=seed),
        channel=dict(environment="urban_intersection" if name == "intersection" else "highway"),
    )


def build_engine(cfg, enabled=True, length=1200.0):
    seed = cfg.simulation.seed
    urban = cfg.scenario == "intersection"
    dense = cfg.scenario == "congestion"
    fleet = (
        ["DSRC"] * cfg.num_dsrc_vehicles
        + ["CV2X"] * cfg.num_cv2x_vehicles
        + ["DUAL_STACK"] * cfg.num_dual_vehicles
    )
    random.Random(seed).shuffle(fleet)
    n = len(fleet)
    sec = cfg.security
    if cfg.cv2x.mcs_index not in LTE_V2X_MCS_TABLE:
        raise ValueError("Unsupported C-V2X MCS. Choose an index from " + str(sorted(LTE_V2X_MCS_TABLE)))
    pki = build_simulated_pki(num_vehicles=n, certs_per_vehicle=sec.pseudonym_pool_size)
    for digest, cert in pki.entity_certs.items():
        if any(
            cert.to_be_signed.cert_id.startswith(f"Vehicle-{i}-Pseudo-") for i in sec.revoked_vehicles
        ):
            pki.revoked.add(digest)
    vm = VehicleManager()
    spacing = min(10 if dense else 80, length / max(2, n))
    for index, tech in enumerate(fleet):
        i = index + 1
        name = f"Vehicle-{i}"
        lane = index % 3
        if cfg.scenario == "accident":
            mobility = FollowingCar(length / 2 + 70 - index * cfg.safety.spacing_m, cfg.safety)
        elif urban:
            mobility = IntersectionMobilityModel(
                approach_from=("west", "east", "south", "north")[index % 4],
                approach_distance_m=120 + index // 4 * 40,
                cruise_speed_mps=14,
                slow_speed_mps=6,
            )
        else:
            args = dict(
                start_x=max(0, length / 2 - n * spacing / 4) + index // 3 * spacing,
                start_y=lane * 4,
                initial_speed_mps=5 if dense else (25, 28, 32)[lane],
                heading_deg=90,
            )
            mobility = (
                BrakingModel(1 + ((n - 1) // 3 - index // 3) * 0.6, **args)
                if cfg.scenario == "braking"
                else LinearMobilityModel(**args)
            )
        d = c = None
        if tech != "CV2X":
            d = DSRCStack(
                name,
                pki,
                mac_address=b"\x02" + i.to_bytes(5, "big"),
                default_mcs=cfg.dsrc.mcs_index,
                tx_power_dbm=cfg.dsrc.tx_power_dbm,
            )
            d.mac.sync_interval_ms = cfg.dsrc.sync_interval_ms
            d.mac.cch_interval_ms = cfg.dsrc.cch_interval_ms
            d.mac.guard_interval_ms = cfg.dsrc.guard_interval_ms
            d.verifier.replay_window_ms = sec.replay_window_ms
            d.cert_manager.rotation_interval_seconds = sec.pseudonym_rotation_interval_s
        if tech != "DSRC":
            c = CV2XStack(
                name,
                pki,
                source_l2_id=i.to_bytes(3, "big"),
                default_mcs=cfg.cv2x.mcs_index,
                tx_power_dbm=cfg.cv2x.tx_power_dbm,
                num_subchannels=cfg.cv2x.num_subchannels,
            )
            c.rng = random.Random(seed * 1000 + i)
            c.resource_pool.sensing_window_ms = cfg.cv2x.sensing_window_ms
            c.resource_pool.subchannel_size_prbs = cfg.cv2x.subchannel_prbs
            c.security.replay_window_ms = sec.replay_window_ms
            c.cert_manager.rotation_interval_seconds = sec.pseudonym_rotation_interval_s
        vm.add_vehicle(Vehicle(f"veh_{i:02d}", 1000 + i, tech, mobility, d, c))
    gw = None
    if enabled:
        cert = next(c for c in pki.entity_certs.values() if c.to_be_signed.cert_id == "V2X-Gateway")
        gw = V2XGateway(
            cert,
            pki.get_private_key(cert.compute_digest8()),
            pki,
            dedup_window_seconds=sec.dedup_window_seconds,
            replay_window_ms=sec.replay_window_ms,
            warn_latency_threshold_ms=cfg.gateway.max_gateway_latency_ms,
        )
        gw.log_every_message = cfg.gateway.log_every_message
        gw.translator.default_cv2x_mcs = cfg.cv2x.mcs_index
    return SimulationEngine(
        vm,
        gw,
        gateway_position=(0, 0, 8) if urban else (length / 2, -6, 6),
        gateway_range_m=300 if urban else 500,
        channel_model=(
            PathLossType.URBAN_NLOS
            if cfg.channel.environment == "urban_intersection"
            else PathLossType.HIGHWAY_LOS
        ),
        fading_type=FadingType.RAYLEIGH if urban else FadingType.RICIAN,
        seed=seed,
        config=cfg,
    )
