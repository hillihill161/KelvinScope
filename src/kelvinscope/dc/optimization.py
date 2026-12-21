"""固定载流网络下的高阻差分取样优化。"""

from collections import Counter
from copy import deepcopy
from math import dist
from time import perf_counter

import numpy as np
import shapely as sh

from .. import __version__
from ..api import analyze
from ..proof import digest
from .differential import solve_differential
from .instrumentation import begin, end, to_list
from .model import DCError
from .network import TOL
from .pickup import Field, domains, generate, identify, options
from .sampling import build, settings

SIDES = ("plus", "minus")


def variants(cfg, o):
    yield "主接触", cfg
    for name, changes in o["contacts"].items():
        altered = deepcopy(cfg)
        for c in altered["channels"]:
            for key, value in changes.get(c["name"], {}).items():
                c[key]["contact_mm"] = value
        yield name, altered


def run_fields(board, cfg, o):
    """每组只保留最后两档的单位场。每个直接工况仍由原求解器检查。"""
    runs, models, fields = [], [], []
    for name, params in variants(cfg, o):
        model = build(board, params)
        grids = []

        def capture(patches, volts, grids=grids):
            grids.append({p.island["id"]: Field(p, volts) for p in patches})

        t = perf_counter()
        run = solve_differential(board, params, capture=capture)
        if run["status"] != "stable":
            raise DCError(
                "MESH_REVIEW",
                "原始响应未达到网格稳定条件，暂不优化",
                contact=name,
                change=run["levels"][-1]["relative_change"],
            )
        run.update(label=name, seconds=perf_counter() - t)
        fields.append(grids)
        models.append(model)
        runs.append(run)
    return runs, models, fields


def unit_matrix(runs, row, key):
    return np.array(
        [
            [
                [u["readings"][row][key] for u in level["units"]]
                for level in r["levels"][-2:]
            ]
            for r in runs
        ]
    )


class Side:
    def __init__(self, board, models, runs, fields, row, sign, o):
        self.o = o
        self.resistance = models[0].channels[row]["ohm"]
        self.fields = fields
        self.key = "plus" if sign == 1 else "minus"
        self.counts = Counter()
        self.points = []
        self.voltages = []
        self.seen = set()
        land, orig = identify(board, models[0], row, sign)
        self.original = unit_matrix(runs, row, self.key + "_v")
        self.terminal = unit_matrix(runs, row, "shunt_" + self.key + "_v")
        self.anchor = orig["xy_mm"]
        self.land = land
        self.orig = orig
        self.doms = []
        self.fixed = self.key in o["fixed"].get(models[0].channels[row]["name"], [])
        if self.fixed:
            self.points.append(
                {
                    "layer": orig["layer"],
                    "island": orig["island"],
                    "net": orig["probe"]["net"],
                    "xy_mm": self.anchor,
                    "move_mm": 0.0,
                    "kind": "保留原焊盘面积均值",
                    "escape_mm": None,
                    "sources": [orig["probe"]],
                    "offsets_mm": [],
                }
            )
            self.voltages.append(np.repeat(self.original[:, :, None, :], 5, axis=2))
        else:
            self.doms = list(
                domains(board, models, row, sign, land, orig, o, self.counts)
            )
        self.sample()
        self.coarse = len(self.points)

    @property
    def array(self):
        return np.asarray(self.voltages)

    def sample(self, seeds=None):
        for d in self.doms:
            uid = d["public"]["island"]
            centers = (
                None
                if seeds is None
                else [p["xy_mm"] for p in seeds if p["island"] == uid]
            )
            if centers == []:
                continue
            batch = []
            for coords, escape in generate(d, self.o, self.counts, centers):
                xy = coords[0]
                key = (uid, round(xy[0], 8), round(xy[1], 8))
                if key in self.seen:
                    self.counts["重复坐标"] += 1
                    continue
                self.seen.add(key)
                batch.append((coords, escape))
            if not batch:
                continue
            xy = [coords + [coords[0]] * (5 - len(coords)) for coords, _ in batch]
            values = np.array(
                [[g[uid].read(xy) for g in group] for group in self.fields]
            )
            values = values.reshape(len(self.fields), 2, len(batch), 5, -1)
            for j, (coords, escape) in enumerate(batch):
                column = values[:, :, j]
                if not np.isfinite(column).all():
                    self.counts["缺少同岛可信电位"] += 1
                    continue
                pos = sh.Point(coords[0])
                sources = [
                    {"id": p["id"], "type": p["type"], "source": p["source"]}
                    for p in d["source"]
                    if sh.dwithin(p["geometry"], pos, 1e-8)
                ]
                if not sources:
                    self.counts["缺少图元出处"] += 1
                    continue
                self.points.append(
                    {
                        "layer": d["public"]["layer"],
                        "island": uid,
                        "net": d["public"]["net"],
                        "xy_mm": coords[0],
                        "move_mm": dist(coords[0], self.anchor),
                        "sources": sources,
                        "offsets_mm": coords[1:],
                        "escape_mm": escape,
                        "kind": "焊盘外缘" if escape else "铜面",
                    }
                )
                self.voltages.append(column.copy())

    def describe(self, currents, factor):
        orig = self.orig
        checks = []
        for name, xy in (
            ("原交点或中心", self.anchor),
            ("取样焊盘中心", orig["probe"]["center_mm"]),
        ):
            v = np.array(
                [
                    group[-1][orig["island"]].read([xy], original=True)[0]
                    for group in self.fields
                ]
            )
            if not np.isfinite(v).all():
                checks.append({"name": name, "xy_mm": xy, "available": False})
                continue
            delta = (v - self.original[:, -1]) @ currents.T
            checks.append(
                {
                    "name": name,
                    "xy_mm": xy,
                    "available": True,
                    "unit_v": to_list(v),
                    "max_point_vs_area_ma": to_list(
                        (abs(delta * factor) * 1000).max(axis=1)
                    ),
                }
            )
        return {
            "terminal": self.land.spec,
            "pad": self.land.geometry,
            "original": orig,
            "consistency": checks,
            "domains": [d["public"] for d in self.doms],
            "coarse": self.coarse,
            "total": len(self.points),
            "counts": dict(self.counts),
            "fixed": self.fixed,
            "points": self.points,
        }


