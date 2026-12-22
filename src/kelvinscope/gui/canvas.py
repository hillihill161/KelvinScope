"""PCB 世界坐标为毫米、Y 向上。并排对比共用同一个视口变换。"""

import math
import threading
import time
from pathlib import Path

import numpy as np
from PySide6.QtCore import (
    QDataStream,
    QFile,
    QIODevice,
    QObject,
    QPointF,
    QRectF,
    QRunnable,
    Qt,
    QThreadPool,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPolygonF,
    QTransform,
)
from PySide6.QtWidgets import QWidget

from . import field
from .editor import select_pad
from .style import theme_tokens

MODES = [
    "PCB 原始布局",
    "实际导电铜面",
    "物理铜岛",
    "电流路径",
    "电位分布",
    "电流密度",
    "有符号误差贡献",
    "候选区域",
    "Kelvin 推荐",
    "改板 · 并排",
    "改板 · 叠加",
    "改板 · 仅差异",
    "过孔电流",
    "过孔压降",
]
COLORS = ["#eb706a", "#5796ee", "#4bc698", "#ad81ed", "#e7b864", "#af98dc"]
AQUA = "#54e7db"
GOLD = "#ffd16c"
BLUE = "#62afff"
RED = "#ff737d"
GREEN = "#5ae699"


def geometry(obj):
    q = QPainterPath()
    if obj and obj.get("type") in ("Polygon", "MultiPolygon"):
        coords = obj.get("coordinates", [])
        for poly in [coords] if obj["type"] == "Polygon" else coords:
            for ring in poly:
                q.addPolygon(QPolygonF([QPointF(*v) for v in ring]))
    return q


def pen(color, width=1):
    p = QPen(QColor(color))
    p.setWidthF(width)
    p.setCosmetic(True)
    return p


def line(p, a, b, color):
    p.setPen(pen(color, 1.6))
    p.drawLine(a, b)
    angle = math.atan2(b.y() - a.y(), b.x() - a.x())
    for d in [-0.48, 0.48]:
        p.drawLine(b, b - QPointF(math.cos(angle + d), math.sin(angle + d)) * 6)


def dot(p, xy, c, r=5):
    p.setPen(pen(theme_tokens()["canvas_bg"], 1.3))
    p.setBrush(QColor(c))
    p.drawEllipse(xy, float(r), float(r))


def _card(p, rect, radius=5):
    colors = theme_tokens()
    p.setBrush(QColor(colors["canvas_card_bg"]))
    p.setPen(pen(colors["canvas_card_border"]))
    p.drawRoundedRect(rect.adjusted(0.5, 0.5, -0.5, -0.5), radius, radius)
    p.setPen(QColor(colors["canvas_text"]))


def tag(p, pt, text, color=None):
    w = p.fontMetrics().horizontalAdvance(text) + 14
    h = max(22, p.fontMetrics().height() + 6)
    x = max(3, min(pt.x(), p.viewport().width() - w - 4))
    y = max(4, min(pt.y(), p.viewport().height() - h - 4))
    rect = QRectF(x, y, w, h)
    _card(p, rect)
    if color:
        p.setPen(QColor(color))
    p.drawText(rect, Qt.AlignCenter, text)
    return rect


def _place_card(preferred, bounds, occupied):
    """只移动屏幕上的卡片。在障碍物各边找离首选位置最近的空位。"""
    w, h = preferred.width(), preferred.height()
    x = min(max(preferred.x(), bounds.left()), bounds.right() - w)
    y = min(max(preferred.y(), bounds.top()), bounds.bottom() - h)
    rect = QRectF(x, y, w, h)
    if not any(rect.intersects(r) for r in occupied):
        return rect
    xs, ys = [x], [y]
    for r in occupied:
        xs.extend((r.left() - w, r.right()))
        ys.extend((r.top() - h, r.bottom()))
    choices = (
        QRectF(i, j, w, h)
        for i in xs
        if bounds.left() <= i <= bounds.right() - w
        for j in ys
        if bounds.top() <= j <= bounds.bottom() - h
    )

    def cost(candidate):
        overlap = 0
        for r in occupied:
            common = r.intersected(candidate)
            overlap += common.width() * common.height()
        return overlap, (candidate.x() - x) ** 2 + (candidate.y() - y) ** 2

    return min(choices, key=cost, default=rect)


class Ready(QObject):
    result = Signal(int, object)


class PaintTask(QRunnable):
    def __init__(self, index, fn, ready):
        super().__init__()
        self.index, self.fn, self.ready = index, fn, ready
        self.cancelled = threading.Event()

    def run(self):
        started = time.perf_counter()
        try:
            r = self.fn(self.cancelled)
        except (
            ValueError,
            KeyError,
            TypeError,
            IndexError,
            OSError,
            MemoryError,
            ArithmeticError,
            RuntimeError,
        ) as e:
            r = str(e)
        if not self.cancelled.is_set():
            self.ready.result.emit(self.index, (r, time.perf_counter() - started))

    def cancel(self):
        self.cancelled.set()


