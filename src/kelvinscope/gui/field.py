"""从 CLI 原场提取绘图数组，不改变任何求解网格或物理量。"""

import numpy as np


def prepare(data, folder):
    fields = data.pop("fields", None)
    field = fields[-1] if fields else data.pop("field")
    data["routes"] = data.pop("view", {}).get("routes", [])
    layers = []
    if isinstance(field, dict) and "cells" in field:
        x, y = (np.array(field[a + "_edges_mm"]) for a in "xy")
        cells = field["cells"]
        i, j = np.array([c[:2] for c in cells], int).T
        pts = np.stack(
            (
                np.column_stack((x[i], y[j])),
                np.column_stack((x[i + 1], y[j])),
                np.column_stack((x[i + 1], y[j + 1])),
                np.column_stack((x[i], y[j + 1])),
            ),
            1,
        )
        values = np.asarray(field.get("cases", [[c[3:] for c in cells]]), float)
        np.savez(folder / "0.npz", points=pts, values=values)
        layers.append(data["settings"]["layer"])
    else:
        for k, p in enumerate(field["patches"] if fields else field):
            tri = np.asarray(p["triangles"])
            pts = np.asarray(p["xy_mm"])[tri]
            arrays = {}
            if "units" in p:
                arrays["errors"] = np.array(
                    [
                        [a if a is not None else np.zeros(len(tri)) for a in row]
                        for row in p["error_ma_per_a"]
                    ]
                )
            result = []
            for u in p.get("units", [p]):
                if u is None:
                    v = np.zeros((len(tri), 3))
                else:
                    v = np.column_stack(
                        (
                            np.asarray(u["v"])[tri].mean(axis=1),
                            np.asarray(u["j_a_mm2"], float),
                        )
                    )
                v[p["ideal_triangles"], 1:] = np.nan
                result.append(v)
            np.savez(folder / f"{k}.npz", points=pts, values=result, **arrays)
            layers.append(p["layer"])
    data["field_layers"] = layers


PALETTES = [
    ["#21265b", "#2566af", "#179ea9", "#6dd29e", "#ffec79"],
    ["#231946", "#50308b", "#b33474", "#f87e48", "#fff49a"],
    ["#1472fb", "#50bfff", "#243446", "#ff9568", "#f9314b"],
]
UNITS = ["mV", "A/mm²", "mA / 单元"]


def palette(mode):
    stops = np.array([list(bytes.fromhex(c[1:])) for c in PALETTES[mode]])
    return np.array(
        [np.interp(np.linspace(0, 4, 256), np.arange(5), a) for a in stops.T], np.uint8
    ).T


def arrays(folder, data, case, ch, mode, visible):
    if mode == 2 and "attribution" not in data["levels"][-1]:
        return []
    result = []
    for k, layer in enumerate(data["field_layers"]):
        if layer not in visible:
            continue
        with np.load(folder / f"{k}.npz", allow_pickle=False) as z:
            pts = z["points"]
            if "errors" in z:
                amps = np.array(data["levels"][-1]["cases"][case]["actual_a"])
                v = np.einsum("i,ijk->jk", amps, z["values"])
                if mode == 2:
                    val = amps @ z["errors"][ch]
            else:
                v = z["values"][case]
            if mode == 0:
                val = v[:, 0] * 1000
            if mode == 1:
                val = np.hypot(v[:, 1], v[:, 2])
            valid = np.isfinite(val)
            if valid.any():
                result.append((layer, pts[valid], val[valid], v[valid, 1:]))
    return result


def scale(parts, mode, manual):
    if manual:
        return manual
    lo = min(a.min() for _, _, a, _ in parts)
    hi = max(a.max() for _, _, a, _ in parts)
    if mode == 2:
        hi = max(abs(lo), abs(hi))
        lo = -hi
    if mode == 1:
        lo = 0
    return lo, hi


def bounds(pts):
    return (*pts.min(axis=1).T.copy(), *pts.max(axis=1).T.copy())


def hit(pts, xy, box=None):
    a, b, c, d = box or bounds(pts)
    x, y = xy
    mask = (a <= x) & (c >= x) & (b <= y) & (d >= y)
    ids = np.where(mask)[0]
    p = pts[ids] - xy
    q = np.roll(p, -1, axis=1)
    cross = p[:, :, 0] * q[:, :, 1] - p[:, :, 1] * q[:, :, 0]
    return ids[np.all(cross >= -1e-12, axis=1) | np.all(cross <= 1e-12, axis=1)]


def raster(pts, values, mode, limits, w, h, x, y, s):
    """在实际三角形 / 有限体积单元内按像素中心取样，保留原场供读数。"""
    img = np.zeros((h, w, 4), np.uint8)
    points = pts * [s, -s] + [x, y]
    size = [w, h]
    low = np.clip(np.ceil(points.min(axis=1) - 0.5), 0, size).astype(int)
    high = np.clip(np.floor(points.max(axis=1) + 0.5), 0, size).astype(int)
    count = np.prod(high - low, axis=1)
    ids = np.flatnonzero(count)
    colors = palette(mode)
    a, b = limits
    idx = (
        np.rint(np.clip((values - a) / (b - a), 0, 1) * 255).astype(int)
        if a != b
        else np.full(len(values), 128 if mode == 2 else 0)
    )
    sums = count[ids].cumsum()
    start = 0
    while start < len(ids):
        end = max(start + 1, sums.searchsorted(sums[start] + 250000, side="right"))
        chosen = ids[start:end]
        n = count[chosen]
        indexes = np.repeat(chosen, n)
        offset = np.arange(n.sum()) - np.repeat(n.cumsum() - n, n)
        dx = high[indexes, 0] - low[indexes, 0]
        u = low[indexes, 0] + offset % dx
        v = low[indexes, 1] + offset // dx
        if pts.shape[1] == 3:
            pos = neg = np.ones(len(indexes), bool)
            for j in range(3):
                x1, y1 = points[indexes, j].T
                x2, y2 = points[indexes, j - 1].T
                z = (x2 - x1) * (v + 0.5 - y1) - (y2 - y1) * (u + 0.5 - x1)
                pos = pos & (z >= -1e-9)
                neg = neg & (z <= 1e-9)
            ok = pos | neg
            indexes, u, v = indexes[ok], u[ok], v[ok]
        img[v, u, :3] = colors[idx[indexes]]
        img[v, u, 3] = 255
        start = end
    return img