def worst(error):
    i = int(np.argmax(abs(error)))
    return {"worst_ma": float(abs(error[i])), "worst_case": i + 1}


def improvement(before, after):
    change = before - after
    return {
        "improvement_ma": change,
        "improvement_pct": 100 * change / before if before > 1e-6 else None,
    }


TOP_K = 5
STATUS_LABELS = {
    "reliable": "收益可区分",
    "rank_uncertain": "收益可区分，名次待复核",
    "indistinguishable_from_grid_noise": "当前网格无法可靠区分",
    "insufficient_margin": "接触、偏移或最低收益未通过",
    "no_candidate": "无可比较点对",
}


def compare_candidate_orders(coarse_ids, fine_ids):
    """同一可行集去重、收益筛选前的展平 ID，与 pair_order 一致。"""
    coarse = [int(k) for k in coarse_ids[:TOP_K]]
    fine = [int(k) for k in fine_ids[:TOP_K]]
    return {
        "top_k": TOP_K,
        "coarse_top_k": coarse,
        "fine_top_k": fine,
        "top1_changed": coarse[:1] != fine[:1],
        "order_changed": coarse != fine,
    }


def candidate_stability(improvement_ma, mesh_ma, margin_ma, rank_uncertain=False):
    gain, noise = improvement_ma / 1000, mesh_ma / 1000
    if gain <= noise:
        status = "indistinguishable_from_grid_noise"
    elif margin_ma <= 0:
        status = "insufficient_margin"
    else:
        status = "rank_uncertain" if rank_uncertain else "reliable"
    return {
        "predicted_improvement_a": gain,
        "grid_fluctuation_a": noise,
        "grid_to_improvement_ratio": noise / gain if gain > 0 else None,
        "reliable": status in {"reliable", "rank_uncertain"},
        "reliability_status": status,
        "reliability_label": STATUS_LABELS[status],
    }


