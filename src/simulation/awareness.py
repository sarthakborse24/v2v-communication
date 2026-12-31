"""Exploratory constant-velocity proximity measurements for decoded simulated BSMs."""

import math
from vehicles.mobility_model import wgs84_to_cartesian


def velocity(speed, heading):
    angle = math.radians(heading)
    return speed * math.sin(angle), speed * math.cos(angle)


def closest_approach(position, relative_velocity, horizon=3.0):
    """Return time and separation at closest future approach, or None if diverging."""
    x, y = position
    vx, vy = relative_velocity
    squared = vx * vx + vy * vy
    if squared < 1e-8:
        return None
    t = -(x * vx + y * vy) / squared
    if not 0 < t <= horizon:
        return None
    return t, math.hypot(x + t * vx, y + t * vy)


def observe(peer, bsm, now, age, check):
    x, y, _ = wgs84_to_cartesian(bsm.lat_degrees, bsm.lon_degrees, 0, peer.ref_lat, peer.ref_lon)
    vx, vy = velocity(bsm.speed_mps, bsm.heading_degrees)
    source_time = now - age
    suspect = False
    if check:
        prior = peer.observations.get(bsm.vehicle_id)
        if prior:
            t, px, py = prior
            dt = source_time - t
            suspect = dt > 0 and math.hypot(x - px, y - py) > 3 + 90 * dt
        if not prior or source_time > prior[0]:
            peer.observations[bsm.vehicle_id] = (source_time, x, y)
    model = peer.mobility_model
    rx, ry, _ = model.get_position(now)
    ux, uy = velocity(model.get_speed_mps(now), model.get_heading_deg(now))
    prediction = closest_approach((x + vx * age - rx, y + vy * age - ry), (vx - ux, vy - uy))
    return suspect, prediction if prediction and prediction[1] < 2.5 else None
