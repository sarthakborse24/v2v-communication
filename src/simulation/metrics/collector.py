"""
V2X Simulation Engine — Metrics Collector
=========================================
Aggregates telemetry and performance measurements during simulation runs:
  - Packet delivery events (distance, Prx, SINR, PDR, delivery outcome)
  - Latency samples (air interface + gateway transit)
  - Throughput tracking over time
  - Gateway translation metrics (ingress, egress, deduplicated, loop dropped)
  - Distance-binned PDR statistics
"""

from __future__ import annotations

from dataclasses import dataclass
from collections import Counter, defaultdict, deque
import random
from typing import Any, Dict, List, Optional
import numpy as np


@dataclass(slots=True)
class PacketTxRecord:
    tx_time_s: float
    sender_id: str
    technology: str
    msg_cnt: int
    payload_bytes: int


@dataclass(slots=True)
class PacketRxRecord:
    rx_time_s: float
    sender_id: str
    receiver_id: str
    technology: str
    distance_m: float
    prx_dbm: Optional[float]
    sinr_db: Optional[float]
    modeled_pdr: float
    delivered: bool
    latency_ms: float
    is_gateway_bridged: bool = False
    reason: Optional[str] = None
    tx_time_s: float = 0.0
    overlaps: int = 0


@dataclass(slots=True)
class GatewayEventRecord:
    timestamp_s: float
    ingress_tech: str
    egress_tech: str
    transit_latency_ms: float
    dropped: bool
    drop_reason: Optional[str] = None
    processing_ms: float = 0.0
    queue_ms: float = 0.0