def evaluate(c, row, currents, p, n, ends):
    """单位列按端点位置组合，输出可直接与原求解对照的工程量。"""
    factor = c["direction"] * c["polarity"] / c["ohm"]
    matrix = factor * (p - n)
    vp = currents @ p
    vn = currents @ n
    actual = currents[:, row]
    measured = vp - vn
    indicated = factor * measured
    err = (indicated - actual) * 1000
    left = 1000 * factor * (vp - currents @ ends[0])
    right = 1000 * factor * (currents @ ends[1] - vn)
    if not np.allclose(
        left + right,
        err,
        rtol=0,
        atol=TOL * max(1.0, float(abs(currents).max())) * 1000,
    ):
        raise DCError("CONSISTENCY", "分流端头与两侧附加项无法闭合")
    cases = [
        {
            "case": i + 1,
            "actual_a": float(a),
            "ideal_raw_v": float(a / factor),
            "plus_v": float(vp[i]),
            "minus_v": float(vn[i]),
            "measured_v": float(measured[i]),
            "indicated_a": float(indicated[i]),
            "error_ma": float(err[i]),
            "absolute_error_ma": float(abs(err[i])),
            "relative_error_pct": float(err[i] / (10 * a)) if a else None,
            "extra_plus_ma": float(left[i]),
            "extra_minus_ma": float(right[i]),
        }
        for i, a in enumerate(actual)
    ]
    peak = worst(err)
    if peak["worst_ma"] <= TOL * abs(currents).max() * 1000:
        peak.update(raw_worst_ma=peak["worst_ma"], worst_ma=0.0)
    return dict(
        response=to_list(matrix),
        gain_error_pct=float(100 * (matrix[row] - 1)),
        coupling_ma_per_a=[
            None if j == row else float(v * 1000) for j, v in enumerate(matrix)
        ],
        cases=cases,
        **peak,
    )


def spacing(points, opp, limit):
    # 两条试引线只检验本地投影。同层的异网端点不能互相占用间距。
    def lines(ps):
        return np.array(
            [
                sh.LineString([p["xy_mm"], p["escape_mm"]])
                if p["escape_mm"]
                else sh.Point(p["xy_mm"])
                for p in ps
            ]
        )

    a, b = lines(points), lines(opp)
    close = sh.STRtree(b).query(a, predicate="dwithin", distance=limit)
    layer = np.array([p["layer"] for p in points])
    other = np.array([p["layer"] for p in opp])
    x, y = close
    keep = layer[x] == other[y]
    return x[keep], y[keep]