class GeometryTask(QRunnable):
    def __init__(self, index, board, file, ready):
        super().__init__()
        self.index, self.board, self.file, self.ready = index, board, file, ready
        self.cancelled = threading.Event()

    def run(self):
        if self.cancelled.is_set():
            return
        try:
            src = QFile(self.file)
            if not src.open(QIODevice.ReadOnly):
                raise OSError(src.errorString())
            stream = QDataStream(src)
            outline = QPainterPath()
            stream >> outline
            bounds = outline.boundingRect()
            paths = {}
            for group in ("primitives", "islands", "cuts"):
                paths[group] = []
                for item in self.board[group]:
                    if self.cancelled.is_set():
                        src.close()
                        return
                    path = QPainterPath()
                    stream >> path
                    rect = path.boundingRect()
                    paths[group].append((item, path, rect))
                    if outline.isEmpty():
                        bounds = bounds.united(rect)
            src.close()
            byid = {
                item["id"]: item
                for item in self.board["pads"]
                + self.board["vias"]
                + self.board["components"]
            }
            result = outline, bounds, paths, byid
        except (
            OSError,
            ValueError,
            KeyError,
            TypeError,
            IndexError,
            RuntimeError,
            MemoryError,
        ) as exc:
            result = str(exc)
        if not self.cancelled.is_set():
            self.ready.result.emit(self.index, result)

    def cancel(self):
        self.cancelled.set()