class MetricsCollector:
    """Collects and analyzes simulation metrics."""

    def __init__(self, bin_width_m: float = 50.0, max_distance_m: float = 1000.0):
        self.bin_width_m = bin_width_m
        self.max_distance_m = max_distance_m

        self.tx_records = deque(maxlen=100000)
        self.rx_records = deque(maxlen=100000)
        self.gateway_records = deque(maxlen=100000)
        self.duration = 0.0
        self.totals = Counter()
        self.alerts = deque(maxlen=10000)
        self.profile = Counter()
        self.failures = Counter()
        self.bins = defaultdict(Counter)
        self.seconds = defaultdict(Counter)
        self.links = {}
        self.latencies = []
        self.sampler = random.Random(1234)

    def record_tx(
        self,
        tx_time_s: float,
        sender_id: str,
        technology: str,
        msg_cnt: int,
        payload_bytes: int,
    ) -> None:
        self.totals["tx"] += 1
        self.totals["bytes"] += payload_bytes
        self.tx_records.append(
            PacketTxRecord(
                tx_time_s=tx_time_s,
                sender_id=sender_id,
                technology=technology,
                msg_cnt=msg_cnt,
                payload_bytes=payload_bytes,
            )
        )

    def record_rx(
        self,
        rx_time_s: float,
        sender_id: str,
        receiver_id: str,
        technology: str,
        distance_m: float,
        prx_dbm: Optional[float],
        sinr_db: Optional[float],
        modeled_pdr: float,
        delivered: bool,
        latency_ms: float,
        is_gateway_bridged: bool = False,
        reason=None,
        tx_time_s=0.0,
        overlaps=0,
    ) -> None:
        route = "cross" if is_gateway_bridged else "direct"
        bucket = int(distance_m // self.bin_width_m)
        self.max_distance_m = max(self.max_distance_m, (bucket + 1) * self.bin_width_m)
        for counter in (
            self.totals,
            self.bins[bucket, technology, is_gateway_bridged],
            self.seconds[int(tx_time_s)],
        ):
            counter["attempts"] += 1
            counter["delivered"] += int(delivered)
            counter[route] += 1
            counter[route + "_ok"] += int(delivered)
            counter["overlap"] += int(overlaps > 0)
            if sinr_db is not None:
                counter["sinr"] += sinr_db
                counter["samples"] += 1
        if not delivered:
            self.failures[reason or "unknown"] += 1
        else:
            self.totals["max_latency"] = max(self.totals["max_latency"], latency_ms)
            self.totals["latency"] += latency_ms
            self.totals["late"] += int(latency_ms > 100)
            self.seconds[int(tx_time_s)]["latency"] += latency_ms
            key = sender_id, receiver_id
            if key in self.links:
                prev_rx, prev_tx = self.links[key]
                self.totals["interval"] += (rx_time_s - prev_rx) * 1000
                self.totals["peak_age"] += (rx_time_s - prev_tx) * 1000
                self.totals["intervals"] += 1
            self.links[key] = rx_time_s, tx_time_s
            if len(self.latencies) < 100000:
                self.latencies.append(latency_ms)
            else:
                index = self.sampler.randrange(self.totals["delivered"])
                if index < len(self.latencies):
                    self.latencies[index] = latency_ms
        self.rx_records.append(
            PacketRxRecord(
                rx_time_s=rx_time_s,
                sender_id=sender_id,
                receiver_id=receiver_id,
                technology=technology,
                distance_m=distance_m,
                prx_dbm=prx_dbm,
                sinr_db=sinr_db,
                modeled_pdr=modeled_pdr,
                delivered=delivered,
                latency_ms=latency_ms,
                is_gateway_bridged=is_gateway_bridged,
                reason=reason,
                tx_time_s=tx_time_s,
                overlaps=overlaps,
            )
        )

    def record_gateway_event(
        self,
        timestamp_s: float,
        ingress_tech: str,
        egress_tech: str,
        transit_latency_ms: float,
        dropped: bool,
        drop_reason: Optional[str] = None,
        processing_ms=0.0,
        queue_ms=0.0,
    ) -> None:
        self.totals["ingress"] += 1
        self.totals["forwarded"] += int(not dropped)
        self.totals["processing"] += processing_ms
        self.totals["queue"] += queue_ms
        if not dropped:
            self.totals["transit"] += transit_latency_ms
        self.gateway_records.append(
            GatewayEventRecord(
                timestamp_s=timestamp_s,
                ingress_tech=ingress_tech,
                egress_tech=egress_tech,
                transit_latency_ms=transit_latency_ms,
                dropped=dropped,
                drop_reason=drop_reason,
                processing_ms=processing_ms,
                queue_ms=queue_ms,
            )
        )

    def get_total_tx_count(self) -> int:
        return self.totals["tx"]

    def get_total_rx_attempts(self) -> int:
        return self.totals["attempts"]

    def get_total_delivered_count(self) -> int:
        return self.totals["delivered"]

    def get_overall_pdr(self) -> float:
        total = self.get_total_rx_attempts()
        if total == 0:
            return 0.0
        return self.get_total_delivered_count() / total

    def compute_binned_pdr(
        self,
        technology: Optional[str] = None,
        only_gateway_bridged: Optional[bool] = None,
    ) -> List[Dict[str, Any]]:
        """Compute PDR partitioned into distance intervals [0, 50), [50, 100), etc."""
        num_bins = int(self.max_distance_m / self.bin_width_m)
        bin_edges = [i * self.bin_width_m for i in range(num_bins + 1)]

        bins_data = [
            {
                "bin_start_m": bin_edges[i],
                "bin_end_m": bin_edges[i + 1],
                "bin_center_m": (bin_edges[i] + bin_edges[i + 1]) / 2.0,
                "total_attempts": 0,
                "delivered": 0,
                "pdr": 0.0,
            }
            for i in range(num_bins)
        ]

        for (index, tech, bridge), counts in self.bins.items():
            if technology and technology.upper() != tech.upper():
                continue
            if only_gateway_bridged is not None and bridge != only_gateway_bridged:
                continue
            if 0 <= index < num_bins:
                bins_data[index]["total_attempts"] += counts["attempts"]
                bins_data[index]["delivered"] += counts["delivered"]

        for b in bins_data:
            if b["total_attempts"] > 0:
                b["pdr"] = b["delivered"] / b["total_attempts"]
            else:
                b["pdr"] = 0.0

        return bins_data

    def get_latency_percentiles(self) -> Dict[str, float]:
        """Compute latency percentiles (mean, min, 50th, 90th, 95th, 99th, max) in ms."""
        delivered_latencies = self.latencies
        if not delivered_latencies:
            return {
                "count": 0,
                "mean_ms": 0.0,
                "p50_ms": 0.0,
                "p90_ms": 0.0,
                "p95_ms": 0.0,
                "p99_ms": 0.0,
                "max_ms": 0.0,
            }
        arr = np.array(delivered_latencies)
        return {
            "count": self.totals["delivered"],
            "mean_ms": self.totals["latency"] / self.totals["delivered"],
            "p50_ms": float(np.percentile(arr, 50)),
            "p90_ms": float(np.percentile(arr, 90)),
            "p95_ms": float(np.percentile(arr, 95)),
            "p99_ms": float(np.percentile(arr, 99)),
            "max_ms": self.totals["max_latency"],
        }

    def get_gateway_summary(self) -> Dict[str, Any]:
        """Summary of gateway translation performance."""
        t = self.totals
        n = t["ingress"]
        latencies = [r.transit_latency_ms for r in self.gateway_records if not r.dropped]
        return dict(
            total_ingress=n,
            forwarded=t["forwarded"],
            dropped=n - t["forwarded"],
            mean_transit_ms=t["transit"] / max(1, t["forwarded"]),
            mean_processing_ms=t["processing"] / max(1, n),
            mean_queue_ms=t["queue"] / max(1, n),
            p95_transit_ms=float(np.percentile(latencies, 95)) if latencies else 0.0,
        )

    def summary(self):
        t = self.totals
        return dict(
            transmitted=t["tx"],
            attempts=t["attempts"],
            delivered=t["delivered"],
            overall_pdr=self.get_overall_pdr(),
            direct_attempts=t["direct"],
            cross_attempts=t["cross"],
            direct_delivered=t["direct_ok"],
            cross_delivered=t["cross_ok"],
            direct_pdr=t["direct_ok"] / t["direct"] if t["direct"] else None,
            cross_pdr=t["cross_ok"] / t["cross"] if t["cross"] else None,
            unique_pairs=len(self.links),
            tx_kbps=t["bytes"] * 8 / 1000 / max(0.000001, self.duration),
            mean_interval_ms=t["interval"] / t["intervals"] if t["intervals"] else None,
            mean_peak_age_ms=t["peak_age"] / t["intervals"] if t["intervals"] else None,
            late_over_100ms=t["late"],
            overlapping_attempts=t["overlap"],
            close_approach_samples=t["close_approach"],
            position_jump_samples=t["position_jump"],
            host_stage_total_ms=dict(self.profile),
            transit_over_budget=t["transit_exceeded"],
            failures=dict(self.failures),
            latency=self.get_latency_percentiles(),
            gateway=self.get_gateway_summary(),
        )