def rank(plus, minus, row, scale, currents, o):
    """分块穷举有限候选集。对两侧独立位置扰动使用线性区间的精确极值。"""
    m, n = len(plus.points), len(minus.points)
    if not m or not n:
        return None
    if m * n > 4_000_000:
        raise DCError(
            "SEARCH_LIMIT", "点对超过 400 万，请缩小范围或增大间距", pairs=m * n
        )
    # 两侧均可能偏移，先按最大横向侵入量留出余量。
    drift = sum(
        0 if getattr(s, "fixed", False) else o.get("offset_mm", 0)
        for s in (plus, minus)
    )
    x, y = spacing(plus.points, minus.points, o["width_mm"] + o["clearance_mm"] + drift)
    size = m * n
    stats = {
        k: np.zeros(size)
        for k in ("robust", "offset", "mesh", "sensitivity", "move", "coarse")
    }
    stats["margin"] = np.full(size, np.inf)
    stats["move"][:] = (
        np.array([p["move_mm"] for p in plus.points])[:, None]
        + np.array([p["move_mm"] for p in minus.points])
    ).ravel()
    scores = []
    p, nv = plus.array, minus.array
    actual = currents[:, row] * 1000
    origin = 1000 * scale * (plus.original - minus.original) @ currents.T - actual
    floor = max(TOL * 1000 * abs(currents).max(), o["min_improvement_ma"])
    for group in range(len(plus.fields)):
        left = p[:, group] @ (1000 * scale * currents.T)
        right = nv[:, group] @ (1000 * scale * currents.T)
        lmin, lmax = left[:, -1].min(axis=1), left[:, -1].max(axis=1)
        rmin, rmax = right[:, -1].min(axis=1), right[:, -1].max(axis=1)
        score = np.zeros(size)
        scores.append(score)
        baseline = abs(origin[group, -1]).max()
        fluct = abs(origin[group, -1] - origin[group, 0]).max()
        step = max(1, 250000 // len(currents))
        for start in range(0, size, step):
            sl = slice(start, min(size, start + step))
            a, b = np.divmod(np.arange(sl.start, sl.stop), n)
            err = left[a, -1, 0] - right[b, -1, 0] - actual
            coarse = left[a, 0, 0] - right[b, 0, 0] - actual
            high = lmax[a] - rmin[b] - actual
            low = lmin[a] - rmax[b] - actual
            shift = np.maximum(high - err, err - low).max(axis=1)
            off = np.maximum(abs(high), abs(low)).max(axis=1)
            noise = abs(err - coarse).max(axis=1) + fluct
            score[sl] = abs(err).max(axis=1)
            for key, metric in (
                ("offset", off),
                ("mesh", noise),
                ("sensitivity", shift),
                ("coarse", abs(coarse).max(axis=1)),
            ):
                np.maximum(stats[key][sl], metric, out=stats[key][sl])
            stats["margin"][sl] = np.minimum(
                stats["margin"][sl], baseline - off - np.maximum(noise, floor)
            )
        score[x * n + y] = np.inf
        stats["robust"] = np.maximum(stats["robust"], score)
    stats["margin"][x * n + y] = -np.inf
    stats["coarse"][x * n + y] = np.inf
    robust = stats["robust"]
    valid = np.flatnonzero(np.isfinite(robust))
    spread = np.ptp(np.asarray(scores)[:, valid], axis=0)

    # 仅合并数值舍入范围内的平局。近似最优的空间替代点另列。
    def order(values):
        idx = np.lexsort(
            (
                valid,
                spread,
                stats["sensitivity"][valid],
                stats["move"][valid],
                np.round(values[valid], 9),
            )
        )
        return valid[idx]

    ids = order(robust)
    return {
        "stats": stats,
        "ids": ids,
        "scores": scores,
        "best": [order(q)[:1] for q in scores],
        "coarse": order(stats["coarse"])[:TOP_K].copy(),
        "size": size,
        "conflicts": len(x),
    }


def diverse(ids, sides, o, limit):
    selected = []
    equivalent = set()
    for idx in ids:
        pair = divmod(int(idx), len(sides[1].points))
        # 合并全部单位激励、接触与两档网格上相同的差分响应。
        a, b = (s.voltages[j] for s, j in zip(sides, pair))
        key = tuple(
            np.round(((a[:, :, 0] - b[:, :, 0]) / sides[0].resistance).ravel(), 11)
        )
        if key in equivalent:
            continue
        if any(
            all(
                s.points[j]["layer"] == s.points[k]["layer"]
                and dist(s.points[j]["xy_mm"], s.points[k]["xy_mm"])
                < o["merge_mm"] - 1e-10
                for s, j, k in zip(sides, pair, prev)
            )
            for prev in selected
        ):
            continue
        selected.append(pair)
        equivalent.add(key)
        if len(selected) == limit:
            break
    return selected


def _grid_target_change(coarse, fine, row):
    # 一次取样只改变矩阵的一行，必须按读数通道拆分对角与交叉项。
    delta = [
        abs(a - b) for a, b in zip(coarse["response"], fine["response"], strict=True)
    ]
    return {
        "sampling_potential_delta_v": max(
            abs(a["measured_v"] - b["measured_v"])
            for a, b in zip(coarse["cases"], fine["cases"], strict=True)
        ),
        "response_matrix_max_delta_a_per_a": max(delta),
        "response_diagonal_max_delta_a_per_a": delta[row],
        "response_coupling_max_delta_ma_per_a": 1000
        * max((v for j, v in enumerate(delta) if j != row), default=0.0),
        "worst_case_error_delta_ma": abs(coarse["worst_ma"] - fine["worst_ma"]),
    }


def grid_stability_summary(
    runs, row, baseline, ranking, candidate=None, coarse_best=None, rank_uncertain=False
):
    """同一位置在实际末两档的读数。先逐接触组比较，再按指标取最大变化。"""

    def snapshot(metric):
        return {
            "measured_v": [x["measured_v"] for x in metric["cases"]],
            "response": metric["response"],
            "worst_ma": metric["worst_ma"],
            "worst_case": metric["worst_case"],
        }

    targets = {"baseline": baseline}
    if candidate:
        targets["best"] = (coarse_best, candidate["metrics"])
    changes = {}
    groups = []
    for g, run in enumerate(runs):
        levels = []
        for k, level in enumerate(run["levels"][-2:]):
            levels.append(
                {
                    "index": len(run["levels"]) - 1 + k,
                    "step_mm": level["step_mm"],
                    "vertices": level["vertices"],
                    "adaptive_vertices": level.get("adaptive_vertices"),
                    **{key: snapshot(pair[k][g]) for key, pair in targets.items()},
                }
            )
        groups.append({"contact": run["label"], "coarse": levels[0], "fine": levels[1]})
    for key, (coarse, fine) in targets.items():
        deltas = [
            _grid_target_change(a, b, row) for a, b in zip(coarse, fine, strict=True)
        ]
        changes[key] = {field: max(d[field] for d in deltas) for field in deltas[0]}
    changes.setdefault("best", None)
    status = candidate["reliability_status"] if candidate else "no_candidate"
    return {
        **ranking,
        "rank_uncertain": rank_uncertain,
        "status": status,
        "label": STATUS_LABELS[status],
        "groups": groups,
        "target_changes": changes,
        **{
            key: candidate[key] if candidate else None
            for key in (
                "pair_id",
                "predicted_improvement_a",
                "grid_fluctuation_a",
                "grid_to_improvement_ratio",
                "margin_ma",
            )
        },
    }


def optimize_channel(board, models, runs, fields, row, currents, o):
    c = models[0].channels[row]
    scale = c["direction"] * c["polarity"] / c["ohm"]
    sides = [Side(board, models, runs, fields, row, sign, o) for sign in (1, -1)]
    p, n = sides

    def read(group, left, right):
        return evaluate(
            c, row, currents, left, right, [s.terminal[group, -1] for s in sides]
        )

    def read_coarse(group, left, right):
        return evaluate(
            c, row, currents, left, right, [s.terminal[group, 0] for s in sides]
        )

    base = [read(j, p.original[j, -1], n.original[j, -1]) for j in range(len(runs))]
    base_coarse = [
        read_coarse(j, p.original[j, 0], n.original[j, 0]) for j in range(len(runs))
    ]
    for g, run in enumerate(runs):
        direct = run["levels"][-1]["cases"]
        for recorded, test in zip(direct, base[g]["cases"], strict=True):
            delta = abs(recorded["indicated_a"][row] - test["indicated_a"])
            if delta > TOL * max(map(abs, recorded["actual_a"])):
                raise DCError("CONSISTENCY", "原面积读数与直接解不符")
    search = rank(p, n, row, scale, currents, o)
    coarse_pairs = search["size"] if search else 0
    if search and o["refine"] > 1:
        seeds = diverse(search["ids"], sides, o, max(o["top"], 8))
        for best in search["best"]:
            seeds += diverse(best, sides, o, 1)
        for k, side in enumerate(sides):
            if not side.fixed:
                side.sample([side.points[i] for i in sorted({z[k] for z in seeds})])
        search = rank(p, n, row, scale, currents, o)
    baseline = max(b["worst_ma"] for b in base)
    result = {
        "channel": c["name"],
        "ports": c,
        "baseline": base,
        "baseline_ma": baseline,
        "action": "保留原位置",
        "reason": "允许区为空或没有满足间距的点对",
        "top": [],
        "recommended": None,
        "coarse_pairs": coarse_pairs,
        "pairs": search["size"] if search else 0,
        "conflicts": search["conflicts"] if search else 0,
        "sides": [s.describe(currents, scale) for s in sides],
        "reliable_pairs": 0,
        "rank_uncertain": False,
    }
    ranking = (
        compare_candidate_orders(search["coarse"], search["ids"])
        if search
        else compare_candidate_orders([], [])
    )
    for s in sides:
        for i, point in enumerate(s.points):
            point["unit_v"] = to_list(s.voltages[i][:, -1, 0])
            point["best_pair_ma"] = None
    if not search or not len(search["ids"]):
        result["grid_stability"] = grid_stability_summary(
            runs, row, (base_coarse, base), ranking
        )
        return result
    ids = search["ids"]
    stats = search["stats"]
    # 保持逐组偏移后余量门槛，同时要求跨组最坏收益也严格大于最大波动。
    eligible = (stats["margin"] > 0) & (baseline - stats["robust"] > stats["mesh"])
    reliable = ids[eligible[ids]]
    result["reliable_pairs"] = len(reliable)
    candidate_started = begin("candidate_serialization")
    result["pair_order"] = to_list(ids)
    result["pair_scores_ma"] = to_list(stats["robust"][ids])
    end(candidate_started)
    for j, s in enumerate(sides):
        score = stats["robust"].reshape(len(p.points), -1).min(axis=1 - j)
        for point, q in zip(s.points, score):
            point["best_pair_ma"] = float(q) if np.isfinite(q) else None

    def details(i, j, full=True, coarse_out=None):
        ix = i * len(n.points) + j
        vals = []
        for g in range(len(runs)):
            left = p.voltages[i][g]
            right = n.voltages[j][g]
            v = read(g, left[-1, 0], right[-1, 0])
            v.update(improvement(base[g]["worst_ma"], v["worst_ma"]))
            coarse_v = read_coarse(g, left[0, 0], right[0, 0])
            v["coarse_ma"] = coarse_v["worst_ma"]
            v["move_plus_only_ma"] = read(g, left[-1, 0], n.original[g, -1])["worst_ma"]
            v["move_minus_only_ma"] = read(g, p.original[g, -1], right[-1, 0])[
                "worst_ma"
            ]
            delta = (
                1000 * scale * (left[-1, :, None] - right[-1, None, :]) @ currents.T
                - 1000 * currents[:, row]
            )
            v["offset_worst_ma"] = float(abs(delta).max())
            v["offset_change_ma"] = float(abs(delta - delta[0, 0]).max())
            if not full:
                v.pop("cases")
            vals.append(v)
            if coarse_out is not None:
                coarse_out.append(coarse_v)
        # 统一导出值的浮点运算次序，逐点和逐工况表以同一条明细为准。
        peak = max(v["worst_ma"] for v in vals)
        return dict(
            pair_id=ix,
            point_ids=[i, j],
            plus=p.points[i],
            minus=n.points[j],
            metrics=vals,
            robust_ma=peak,
            **{
                key + "_ma": float(val[ix])
                for key, val in stats.items()
                if key not in ("move", "robust")
            },
            total_move_mm=float(stats["move"][ix]),
            **candidate_stability(
                baseline - peak, float(stats["mesh"][ix]), float(stats["margin"][ix])
            ),
            **improvement(baseline, peak),
        )

    result["contact_best"] = [
        details(*divmod(int(x[0]), len(n.points)), False) for x in search["best"]
    ]
    result["mesh_best"] = details(
        *divmod(int(search["coarse"][0]), len(n.points)), False
    )
    result["raw_best"] = details(*divmod(int(ids[0]), len(n.points)), False)
    chosen = reliable if len(reliable) else ids
    coarse_best = []
    for i, j in diverse(chosen, sides, o, o["top"]):
        result["top"].append(
            details(i, j, coarse_out=None if result["top"] else coarse_best)
        )
    best = result["top"][0]
    result["rank_uncertain"] = ranking["order_changed"] or any(
        q["robust_ma"] - best["robust_ma"] <= q["mesh_ma"] + best["mesh_ma"]
        for q in result["top"][1:]
    )
    if result["rank_uncertain"]:
        for q in result["top"]:
            if q["reliable"]:
                q.update(
                    reliability_status="rank_uncertain",
                    reliability_label=STATUS_LABELS["rank_uncertain"],
                )
    result["grid_stability"] = grid_stability_summary(
        runs,
        row,
        (base_coarse, base),
        ranking,
        best,
        coarse_best,
        result["rank_uncertain"],
    )
    if len(reliable) and best["reliable"]:
        result.update(
            action="推荐试引",
            recommended=best,
            reason=("各接触假设下" if len(runs) > 1 else "当前单一接触假设下")
            + "最坏误差均降低，偏移后收益仍超过网格波动及最低改善门槛。",
        )
    elif baseline <= TOL * 1000 * abs(currents).max():
        result["reason"] = "原方案误差处于数值零范围。"
    elif best["improvement_ma"] <= 0:
        result["reason"] = "候选未降低最坏误差。"
    else:
        result["reason"] = (
            "暂时无法可靠区分。收益未在全部接触、网格与位置偏移检查中超过门槛。"
        )
    if best["reliability_status"] == "indistinguishable_from_grid_noise":
        result["reason"] = (
            "当前网格无法可靠区分。预测改善未超过网格波动，候选仅供比较。"
        )
    return result


def envelope(channels, runs, changed):
    results = []
    for c in channels:
        pick = c["recommended"] if changed else None
        metrics = pick["metrics"] if pick else c["baseline"]
        for g, item in enumerate(metrics):
            results.append(
                {
                    "channel": c["channel"],
                    "contact": runs[g]["label"],
                    "worst_ma": item["worst_ma"],
                    "worst_case": item["worst_case"],
                }
            )
    return max(results, key=lambda x: x["worst_ma"])


def optimize_board(board, config):
    cfg = deepcopy(config)
    search = cfg.pop("optimization", {})
    settings(cfg)
    o = options(board, cfg, search)
    runs, models, fields = run_fields(board, cfg, o)
    t = perf_counter()
    current = np.array(
        [[a[k] for k in runs[0]["order"]] for a in cfg["cases_a"]], float
    )
    channels = [
        optimize_channel(board, models, runs, fields, i, current, o)
        for i in range(len(cfg["channels"]))
    ]
    before = envelope(channels, runs, False)
    after = envelope(channels, runs, True)
    summary = dict(
        original=before,
        predicted=after,
        **improvement(before["worst_ma"], after["worst_ma"]),
    )
    groups = []
    for r in runs:
        levels = []
        for level in r["levels"]:
            levels.append(
                {
                    k: level.get(k)
                    for k in (
                        "step_mm",
                        "vertices",
                        "adaptive_vertices",
                        "span_change",
                        "nodes",
                        "cells",
                        "matrix",
                        "components",
                        "groups",
                        "relative_change",
                        "barrel_change_per_a",
                        "max_kcl_per_a",
                        "power_relative_error",
                        "imbalance_per_a",
                        "max_difference_a",
                    )
                }
            )
        groups.append(
            {
                "label": r["label"],
                "seconds": r["seconds"],
                "levels": levels,
                "electrodes": r["model"]["electrodes"],
                "corrections": r["model"]["corrections"],
                "checks": r["checks"],
                "sensitivity": r["sensitivity"],
            }
        )
    return {
        "schema": "kelvinscope.optimization.1",
        "version": __version__,
        "status": "evaluated",
        "settings": cfg | {"optimization": o},
        "board": runs[0]["board"],
        "order": runs[0]["order"],
        "summary": summary,
        "channels": channels,
        "groups": groups,
        "view": runs[0]["view"],
        "diagnostics": board["diagnostics"],
        "search_seconds": perf_counter() - t,
        "numpy": runs[0]["numpy"],
        "scipy": runs[0]["scipy"],
        "scope": "载流网络固定，取样高阻。外缘仅检查局部试引，铜面点仅检查落点。机械、焊锡、阻值定义位置、完整布线和 DRC 待确认。未做改板复算或实测。",
    }


def optimize_project(path, config, *, pour_proof=None, source_state=None):
    start = perf_counter()
    if (
        not isinstance(config, dict)
        or not isinstance(config.get("pcb"), str)
        or not config["pcb"].strip()
    ):
        raise DCError("CONFIG", "需指定唯一 PCB")
    data = analyze(path, pcb=config["pcb"], pour_proof=pour_proof)
    project = data["project"]
    board = data["pcbs"][0]
    provenance = {
        "project": project["name"],
        "entry": project["entry"],
        "sha256": project["files"],
        "input_sha256": digest(project["files"]),
        "python": data["python"],
        "shapely": data["shapely"],
        "units": data["units"],
        "pour_proof": board.get("pour_proof"),
        "pcb": board["uuid"],
        "diagnostics": project["diagnostics"],
    }
    try:
        if (
            "input_sha256" in config
            and config["input_sha256"] != provenance["input_sha256"]
        ):
            raise DCError("INPUT_CHANGED", "工程摘要与端口配置不匹配")
        if board["blocked"]:
            raise DCError(
                "BLOCKED", "工程存在阻断项，禁止优化", diagnostics=board["diagnostics"]
            )
        result = optimize_board(board, config)
    except DCError as e:
        e.detail["input"] = provenance
        raise
    from ..provenance import build_source_summary

    result.update(
        input=provenance,
        seconds=perf_counter() - start,
        source_summary=build_source_summary(
            board, config, state=source_state, result=result
        ),
    )
    return result
