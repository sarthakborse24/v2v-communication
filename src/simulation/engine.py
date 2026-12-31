"""Discrete-event radio and gateway simulation. One outcome per BSM and peer."""

from dataclasses import dataclass, field
import math
import time
import numpy as np
import simpy
from simpy.rt import RealtimeEnvironment
from common.config_schema import V2XSimConfig
from common.exceptions import V2XError
from cv2x.stack import LTE_V2X_MCS_TABLE, PSCCH_SENSITIVITY_DBM
from dsrc.phy.dsrc_phy import DSRCPhyModel, DSRC_MCS_TABLE
from simulation.channel.fading import ChannelFadingSimulator, FadingType
from simulation.channel.interference import ChannelInterferenceModel
from simulation.channel.path_loss import PathLossCalculator, PathLossType
from simulation.metrics.collector import MetricsCollector
from simulation.awareness import observe
from simulation.safety import Incident


@dataclass(eq=False)
class Transmission:
    tech: str
    position: tuple
    power: float
    channel: int
    end: float
    overlaps: list = field(default_factory=list)


class SimulationEngine:
    def __init__(
        self,
        vehicle_manager,
        gateway=None,
        gateway_position=(0.0, 0.0, 5.0),
        gateway_tx_power_dbm=23.0,
        gateway_range_m=400.0,
        channel_model=PathLossType.HIGHWAY_LOS,
        fading_type=FadingType.RAYLEIGH,
        shadowing_enabled=True,
        tx_power_dbm=20.0,
        seed=42,
        config=None,
    ):
        cfg = self.config = config or V2XSimConfig()
        if config is None:
            cfg.dsrc.tx_power_dbm = cfg.cv2x.tx_power_dbm = tx_power_dbm
        self.env = RealtimeEnvironment(strict=False) if cfg.simulation.real_time else simpy.Environment()
        self.vehicle_manager = vehicle_manager
        self.gateway = gateway
        self.server = simpy.Resource(self.env, capacity=1)
        self.gateway_position = gateway_position
        self.gateway_x, self.gateway_y, self.gateway_z = gateway_position
        self.gateway_range_m = cfg.gateway.range_m or gateway_range_m
        self.gateway_tx_power_dbm = cfg.gateway.tx_power_dbm if config else gateway_tx_power_dbm
        self.metrics = MetricsCollector()
        self.active = []
        self.base_epoch_s = math.floor(time.time())
        self.path_loss = PathLossCalculator(
            PathLossType.FREE_SPACE if cfg.channel.model == "free_space" else channel_model,
            cfg.channel.carrier_frequency_hz,
        )
        seeds = np.random.SeedSequence(seed).spawn(7)
        self.rng = np.random.default_rng(seeds[0])
        self.draw = [np.random.default_rng(s) for s in seeds[1:4]]
        self.faders = [
            ChannelFadingSimulator(
                fading_type if cfg.channel.enable_fading else FadingType.NONE,
                shadowing_enabled=shadowing_enabled and cfg.channel.enable_fading,
                seed=s,
            )
            for s in seeds[4:]
        ]
        self.radio = {"DSRC": cfg.dsrc, "CV2X": cfg.cv2x}
        self.channels = {
            k: ChannelInterferenceModel(
                noise_figure_db=r.noise_figure_db
                + 10 * math.log10(cfg.channel.temperature_kelvin / 290),
                tx_antenna_gain_dbi=r.antenna_gain_dbi,
                rx_antenna_gain_dbi=r.antenna_gain_dbi,
            )
            for k, r in self.radio.items()
        }
        self.phy = DSRCPhyModel(default_mcs=cfg.dsrc.mcs_index)
        self.progress = None
        self.incident = Incident(self) if cfg.scenario == "accident" else None

    @property
    def current_wall_time_s(self):
        return self.base_epoch_s + self.env.now

    def run(self, duration_seconds=10.0):
        if not math.isfinite(duration_seconds) or duration_seconds <= 0 or not len(self.vehicle_manager):
            raise ValueError("Positive duration and a nonempty fleet required")
        self.duration = duration_seconds
        self.metrics.duration = duration_seconds
        if self.incident:
            self.env.process(self.incident.tick())
        for v in self.vehicle_manager:
            v.update_state(0)
            for stack in (v.dsrc_stack, v.cv2x_stack):
                if stack:
                    stack.cert_manager._last_rotation_time = self.base_epoch_s
            self.env.process(self._broadcast(v))
        # Stop generating at the horizon, then drain all outstanding deliveries.
        self.env.run()
        for v in self.vehicle_manager:
            v.update_state(duration_seconds)
        return self.metrics

    def _broadcast(self, v):
        period = 1 / self.config.simulation.bsm_rate_hz
        phase = self.rng.uniform(0, period)
        n = 0
        while phase + n * period < self.duration:
            yield self.env.timeout(max(0, phase + n * period - self.env.now))
            tech = v.technology.value
            if tech == "DUAL_STACK":
                tech = ("DSRC", "CV2X")[n % 2]
            stack = v.dsrc_stack if tech == "DSRC" else v.cv2x_stack
            cert, _ = stack.cert_manager.get_active_credentials(current_time=self.current_wall_time_s)
            stack.bsm_generator.update_vehicle_id(cert.compute_digest8()[-4:])
            frame = v.generate_bsm_payload(self.current_wall_time_s, self.env.now, tech)
            size = len(frame) if tech == "DSRC" else len(frame.raw_tb_bytes) + len(frame.raw_sci_bytes)
            self.metrics.record_tx(self.env.now, v.vehicle_id, tech, v.message_count, size)
            self.env.process(self._send(v, tech, frame, self.env.now, v.airtime_s))
            if self.progress and not self.incident:
                self.progress(self)
            n += 1

    def _air(self, tech, position, power, frame, airtime):
        tx = Transmission(
            tech, position, power, getattr(frame, "subchannel_index", 0), self.env.now + airtime
        )
        if self.config.channel.enable_interference:
            for other in self.active:
                if other.end > self.env.now and other.tech == tech and other.channel == tx.channel:
                    tx.overlaps.append((other.position, other.power))
                    other.overlaps.append((tx.position, tx.power))
        self.active.append(tx)
        yield self.env.timeout(airtime)
        self.active.remove(tx)
        return tx

    def _link(self, tx, pos, stream):
        radio = self.channels[tx.tech]
        loss = self.path_loss.compute_path_loss_db(math.dist(tx.position, pos))
        power = radio.compute_received_power_dbm(
            tx.power, self.faders[stream].compute_total_attenuation_db(loss)
        )
        interferers = [
            radio.compute_received_power_dbm(
                p, self.path_loss.compute_path_loss_db(math.dist(origin, pos))
            )
            for origin, p in tx.overlaps
        ]
        sinr = radio.compute_sinr_db(power, interferers)
        mcs = self.radio[tx.tech].mcs_index
        ok, pdr = radio.is_packet_delivered(sinr, tx.tech, mcs, self.draw[stream])
        threshold = (
            DSRC_MCS_TABLE[mcs].sensitivity_dbm
            if tx.tech == "DSRC"
            else max(
                PSCCH_SENSITIVITY_DBM, LTE_V2X_MCS_TABLE.get(mcs, LTE_V2X_MCS_TABLE[10]).sensitivity_dbm
            )
        )
        reason = None if ok else "channel"
        if (
            not ok
            and interferers
            and radio.compute_pdr(radio.compute_sinr_db(power), tx.tech, mcs) > pdr
        ):
            reason = "channel_with_overlap"
        if power < threshold:
            reason = "sensitivity"
        return power, sinr, pdr, reason

    def _receive(self, sender, peer, tech, frame, start, tx=None, reason=None, bridge=False):
        pos = peer.mobility_model.get_position(start)
        distance = math.dist(sender.mobility_model.get_position(start), pos)
        power = sinr = None
        pdr = 0.0
        if tx:
            power, sinr, pdr, reason = self._link(
                tx, peer.mobility_model.get_position(self.env.now), 2 if bridge else 0
            )
            if reason is None:
                if peer.receive_frame(frame, power, sinr, self.current_wall_time_s) is None:
                    reason = peer.last_failure or "rejected"
                elif peer.last_bsm is not None:
                    suspect, near = observe(
                        peer,
                        peer.last_bsm,
                        self.env.now,
                        self.env.now - start,
                        self.config.security.enable_misbehavior_detection,
                    )
                    if self.incident and not suspect and self.env.now <= self.duration:
                        peer.mobility_model.receive(peer, peer.last_bsm, self.env.now, start, bridge)
                    if suspect or near:
                        kind = "position_jump" if suspect else "close_approach"
                        self.metrics.totals[kind] += 1
                        self.metrics.alerts.append(
                            dict(
                                time_s=self.env.now,
                                sender=sender.vehicle_id,
                                receiver=peer.vehicle_id,
                                kind=kind,
                                seconds_ahead=near[0] if near else None,
                                separation_m=near[1] if near else None,
                            )
                        )
            elif reason == "sensitivity":
                peer.stats.rx_dropped_snr += 1
        self.metrics.record_rx(
            self.env.now,
            sender.vehicle_id,
            peer.vehicle_id,
            tech,
            distance,
            power,
            sinr,
            pdr,
            reason is None,
            1000 * (self.env.now - start),
            bridge,
            reason,
            start,
            len(tx.overlaps) if tx else 0,
        )

    def _send(self, sender, tech, frame, start, airtime):
        origin = sender.mobility_model.get_position(start)
        tx = yield from self._air(tech, origin, self.radio[tech].tx_power_dbm, frame, airtime)
        targets = []
        for peer in self.vehicle_manager:
            if peer is sender:
                continue
            if peer.technology.value in (tech, "DUAL_STACK"):
                self._receive(sender, peer, tech, frame, start, tx)
            else:
                targets.append(peer)
        outbound = "CV2X" if tech == "DSRC" else "DSRC"
        gw = self.config.gateway
        enabled = gw.enable_dsrc_to_cv2x if tech == "DSRC" else gw.enable_cv2x_to_dsrc
        if not targets:
            return
        if not self.gateway or not enabled:
            reason = "no_route"
        elif self.config.scenario == "outage" and self.duration / 3 <= start < 2 * self.duration / 3:
            reason = "outage"
        elif math.dist(origin, self.gateway_position) > self.gateway_range_m:
            reason = "gateway_range"
        else:
            reason = self._link(tx, self.gateway_position, 1)[-1]
            if reason:
                reason = "ingress_" + reason
        out_tx = out_frame = None
        if reason is None:
            arrival = self.env.now
            with self.server.request() as ticket:
                yield ticket
                wait = 1000 * (self.env.now - arrival)
                before = time.perf_counter()
                now = int(self.current_wall_time_s * 1000)
                try:
                    if tech == "DSRC":
                        out_frame = self.gateway.ingress_dsrc(frame, current_time_ms=now)
                        self.gateway.forwarder.pop_next_cv2x()
                    else:
                        out_frame = self.gateway.ingress_cv2x(
                            frame.raw_sci_bytes, frame.raw_tb_bytes, current_time_ms=now
                        )
                        self.gateway.forwarder.pop_next_dsrc()
                    if out_frame is None:
                        reason = "gateway_filter"
                except V2XError as exc:
                    reason = type(exc).__name__
                elapsed = (time.perf_counter() - before) * 1000
                self.metrics.profile.update(self.gateway.profile_ms)
                yield self.env.timeout(gw.service_ms / 1000)
                if (self.env.now - arrival) * 1000 > gw.max_gateway_latency_ms:
                    self.metrics.totals["transit_exceeded"] += 1
                self.metrics.record_gateway_event(
                    self.env.now,
                    tech,
                    outbound,
                    1000 * (self.env.now - arrival),
                    reason is not None,
                    reason,
                    elapsed,
                    wait,
                )
            if reason is None:
                if outbound == "DSRC":
                    out_frame = out_frame.serialize(compute_fcs=True)
                    duration = self.phy.calculate_transmission_time_us(len(out_frame)) / 1e6
                else:
                    duration = 0.001
                out_tx = yield from self._air(
                    outbound, self.gateway_position, self.gateway_tx_power_dbm, out_frame, duration
                )
        for peer in targets:
            self._receive(sender, peer, outbound, out_frame, start, out_tx, reason, True)
