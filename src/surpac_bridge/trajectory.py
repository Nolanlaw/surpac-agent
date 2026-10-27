"""Independent circular-arc desurveying in east/north/elevation coordinates.

Angles are degrees: azimuth clockwise from north, dip positive upwards.
Single-station holes use that direction throughout. Before the first station
the first direction is used; after the last station the last arc continues,
as described by the installed Surpac 2020 database help. No survey is invented.
An opt-in small-angle linear branch reproduces an empirically checked native
implementation detail; the default is the mathematical circular arc.
"""
import math


def direction(dip, azimuth):
    dip, azimuth = math.radians(dip), math.radians(azimuth)
    return math.cos(dip) * math.sin(azimuth), math.cos(dip) * math.cos(azimuth), math.sin(dip)


def arc(start, end, interval, distance, *, linear_below_radians=0.0):
    if interval <= 0:
        raise ValueError("Survey depths must strictly increase")
    cosine = max(-1.0, min(1.0, sum(a*b for a, b in zip(start, end))))
    angle = math.acos(cosine)
    if angle < 1e-10:
        return tuple(distance*v for v in start), start
    if angle < linear_below_radians:
        # Optional, explicit compatibility with the observed Surpac 2020
        # small-dogleg branch. The mathematical arc remains the default.
        tangent = end if distance == interval else start
        return tuple(distance*v for v in start), tangent
    if math.pi - angle < 1e-8:
        raise ValueError("Antipodal survey directions do not define a unique arc")
    orthogonal = tuple((b-cosine*a)/math.sin(angle) for a, b in zip(start, end))
    phase = angle * distance / interval
    delta = tuple(interval/angle * (math.sin(phase)*a + (1-math.cos(phase))*b)
                  for a, b in zip(start, orthogonal))
    tangent = tuple(math.cos(phase)*a + math.sin(phase)*b for a, b in zip(start, orthogonal))
    return delta, tangent


def desurvey(collar, stations, depth, *, arc_linear_below_radians=0.0):
    if depth < 0 or depth > float(collar["max_depth"]) + 1e-8:
        raise ValueError("Depth outside the declared hole")
    position = [float(collar[k]) for k in ("x", "y", "z")]
    if collar["hole_path"].upper() == "VERTICAL":
        return position[0], position[1], position[2]-depth, 0.0, -90.0
    surveys = sorted((float(s["depth"]), direction(float(s["dip"]), float(s["azimuth"]))) for s in stations)
    if not surveys:
        raise ValueError("Non-vertical hole has no survey")
    if any(b[0] <= a[0] for a, b in zip(surveys, surveys[1:])):
        raise ValueError("Duplicate survey depth")
    first_depth, tangent = surveys[0]
    remaining = min(depth, first_depth)
    position = [p+remaining*v for p, v in zip(position, tangent)]
    if depth > first_depth:
        if len(surveys) == 1:
            position = [p+(depth-first_depth)*v for p, v in zip(position, tangent)]
        else:
            for index, ((d0, u0), (d1, u1)) in enumerate(zip(surveys, surveys[1:])):
                if depth <= d0:
                    break
                distance = depth-d0 if index == len(surveys)-2 else min(depth, d1)-d0
                if collar["hole_path"].upper() == "LINEAR":
                    delta, tangent = tuple(distance*v for v in u0), u0
                    if depth == d1:
                        tangent = u1
                    if depth > d1 and index == len(surveys)-2:
                        delta = tuple((d1-d0)*a + (depth-d1)*b for a, b in zip(u0, u1))
                        tangent = u1
                else:
                    delta, tangent = arc(u0, u1, d1-d0, distance,
                                         linear_below_radians=arc_linear_below_radians)
                position = [p+v for p, v in zip(position, delta)]
    azimuth = math.degrees(math.atan2(tangent[0], tangent[1])) % 360
    dip = math.degrees(math.asin(max(-1.0, min(1.0, tangent[2]))))
    return *position, azimuth, dip
