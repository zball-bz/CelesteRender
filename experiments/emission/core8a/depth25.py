"""Prepare optional depth data. All Z values are native pixels towards the camera."""
import numpy as np


def profile(settings):
    """Shader header in depth25.glsl, four floats per row:
    version/actor slab/extinction, reflector/port, bounds/support, angular lobe.
    """
    actor = settings["actor"]
    front = settings["reflector"]
    lo = actor["center"] - 0.5 * actor["thickness"]
    hi = actor["center"] + 0.5 * actor["thickness"]
    if not lo < hi or actor["sigma"] < 0:
        raise ValueError("Actor needs positive thickness and nonnegative extinction")
    for key in ("terrain", "block"):
        back, surface, face = settings[key]
        if not back <= surface <= face or back >= face:
            raise ValueError(f"{key}: expected [back, receiver, front]")
    if settings["medium"][0] >= settings["medium"][1]:
        raise ValueError("Invalid medium interval")
    far, middle, near = settings["parallaxReceivers"]
    if not far < middle < near < 0 or not np.isfinite(far):
        raise ValueError("Parallax receivers must be ordered from far to near behind the play plane")
    if not (0 <= front["share"] <= 1 and 0 <= front["reflectance"] <= 1):
        raise ValueError("Invalid reflector weight")
    if not (0 < settings["sheetRadius"] <= 90 and settings["sheetSoftness"] > 0):
        raise ValueError("Invalid parallax kernel")
    if not (0 <= settings["directionalFill"] <= 1 and front["spread"] >= 0.18 and len(front["slope"]) == 2):
        raise ValueError("Invalid contact or angular profile")
    slabs = [settings[k] for k in ("terrain", "block", "medium")]
    bottom = min(lo, *(s[0] for s in slabs))
    top = max(hi, *(s[-1] for s in slabs))
    if front["z"] <= max(0, top, settings["backgroundTile"]):
        raise ValueError("The virtual reflector must be in front of the scene")
    values = np.array([
        1, lo, hi, actor["sigma"],
        front["z"], front["reflectance"], front["share"], settings["source"]["port"],
        bottom, top, settings["sheetRadius"], settings["sheetSoftness"],
        *front["slope"], front["spread"], settings["directionalFill"],
    ], dtype="<f4")
    if not np.isfinite(values).all() or not np.isfinite(list(settings["source"].values())).all():
        raise ValueError("Non-finite depth setting")
    return values


def geometry(scene, settings):
    """Pack receiver depth, volume interval and extinction, independently of albedo."""
    flags = scene[2, ..., 1]
    role = scene[4]
    solid = flags & 1 != 0
    moving = role[..., 2] != 0
    rear = role[..., 1] != 0
    media = (flags & 12 != 0) & ~solid
    z = np.zeros(role.shape, dtype="<f4")
    z[..., 0] = settings["backgroundTile"]
    # The luminous layers retain their own emission depths. Moving a rock
    # receiver must not simultaneously move the emitter used to light it.
    levels = np.asarray(settings["parallaxReceivers"], dtype="<f4")
    z[rear, 0] = levels[role[rear, 1] - 1]
    for mask, key in ((solid & ~moving, "terrain"), (moving, "block")):
        lower, height, upper = settings[key]
        z[mask, :3] = [height, lower, upper]
    z[media, 1:3] = settings["medium"]
    z[media, 3] = np.where(flags[media] & 4 != 0, 0.015, 0.14)
    # Actor coverage remains independent of the wall volume in this texel.
    return z


def add_depth(data, settings, local_groups, fire_count):
    """Append Z to each tap before runtime filters/reorders light families."""
    data["depthProfile"] = profile(settings)
    data["depth"] = geometry(data["scene"], settings)
    source = settings["source"]
    local_z = []
    for group, taps in local_groups.items():
        height = source["magma" if group == "magma" else "local"]
        local_z.extend([height] * len(taps))
    local_z.extend([source["fireball"]] * fire_count)
    wall = data["block"]
    block_z = np.where(wall[:, 10] > 0, source["block"], source["fragment"])
    for key, heights in (
        ("local", local_z),
        ("block", block_z),
        ("environment", -data["environment"][:, 2]),
    ):
        data[key] = np.column_stack((data[key], np.asarray(heights, dtype="<f4")))


def validate(data):
    params, z = data["depthProfile"], data["depth"]
    if params.shape != (16,) or params.dtype != np.dtype("<f4") or params[0] != 1:
        raise ValueError("Invalid depth profile")
    if z.shape != data["scene"][0].shape or z.dtype != np.dtype("<f4"):
        raise ValueError("Invalid depth map")
    if not np.isfinite(params).all() or not np.isfinite(z).all():
        raise ValueError("Invalid depth value")
    if not (params[8] <= params[1] < params[2] <= params[9] and params[3] >= 0
            and params[4] > max(0, params[9]) and params[14] >= np.float32(0.18) and 0 <= params[15] <= 1
            and 0 <= params[5] <= 1 and 0 <= params[6] <= 1 and params[8] < params[9]
            and 0 < params[10] <= 90 and params[11] > 0):
        raise ValueError("Invalid depth bounds")
    if (z[..., 1] > z[..., 2]).any() or (z[..., 3] < 0).any():
        raise ValueError("Invalid depth volume")
    occupied = z[..., 2] > z[..., 1]
    if np.any(occupied & ((z[..., 1] < params[8]) | (z[..., 2] > params[9]))):
        raise ValueError("Depth interval outside the scene bounds")
    if np.any(z[..., 0] >= params[4]):
        raise ValueError("A receiver reaches the virtual reflector")
