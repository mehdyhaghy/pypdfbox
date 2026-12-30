import logging
import struct
from typing import TYPE_CHECKING, Any

from .kerning_subtable import KerningSubtable
from .ttf_table import TTFTable

if TYPE_CHECKING:
    from .true_type_font import TrueTypeFont

_log = logging.getLogger(__name__)


class KerningTable(TTFTable):
    """``kern`` — the TrueType kerning table.

    Mirrors ``org.apache.fontbox.ttf.KerningTable``. The on-disk decoding
    is delegated to ``fontTools.ttLib`` — this class is only the API
    shim that preserves PDFBox's ``getSubtables`` /
    ``getHorizontalKerningSubtable`` surface and wraps each fontTools
    subtable inside a :class:`KerningSubtable` view.
    """

    TAG: str = "kern"

    def __init__(self) -> None:
        super().__init__()
        self._subtables: list[KerningSubtable] = []
        # Upstream stores the version too — fontTools exposes it on the
        # parent table as a float (0 for OpenType, 1.0 for Apple AAT).
        self._version: float | int = 0

    @classmethod
    def from_fonttools(
        cls,
        ft_kern: Any,
        ttf: TrueTypeFont,
    ) -> KerningTable:
        """Build a :class:`KerningTable` view backed by a fontTools
        ``table__k_e_r_n`` instance.

        Used by :meth:`TrueTypeFont.get_kerning_table`. Each fontTools
        subtable is wrapped in :class:`KerningSubtable` so callers see the
        upstream API surface.
        """
        view = cls()
        view._version = ft_kern.version
        view._subtables = [
            KerningSubtable(sub, ttf) for sub in (ft_kern.kernTables or [])
        ]
        view.initialized = True
        return view

    @staticmethod
    def decompile_limited(tt: Any) -> Any:
        """Return the fontTools ``kern`` table of the fontTools font ``tt``.

        PDFBOX-6392: a declared number of subtables that does not fit into the
        table is reduced first, as fontTools reads as many as declared."""
        reader = getattr(tt, "reader", None)
        if reader is None or tt.isLoaded("kern"):
            return tt["kern"]
        data = reader["kern"]
        limited = data
        if data[:2] == b"\x00\x00" and len(data) >= 4:  # MS
            # 4 bytes table header, at least 6 bytes per subtable header
            count = int.from_bytes(data[2:4], "big")
            limit = (len(data) - 4) // 6
            if count > limit:
                limited = data[:2] + struct.pack(">H", limit) + data[4:]
        elif data[:4] == b"\x00\x01\x00\x00" and len(data) >= 8:  # Apple
            # 8 bytes table header, at least 8 bytes per subtable header
            count = int.from_bytes(data[4:8], "big")
            limit = (len(data) - 8) // 8
            if count > limit:
                limited = data[:4] + struct.pack(">L", limit) + data[8:]
        if limited is data:
            return tt["kern"]
        _log.warning(
            "The kerning table declares %d subtables, but has only space for %d",
            count,
            limit,
        )
        from fontTools.ttLib import getTableClass  # type: ignore[import-untyped]

        table = getTableClass("kern")("kern")
        table.decompile(limited, tt)
        return table

    # ---------- accessors ----------

    def get_subtables(self) -> list[KerningSubtable]:
        """Return all kerning subtables in document order."""
        return list(self._subtables)

    def get_version(self) -> float | int:
        """``kern`` table version (0 for the OpenType layout PDFBox parses;
        1.0 for the Apple AAT extended layout)."""
        return self._version

    def get_horizontal_kerning_subtable(
        self, cross: bool = False
    ) -> KerningSubtable | None:
        """Return the first subtable that supports horizontal kerning.

        ``cross=False`` (default) finds an inline-progression horizontal
        subtable; ``cross=True`` finds a cross-stream horizontal subtable.
        Returns ``None`` if no matching subtable exists, matching upstream.
        """
        for s in self._subtables:
            if s.is_horizontal_kerning(cross):
                return s
        return None


__all__ = ["KerningTable"]