class Canvas(QWidget):
    def __init__(self, host):
        super().__init__()
        self.host = host
        self.setMinimumSize(260, 160)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.StrongFocus)
        self.generation = 0
        self.data_generation = 0
        self.ready = Ready()
        self.ready.result.connect(self.rendered)
        self.geometry_ready = Ready()
        self.geometry_ready.result.connect(self.geometry_loaded)
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(1)
        self.active_task = None
        self.active_geometry_task = None
        self.timer = QTimer(self, singleShot=True, interval=65)
        self.timer.timeout.connect(self.render_field)
        self.settle = QTimer(self, singleShot=True, interval=115)
        self.settle.timeout.connect(self.update)
        self.grid = True
        self.box = False
        self.start = None
        self.panning = False
        self.mode = 0
        self.board = None
        self.view = (1.0, 0.0, 0.0)
        self.clean()

    def clean(self):
        self.data_generation += 1
        if self.active_geometry_task:
            self.active_geometry_task.cancel()
            self.active_geometry_task = None
        self.board = None
        self.outline = QPainterPath()
        self.bounds = QRectF()
        self.layers = {}
        self.paths = {group: [] for group in ("primitives", "islands", "cuts")}
        self.cache = {}
        self.settle.stop()
        self.start = None
        self.panning = False
        self.byid = {}
        self.nets = set()
        self.isolate = False
        self.selected = None
        self.manual = None
        self.auto = True
        self.diff = []
        self.case = self.ch = self.excite = self.rank = 0
        self.mode = 0
        self.loading = False
        self.invalidate()

    def load(self, b, file):
        self.clean()
        self.board = b
        self.loading = True
        self.loading_started = time.perf_counter()
        self.first_draw_logged = False
        self.field_refresh_logged = False
        self.layers = {
            k: [True, COLORS[0 if k == 1 else 1 if k == 2 else (i % 4) + 2], 82]
            for i, k in enumerate(b["stack"])
        }
        self.infotext = "正在读取显示缓存…"
        self.update()
        task = GeometryTask(self.data_generation, b, str(file), self.geometry_ready)
        self.active_geometry_task = task
        self.pool.start(task, 1)

    def geometry_loaded(self, index, result):
        if index != self.data_generation or self.board is None:
            return
        self.active_geometry_task = None
        if isinstance(result, str):
            self.loading = False
            self.infotext = result
            self.update()
            return
        self.outline, self.bounds, self.paths, self.byid = result
        self.cache.clear()
        self.loading = False
        self.host.log.appendPlainText(
            f"显示缓存载入与主线程接收完成 · {time.perf_counter() - self.loading_started:.3f} s"
        )
        self.fit()
        self.invalidate()

    def invalidate(self):
        self.generation += 1
        if self.active_task:
            self.active_task.cancel()
            self.active_task = None
        self.image = None
        self.parts = []
        self.boxes = []
        self.infotext = "正在读取显示缓存…" if self.loading else ""
        self.timer.stop()
        if self.board and not self.loading and 4 <= self.mode <= 6:
            self.infotext = "正在绘制单元场…"
            self.timer.start()
        self.update()

    def rendered(self, n, result):
        if n != self.generation:
            return
        result, elapsed = result
        if isinstance(result, str):
            self.infotext = result
        else:
            self.image, self.parts, self.limits, self.boxes = result
            self.infotext = ""
            if not self.field_refresh_logged:
                self.host.log.appendPlainText(f"场图首次刷新完成 · {elapsed:.3f} s")
                self.field_refresh_logged = True
        self.update()

    def render_field(self):
        if self.loading:
            return
        data = self.host.results.get("solve")
        if not data:
            self.infotext = "尚无电场 · 请先分析"
            self.update()
            return
        s, x, y = self.view
        w, h = self.width(), self.height()
        layers = {k: a / 100 for k, (ok, _, a) in self.layers.items() if ok}
        path = Path(self.host.dirs["solve"])
        case, ch, mode, manual = self.case, self.ch, self.mode - 4, self.manual

        def render(cancelled):
            parts = field.arrays(path, data, case, ch, mode, layers)
            if cancelled.is_set():
                return ""
            if not parts:
                return "当前层无解域或该模型无此场量"
            limits = field.scale(parts, mode, manual)
            imgs = []
            for k, pts, v, _ in parts:
                if cancelled.is_set():
                    return ""
                img = field.raster(pts, v, mode, limits, w, h, x, y, s)
                imgs.append(
                    (
                        layers[k],
                        QImage(img.data, w, h, w * 4, QImage.Format_RGBA8888).copy(),
                    )
                )
            return imgs, parts, limits, [field.bounds(p) for _, p, _, _ in parts]

        task = PaintTask(self.generation, render, self.ready)
        self.active_task = task
        self.pool.start(task)

    def cancel_background_work(self):
        self.generation += 1
        self.data_generation += 1
        self.timer.stop()
        if self.active_task:
            self.active_task.cancel()
            self.active_task = None
        if self.active_geometry_task:
            self.active_geometry_task.cancel()
            self.active_geometry_task = None
        self.pool.clear()

    def width1(self):
        return self.width() / (2 if self.mode == 9 else 1)

    def fit(self, r=None):
        if not self.board or self.loading:
            return
        self.settle.stop()
        self.auto = r is None
        r = self.bounds if r is None else r
        s = min(
            (self.width1() - 50) / max(0.5, r.width()),
            (self.height() - 66) / max(0.5, r.height()),
        )
        self.view = (
            s,
            self.width1() / 2 - r.center().x() * s,
            self.height() / 2 + r.center().y() * s,
        )
        self.invalidate()

    def focus(self, xy, span=6):
        self.fit(QRectF(xy[0] - span / 2, xy[1] - span / 2, span, span))

    def resizeEvent(self, e):
        if self.auto:
            self.fit()
        else:
            self.invalidate()

    def transform(self, offset=0):
        s, x, y = self.view
        return QTransform(s, 0, 0, -s, x + offset, y)

    def world(self, pt):
        return (
            self.transform(
                self.width1() if self.mode == 9 and pt.x() > self.width1() else 0
            )
            .inverted()[0]
            .map(pt)
        )

    def zoom(self, pt, f):
        a = self.world(pt)
        s, x, y = self.view
        z = min(30000, max(0.05, s * f))
        self.settle.start()
        self.view = (z, x + (s - z) * a.x(), y + (z - s) * a.y())
        self.auto = False
        self.invalidate()

    def wheelEvent(self, e):
        self.zoom(e.position(), 1.22 ** (e.angleDelta().y() / 120))

    def mouseDoubleClickEvent(self, e):
        self.start = None
        self.fit()

    def mousePressEvent(self, e):
        if e.button() == Qt.RightButton:
            self.fit()
            return
        self.start = self.end = e.position()
        self.old = self.view
        self.dragbox = self.box or bool(e.modifiers() & Qt.ShiftModifier)
        self.setCursor(Qt.CrossCursor if self.dragbox else Qt.ClosedHandCursor)

    def mouseMoveEvent(self, e):
        if not self.board:
            return
        xy = self.world(e.position())
        if self.start is not None:
            self.end = e.position()
            if not self.dragbox:
                s, x, y = self.old
                d = self.end - self.start
                self.auto = False
                self.panning = True
                self.settle.start()
                self.view = (s, x + d.x(), y + d.y())
                self.invalidate()
            self.update()
        text = f"X {xy.x():.3f}    Y {xy.y():.3f}  mm"
        if self.parts:
            for (k, pts, v, _), box in reversed(list(zip(self.parts, self.boxes))):
                ids = field.hit(pts, xy.toTuple(), box)
                if ids.size:
                    text += f"    L{k}   {v[ids[0]]:.6g} {field.UNITS[self.mode - 4]}"
                    break
        elif self.start is None:
            obj = self.hit(xy)
            if obj:
                text += "    " + self.describe(obj)
        self.host.coords.setText(text[:95])

    def mouseReleaseEvent(self, e):
        self.unsetCursor()
        if self.start is None:
            return
        if (self.start - e.position()).manhattanLength() < 5:
            obj = self.hit(self.world(e.position()))
            if obj:
                self.host.select(obj)
        elif self.dragbox:
            self.fit(
                QRectF(self.world(self.start), self.world(e.position())).normalized()
            )
        self.start = None
        self.panning = False
        self.update()

    def visible(self, v):
        layer = v.get("layer")
        return (
            v.get("role", "copper") == "copper"
            and (layer not in self.layers or self.layers[layer][0])
            and (not self.isolate or not self.nets or v.get("net") in self.nets)
        )

    def hit(self, xy):
        if not self.board:
            return None
        if self.mode in (9, 10, 11):
            # Raw entities below a revised drawing would describe the wrong revision.
            return None
        for v in self.board["vias"]:
            if (
                math.dist(v["center_mm"], xy.toTuple()) < v["diameter_mm"] / 2
                and any(self.layers.get(k, [False])[0] for k in v["layers"])
                and self.visible(v)
            ):
                return v
        g = "islands" if self.mode in (1, 2) else "primitives"
        choices = [
            v
            for v, path, r in self.paths[g]
            if r.contains(xy) and self.visible(v) and path.contains(xy)
        ]
        v = min(
            choices,
            key=lambda a: {"PAD": 0, "LINE": 1, "ARC": 1}.get(a.get("type"), 3),
            default=None,
        )
        if v and v.get("type") == "PAD":
            return self.byid[v["id"]]
        if self.mode == 0 and (not v or v.get("type") not in ("LINE", "ARC")):
            for c in self.board["components"]:
                if (
                    self.visible(c)
                    and math.dist(c["center_mm"], xy.toTuple()) * self.view[0] < 8
                ):
                    return c
        return v

    def describe(self, v):
        name = (
            v.get("ref")
            or v.get("type")
            or ("VIA" if "hole_mm" in v else "铜岛" if "region" in v else "PAD")
        )
        return f"{name} {v.get('num', '')}   {v.get('net', '')}   {v.get('id', '')}"

    def copper(self, p, t):
        m = self.mode
        board = self.board
        colors = theme_tokens()
        window = t.inverted()[0].mapRect(QRectF(self.rect()))
        p.save()
        p.setTransform(t)
        p.fillPath(self.outline, QColor(colors["canvas_outline_fill"]))
        p.strokePath(self.outline, pen(colors["canvas_outline_stroke"], 1.4))
        if self.loading or (m >= 9 and m <= 11):
            p.restore()
            return
        p.resetTransform()
        selected = []
        # Cache only display pixels. During a gesture the last layer follows the
        # cursor, then its original vector paths are redrawn at the new scale.
        for k, (shown, color, alpha) in reversed(list(self.layers.items())):
            if not shown:
                continue
            key = (
                self.width(),
                self.height(),
                color,
                m,
                frozenset(self.nets),
                self.isolate,
                id(self.selected),
            )
            record = self.cache.get(k)
            if (
                not record
                or record[0] != key
                or (record[1] != self.view and not self.settle.isActive())
            ):
                image = QImage(self.size(), QImage.Format_ARGB32_Premultiplied)
                image.fill(Qt.transparent)
                qpaint = QPainter(image)
                qpaint.setRenderHint(QPainter.Antialiasing)
                qpaint.setTransform(t)
                active = []
                for group in ["islands", "primitives"] if m == 0 else ["islands"]:
                    for v, q, r in self.paths[group]:
                        if (
                            v["layer"] != k
                            or not r.intersects(window)
                            or not self.visible(v)
                        ):
                            continue
                        typ = v.get("type")
                        if typ in ("POURED", "FILL"):
                            continue
                        c = color
                        if m == 2:
                            c = QColor.fromHsv((v["id"] * 137 + 30) % 360, 170, 217)
                        if typ == "PAD":
                            c = "#eac385"
                        if typ == "VIA":
                            c = "#d4af72"
                        if self.nets and v["net"] in self.nets:
                            c = AQUA
                        opacity = (
                            (0.49 if k == 1 else 0.28)
                            if group == "islands" and m == 0
                            else 1
                        )
                        if self.nets and v["net"] not in self.nets:
                            opacity *= 0.15
                        qpaint.setOpacity(opacity)
                        qpaint.fillPath(q, QColor(c))
                        if self.selected is not None and (
                            v["id"] == self.selected["id"]
                            or self.byid.get(v["id"], {}).get("component")
                            == self.selected["id"]
                        ):
                            active.append(q)
                qpaint.end()
                record = self.cache[k] = (key, self.view, image, active)
            _, (old, ox, oy), image, active = record
            selected.extend(active)
            scale, x, y = self.view
            z = scale / old
            p.setOpacity(
                alpha
                / 100
                * (0.17 if 4 <= m <= 6 else 0.48 if m in (7, 8, 12, 13) else 1)
            )
            p.drawImage(
                QRectF(x - ox * z, y - oy * z, self.width() * z, self.height() * z),
                image,
            )
        p.setTransform(t)
        p.setOpacity(1)
        for v, q, r in self.paths["cuts"]:
            if r.intersects(window):
                p.fillPath(q, QColor(colors["canvas_bg"]))
                p.strokePath(q, pen(colors["canvas_outline_stroke"], 0.8))
        for q in selected:
            p.fillPath(q, QColor("#7040dced"))
            p.strokePath(q, pen("#baffff", 2))
        p.restore()
        if m == 0 and not self.nets:
            p.setPen(QColor(colors["canvas_text"]))
            p.setFont(QFont("Consolas", 9))
            seen = []
            shunts = {a["ref"] for a in board["shunts"]}
            for v in sorted(board["components"], key=lambda c: c["ref"] not in shunts):
                if self.visible(v) and (self.view[0] >= 17 or v["ref"] in shunts):
                    pt = t.map(QPointF(*v["center_mm"]))
                    rect = QRectF(pt.x() - 21, pt.y() - 7, 42, 15)
                    if any(r.intersects(rect) for r in seen):
                        continue
                    seen.append(rect)
                    p.fillRect(
                        rect.adjusted(5, 0, -5, 0), QColor(colors["canvas_card_bg"])
                    )
                    p.drawText(rect, Qt.AlignCenter, v["ref"] or "?")
        if m in (0, 1, 2):
            for v in board["vias"]:
                if self.visible(v) and any(
                    self.layers.get(k, [False])[0] for k in v["layers"]
                ):
                    pt = t.map(QPointF(*v["center_mm"]))
                    p.setBrush(QColor(colors["canvas_bg"]))
                    p.setPen(
                        pen(
                            AQUA if self.selected is v else "#d7c393",
                            max(
                                1, self.view[0] * (v["diameter_mm"] - v["hole_mm"]) / 2
                            ),
                        )
                    )
                    r = self.view[0] * (v["diameter_mm"] + v["hole_mm"]) / 4
                    p.drawEllipse(pt, r, r)

    def make_diff(self):
        self.diff = []
        data = self.host.results.get("compare")
        if not data:
            return
        from .service import read

        folder = Path(self.host.dirs["compare"])
        src = QFile(str(folder / "diff.bin"))
        if not src.open(QIODevice.ReadOnly):
            raise OSError(src.errorString())
        stream = QDataStream(src)
        for layer, kind, color in read(folder / "diff-index.json"):
            path = QPainterPath()
            stream >> path
            self.diff.append((layer, kind, color, path))
        src.close()

    def revision(self, p, t, side):
        data = self.host.results.get("compare")
        if not data:
            return
        p.save()
        p.setTransform(t)
        for k, name, c, q in self.diff:
            if not self.layers.get(k, [False])[0]:
                continue
            if self.mode == 9 and name in (
                ("added", "after") if not side else ("removed", "before")
            ):
                continue
            if self.mode == 11 and name == "common":
                continue
            p.setOpacity(self.layers[k][2] / 100)
            p.fillPath(q, QColor(c))
            if name in ("before", "after"):
                p.strokePath(q, pen(c, 1.4))
        p.restore()
        pred = data["recommended"][self.ch]["predicted"]
        for j, k in enumerate(["plus", "minus"]):
            before = data["paths"][0][self.ch][j]
            after = data["paths"][1][self.ch][j]
            if (self.mode != 9 or not side) and self.visible(before):
                dot(p, t.map(QPointF(*before["xy_mm"])), BLUE, 7)
            if pred and self.visible(pred[k]):
                dot(p, t.map(QPointF(*pred[k]["xy_mm"])), GOLD, 5)
            if (self.mode != 9 or side) and self.visible(after):
                dot(p, t.map(QPointF(*after["xy_mm"])), AQUA, 3.8)

    def candidates(self, p, t):
        if not (v := self.host.results.get("optimize")):
            return
        a = v["channels"][self.ch]
        for j, b in enumerate(a["sides"]):
            for area in b["domains"]:
                if not self.visible(area):
                    continue
                if self.mode == 7:
                    for item in area["blocked"].values():
                        p.fillPath(t.map(geometry(item)), QColor("#55fa365c"))
                p.fillPath(t.map(geometry(area["area"])), QColor("#6642da96"))
                for edge in area.get("edges", []):
                    p.setPen(pen(GREEN, 3))
                    p.drawPolyline(
                        t.map(QPolygonF([QPointF(*pt) for pt in edge["coordinates"]]))
                    )
            if self.mode == 7:
                for point in b["points"]:
                    if self.visible(point):
                        dot(p, t.map(QPointF(*point["xy_mm"])), AQUA, 2.7)
            if not b["original"].get("xy_mm") or not self.visible(b["original"]):
                continue
            pt = t.map(QPointF(*b["original"]["xy_mm"]))
            dot(p, pt, BLUE, 6)
            if self.mode == 8 and a["top"]:
                q = a["top"][self.rank][["plus", "minus"][j]]
                if not self.visible(q):
                    continue
                dest = t.map(QPointF(*q["xy_mm"]))
                if q.get("escape_mm"):
                    trial = pen(GOLD, 1.5)
                    trial.setStyle(Qt.DashLine)
                    p.setPen(trial)
                    p.drawLine(dest, t.map(QPointF(*q["escape_mm"])))
                if q["move_mm"] > 1e-7:
                    line(p, pt, dest, GOLD)
                dot(p, dest, GOLD, 4.5)
                tag(
                    p,
                    dest + QPointF(10, -34 if not j else 15),
                    ("IN+  " if not j else "IN−  ") + f"{q['move_mm']:.3f} mm",
                    GOLD,
                )

    def marks(self, p, t):
        cfg = self.host.state.get("config", {})
        c = cfg.get("channels", [])
        probe = c[self.ch] if c else cfg
        feed = c[self.excite] if c else cfg
        sources = feed.get("sources", [feed.get("source")])
        sinks = [feed.get("sink", cfg.get("sink"))]
        amps = (
            cfg["cases_a"][self.case].get(feed["name"]) if c else cfg.get("current_a")
        )
        reverse = (amps or 0) * (feed.get("direction") or 1) < 0
        occupied = []
        for key, group, color in (
            ("IN+", [probe.get("sense_plus")], GOLD),
            ("IN−", [probe.get("sense_minus")], AQUA),
            ("入口", sources, RED),
            ("出口", sinks, BLUE),
        ):
            for j, spec in enumerate(group):
                obj = select_pad(self.board, spec)
                if not obj or not any(
                    self.layers.get(k, [False])[0] for k in obj["layers"]
                ):
                    continue
                if spec.get("layer") and not self.visible(spec):
                    continue
                pt = t.map(QPointF(*obj["center_mm"]))
                if not QRectF(self.rect()).contains(pt):
                    continue
                dot(p, pt, color)
                if key in ("入口", "出口") and amps and feed.get("direction", 1):
                    delta = QPointF(0, -26)
                    a, b = (
                        (pt, pt + delta)
                        if (key == "出口") != reverse
                        else (pt + delta, pt)
                    )
                    line(p, a, b, color)
                if not j:
                    pos = pt + QPointF(9, -12)
                    while any(r.contains(pos + QPointF(3, 3)) for r in occupied):
                        pos += QPointF(0, 24)
                    occupied.append(tag(p, pos, key, color))
        if self.mode == 3:
            routes = self.host.results.get("solve", {}).get("routes")
            if routes:
                for route, col in zip(routes[self.ch], [GOLD, AQUA]):
                    if route.get("line_mm") and self.visible(route):
                        p.setPen(pen(col, 3))
                        p.drawPolyline(
                            t.map(QPolygonF([QPointF(*x) for x in route["line_mm"]]))
                        )

    def heat(self, p, t, scale_rect):
        if not self.image:
            return
        for opacity, img in self.image:
            p.setOpacity(opacity)
            p.drawImage(0, 0, img)
        p.setOpacity(1)
        m = self.mode - 4
        markers = []
        if self.parts:
            if m == 1:
                marked = set()
                for k, pts, vals, vec in self.parts:
                    for i in np.argsort(vals)[:: -max(1, len(vals) // 600)]:
                        if vals[i] <= 0:
                            break
                        pt = t.map(QPointF(*pts[i].mean(axis=0)))
                        if not QRectF(self.rect()).contains(pt):
                            continue
                        key = int(pt.x() / 49), int(pt.y() / 49)
                        if key in marked:
                            continue
                        marked.add(key)
                        arrow = QPointF(vec[i, 0], -vec[i, 1]) * (7 / vals[i])
                        line(p, pt - arrow, pt + arrow, "#d6ffffff")
            for maximum in (False, True):
                candidates = []
                for k, pts, v, _ in self.parts:
                    i = np.argmax(v) if maximum else np.argmin(v)
                    candidates.append((v[i], pts[i].mean(axis=0)))
                val, xy = (max if maximum else min)(candidates, key=lambda x: x[0])
                pt = t.map(QPointF(*xy))
                if self.rect().contains(pt.toPoint()):
                    markers.append((pt, maximum, f"{val:.4g}"))

        self._field_cards(p, markers, scale_rect)

    def _field_cards(self, p, markers, scale_rect):
        bounds = QRectF(self.rect()).adjusted(8, 8, -8, -8)
        occupied = [scale_rect.adjusted(-6, -6, 6, 6)]
        occupied.extend(QRectF(pt.x() - 8, pt.y() - 8, 16, 16) for pt, _, _ in markers)
        m = self.mode - 4
        low, high = (f"{v:.4g}" for v in self.limits)
        p.save()
        title_font = p.font()
        title_font.setWeight(QFont.DemiBold)
        p.setFont(title_font)
        title_h = p.fontMetrics().height()
        ticks = QFont("Consolas", 9)
        p.setFont(ticks)
        fm = p.fontMetrics()
        widest = max(fm.horizontalAdvance(low), fm.horizontalAdvance(high))
        w = min(bounds.width(), max(208, 2 * widest + 48))
        h = title_h + fm.height() + 36
        rect = QRectF(bounds.right() - w, bounds.top(), w, h)
        # 默认保留右上角。极值点落入色标时，先放短引线和读数，再让色标避让。
        reserved = rect.adjusted(-5, -5, 5, 5)
        if any(reserved.intersects(r) for r in occupied):
            self._extrema(p, markers, bounds, occupied)
            rect = _place_card(rect, bounds, occupied)
        else:
            self._extrema(p, markers, bounds, [*occupied, reserved])
        _card(p, rect, 8)
        title = QRectF(rect.x() + 12, rect.y() + 8, w - 24, title_h)
        p.setFont(title_font)
        p.drawText(title, Qt.AlignLeft | Qt.AlignVCenter, MODES[self.mode])
        title_font.setWeight(QFont.Normal)
        p.setFont(title_font)
        p.drawText(title, Qt.AlignRight | Qt.AlignVCenter, field.UNITS[m])

        bar = QRectF(title.left(), title.bottom() + 6, title.width(), 10)
        grad = QLinearGradient(bar.topLeft(), bar.topRight())
        for i, c in enumerate(field.PALETTES[m]):
            grad.setColorAt(i / 4, QColor(c))
        p.fillRect(bar, grad)
        p.setFont(ticks)
        labels = QRectF(bar.left(), bar.bottom() + 4, bar.width(), fm.height())
        p.drawText(labels, Qt.AlignLeft | Qt.AlignVCenter, low)
        p.drawText(labels, Qt.AlignRight | Qt.AlignVCenter, high)
        if m == 2:
            p.drawText(labels, Qt.AlignCenter, "0")
        p.restore()

    def _extrema(self, p, markers, bounds, occupied):
        p.save()
        p.setFont(QFont("Consolas", 10))
        fm = p.fontMetrics()
        h = fm.height() + 6
        cards = []
        for pt, maximum, value in markers:
            label, color = ("MAX", RED) if maximum else ("MIN", BLUE)
            w = fm.horizontalAdvance(f"{label} {value}") + 16
            x = pt.x() + 9 if pt.x() + 9 + w <= bounds.right() else pt.x() - 9 - w
            preferred = QRectF(x, pt.y() + (-h - 9 if maximum else 9), w, h)
            rect = _place_card(preferred, bounds, occupied)
            cards.append((rect, label, color, value))
            edge = QPointF(
                min(max(pt.x(), rect.left()), rect.right()),
                min(max(pt.y(), rect.top()), rect.bottom()),
            )
            p.setPen(pen(color, 1.3))
            # 靠边堆叠时，长引线从卡片侧面进入，避开另一行读数。
            if abs(edge.y() - pt.y()) > 10 and abs(edge.x() - pt.x()) > 4:
                bend = QPointF(edge.x() - math.copysign(4, edge.x() - pt.x()), edge.y())
                p.drawLine(pt, bend)
                p.drawLine(bend, edge)
            else:
                p.drawLine(pt, edge)
            occupied.append(rect.adjusted(-4, -4, 4, 4))
            occupied.append(QRectF(pt, edge).normalized().adjusted(-2, -2, 2, 2))
        for rect, label, color, value in cards:
            _card(p, rect)
            text = rect.adjusted(8, 0, -8, 0)
            p.drawText(text, Qt.AlignRight | Qt.AlignVCenter, value)
            p.setPen(QColor(color))
            p.drawText(text, Qt.AlignLeft | Qt.AlignVCenter, label)
        coincident = len(markers) == 2 and markers[0][0] == markers[1][0]
        for pt, maximum, _ in markers:
            dot(
                p,
                pt,
                RED if maximum else BLUE,
                5.5 if coincident and not maximum else 3.5,
            )
        p.restore()

    def paintEvent(self, event):
        p = QPainter(self)
        colors = theme_tokens()
        p.fillRect(self.rect(), QColor(colors["canvas_bg"]))
        if not self.board:
            p.end()
            return
        p.setRenderHint(QPainter.Antialiasing, not self.panning)
        s, x, y = self.view
        step = 10 ** math.floor(math.log10(100 / s))
        if step * s < 20:
            step *= 5
        elif step * s < 43:
            step *= 2
        pitch = step * s
        scale_text = f"{step:g} mm"
        scale_y = self.height() - 18
        fm = p.fontMetrics()
        scale_rect = QRectF(
            16,
            scale_y - 8 - fm.height(),
            max(pitch, fm.horizontalAdvance(scale_text)),
            fm.height() + 13,
        )
        w = self.width1()
        for side in range(2 if self.mode == 9 else 1):
            left = w * side
            t = self.transform(left)
            p.save()
            p.setClipRect(QRectF(left, 0, w, self.height()))
            if self.grid:
                p.setRenderHint(QPainter.Antialiasing, False)
                p.setPen(pen(colors["canvas_grid"]))
                for i in range(int(w / pitch) + 1):
                    xx = int(x % pitch + i * pitch + left)
                    p.drawLine(xx, 0, xx, self.height())
                for i in range(int(self.height() / pitch) + 1):
                    yy = int(y % pitch + i * pitch)
                    p.drawLine(0, yy, self.width(), yy)
                p.setRenderHint(QPainter.Antialiasing, not self.panning)
            self.copper(p, t)
            p.setFont(QFont("Microsoft YaHei UI", 9))
            if self.mode in (9, 10, 11):
                self.revision(p, t, side)
            elif self.mode in (7, 8):
                self.candidates(p, t)
            elif self.mode in (4, 5, 6):
                self.heat(p, t, scale_rect)
            elif self.mode in (12, 13):
                key = "current_a" if self.mode == 12 else "drop_v"
                vs = self.host.vias()
                peak = max([abs(a[key]) for a in vs] + [0])
                for v in vs:
                    if self.layers[v["from_layer"]][0]:
                        pt = t.map(QPointF(*v["center_mm"]))
                        dot(
                            p,
                            pt,
                            RED if v[key] > 0 else BLUE,
                            3 + 9 * abs(v[key]) / (peak or 1),
                        )
                tag(
                    p,
                    QPointF(12, 10),
                    (
                        "红 + / 蓝 −   ·   孔段峰值 "
                        + f"{peak:.4g} "
                        + ("A" if self.mode == 12 else "V")
                    )
                    if vs
                    else "未计算孔段",
                )
            elif self.mode in (0, 3):
                self.marks(p, t)
            if self.mode == 9:
                tag(
                    p,
                    QPointF(left + 10, 10),
                    "B   改版" if side else "A   原版",
                    GREEN if side else BLUE,
                )
            p.restore()
        if self.mode == 9:
            p.setPen(pen(colors["canvas_card_border"]))
            p.drawLine(int(w), 0, int(w), self.height())
        msg = self.infotext
        if self.mode in (7, 8):
            msg = (
                (
                    "蓝 原位置   /   金 试引候选   ·   未验证完整布线及 DRC"
                    if self.mode == 8
                    else "绿 允许   /   红 排除   /   青 候选"
                )
                if "optimize" in self.host.results
                else "请先运行取样优化"
            )
        if self.mode in (9, 10, 11):
            msg = (
                "红 删线   绿 增线   暗红 / 暗绿 铜面变化    蓝 原点   金 建议   青 实际"
                if self.diff
                else "请先运行改板复算"
            )
        if msg:
            tag(
                p,
                QPointF(
                    self.width() / 2 - p.fontMetrics().horizontalAdvance(msg) / 2,
                    self.height() - 34,
                ),
                msg,
            )
        ruler = pen(colors["canvas_text"], 2)
        ruler.setCapStyle(Qt.RoundCap)
        p.setPen(ruler)
        p.drawLine(QPointF(16, scale_y), QPointF(16 + pitch, scale_y))
        for xx in (16, 16 + pitch):
            p.drawLine(QPointF(xx, scale_y - 5), QPointF(xx, scale_y + 5))
        p.drawText(scale_rect, Qt.AlignLeft | Qt.AlignTop, scale_text)
        if self.start is not None and self.dragbox:
            accent = QColor(colors["accent"])
            accent.setAlpha(235)
            p.setPen(pen(accent, 1.5))
            accent.setAlpha(48)
            p.setBrush(accent)
            p.drawRect(QRectF(self.start, self.end).normalized())
        self.host.scale_label.setText(f"{s:.1f} px/mm")
        p.end()
        if not self.loading and not self.first_draw_logged:
            self.host.log.appendPlainText(
                f"画布首次绘制完成 · {time.perf_counter() - self.loading_started:.3f} s"
            )
            self.first_draw_logged = True
