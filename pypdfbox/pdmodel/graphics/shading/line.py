"""Rasterised line segment used by triangle-based shadings.

Mirrors PDFBox ``org.apache.pdfbox.pdmodel.graphics.shading.Line``.

The line keeps two endpoint colours and uses Bresenham's algorithm to
compute the set of integer-coordinate points along the segment. Colours
of intermediate points are computed by linear interpolation along the
dominant axis.
"""

from collections.abc import Sequence


class Line:
    """A 2D line described by two coloured integer endpoints."""

    __slots__ = ("point0", "point1", "color0", "color1")

    def __init__(
        self,
        p0: tuple[int, int],
        p1: tuple[int, int],
        c0: Sequence[float],
        c1: Sequence[float],
    ) -> None:
        self.point0: tuple[int, int] = (int(p0[0]), int(p0[1]))
        self.point1: tuple[int, int] = (int(p1[0]), int(p1[1]))
        self.color0: list[float] = [float(v) for v in c0]
        self.color1: list[float] = [float(v) for v in c1]

    @staticmethod
    def calc_line(x0: int, y0: int, x1: int, y1: int) -> set[tuple[int, int]]:
        """Bresenham's line algorithm yielding the rasterised pixel set."""
        points: set[tuple[int, int]] = set()
        dx = abs(x1 - x0)
        dy = abs(y1 - y0)
        sx = 1 if x0 < x1 else -1
        sy = 1 if y0 < y1 else -1
        err = dx - dy
        while True:
            points.add((x0, y0))
            if x0 == x1 and y0 == y1:
                break
            e2 = 2 * err
            if e2 > -dy:
                err -= dy
                x0 += sx
            if e2 < dx:
                err += dx
                y0 += sy
        return points

    def get_line_points(self) -> set[tuple[int, int]]:
        """Return all the points on the rasterized line."""
        return self.calc_line(*self.point0, *self.point1)

    def clip(self, device_bounds: tuple[int, int, int, int]) -> Line | None:
        """Return this line clipped by the ``(x, y, width, height)`` device
        bounds, or ``None`` if it is outside of them (PDFBOX-6407).

        Upstream clamps the start to the minimum and the end to the maximum of
        the bounds and keeps the colors. That only fits lines that go up and
        to the right, so the segment is properly intersected here.
        """
        x, y, width, height = device_bounds
        x0, y0 = self.point0
        dx = self.point1[0] - x0
        dy = self.point1[1] - y0
        start, end = 0.0, 1.0
        for delta, low, high in (
            (dx, x - x0, x + width - x0),
            (dy, y - y0, y + height - y0),
        ):
            if delta == 0:
                if low > 0 or high < 0:
                    return None
                continue
            t0, t1 = low / delta, high / delta
            start = max(start, min(t0, t1))
            end = min(end, max(t0, t1))
        if start > end:
            return None
        if start == 0.0 and end == 1.0:
            return self
        p0 = (x0 + round(dx * start), y0 + round(dy * start))
        p1 = (x0 + round(dx * end), y0 + round(dy * end))
        return Line(p0, p1, self.calc_color(p0), self.calc_color(p1))

    def contains(self, p: tuple[int, int]) -> bool:
        """Tell whether ``p`` lies on the infinite line through both points."""
        if self.point0 == self.point1:
            return p == self.point0
        x0, y0 = self.point0
        x1, y1 = self.point1
        return (x1 - x0) * (p[1] - y0) == (y1 - y0) * (p[0] - x0)

    def calc_color(self, p: tuple[int, int]) -> list[float]:
        """Linearly interpolate this segment's colour at point ``p``."""
        x0, y0 = self.point0
        x1, y1 = self.point1
        if x0 == x1 and y0 == y1:
            return list(self.color0)
        number_of_color_components = len(self.color0)
        pc = [0.0] * number_of_color_components
        if x0 == x1:
            length = float(y1 - y0)
            for i in range(number_of_color_components):
                pc[i] = (
                    self.color0[i] * (y1 - p[1]) / length
                    + self.color1[i] * (p[1] - y0) / length
                )
        else:
            length = float(x1 - x0)
            for i in range(number_of_color_components):
                pc[i] = (
                    self.color0[i] * (x1 - p[0]) / length
                    + self.color1[i] * (p[0] - x0) / length
                )
        return pc
