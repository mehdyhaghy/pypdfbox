"""Tkinter port of the top-level ``PDFDebugger`` shell.

Mirrors ``org.apache.pdfbox.debugger.PDFDebugger``. The Swing original
is a ``JFrame`` hosting a ``JSplitPane`` (COS tree on the left, detail
pane on the right) with a ``JMenuBar`` and a ``ReaderBottomPanel``
status bar. We translate the layout to ``ttk.PanedWindow`` +
``ttk.Treeview`` + ``tk.Menu``; the right-hand component is swapped
on each tree-selection-changed event to one of:

* :class:`PagePane` (page dictionaries),
* :class:`StreamPane` (content / image streams),
* :class:`HexEditor` (other non-content-stream binary),
* :class:`StringPane` (``COSString``),
* :class:`FontEncodingView` (font dictionaries, via
  :class:`FontEncodingPaneController`),
* :class:`CSDeviceN` / :class:`CSIndexed` / :class:`CSSeparation` /
  :class:`CSArrayBased` (colour-space arrays),
* :class:`FlagBitsPane` (flag-bearing dictionary entries),
* :class:`SignaturePane` (PKCS#7 signature ``/Contents``), or
* a generic ``ttk.Treeview`` "key=value" details panel.

The Swing original is wired against a CLI built on Picocli. The port
exposes the same surface via :meth:`PDFDebugger.main`, but the bulk
of the functionality is reusable as an embeddable Python widget:
construct a :class:`PDFDebugger` over any ``tk.Misc`` master, drive
:meth:`open_document` to load a PDF, and the panes update via the
standard ``<<TreeviewSelect>>`` virtual event.

Behavioural deviations from upstream are recorded in CHANGES.md:

* Printing (Swing ``PrinterJob``) is delegated to the host OS print
  pipeline (``lp`` / ``lpr`` on POSIX, ``os.startfile(..., "print")``
  on Windows). Pages are rasterised via :class:`PDFRenderer` and
  bundled into a temporary multi-page PDF that the OS print spooler
  consumes.
* Reflection-based macOS hooks are replaced by the stdlib
  ``createcommand`` route in :class:`OSXAdapter`.
* Drag-and-drop (Swing ``TransferHandler``) is omitted; tkdnd is a
  third-party package not in scope for the port.
* The picocli-based CLI is replaced by ``argparse`` so ``main`` runs
  without external dependencies.
"""

import contextlib
import functools
import logging
import secrets
import sys
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk
from typing import TYPE_CHECKING, Any, cast

from pypdfbox.cos import (
    COSArray,
    COSBoolean,
    COSDictionary,
    COSFloat,
    COSInteger,
    COSName,
    COSNull,
    COSObject,
    COSStream,
    COSString,
)
from pypdfbox.debugger.app_icon import apply_window_icon
from pypdfbox.debugger.colorpane.cs_array_based import CSArrayBased
from pypdfbox.debugger.colorpane.cs_device_n import CSDeviceN
from pypdfbox.debugger.colorpane.cs_indexed import CSIndexed
from pypdfbox.debugger.colorpane.cs_separation import CSSeparation
from pypdfbox.debugger.flagbitspane.flag_bits_pane import FlagBitsPane
from pypdfbox.debugger.fontencodingpane.font_encoding_pane_controller import (
    FontEncodingPaneController,
)
from pypdfbox.debugger.hexviewer.hex_view import HexView
from pypdfbox.debugger.pagepane.page_pane import PagePane
from pypdfbox.debugger.signaturepane.signature_pane import SignaturePane
from pypdfbox.debugger.streampane.stream_pane import StreamPane
from pypdfbox.debugger.stringpane.string_pane import StringPane
from pypdfbox.debugger.treestatus.tree_status import TreeStatus
from pypdfbox.debugger.treestatus.tree_status_pane import TreeStatusPane
from pypdfbox.debugger.ui.array_entry import ArrayEntry
from pypdfbox.debugger.ui.document_entry import DocumentEntry
from pypdfbox.debugger.ui.error_dialog import ErrorDialog
from pypdfbox.debugger.ui.image_type_menu import ImageTypeMenu
from pypdfbox.debugger.ui.map_entry import MapEntry
from pypdfbox.debugger.ui.osx_adapter import OSXAdapter
from pypdfbox.debugger.ui.page_entry import PageEntry
from pypdfbox.debugger.ui.pdf_tree_model import PDFTreeModel
from pypdfbox.debugger.ui.reader_bottom_panel import ReaderBottomPanel
from pypdfbox.debugger.ui.recent_files import RecentFiles
from pypdfbox.debugger.ui.render_destination_menu import RenderDestinationMenu
from pypdfbox.debugger.ui.rotation_menu import RotationMenu
from pypdfbox.debugger.ui.tree import Tree
from pypdfbox.debugger.ui.tree_view_menu import TreeViewMenu
from pypdfbox.debugger.ui.view_menu import ViewMenu
from pypdfbox.debugger.ui.window_prefs import WindowPrefs
from pypdfbox.debugger.ui.xref_entries import XrefEntries
from pypdfbox.debugger.ui.xref_entry import XrefEntry
from pypdfbox.debugger.ui.zoom_menu import ZoomMenu

if TYPE_CHECKING:
    from pypdfbox.pdmodel import PDDocument


_LOG = logging.getLogger(__name__)


def _is_mac_os() -> bool:
    """Return ``True`` iff we're running on macOS."""
    return sys.platform == "darwin"


# Color-space ``/Type`` first-array-entry names. Mirrors upstream
# ``PDFDebugger.SPECIALCOLORSPACES`` / ``OTHERCOLORSPACES``.
_SPECIAL_COLORSPACES: frozenset[str] = frozenset({"Indexed", "Separation", "DeviceN"})
_OTHER_COLORSPACES: frozenset[str] = frozenset(
    {"ICCBased", "Pattern", "CalGray", "CalRGB", "Lab"}
)


class PDFDebugger:
    """The top-level debugger shell.

    Instances are designed to be both used as a standalone application
    (via :py:meth:`main`) and embedded into a larger Tk application —
    pass any ``tk.Misc`` ``master`` and the debugger builds its widget
    tree as a child of that master.
    """

    TITLE = "Apache PDFBox Debugger"

    # Mirrors upstream's ``public static final Properties configuration``.
    # A class-level mapping shared by all instances; populated lazily by
    # :meth:`_load_configuration` when ``config.properties`` is present.
    configuration: dict[str, str] = {}

    def __init__(
        self,
        master: tk.Misc | None = None,
        initial_view_mode: str | None = None,
    ) -> None:
        """Build the widget tree.

        :param master: parent widget. ``None`` means "use the implicit
            default root", typically created by :py:meth:`main`.
        :param initial_view_mode: optional tree-view mode string —
            one of :class:`TreeViewMenu`'s ``VIEW_*`` constants.
            Falls back to :attr:`TreeViewMenu.VIEW_PAGES` when ``None``
            or invalid.
        """
        self._master: tk.Misc = master if master is not None else _ensure_default_root()
        self._toplevel: tk.Misc = self._master
        # Track view mode locally so we don't depend on a TreeViewMenu
        # being instantiated for non-GUI tests.
        self._current_tree_view_mode = TreeViewMenu.VIEW_PAGES
        if initial_view_mode is not None and TreeViewMenu.is_valid_view_mode(
            initial_view_mode
        ):
            self._current_tree_view_mode = initial_view_mode

        self._document: PDDocument | None = None
        self._document_password: str | bytes = ""
        self._current_file_path: str | None = None

        # Persistent prefs / recent-files history. Mirrors upstream
        # ``WindowPrefs`` and ``RecentFiles``.
        self._window_prefs = WindowPrefs(self.__class__)
        self._recent_files = RecentFiles(self.__class__, 5)

        # Built lazily by :meth:`_init_menu_bar`.
        self._recent_files_menu: tk.Menu | None = None
        self._save_as_menu_index: int | None = None
        self._reopen_menu_index: int | None = None
        self._print_menu_index: int | None = None
        self._file_menu: tk.Menu | None = None
        self._find_menu: tk.Menu | None = None
        self._find_menu_index: int | None = None
        self._find_next_menu_index: int | None = None
        self._find_previous_menu_index: int | None = None
        self._edit_menu_index: int | None = None
        self._window_menu: tk.Menu | None = None

        # Build the body.
        self._main_frame = ttk.Frame(self._master)
        self._main_frame.pack(fill="both", expand=True)
        self._init_components()
        self._init_menu_bar()
        self._init_global_event_handlers()

        # Right-hand-side detail panel widget currently mounted.
        self._current_right_widget: tk.Widget | None = None

    # ------------------------------------------------------------------
    # Construction helpers
    # ------------------------------------------------------------------

    def _init_components(self) -> None:
        """Build the split-pane body + status bar."""
        # ttk.PanedWindow replaces JSplitPane(HORIZONTAL_SPLIT).
        self._paned = ttk.PanedWindow(self._main_frame, orient=tk.HORIZONTAL)

        # Tree on the left. We wrap it in a Frame so the TreeStatusPane
        # can sit *above* the tree (mirrors upstream's PAGE_START).
        left_frame = ttk.Frame(self._paned)
        self._tree = Tree(left_frame)
        self._tree_status_pane = TreeStatusPane(
            self._tree, node_lookup=self._tree.get_node
        )
        self._tree_status_pane.init()
        self._tree_status_pane.get_panel().pack(side="top", fill="x")
        tree_scroller = ttk.Scrollbar(
            left_frame, orient="vertical", command=self._tree.yview
        )
        self._tree.configure(yscrollcommand=tree_scroller.set)
        tree_scroller.pack(side="right", fill="y")
        self._tree.pack(side="left", fill="both", expand=True)

        # Right-hand-side container — we ``forget`` and re-add a child
        # widget here on every selection change.
        self._right_frame = ttk.Frame(self._paned)

        self._paned.add(left_frame, weight=1)
        self._paned.add(self._right_frame, weight=3)
        self._paned.pack(fill="both", expand=True)

        # Status bar (Swing's ReaderBottomPanel) lives at the bottom.
        self._status_bar = ReaderBottomPanel(self._main_frame)
        self._status_bar.init()
        self._status_bar.pack(side="bottom", fill="x")

        # Wire the tree-selection event. Swing uses
        # ``addTreeSelectionListener``; Tk uses ``<<TreeviewSelect>>``.
        self._tree.bind(
            "<<TreeviewSelect>>", self._on_tree_selection_changed, add="+"
        )

        # Title and window-state restoration. ``_master`` is a Tk root or
        # Toplevel; ``ttk.Frame`` does not own ``title``.
        with contextlib.suppress(AttributeError, tk.TclError):
            cast("tk.Wm", self._master).title(self.TITLE)

        with contextlib.suppress(AttributeError, tk.TclError):
            # Mirror upstream WindowPrefs.getBounds, which reads the real
            # screen dimensions from ``Toolkit.getDefaultToolkit()``. The
            # Python WindowPrefs defaults are 1280x800 — too small for
            # modern displays. Pass actual screen size so the default
            # bounds (screen/4 offset, screen/2 width+height) adapt.
            sw = self._master.winfo_screenwidth()
            sh = self._master.winfo_screenheight()
            x, y, w, h = self._window_prefs.get_bounds(
                screen_width=sw, screen_height=sh
            )
            cast("tk.Wm", self._master).geometry(f"{w}x{h}+{x}+{y}")

    def _init_menu_bar(self) -> None:
        """Construct the menubar and attach it to the toplevel."""
        # ``master`` may be a Frame embedded somewhere; ``winfo_toplevel``
        # always lands on the owning toplevel widget.
        toplevel = self._master.winfo_toplevel()
        self._toplevel = toplevel

        menubar = tk.Menu(toplevel)
        self._file_menu = self.create_file_menu(menubar)
        menubar.add_cascade(label="File", menu=self._file_menu, underline=0)

        edit_menu = self.create_edit_menu(menubar)
        menubar.add_cascade(label="Edit", menu=edit_menu, underline=0)
        self._edit_menu_index = menubar.index("end")

        view_menu = self.create_view_menu(menubar)
        menubar.add_cascade(label="View", menu=view_menu, underline=0)

        self._window_menu = self.create_window_menu(menubar)
        menubar.add_cascade(label="Window", menu=self._window_menu, underline=0)

        help_menu = self.create_help_menu(menubar)
        menubar.add_cascade(label="Help", menu=help_menu, underline=0)

        # Install on the toplevel.
        with contextlib.suppress(tk.TclError):
            toplevel.configure(menu=menubar)

        # Bind keyboard shortcuts (Cmd on macOS, Ctrl elsewhere).
        modifier = "Command" if _is_mac_os() else "Control"
        toplevel.bind_all(
            f"<{modifier}-o>", lambda _evt: self._open_menu_item_action_performed()
        )
        toplevel.bind_all(
            f"<{modifier}-u>", lambda _evt: self._open_url_menu_item_action_performed()
        )
        toplevel.bind_all(
            f"<{modifier}-r>", lambda _evt: self._reopen_menu_item_action_performed()
        )
        toplevel.bind_all(
            f"<{modifier}-f>", lambda _evt: self._find_menu_item_action_performed()
        )
        toplevel.bind_all(
            f"<{modifier}-p>", lambda _evt: self._print_menu_item_action_performed()
        )

    def create_file_menu(self, parent: tk.Menu) -> tk.Menu:
        """Build the ``File`` cascade and return the menu.

        Mirrors upstream's private ``createFileMenu()`` — promoted to a
        public method here so tests and downstream embedders can rebuild
        the cascade without having to instantiate the full debugger.
        Tk has no ``JMenuBar``, so the menubar is passed in as ``parent``
        and the freshly-built :class:`tkinter.Menu` is returned for the
        caller to attach via ``add_cascade``.
        """
        modifier = "Command" if _is_mac_os() else "Ctrl"
        file_menu = tk.Menu(parent, tearoff=0)
        file_menu.add_command(
            label="Open...",
            command=self._open_menu_item_action_performed,
            accelerator=f"{modifier}+O",
        )
        file_menu.add_command(
            label="Open URL...",
            command=self._open_url_menu_item_action_performed,
            accelerator=f"{modifier}+U",
        )
        file_menu.add_command(
            label="Reopen",
            command=self._reopen_menu_item_action_performed,
            accelerator=f"{modifier}+R",
            state="disabled",
        )
        self._reopen_menu_index = file_menu.index("end")

        self._recent_files_menu = tk.Menu(file_menu, tearoff=0)
        file_menu.add_cascade(
            label="Open Recent", menu=self._recent_files_menu, state="disabled"
        )
        self._populate_recent_files_menu()

        file_menu.add_command(
            label="Save as...",
            command=self._save_as_menu_item_action_performed,
            state="disabled",
        )
        self._save_as_menu_index = file_menu.index("end")

        # Stream-saving entries (delegate to the right-hand pane when
        # available — see :meth:`_save_decoded_stream` /
        # :meth:`_save_raw_stream`).
        file_menu.add_command(
            label="Save Decoded Stream...",
            command=self._save_decoded_stream,
            state="disabled",
        )
        file_menu.add_command(
            label="Save Raw Stream...",
            command=self._save_raw_stream,
            state="disabled",
        )

        file_menu.add_separator()
        file_menu.add_command(
            label="Print",
            command=self._print_menu_item_action_performed,
            accelerator=f"{modifier}+P",
            state="disabled",
        )
        self._print_menu_index = file_menu.index("end")

        if not _is_mac_os():
            file_menu.add_separator()
            file_menu.add_command(
                label="Exit",
                command=self._exit_menu_item_action_performed,
                accelerator="Alt+F4",
            )
        return file_menu

    def create_edit_menu(self, parent: tk.Menu) -> tk.Menu:
        """Build the ``Edit`` cascade and return the menu.

        Mirrors upstream's private ``createEditMenu()`` — promoted here
        because the cascade hosts the ``Find`` submenu, and external
        ``Searcher`` callers want a way to install their own ``Edit``
        cascade without instantiating the full menubar.
        """
        edit_menu = tk.Menu(parent, tearoff=0)
        edit_menu.add_command(label="Cut", state="disabled")
        edit_menu.add_command(label="Copy", state="disabled")
        edit_menu.add_command(label="Paste", state="disabled")
        edit_menu.add_command(label="Delete", state="disabled")
        edit_menu.add_separator()
        edit_menu.add_command(
            label="Copy Tree Path",
            command=self._copy_tree_path,
        )
        edit_menu.add_separator()

        find_menu = self.create_find_menu(edit_menu)
        edit_menu.add_cascade(label="Find", menu=find_menu, state="disabled")
        return edit_menu

    def create_find_menu(self, parent: tk.Menu) -> tk.Menu:
        """Build the ``Edit > Find`` cascade and stash the menu indices.

        Mirrors upstream's ``createFindMenu()`` — split out of
        :meth:`create_edit_menu` so external callers and tests can
        reuse it without going through the full Edit menu.
        """
        modifier = "Command" if _is_mac_os() else "Ctrl"
        find_menu = tk.Menu(parent, tearoff=0)
        find_menu.add_command(
            label="Find...",
            command=self._find_menu_item_action_performed,
            accelerator=f"{modifier}+F",
        )
        self._find_menu = find_menu
        self._find_menu_index = find_menu.index("end")
        find_menu.add_command(
            label="Find Next",
            command=self._find_next_menu_item_action_performed,
            accelerator="Cmd+G" if _is_mac_os() else "F3",
        )
        self._find_next_menu_index = find_menu.index("end")
        find_menu.add_command(
            label="Find Previous",
            command=self._find_previous_menu_item_action_performed,
            accelerator="Cmd+Shift+G" if _is_mac_os() else "Shift+F3",
        )
        self._find_previous_menu_index = find_menu.index("end")
        return find_menu

    def create_view_menu(self, parent: tk.Menu) -> tk.Menu:
        """Build the ``View`` cascade and return the underlying Tk menu.

        Upstream Swing simply calls ``ViewMenu.getInstance(this)`` and
        adds the result to the menubar — there is no ``createViewMenu``
        helper in PDFBox. We factor the same wiring out so the menubar
        builder, tests, and downstream embedders can swap a custom
        ``ViewMenu`` in by overriding this hook. Returns the
        :class:`tkinter.Menu` (not the :class:`ViewMenu` wrapper) for
        consistency with the other ``create_*_menu`` builders.
        """
        # Reset the singleton ViewMenu so multiple tests can instantiate
        # the debugger without inheriting stale state.
        ViewMenu._reset_instance()
        view_menu = ViewMenu.get_instance(pdf_debugger=self, master=parent)
        return view_menu.get_menu()

    def create_window_menu(self, parent: tk.Menu) -> tk.Menu:
        """Build the ``Window`` cascade and return the menu.

        The PDFBox Swing original does not have a dedicated Window menu
        — it relies on the OS-native window management. pypdfbox keeps a
        stub Window cascade so the menubar layout matches the Tk port's
        existing widget tree; subclasses can override to add per-window
        items.
        """
        return tk.Menu(parent, tearoff=0)

    def create_help_menu(self, parent: tk.Menu) -> tk.Menu:
        """Build the ``Help`` cascade and return the menu.

        Mirrors upstream's inline ``JMenu help = new JMenu("Help")``
        snippet inside the menubar-construction block — factored out so
        callers can replace the ``About`` handler without rebuilding the
        whole menubar.
        """
        help_menu = tk.Menu(parent, tearoff=0)
        help_menu.add_command(label="About PDFBox", command=self._show_about_dialog)
        return help_menu

    def add_recent_file_items(self) -> None:
        """Rebuild the ``File > Open Recent`` submenu from ``RecentFiles``.

        Mirrors upstream's ``addRecentFileItems()`` — the Java method
        wires each freshly-loaded entry to a shared ``AbstractAction``
        whose ``actionPerformed`` reads back the menu item's ``"path"``
        client property and dispatches into ``readPDFFile``. Tk
        ``Menu`` entries have no client-property bag, so we capture
        ``path`` in a default-argument closure instead. The submenu is
        wiped + repopulated each call so newly-opened files surface at
        the top without the caller having to track deltas.
        """
        if self._recent_files_menu is None or self._file_menu is None:
            return
        if self._recent_files.is_empty():
            return
        # Wipe + repopulate.
        self._recent_files_menu.delete(0, "end")
        files = self._recent_files.get_files()
        # Java iterates ``for (int i = files.size() - 1; i >= 0; i--)`` so
        # the most-recently-added file appears at the top of the cascade;
        # ``reversed(files)`` reproduces that ordering.
        for path in reversed(files):
            name = Path(path).name

            def _opener(path: str = path) -> None:
                try:
                    self._read_pdf_file(path, "")
                except OSError as ex:
                    ErrorDialog(ex).set_visible(True)

            self._recent_files_menu.add_command(label=name, command=_opener)
        # Enable the cascade itself — its position is ``reopen + 1``
        # per :meth:`create_file_menu`.
        if self._reopen_menu_index is not None:
            with contextlib.suppress(tk.TclError):
                self._file_menu.entryconfigure(
                    self._reopen_menu_index + 1, state="normal"
                )

    def _init_global_event_handlers(self) -> None:
        """Install macOS hooks via :class:`OSXAdapter` (no-op elsewhere)."""
        if not _is_mac_os():
            return
        OSXAdapter.register(
            self._toplevel,
            callbacks={
                "quit": self._exit_menu_item_action_performed,
                "about": self._show_about_dialog,
                "file": self._osx_open_file,
            },
        )

    def init_components(self) -> None:
        """Rebuild the split-pane body + status bar widgets.

        Mirrors upstream's private ``initComponents()``. The constructor
        wires this up once via :meth:`_init_components` (the protected
        spelling kept for the original call sites); this public wrapper
        exists so external callers can trigger a re-layout — useful for
        embedded hosts that swap the master after construction.
        """
        # Tear down everything mounted under ``_main_frame`` first.
        for child in self._main_frame.winfo_children():
            with contextlib.suppress(tk.TclError):
                child.destroy()
        self._init_components()

    def init_global_event_handlers(self) -> None:
        """Install application-global event handlers (macOS adapter).

        Mirrors upstream's protected ``initGlobalEventHandlers()`` — the
        Swing version registers ``osxOpenFiles`` + ``osxQuit`` via
        reflection on macOS only. We delegate to :meth:`_init_global_event_handlers`
        so external subclasses can override the public spelling exactly
        as the upstream subclassing contract suggests.
        """
        self._init_global_event_handlers()

    # ------------------------------------------------------------------
    # Window listener hooks (mirrors upstream's WindowAdapter inner class)
    # ------------------------------------------------------------------

    def window_opened(self, _event: Any = None) -> None:
        """Window-opened hook. Mirrors upstream's
        ``WindowAdapter.windowOpened(WindowEvent)`` — focuses the tree so
        keyboard navigation works immediately after the window appears.

        :param _event: ignored; matches the Swing ``WindowEvent``
            signature shape. Tk fires the same kind of hook via
            ``<Map>`` bindings; subclasses pass through the
            ``tk.Event[Any]`` directly.
        """
        with contextlib.suppress(tk.TclError):
            self._tree.focus_set()

    def window_closing(self, _event: Any = None) -> None:
        """Window-closing hook. Mirrors upstream's
        ``WindowAdapter.windowClosing(WindowEvent)`` — delegates to the
        regular exit path so the prefs/recent-files state is persisted.

        Bind via ``toplevel.protocol("WM_DELETE_WINDOW",
        debugger.window_closing)`` to wire this up against Tk's
        equivalent of Swing's close-button event.
        """
        self._exit_menu_item_action_performed()

    # ------------------------------------------------------------------
    # Public API mirroring upstream
    # ------------------------------------------------------------------

    def get_tree_view_mode(self) -> str:
        """Return the active tree-view mode string."""
        return self._current_tree_view_mode

    def set_tree_view_mode(self, view_mode: str) -> None:
        """Update the active tree-view mode (no-op if invalid)."""
        if TreeViewMenu.is_valid_view_mode(view_mode):
            self._current_tree_view_mode = view_mode

    def has_document(self) -> bool:
        """Return ``True`` iff a document is currently open."""
        return self._document is not None

    def open_document(self, path: str | Path, password: str | bytes = "") -> None:
        """Load a PDF from ``path``. Mirrors upstream ``readPDFFile``."""
        self._read_pdf_file(str(path), password)

    def get_document(self) -> PDDocument | None:
        """Return the currently-loaded document, or ``None``."""
        return self._document

    def get_tree(self) -> Tree:
        """Return the underlying COS tree widget."""
        return self._tree

    def get_right_widget(self) -> tk.Widget | None:
        """Return the currently mounted detail-pane widget."""
        return self._current_right_widget

    def get_status_bar(self) -> ReaderBottomPanel:
        """Return the bottom status panel."""
        return self._status_bar

    def get_find_menu(self) -> tk.Menu | None:
        """Return the ``Edit > Find`` cascade (for ``Searcher`` wiring)."""
        return self._find_menu

    def get_find_menu_item(self) -> tuple[tk.Menu, int] | None:
        """Return the ``Edit > Find > Find...`` (menu, index) tuple.

        Mirrors upstream's ``getFindMenuItem`` accessor. Swing's
        ``JMenuItem`` does not have a direct Tk equivalent — Tk uses
        the ``(menu, entry-index)`` pair to configure a row — so we
        surface that pair to callers wiring up :class:`Searcher`.
        Returns ``None`` if the menu has not been built yet.
        """
        if self._find_menu is None or self._find_menu_index is None:
            return None
        return self._find_menu, self._find_menu_index

    def get_find_next_menu_item(self) -> tuple[tk.Menu, int] | None:
        """Return the ``Edit > Find > Find Next`` (menu, index) tuple."""
        if self._find_menu is None or self._find_next_menu_index is None:
            return None
        return self._find_menu, self._find_next_menu_index

    def get_find_previous_menu_item(self) -> tuple[tk.Menu, int] | None:
        """Return the ``Edit > Find > Find Previous`` (menu, index) tuple."""
        if self._find_menu is None or self._find_previous_menu_index is None:
            return None
        return self._find_menu, self._find_previous_menu_index

    @classmethod
    def get_configuration(cls) -> dict[str, str]:
        """Return the shared configuration mapping.

        Mirrors upstream's ``public static final Properties configuration``
        — a class-level key/value store loaded from ``config.properties``
        at startup. Java ``Properties`` is effectively a
        ``Map<String, String>``; we use a plain ``dict``.
        """
        return cls.configuration

    @staticmethod
    def get_page_label(document: PDDocument, page_index: int) -> str | None:
        """Return the page label for ``page_index`` (0-based), or ``None``.

        Mirrors upstream's ``getPageLabel(PDDocument, int)`` —
        convenience accessor used by :class:`PagePane` and the page
        tree to show e.g. ``"i"`` / ``"ii"`` / ``"3"`` instead of bare
        zero-based indices.
        """
        try:
            catalog = document.get_document_catalog()
            page_labels = catalog.get_page_labels()
        except OSError as ex:
            return str(ex)
        except Exception:  # mirrors upstream's broad catch
            return None
        if page_labels is None or page_index < 0:
            return None
        try:
            labels = page_labels.get_labels_by_page_indices()
        except OSError:
            return None
        if labels is None or page_index >= len(labels):
            return None
        return labels[page_index]

    def init_tree(self) -> None:
        """Rebuild the tree for the current document and view mode."""
        if self._document is None:
            return
        cos_doc = self._document.get_document()
        tree_status = TreeStatus(cos_doc.get_trailer())
        self._tree_status_pane.update_tree_status(tree_status)
        self._tree.set_tree_status(tree_status)

        mode = self._current_tree_view_mode
        model: PDFTreeModel
        root_label: str
        root_obj: Any
        if mode == TreeViewMenu.VIEW_PAGES:
            filename = (
                Path(self._current_file_path).name
                if self._current_file_path is not None
                else "document"
            )
            doc_entry = DocumentEntry(self._document, filename)
            with contextlib.suppress(Exception):
                ZoomMenu.get_instance(master=self._toplevel).reset_zoom()
            with contextlib.suppress(Exception):
                RotationMenu.get_instance(
                    master=self._toplevel
                ).set_rotation_selection(RotationMenu.ROTATE_0_DEGREES)
            with contextlib.suppress(Exception):
                ImageTypeMenu.get_instance(
                    master=self._toplevel
                ).set_image_type_selection(ImageTypeMenu.IMAGETYPE_RGB)
            with contextlib.suppress(Exception):
                RenderDestinationMenu.get_instance(
                    master=self._toplevel
                ).set_render_destination_selection(
                    RenderDestinationMenu.RENDER_DESTINATION_EXPORT
                )
            model = PDFTreeModel(doc_entry)
            root_obj = doc_entry
            root_label = filename
        elif mode == TreeViewMenu.VIEW_CROSS_REF_TABLE:
            xrefs = XrefEntries(self._document)
            model = PDFTreeModel(xrefs)
            root_obj = xrefs
            root_label = XrefEntries.PATH
        else:
            model = PDFTreeModel(self._document)
            root_obj = model.get_root()
            root_label = "Root"

        self._render_tree(model, root_obj, root_label)

    # ------------------------------------------------------------------
    # Tree population
    # ------------------------------------------------------------------

    def _render_tree(
        self, model: PDFTreeModel, root_obj: Any, root_label: str
    ) -> None:
        """Insert ``root_obj`` (and one level of children) into the Treeview."""
        # Reset state.
        for iid in self._tree.get_children(""):
            self._tree.delete(iid)
        self._tree._node_for_iid.clear()

        if root_obj is None:
            return

        root_iid = self._tree.insert("", "end", text=root_label, open=True)
        self._tree.register_node(root_iid, root_obj)
        self._populate_children(model, root_iid, root_obj)

        # Auto-select the first child so a freshly opened doc lands on
        # a useful pane (matches Swing's ``tree.setSelectionPath(...)``).
        children = self._tree.get_children(root_iid)
        if children:
            self._tree.selection_set(children[0])

    def _populate_children(
        self, model: PDFTreeModel, parent_iid: str, parent_node: Any
    ) -> None:
        """Populate one level of children under ``parent_iid``.

        We populate one level eagerly; deeper levels are populated on
        demand via the ``<<TreeviewOpen>>`` event for performance on
        large documents.
        """
        try:
            count = model.get_child_count(parent_node)
        except Exception as ex:
            _LOG.error("get_child_count failed: %s", ex)
            return
        for i in range(count):
            try:
                child = model.get_child(parent_node, i)
            except Exception as ex:
                _LOG.error("get_child failed: %s", ex)
                continue
            label = _node_label(child)
            iid = self._tree.insert(parent_iid, "end", text=label)
            self._tree.register_node(iid, child)
            # Insert a sentinel marker so the disclosure triangle shows.
            try:
                if not model.is_leaf(child):
                    self._tree.insert(iid, "end", text="...")
            except Exception:
                pass
        # On-demand expand handler — replace the sentinel with real
        # children when the user opens a node.
        self._tree.bind("<<TreeviewOpen>>", self._on_tree_open, add="+")

    def _on_tree_open(self, _event: tk.Event[Any]) -> None:
        if self._document is None:
            return
        selection = self._tree.focus()
        if not selection:
            return
        children = self._tree.get_children(selection)
        # If the only child is the sentinel, replace it.
        if (
            len(children) == 1
            and self._tree.item(children[0], "text") == "..."
            and self._tree.get_node(children[0]) is None
        ):
            self._tree.delete(children[0])
            node = self._tree.get_node(selection)
            if node is None:
                return
            model = PDFTreeModel(self._document)
            self._populate_children(model, selection, node)

    # ------------------------------------------------------------------
    # Tree-selection dispatch
    # ------------------------------------------------------------------

    def _on_tree_selection_changed(self, _event: tk.Event[Any]) -> None:
        selection = self._tree.selection()
        if not selection:
            return
        iid = selection[0]
        node = self._tree.get_node(iid)
        if node is None:
            return
        parent_iid = self._tree.parent(iid)
        parent_node = self._tree.get_node(parent_iid) if parent_iid else None
        try:
            self._dispatch_selection(node, parent_node, iid, parent_iid)
        except Exception as ex:
            _LOG.error("%s", ex)
            self._show_text_details(node)

    def _dispatch_selection(
        self,
        node: Any,
        parent_node: Any,
        iid: str,
        parent_iid: str,
    ) -> None:
        """Pick + mount the appropriate detail pane for ``node``."""
        status_label = self._status_bar.get_status_label()
        if status_label is not None:
            status_label.configure(text="")

        if isinstance(node, XrefEntry):
            self._show_text_details(node)
            return
        if self._is_page(node):
            self._show_page(node)
            return
        if self._is_special_colorspace(node) or self._is_other_colorspace(node):
            self._show_color_pane(node)
            return
        if parent_node is not None and self._is_flag_node(node, parent_node):
            self._show_flag_pane(parent_node, node)
            return
        if self._is_stream(node):
            self._show_stream(node, iid, parent_iid)
            return
        if self._is_font(node):
            self._show_font(node, iid)
            return
        if parent_node is not None and self._is_signature(node, parent_node):
            self._show_signature_pane(node)
            return
        if self._is_string(node):
            self._show_string(node)
            return
        self._show_text_details(node)

    # ------------------------------------------------------------------
    # Type tests (mirrors upstream's is*() helpers)
    # ------------------------------------------------------------------

    @staticmethod
    def _get_underneath_object(node: Any) -> Any:
        if isinstance(node, MapEntry):
            return node.get_value()
        if isinstance(node, ArrayEntry):
            return node.get_value()
        if isinstance(node, PageEntry):
            return node.get_dict()
        if isinstance(node, XrefEntry):
            return node.get_object()
        if isinstance(node, COSObject):
            return node.get_object()
        return node

    @staticmethod
    def _get_node_key(node: Any) -> COSName | None:
        if isinstance(node, MapEntry):
            return node.get_key()
        return None

    @classmethod
    def _is_page(cls, node: Any) -> bool:
        underneath = cls._get_underneath_object(node)
        if isinstance(underneath, COSDictionary):
            type_item = underneath.get_item(COSName.TYPE)
            if isinstance(type_item, COSName) and type_item.get_name() == "Page":
                return True
        return False

    @classmethod
    def _is_stream(cls, node: Any) -> bool:
        return isinstance(cls._get_underneath_object(node), COSStream)

    @classmethod
    def _is_string(cls, node: Any) -> bool:
        return isinstance(cls._get_underneath_object(node), COSString)

    @classmethod
    def _is_font(cls, node: Any) -> bool:
        underneath = cls._get_underneath_object(node)
        if isinstance(underneath, COSDictionary):
            type_name = underneath.get_cos_name(COSName.TYPE)
            if type_name is not None and type_name.get_name() == "Font":
                return not cls.is_cid_font(underneath)
        return False

    @classmethod
    def is_cid_font(cls, dic: COSDictionary) -> bool:
        """Return ``True`` iff ``dic`` is a ``CIDFontType0`` / ``CIDFontType2``.

        Mirrors upstream's ``isCIDFont(COSDictionary)`` predicate used by
        :meth:`_is_font` to exclude CID font dictionaries (those are
        only meaningful when wrapped in a ``Type0`` font).
        """
        subtype = dic.get_cos_name(COSName.SUBTYPE)
        if subtype is None:
            return False
        return subtype.get_name() in ("CIDFontType0", "CIDFontType2")

    # Underscore alias preserved for internal call sites that already used
    # the protected name. New code should call :meth:`is_cid_font`.
    _is_cid_font = is_cid_font

    @classmethod
    def _is_special_colorspace(cls, node: Any) -> bool:
        return cls._first_array_name(node) in _SPECIAL_COLORSPACES

    @classmethod
    def _is_other_colorspace(cls, node: Any) -> bool:
        return cls._first_array_name(node) in _OTHER_COLORSPACES

    @classmethod
    def _first_array_name(cls, node: Any) -> str | None:
        underneath = cls._get_underneath_object(node)
        if isinstance(underneath, COSArray) and underneath.size() > 0:
            entry = underneath.get(0)
            if isinstance(entry, COSName):
                return entry.get_name()
        return None

    @classmethod
    def _is_flag_node(cls, node: Any, parent_node: Any) -> bool:
        if not isinstance(node, MapEntry):
            return False
        key = node.get_key()
        if key is None:
            return False
        name = key.get_name()
        if name == "Flags" and cls._is_font_descriptor(parent_node):
            return True
        if name == "F" and cls._is_annot(parent_node):
            return True
        if name in ("Ff", "Panose", "SigFlags"):
            return True
        return name == "P" and cls._is_encrypt(parent_node)

    @classmethod
    def _is_encrypt(cls, node: Any) -> bool:
        if isinstance(node, MapEntry):
            key = node.get_key()
            if key is not None and key.get_name() == "Encrypt":
                return isinstance(node.get_value(), COSDictionary)
        return False

    @classmethod
    def _is_font_descriptor(cls, node: Any) -> bool:
        underneath = cls._get_underneath_object(node)
        if isinstance(underneath, COSDictionary):
            type_name = underneath.get_cos_name(COSName.TYPE)
            return type_name is not None and type_name.get_name() == "FontDescriptor"
        return False

    @classmethod
    def _is_annot(cls, node: Any) -> bool:
        underneath = cls._get_underneath_object(node)
        if isinstance(underneath, COSDictionary):
            type_name = underneath.get_cos_name(COSName.TYPE)
            return type_name is not None and type_name.get_name() == "Annot"
        return False

    @classmethod
    def _is_signature(cls, node: Any, parent_node: Any) -> bool:
        if not isinstance(node, MapEntry) or not isinstance(parent_node, MapEntry):
            return False
        key = node.get_key()
        if key is None or key.get_name() != "Contents":
            return False
        parent_value = parent_node.get_value()
        if isinstance(parent_value, COSDictionary):
            type_name = parent_value.get_cos_name(COSName.TYPE)
            if type_name is not None and type_name.get_name() == "Sig":
                return True
        return False

    # ------------------------------------------------------------------
    # Pane mounting
    # ------------------------------------------------------------------

    def _replace_right_component(self, widget: tk.Widget | None) -> None:
        """Swap the right-hand pane to ``widget``."""
        # Tear down the current widget without destroying any of its
        # children (callers retain references for testability).
        for child in self._right_frame.winfo_children():
            cast("tk.Widget", child).pack_forget()
        if widget is None:
            self._current_right_widget = None
            return
        widget.pack(in_=self._right_frame, fill="both", expand=True)
        self._current_right_widget = widget

    def _show_page(self, node: Any) -> None:
        underneath = self._get_underneath_object(node)
        if not isinstance(underneath, COSDictionary) or self._document is None:
            return
        pane = PagePane(
            self._right_frame,
            self._document,
            underneath,
            self._status_bar.get_status_label(),
        )
        pane.init()
        self._replace_right_component(pane.get_panel())

    def _show_color_pane(self, node: Any) -> None:
        underneath = self._get_underneath_object(node)
        if not isinstance(underneath, COSArray) or underneath.size() == 0:
            return
        first = underneath.get(0)
        if not isinstance(first, COSName):
            return
        name = first.get_name()
        widget: tk.Widget | None
        if name == "Separation":
            widget = CSSeparation(underneath, self._right_frame).get_panel()
        elif name == "DeviceN":
            widget = CSDeviceN(underneath, self._right_frame).get_panel()
        elif name == "Indexed":
            widget = CSIndexed(underneath, self._right_frame).get_panel()
        elif name in _OTHER_COLORSPACES:
            widget = CSArrayBased(underneath, self._right_frame).get_panel()
        else:
            widget = None
        self._replace_right_component(widget)

    def _show_flag_pane(self, parent_node: Any, node: Any) -> None:
        underneath_parent = self._get_underneath_object(parent_node)
        if not isinstance(underneath_parent, COSDictionary):
            return
        key = self._get_node_key(node)
        if key is None:
            return
        pane = FlagBitsPane(
            self._document, underneath_parent, key, self._right_frame
        )
        view = pane.get_pane()
        if view is None:
            return
        # ``FlagBitsPaneView`` is a ``ttk.Frame``-rooted widget; mount it.
        widget = view if isinstance(view, tk.Widget) else getattr(view, "frame", None)
        if widget is None and hasattr(view, "get_panel"):
            widget = view.get_panel()
        self._replace_right_component(widget)

    def _show_stream(self, node: Any, iid: str, parent_iid: str) -> None:
        stream = self._get_underneath_object(node)
        if not isinstance(stream, COSStream):
            return
        is_content_stream = False
        is_thumb = False
        resources_dict: COSDictionary | None = None
        node_key = self._get_node_key(node)
        parent_node = self._tree.get_node(parent_iid) if parent_iid else None
        parent_key = self._get_node_key(parent_node) if parent_node is not None else None

        if node_key is not None and node_key.get_name() == "Contents":
            page_dict = self._get_underneath_object(parent_node)
            if isinstance(page_dict, COSDictionary):
                resources_dict = page_dict.get_cos_dictionary(COSName.RESOURCES)
            is_content_stream = True
        elif parent_key is not None and parent_key.get_name() in (
            "Contents",
            "CharProcs",
        ):
            grand_iid = self._tree.parent(parent_iid)
            grand_node = self._tree.get_node(grand_iid) if grand_iid else None
            page_dict = self._get_underneath_object(grand_node) if grand_node else None
            if isinstance(page_dict, COSDictionary):
                resources_dict = page_dict.get_cos_dictionary(COSName.RESOURCES)
            is_content_stream = True
        else:
            subtype = stream.get_cos_name(COSName.SUBTYPE)
            type_name = stream.get_cos_name(COSName.TYPE)
            pattern_type = stream.get_int("PatternType", 0)
            if (
                (subtype is not None and subtype.get_name() == "Form")
                or (type_name is not None and type_name.get_name() == "Pattern")
                or pattern_type == 1
            ):
                if stream.contains_key(COSName.RESOURCES):
                    resources_dict = stream.get_cos_dictionary(COSName.RESOURCES)
                is_content_stream = True
            elif node_key is not None and node_key.get_name() == "Thumb":
                is_thumb = True
            elif subtype is not None and subtype.get_name() == "Image":
                # Two levels up should be the /Resources dictionary.
                grand_iid = self._tree.parent(parent_iid)
                grand_node = self._tree.get_node(grand_iid) if grand_iid else None
                if grand_node is not None and not isinstance(grand_node, XrefEntries):
                    underneath = self._get_underneath_object(grand_node)
                    if isinstance(underneath, COSDictionary):
                        resources_dict = underneath

        pane = StreamPane(
            self._right_frame,
            stream,
            is_content_stream,
            is_thumb,
            resources_dict,
        )
        pane.init()
        self._replace_right_component(pane.get_panel())

    def _show_font(self, node: Any, iid: str) -> None:
        font_name = self._get_node_key(node)
        if font_name is None:
            self._show_text_details(node)
            return
        # Resources dictionary is two levels up (Font / Resources / ...).
        parent_iid = self._tree.parent(iid)
        grand_iid = self._tree.parent(parent_iid) if parent_iid else ""
        grand_node = self._tree.get_node(grand_iid) if grand_iid else None
        resources_dict = self._get_underneath_object(grand_node)
        if not isinstance(resources_dict, COSDictionary):
            self._show_text_details(node)
            return
        controller = FontEncodingPaneController(
            font_name, resources_dict, self._right_frame
        )
        widget = controller.get_pane()
        if widget is None:
            self._show_text_details(node)
            return
        self._replace_right_component(cast("tk.Widget", widget))

    def _show_signature_pane(self, node: Any) -> None:
        underneath = self._get_underneath_object(node)
        if isinstance(underneath, COSString):
            pane = SignaturePane(self._right_frame, underneath)
            self._replace_right_component(pane.get_pane())

    def _show_string(self, node: Any) -> None:
        underneath = self._get_underneath_object(node)
        if isinstance(underneath, COSString):
            pane = StringPane(self._right_frame, underneath)
            self._replace_right_component(pane.get_pane())

    def _show_text_details(self, node: Any) -> None:
        """Generic fallback: dump the node's stringified value in a ``tk.Text``."""
        # Streams of unknown sort fall through here — mount a HexView when
        # the underneath object is a COSStream that wasn't classified as a
        # content stream.
        underneath = self._get_underneath_object(node)
        if isinstance(underneath, COSStream):
            data = _read_stream_bytes(underneath)
            hex_view = HexView(self._right_frame, data)
            self._replace_right_component(hex_view.get_pane())
            return

        text_widget = tk.Text(self._right_frame, wrap="word")
        rendered = _convert_to_string(node)
        if rendered is None:
            rendered = ""
        with contextlib.suppress(tk.TclError):
            text_widget.insert("1.0", rendered)
            text_widget.configure(state="disabled")
        self._replace_right_component(text_widget)

    # ------------------------------------------------------------------
    # Menu actions
    # ------------------------------------------------------------------

    def _open_menu_item_action_performed(self) -> None:
        path = filedialog.askopenfilename(
            parent=self._toplevel,
            filetypes=[("PDF Files", "*.pdf"), ("All Files", "*.*")],
        )
        if not path:
            return
        try:
            self._read_pdf_file(path, "")
        except OSError as ex:
            ErrorDialog(ex).set_visible(True)

    def _open_url_menu_item_action_performed(self) -> None:
        url = simpledialog.askstring(
            "Open URL", "Enter an URL", parent=self._toplevel
        )
        if not url:
            return
        try:
            self._read_pdf_url(url, "")
        except (OSError, ValueError) as ex:
            ErrorDialog(ex).set_visible(True)

    def _reopen_menu_item_action_performed(self) -> None:
        if self._current_file_path is None:
            return
        try:
            if self._current_file_path.startswith(("http", "file:")):
                self._read_pdf_url(self._current_file_path, "")
            else:
                self._read_pdf_file(self._current_file_path, "")
        except (OSError, ValueError) as ex:
            ErrorDialog(ex).set_visible(True)

    def _save_as_menu_item_action_performed(self) -> None:
        if self._document is None:
            return
        chosen = filedialog.asksaveasfilename(
            parent=self._toplevel,
            defaultextension=".pdf",
            filetypes=[("PDF Files", "*.pdf")],
        )
        if not chosen:
            return
        try:
            if self._prepare_for_saving():
                self._document.save(chosen)
        except OSError as ex:
            ErrorDialog(ex).set_visible(True)

    def _prepare_for_saving(self) -> bool:
        """Prepare the encryption of the document before it is saved.

        Mirrors upstream's private ``prepareForSaving()``. A document which
        wasn't opened with the owner password keeps its encryption, with the
        same user password and permissions and a random owner password. For a
        document opened with the owner password, the user is asked whether to
        keep the encryption, with the same owner password and permissions, or
        to remove it. Returns ``False`` if the user canceled saving.
        """
        from pypdfbox.pdmodel.encryption import (
            AccessPermission,
            StandardProtectionPolicy,
            StandardSecurityHandler,
        )

        document = self._document
        if document is None:
            return False
        document.set_all_security_to_be_removed(False)
        if not document.is_encrypted():
            return True
        ap = document.get_current_access_permission()
        encryption = document.get_encryption()
        # the permissions are read only unless the document was opened with the
        # owner password, there is no owner password with certificates. Check the
        # filter: there is no handler anymore if the document was saved before.
        is_owner = (
            not ap.is_read_only()
            if encryption.get_filter() == StandardSecurityHandler.FILTER
            else ap.is_owner_permission()
        )
        password = self._document_password
        if isinstance(password, bytes):
            # revision 5 and later use UTF-8 passwords
            charset = "utf-8" if encryption.get_revision() >= 5 else "latin-1"
            password = password.decode(charset)
        if is_owner:
            option, user_password = self._ask_keep_encryption()
            if option == "remove":
                document.set_all_security_to_be_removed(True)
                return True
            if option != "keep":
                return False
            owner_password = password
        else:
            owner_password = secrets.token_hex(16)
            user_password = password
        policy = StandardProtectionPolicy(
            owner_password,
            user_password,
            AccessPermission(encryption.get_permissions()),
        )
        policy.set_encryption_key_length(256)
        document.protect(policy)
        return True

    def _ask_keep_encryption(self) -> tuple[str, str]:
        """Ask whether to keep the encryption (the ``JOptionPane`` of upstream
        ``prepareForSaving()``). Returns ``"keep"``, ``"remove"`` or
        ``"cancel"``, and the user password to use when keeping it."""
        dialog = tk.Toplevel(self._toplevel)
        dialog.title("Save As")
        dialog.transient(cast("tk.Wm", self._toplevel))
        answer = "cancel"
        user_password = tk.StringVar(dialog)

        def _answer(option: str) -> None:
            nonlocal answer
            answer = option
            dialog.destroy()

        ttk.Label(
            dialog, text="The document is encrypted. Keep the encryption or remove it?"
        ).pack(padx=10, pady=(10, 5))
        password_row = ttk.Frame(dialog)
        password_row.pack(padx=10)
        ttk.Label(
            password_row, text="User password when keeping the encryption:"
        ).pack(side="left")
        ttk.Entry(password_row, textvariable=user_password, show="*", width=10).pack(
            side="left"
        )
        button_row = ttk.Frame(dialog)
        button_row.pack(padx=10, pady=10)
        for text, option in (
            ("Keep encryption", "keep"),
            ("Remove encryption", "remove"),
            ("Cancel", "cancel"),
        ):
            ttk.Button(
                button_row, text=text, command=functools.partial(_answer, option)
            ).pack(side="left", padx=2)
        dialog.bind("<Return>", lambda _event: _answer("keep"))
        dialog.bind("<Escape>", lambda _event: _answer("cancel"))
        with contextlib.suppress(tk.TclError):
            # fails while the window isn't viewable yet
            dialog.grab_set()
        dialog.wait_window()
        return answer, user_password.get()

    def _save_decoded_stream(self) -> None:
        """Save the decoded body of the currently selected stream."""
        stream = self._selected_stream()
        if stream is None:
            return
        chosen = filedialog.asksaveasfilename(parent=self._toplevel)
        if not chosen:
            return
        try:
            data = _read_stream_bytes(stream, raw=False)
            Path(chosen).write_bytes(data)
        except OSError as ex:
            ErrorDialog(ex).set_visible(True)

    def _save_raw_stream(self) -> None:
        """Save the encoded (raw) body of the currently selected stream."""
        stream = self._selected_stream()
        if stream is None:
            return
        chosen = filedialog.asksaveasfilename(parent=self._toplevel)
        if not chosen:
            return
        try:
            data = _read_stream_bytes(stream, raw=True)
            Path(chosen).write_bytes(data)
        except OSError as ex:
            ErrorDialog(ex).set_visible(True)

    def _print_menu_item_action_performed(self) -> None:
        """Rasterise every page and hand the resulting PDF to the OS spooler.

        Mirrors upstream Swing ``PrinterJob`` semantics by way of the
        host's native print pipeline. Pages are rendered through
        :class:`pypdfbox.rendering.pdf_renderer.PDFRenderer` at 150 DPI
        (matching Swing's default print resolution), packed into a
        temporary multi-page PDF via Pillow, and shipped to ``lp`` /
        ``lpr`` (POSIX) or ``os.startfile(path, "print")`` (Windows).
        Falls back to the platform's default open command if no print
        spooler is available so the user can still drive printing
        manually.
        """
        if self._document is None:
            return
        try:
            n_pages = self._document.get_number_of_pages()
        except Exception as ex:  # surface to user
            messagebox.showerror(
                "Print",
                f"Could not determine page count: {ex}",
                parent=self._toplevel,
            )
            return
        if n_pages == 0:
            messagebox.showinfo(
                "Print",
                "Document has no pages to print.",
                parent=self._toplevel,
            )
            return
        try:
            self._send_document_to_printer(n_pages)
        except Exception as ex:  # surface to user
            messagebox.showerror(
                "Print",
                f"Printing failed: {ex}",
                parent=self._toplevel,
            )

    def _send_document_to_printer(self, n_pages: int) -> None:
        """Rasterise pages, write a temp PDF, and dispatch to the OS spooler.

        Split out from :meth:`_print_menu_item_action_performed` so the
        rasterise / spool steps can be unit-tested independently.
        """
        import os
        import shutil
        import subprocess
        from tempfile import NamedTemporaryFile

        from pypdfbox.rendering.pdf_renderer import PDFRenderer

        renderer = PDFRenderer(cast("PDDocument", self._document))
        # Upstream: pageable.setHintingEnabled(ViewMenu.isHintingEnabled()).
        hinting_setter = getattr(renderer, "set_hinting_enabled", None)
        if callable(hinting_setter):
            from pypdfbox.debugger.ui.view_menu import ViewMenu

            hinting_setter(ViewMenu.is_hinting_enabled())
        images = [
            renderer.render_image_with_dpi(i, dpi=150.0).convert("RGB")
            for i in range(n_pages)
        ]
        with NamedTemporaryFile(suffix=".pdf", delete=False) as tf:
            tmp_path = Path(tf.name)
        images[0].save(
            tmp_path,
            format="PDF",
            save_all=True,
            append_images=images[1:],
        )
        # Platform dispatch. We don't wait on the spooler — printing is
        # asynchronous from the user's perspective.
        if sys.platform == "win32" and hasattr(os, "startfile"):
            os.startfile(str(tmp_path), "print")  # type: ignore[attr-defined]
            return
        for cmd in ("lp", "lpr"):
            if shutil.which(cmd):
                try:
                    subprocess.Popen(  # cmd is from a fixed allow-list
                        [cmd, str(tmp_path)]
                    )
                    return
                except OSError:
                    # Fall through to the GUI opener below.
                    continue
        opener = "open" if sys.platform == "darwin" else "xdg-open"
        if shutil.which(opener):
            subprocess.Popen([opener, str(tmp_path)])
            return
        # No spooler and no opener — surface a friendly note pointing the
        # user at the rasterised PDF so they can hand-print it.
        messagebox.showinfo(
            "Print",
            (
                "No system print command found. The document has been "
                f"rasterised to: {tmp_path}"
            ),
            parent=self._toplevel,
        )

    def _exit_menu_item_action_performed(self) -> None:
        """Close the document, persist prefs, and destroy the window."""
        if self._document is not None:
            with contextlib.suppress(Exception):
                self._document.close()
            self._document = None
        if (
            self._current_file_path is not None
            and not self._current_file_path.startswith("http")
        ):
            self._recent_files.add_file(self._current_file_path)
        self._recent_files.close()
        self.perform_application_exit()

    def _find_menu_item_action_performed(self) -> None:
        # Search wiring is delegated to ``Searcher`` — but no concrete
        # search target is available without a focused text pane. The
        # menu item is enabled when a document is loaded; clicking it
        # surfaces a friendly note rather than silently no-op'ing.
        messagebox.showinfo(
            "Find",
            "Use the editor controls within the right-hand pane to search.",
            parent=self._toplevel,
        )

    def _find_next_menu_item_action_performed(self) -> None:
        pass  # Wired by individual SearchPanel instances.

    def _find_previous_menu_item_action_performed(self) -> None:
        pass  # Wired by individual SearchPanel instances.

    def _copy_tree_path(self) -> None:
        """Copy the current tree-path string to the clipboard."""
        selection = self._tree.selection()
        if not selection:
            return
        iid = selection[0]
        path: list[Any] = []
        current = iid
        while current:
            node = self._tree.get_node(current)
            if node is not None:
                path.append(node)
            current = self._tree.parent(current)
        path.reverse()
        if not path or self._document is None:
            return
        cos_doc = self._document.get_document()
        status = TreeStatus(cos_doc.get_trailer())
        string = status.get_string_for_path(tuple(path))
        with contextlib.suppress(tk.TclError):
            self._toplevel.clipboard_clear()
            self._toplevel.clipboard_append(string)

    # ------------------------------------------------------------------
    # macOS hooks
    # ------------------------------------------------------------------

    def _osx_open_file(self, filename: str) -> None:
        with contextlib.suppress(OSError):
            self._read_pdf_file(filename, "")

    def osx_open_files(self, filename: str) -> None:
        """macOS file-open hook. Mirrors upstream's reflectively-invoked
        ``osxOpenFiles(String)`` — the macOS application bus dispatches a
        single filename per event, so the plural in the upstream name is a
        historical artifact (Java AWT's ``Desktop.setOpenFileHandler`` is
        plural-shaped, but the underlying reflection target on
        ``PDFDebugger`` takes one filename at a time).
        """
        try:
            self._read_pdf_file(filename, "")
        except OSError as ex:
            ErrorDialog(ex).set_visible(True)

    def _show_about_dialog(self) -> None:
        messagebox.showinfo(
            "About Apache PDFBox",
            "Apache PDFBox Debugger (pypdfbox port)",
            parent=self._toplevel,
        )

    # ------------------------------------------------------------------
    # Document loading
    # ------------------------------------------------------------------

    def _read_pdf_file_from_path(
        self, file: str | Path, password: str | bytes = ""
    ) -> None:
        """Open a PDF given a :class:`pathlib.Path`. Mirrors upstream's
        ``readPDFFile(File, String)`` overload — the Java code has two
        ``readPDFFile`` signatures (``String``/``File``) that funnel into
        the same logic. Python's duck-typing makes the distinction less
        meaningful, so this is a thin wrapper that normalises ``file``
        to a string and delegates.
        """
        self._read_pdf_file(str(file), password)

    @classmethod
    def load_configuration(cls) -> None:
        """Load ``config.properties`` into :attr:`configuration`, if present.

        Mirrors upstream's ``loadConfiguration`` — the Java code uses
        ``Properties.load(InputStream)``; here we parse the
        ``key=value`` syntax directly so we don't pull in a third-party
        ``configparser``-style helper.
        """
        config_path = Path("config.properties")
        if not config_path.exists():
            return
        try:
            text = config_path.read_text(encoding="utf-8")
        except OSError as ex:
            _LOG.error("failed to read config.properties: %s", ex)
            return
        for raw_line in text.splitlines():
            line = raw_line.strip()
            if not line or line.startswith(("#", "!")):
                continue
            # Java Properties accepts both ``=`` and ``:`` as separators.
            for sep in ("=", ":"):
                if sep in line:
                    key, _, value = line.partition(sep)
                    cls.configuration[key.strip()] = value.strip()
                    break

    # Internal-use alias retained for callers that still spell it with the
    # underscore prefix.
    @classmethod
    def _load_configuration(cls) -> None:
        cls.load_configuration()

    def call(self) -> int:
        """Run the application lifecycle (init + optional load + show).

        Mirrors upstream's ``Integer call()`` method (the Picocli
        ``Callable<Integer>`` hook). Returns ``0`` on success, ``4`` on
        any uncaught exception — same exit codes upstream uses. The
        actual ``System.setProperty(...)`` / ``UIManager.setLookAndFeel``
        calls are no-ops here because Tk handles look-and-feel
        natively, but the load + show contract is preserved.
        """
        try:
            self._load_configuration()
            if (
                self._current_file_path is not None
                and Path(self._current_file_path).exists()
            ):
                self._read_pdf_file(self._current_file_path, "")
            with contextlib.suppress(AttributeError, tk.TclError):
                cast("tk.Wm", self._toplevel).deiconify()
        except Exception as ex:  # mirrors upstream broad catch
            _LOG.error("PDFDebugger.call failed: %s", ex)
            with contextlib.suppress(Exception):
                ErrorDialog(ex).set_visible(True)
            return 4
        return 0

    def _osx_quit(self) -> None:
        """Mac OS X Quit hook. Mirrors upstream's reflectively-invoked
        ``osxQuit()`` — delegates straight to the regular exit handler.
        """
        self._exit_menu_item_action_performed()

    def osx_quit(self) -> None:
        """Public spelling of :meth:`_osx_quit`. Mirrors upstream's
        ``osxQuit()`` Mac quit hook; both names route to the same exit
        path for parity with the upstream public API surface (the Java
        method is private but is invoked reflectively from
        :class:`OSXAdapter`).
        """
        self._osx_quit()

    def perform_application_exit(self) -> None:
        """Final-stage exit hook. Subclasses override to keep the
        interpreter alive when embedding the debugger; the upstream
        Swing app calls ``System.exit(0)`` here.

        Mirrors upstream's ``protected void performApplicationExit()``.
        """
        with contextlib.suppress(Exception):
            self._toplevel.destroy()

    def text_dialog(self, title: str, resource: str) -> None:
        """Public spelling of :meth:`_text_dialog`. Mirrors upstream's
        private ``textDialog(String, URL)`` — exposed publicly here so
        embedding hosts can pop the same "About" / "License" viewer
        without poking at the underscore-prefixed name.
        """
        self._text_dialog(title, resource)

    def hyperlink_update(self, url: str) -> None:
        """Public spelling of :meth:`_hyperlink_update`. Mirrors
        upstream's ``hyperlinkUpdate(HyperlinkEvent)``. Callers pass the
        URL string; the only Swing branch upstream forwards anything to
        is the ``ACTIVATED`` event type, so a string is sufficient.
        """
        self._hyperlink_update(url)

    def replace_right_component(self, widget: tk.Widget | None) -> None:
        """Public spelling of :meth:`_replace_right_component`. Mirrors
        upstream's private ``replaceRightComponent(Component)`` — swaps
        the right-hand-side detail pane to ``widget`` (or clears it when
        ``None``).
        """
        self._replace_right_component(widget)

    @staticmethod
    def get_node_key(node: Any) -> COSName | None:
        """Public spelling of :meth:`_get_node_key`. Mirrors upstream's
        ``getNodeKey(Object)`` — returns the ``COSName`` key of a
        :class:`MapEntry` node, or ``None`` for any other node shape.
        """
        return PDFDebugger._get_node_key(node)

    @staticmethod
    def get_underneath_object(node: Any) -> Any:
        """Public spelling of :meth:`_get_underneath_object`. Mirrors
        upstream's ``getUnderneathObject(Object)`` — unwraps tree-entry
        wrappers (:class:`MapEntry`, :class:`ArrayEntry`, :class:`PageEntry`,
        :class:`XrefEntry`, :class:`COSObject`) to their underlying COS
        value.
        """
        return PDFDebugger._get_underneath_object(node)

    def action_performed(self, file_path: str) -> None:
        """Recent-file action handler.

        Mirrors the anonymous ``AbstractAction`` declared inside
        upstream's ``addRecentFileItems()`` — the Swing original reads
        the chosen path from the source ``JComponent``'s client property
        and dispatches :meth:`_read_pdf_file`. Tk has no equivalent
        client-property bus, so callers (the recent-files menu) pass
        the resolved path directly.

        :param file_path: absolute path of the recent file to (re)load.
        """
        try:
            self._read_pdf_file(file_path, "")
        except OSError as ex:
            ErrorDialog(ex).set_visible(True)

    def open(self) -> PDDocument | None:  # mirrors upstream name
        """Open a document via the currently selected source path.

        Mirrors the anonymous overrides of
        :meth:`DocumentOpener.open` that the upstream code constructs
        inside ``readPDFFile`` / ``readPDFurl`` to drive the
        password-retry loop. The Python port surfaces a single
        ``open()`` here on :class:`PDFDebugger` so external callers
        that mirror the upstream call-shape (``debugger.open()``) get
        the currently-loaded document or trigger a load against
        :attr:`_current_file_path` if one is set.

        Returns the loaded :class:`PDDocument` (or ``None`` when no
        source path is configured). Mirrors upstream's
        ``PDDocument open() throws IOException`` signature shape.
        """
        if self._document is not None:
            return self._document
        if self._current_file_path is None:
            return None
        if self._current_file_path.startswith(("http", "file:")):
            self._read_pdf_url(self._current_file_path, "")
        else:
            self._read_pdf_file(self._current_file_path, "")
        return self._document

    def _text_dialog(self, title: str, resource: str) -> None:
        """Open ``resource`` (URL or local path) as a modal HTML viewer.

        Mirrors upstream's private ``textDialog(String, URL)`` — used
        by the About / License menu entries. We render the body in a
        read-only :class:`tkinter.Text` because Tk has no HTML widget;
        anchors are passed through verbatim. The dialog is sized
        identically to upstream (400x250) and centred over the master.
        """
        try:
            from urllib.parse import urlparse
            from urllib.request import urlopen

            parsed = urlparse(resource)
            if parsed.scheme in ("", "file"):
                body = Path(parsed.path or resource).read_text(encoding="utf-8")
            else:
                with urlopen(resource) as response:
                    body = response.read().decode("utf-8", errors="replace")
        except OSError as ex:
            ErrorDialog(ex).set_visible(True)
            return
        dialog = tk.Toplevel(self._toplevel)
        dialog.title(title)
        text = tk.Text(dialog, width=60, height=15, wrap="word", background="white")
        text.insert("1.0", body)
        text.configure(state="disabled")
        text.pack(fill="both", expand=True)
        dialog.transient(cast("tk.Wm", self._toplevel))
        # Force the new Toplevel through the geometry queue immediately so
        # ``winfo_children`` on the master picks it up synchronously. On
        # Windows the MapNotify is otherwise deferred until the next
        # idle tick.
        with contextlib.suppress(tk.TclError):
            dialog.update_idletasks()

    def _hyperlink_update(self, url: str) -> None:
        """Open ``url`` in a secondary read-only Toplevel as plain text.

        Mirrors upstream's ``hyperlinkUpdate(HyperlinkEvent)``. Swing
        passes a ``HyperlinkEvent`` which carries the URL plus an
        ``EventType``; Tk's ``Text`` widget does not have a built-in
        hyperlink event, so callers pass the URL string directly.
        Only the ACTIVATED branch is implemented (others were no-ops
        upstream).
        """
        try:
            from urllib.request import urlopen

            with urlopen(url) as response:  # user-supplied URL
                body = response.read().decode("utf-8", errors="replace")
        except OSError as ex:
            ErrorDialog(ex).set_visible(True)
            return
        name = url.rsplit("/", 1)[-1] or url
        dialog = tk.Toplevel(self._toplevel)
        dialog.title(f"Apache PDFBox: {name}")
        text = tk.Text(dialog, width=80, height=25, wrap="word", background="white")
        text.insert("1.0", body)
        text.configure(state="disabled")
        text.pack(fill="both", expand=True)
        dialog.transient(cast("tk.Wm", self._toplevel))

    @staticmethod
    def convert_to_string(node: Any) -> str | None:
        """Render ``node`` as a one-line string for the generic details panel.

        Mirrors upstream's private ``convertToString(Object)`` —
        promoted to a public ``@staticmethod`` so external pane
        controllers can reuse the same node-to-string logic without
        duplicating the type-dispatch ladder.
        """
        return _convert_to_string(node)

    _convert_to_string = convert_to_string

    def _read_pdf_file(self, file_path: str, password: str | bytes = "") -> None:
        """Open ``file_path`` and rebuild the tree."""
        if self._document is not None:
            with contextlib.suppress(Exception):
                self._document.close()
            if (
                self._current_file_path is not None
                and not self._current_file_path.startswith("http")
            ):
                self._recent_files.add_file(self._current_file_path)

        self._current_file_path = file_path
        self._recent_files.remove_file(file_path)
        opener = self._document_opener(file_path, password)
        self._document = opener.parse()
        self._document_password = opener.password

        self._enable_document_actions()
        self.init_tree()

        new_title = (
            Path(file_path).name
            if _is_mac_os()
            else f"PDF Debugger - {Path(file_path).resolve()}"
        )
        with contextlib.suppress(AttributeError, tk.TclError):
            cast("tk.Wm", self._toplevel).title(new_title)
        self._populate_recent_files_menu()

    def _read_pdf_url(self, url_string: str, password: str | bytes = "") -> None:
        """Open a remote PDF and rebuild the tree."""
        from urllib.parse import urlparse
        from urllib.request import urlopen

        parsed = urlparse(url_string)
        if not parsed.scheme:
            raise ValueError(f"invalid URL: {url_string}")

        if self._document is not None:
            with contextlib.suppress(Exception):
                self._document.close()
            if (
                self._current_file_path is not None
                and not self._current_file_path.startswith("http")
            ):
                self._recent_files.add_file(self._current_file_path)

        self._current_file_path = url_string
        # ``urlopen`` is the stdlib equivalent of upstream's
        # ``RandomAccessReadBuffer.createBufferFromStream(url.openStream())``.
        with urlopen(url_string) as response:  # user-supplied URL
            data = response.read()
        opener = self._document_opener(data, password)
        self._document = opener.parse()
        self._document_password = opener.password

        self._enable_document_actions()
        self.init_tree()
        new_title = (
            url_string if _is_mac_os() else f"PDF Debugger - {url_string}"
        )
        with contextlib.suppress(AttributeError, tk.TclError):
            cast("tk.Wm", self._toplevel).title(new_title)
        self._populate_recent_files_menu()

    def _enable_document_actions(self) -> None:
        if self._file_menu is None:
            return
        for idx in (
            self._reopen_menu_index,
            self._save_as_menu_index,
            self._print_menu_index,
        ):
            if idx is not None:
                with contextlib.suppress(tk.TclError):
                    self._file_menu.entryconfigure(idx, state="normal")
        # Save Decoded / Raw stream entries (relative indices: save_as +1, +2)
        if self._save_as_menu_index is not None:
            with contextlib.suppress(tk.TclError):
                self._file_menu.entryconfigure(
                    self._save_as_menu_index + 1, state="normal"
                )
                self._file_menu.entryconfigure(
                    self._save_as_menu_index + 2, state="normal"
                )
        # Find menu (parent cascade index recorded in `_edit_menu_index`).

    def _populate_recent_files_menu(self) -> None:
        if self._recent_files_menu is None or self._file_menu is None:
            return
        # Wipe + repopulate.
        self._recent_files_menu.delete(0, "end")
        files = self._recent_files.get_files()
        for path in reversed(files):
            name = Path(path).name

            def _opener(path: str = path) -> None:  # local default arg
                with contextlib.suppress(OSError):
                    self._read_pdf_file(path, "")

            self._recent_files_menu.add_command(label=name, command=_opener)
        state = "normal" if files else "disabled"
        # Locate the Recent menu in the file menu — its index is
        # ``reopen + 1`` per :meth:`create_file_menu`.
        if self._reopen_menu_index is not None:
            with contextlib.suppress(tk.TclError):
                self._file_menu.entryconfigure(
                    self._reopen_menu_index + 1, state=state
                )

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _selected_stream(self) -> COSStream | None:
        selection = self._tree.selection()
        if not selection:
            return None
        node = self._tree.get_node(selection[0])
        underneath = self._get_underneath_object(node)
        return underneath if isinstance(underneath, COSStream) else None

    # ------------------------------------------------------------------
    # State accessors + file lifecycle (wave 1313)
    # ------------------------------------------------------------------

    def get_current_file_path(self) -> str | None:
        """Return the path or URL of the currently-loaded document.

        Mirrors the implicit ``currentFilePath`` accessor used by
        upstream's reopen handler (Java field-access on ``currentFilePath``).
        ``None`` when no document has been loaded yet.
        """
        return self._current_file_path

    def get_pdf_file(self) -> Path | None:
        """Return the current file as :class:`pathlib.Path`, or ``None``.

        Helper companion to :meth:`get_current_file_path`. URLs (anything
        beginning with ``http`` or ``file:``) return ``None`` since they
        do not have a stable on-disk :class:`Path` equivalent. Mirrors
        the conceptual ``getCurrentFile`` accessor present in
        sibling debugger panes.
        """
        if self._current_file_path is None:
            return None
        if self._current_file_path.startswith(("http", "file:")):
            return None
        return Path(self._current_file_path)

    def read_pdf_file(
        self, file_path: str | Path, password: str | bytes = ""
    ) -> None:
        """Load ``file_path`` and rebuild the tree.

        Public wrapper around the existing private
        :meth:`_read_pdf_file` — mirrors upstream's
        ``readPDFFile(String, String)`` / ``readPDFFile(File, String)``
        overloads, both of which are private in Java but exposed here so
        external tooling can drive the debugger headlessly without
        going through :meth:`open_document` (which only takes a path).
        ``file_path`` may be a string or :class:`pathlib.Path`.
        """
        self._read_pdf_file(str(file_path), password)

    def read_pdf_url(
        self, url_string: str, password: str | bytes = ""
    ) -> None:
        """Load a remote PDF over HTTP(S) and rebuild the tree.

        Public wrapper around :meth:`_read_pdf_url`. Mirrors upstream's
        private ``readPDFurl(String, String)`` — promoted to a public
        surface so callers can drive URL-based loads without going via
        the ``Open URL`` menu handler.
        """
        self._read_pdf_url(url_string, password)

    def parse_document(
        self,
        source: str | Path | bytes,
        password: str | bytes = "",
    ) -> PDDocument:
        """Drive :class:`DocumentOpener`-style password retries.

        Mirrors upstream's ``DocumentOpener.parse()`` flow but accepts
        any of three input shapes: a filesystem path, a URL string, or
        an in-memory ``bytes`` buffer. Returns the loaded
        :class:`PDDocument` — the debugger's own ``_document`` is *not*
        mutated so callers can inspect a document without disturbing
        the UI state. Raises whatever the underlying
        :meth:`PDDocument.load` raises after exhausting password
        retries.
        """
        return self._document_opener(source, password).parse()

    def _document_opener(
        self, source: str | Path | bytes, password: str | bytes
    ) -> DocumentOpener:
        """Build the :class:`DocumentOpener` for ``source`` (an anonymous
        subclass per input type upstream)."""
        from pypdfbox.pdmodel import PDDocument

        opener = DocumentOpener(password=password, master=self._toplevel)

        def _open() -> PDDocument:
            # An empty password is passed too, so that a document which needs
            # one is rejected here and the user is asked for it.
            if isinstance(source, bytes):
                return PDDocument.load(source, opener.password)
            text = str(source)
            if text.startswith(("http://", "https://", "file:")):
                from urllib.request import urlopen

                with urlopen(text) as response:  # user-supplied URL
                    data = response.read()
                return PDDocument.load(data, opener.password)
            return PDDocument.load(text, opener.password)

        opener.open = _open  # type: ignore[method-assign]
        return opener

    def flush_to_disk(
        self, target: str | Path, *, remove_security: bool = True
    ) -> None:
        """Save the current document to ``target`` on disk.

        Headless companion to :meth:`_save_as_menu_item_action_performed`
        — the latter pops a Tk file-chooser and asks what to do with the
        encryption, this one just writes, without encryption unless
        ``remove_security`` is ``False``. No-op when no document is loaded.
        """
        if self._document is None:
            return
        if remove_security:
            with contextlib.suppress(Exception):
                self._document.set_all_security_to_be_removed(True)
        self._document.save(str(target))

    def value_changed(self, _event: tk.Event[Any] | None = None) -> None:
        """Dispatch a tree-selection-changed event.

        Mirrors upstream's private ``jTree1ValueChanged(TreeSelectionEvent)``
        — promoted here as a public entry point so tests and external
        callers can trigger the selection-dispatch ladder without
        having to synthesise a Tk virtual event. Reads the current
        :class:`Tree` selection state internally; ``_event`` is accepted
        for signature parity with the ``<<TreeviewSelect>>`` binding but
        is otherwise unused.
        """
        self._on_tree_selection_changed(_event)  # type: ignore[arg-type]

    def process_tree_selection(self, iid: str) -> None:
        """Select ``iid`` in the tree and dispatch its detail pane.

        Programmatic equivalent of the user clicking a tree row.
        Combines :meth:`Tree.selection_set` with the
        selection-dispatch ladder, so headless tests can verify the
        full ``select + show_*`` flow in a single call. Silently
        ignores unknown ``iid`` values rather than raising — matches
        upstream's defensive null-check inside
        ``jTree1ValueChanged``.
        """
        with contextlib.suppress(tk.TclError):
            self._tree.selection_set(iid)
        self._on_tree_selection_changed(None)  # type: ignore[arg-type]

    def update_title(self, title: str | None = None) -> None:
        """Update the toplevel window title.

        Mirrors upstream's inline ``setTitle(...)`` calls inside
        :meth:`_read_pdf_file` and :meth:`_read_pdf_url` — factored out
        so subclasses can override how the title is composed. ``None``
        recomputes the title from :attr:`_current_file_path`; an
        explicit string is installed verbatim.
        """
        if title is None:
            if self._current_file_path is None:
                title = self.TITLE
            elif _is_mac_os():
                title = (
                    self._current_file_path
                    if self._current_file_path.startswith(("http", "file:"))
                    else Path(self._current_file_path).name
                )
            else:
                title = f"PDF Debugger - {self._current_file_path}"
        with contextlib.suppress(AttributeError, tk.TclError):
            cast("tk.Wm", self._toplevel).title(title)

    def update_status(self, message: str = "") -> None:
        """Replace the status-bar text with ``message``.

        Thin wrapper around ``ReaderBottomPanel.get_status_label`` that
        the dispatch ladder uses internally — exposed here so external
        panes (e.g. :class:`PagePane`) can surface progress messages
        without reaching into ``get_status_bar`` themselves. Silently
        no-ops if the status label has not been built yet.
        """
        label = self._status_bar.get_status_label()
        if label is None:
            return
        with contextlib.suppress(tk.TclError):
            label.configure(text=message)

    def update_tree_pane(self) -> None:
        """Rebuild the tree from the current document + view mode.

        Public alias for :meth:`init_tree`. Upstream Swing rebuilds the
        tree by re-invoking the ``initTree()`` private — we keep that
        method for source-port parity and add this one as the
        intent-revealing name. No-op when no document is loaded.
        """
        if self._document is None:
            return
        self.init_tree()

    def can_import(self, _transfer_support: Any = None) -> bool:
        """Drag-and-drop import predicate.

        Mirrors upstream's ``TransferHandler.canImport(TransferSupport)``
        — Swing answers ``true`` iff the dragged payload carries a
        ``javaFileListFlavor``. Tk's stdlib does not expose drag-and-drop
        (the upstream-equivalent ``tkdnd`` is a third-party package not
        in scope here), so this is documented as a no-op returning
        ``False`` and recorded in CHANGES.md alongside the rest of the
        drag-drop deviation. Subclasses backed by ``tkdnd`` can
        override.
        """
        return False

    def import_data(self, _transfer_support: Any = None) -> bool:
        """Drag-and-drop import handler.

        Mirrors upstream's ``TransferHandler.importData(TransferSupport)``
        — Swing reads the first file from the dropped list and
        dispatches into ``readPDFFile``. We have no stdlib drag-drop
        surface to drive (see :meth:`can_import`), so this is a no-op
        returning ``False`` and intentionally documents the deviation.
        """
        return False

    # ------------------------------------------------------------------
    # CLI entry point
    # ------------------------------------------------------------------

    @classmethod
    def main(cls, args: list[str] | None = None) -> int:
        """Command-line entry point. Mirrors upstream ``PDFDebugger.main``."""
        import argparse

        parser = argparse.ArgumentParser(
            prog="pdfdebugger",
            description=(
                "Analyzes and inspects the internal structure of a PDF document"
            ),
        )
        parser.add_argument(
            "inputfile", nargs="?", help="the PDF file to be loaded"
        )
        parser.add_argument(
            "-password",
            dest="password",
            default=None,
            help="password to decrypt the document",
        )
        parser.add_argument(
            "-viewstructure",
            dest="viewstructure",
            action="store_true",
            help="activate structure mode on startup",
        )
        ns = parser.parse_args(args)

        root = tk.Tk()
        root.title(cls.TITLE)
        # ``iconphoto(True, …)`` also covers Toplevels opened later, so the
        # dialogs below inherit the mark without extra wiring.
        apply_window_icon(root)
        view_mode = (
            TreeViewMenu.VIEW_STRUCTURE
            if ns.viewstructure
            else TreeViewMenu.VIEW_PAGES
        )
        debugger = cls(root, initial_view_mode=view_mode)
        if ns.inputfile and Path(ns.inputfile).exists():
            try:
                debugger.open_document(ns.inputfile, ns.password or "")
            except OSError as ex:
                _LOG.error("failed to open %s: %s", ns.inputfile, ex)
        root.mainloop()
        return 0

    # ------------------------------------------------------------------
    # Listener-shaped public surface (upstream PDFDebugger parity)
    # ------------------------------------------------------------------
    #
    # Upstream PDFDebugger is the JFrame mainline of the debugger; many
    # of its public methods are Swing event handlers (``actionPerformed``
    # variants, the ``TreeSelectionListener`` ``valueChanged`` body) plus
    # a family of static ``isXxx`` predicates the tree-selection dispatch
    # consults. The Tk port already implements all of the underlying
    # logic via underscore-prefixed callbacks (``_open_menu_item_action_performed``
    # etc.) and classmethod predicates (``_is_page`` etc.); the public
    # methods below are thin delegates that match the upstream surface
    # so parity tooling and upstream-style call-sites can invoke them
    # directly.

    def open_menu_item_action_performed(self, event: Any = None) -> None:
        """Open-file menu action. Mirrors upstream ``openMenuItemActionPerformed``."""
        self._open_menu_item_action_performed()

    def save_as_menu_item_action_performed(self, event: Any = None) -> None:
        """Save-as menu action. Mirrors upstream ``saveAsMenuItemActionPerformed``."""
        self._save_as_menu_item_action_performed()

    def print_menu_item_action_performed(self, event: Any = None) -> None:
        """Print menu action. Mirrors upstream ``printMenuItemActionPerformed``."""
        self._print_menu_item_action_performed()

    def exit_menu_item_action_performed(self, event: Any = None) -> None:
        """Exit menu action. Mirrors upstream ``exitMenuItemActionPerformed``."""
        self._exit_menu_item_action_performed()

    def j_tree1_value_changed(self, event: Any = None) -> None:
        """Tree-selection listener. Mirrors upstream ``jTree1ValueChanged``.

        Upstream's body delegates to the dispatch routine that fans out
        per-node-kind handlers (``showPage`` / ``showStream`` / etc.).
        The Tk port wires the same logic via :meth:`_on_tree_selection_changed`
        bound to ``<<TreeviewSelect>>``; this public spelling delegates
        through.
        """
        self._on_tree_selection_changed(None)  # type: ignore[arg-type]

    def read_pd_furl(self, url_string: str, password: str | bytes = "") -> None:
        """Load a PDF from a URL. Mirrors upstream ``readPDFurl(String, String)``.

        Public delegate over the private :meth:`_read_pdf_url`. The
        upstream spelling uses ``PDFurl`` (Pascal-cased token); the
        snake_case mapping is ``read_pd_furl`` as the parity tool reports.
        """
        self._read_pdf_url(url_string, password)

    def show_page(self, node: Any) -> None:
        """Activate the page-preview pane. Mirrors upstream ``showPage``."""
        self._show_page(node)

    def show_color_pane(self, node: Any) -> None:
        """Activate the color-space pane. Mirrors upstream ``showColorPane``."""
        self._show_color_pane(node)

    def show_flag_pane(self, parent_node: Any, node: Any) -> None:
        """Activate the flag-bits pane. Mirrors upstream ``showFlagPane``."""
        self._show_flag_pane(parent_node, node)

    def show_stream(self, node: Any, iid: str, parent_iid: str) -> None:
        """Activate the stream pane. Mirrors upstream ``showStream``."""
        self._show_stream(node, iid, parent_iid)

    def show_font(self, node: Any, iid: str) -> None:
        """Activate the font-encoding pane. Mirrors upstream ``showFont``."""
        self._show_font(node, iid)

    def show_signature_pane(self, node: Any) -> None:
        """Activate the signature pane. Mirrors upstream ``showSignaturePane``."""
        self._show_signature_pane(node)

    def show_string(self, node: Any) -> None:
        """Activate the string-detail pane. Mirrors upstream ``showString``."""
        self._show_string(node)

    @classmethod
    def is_page(cls, node: Any) -> bool:
        """Return True iff ``node`` is a ``/Page`` dictionary.

        Mirrors upstream static ``isPage(Object)``.
        """
        return cls._is_page(node)

    @classmethod
    def is_stream(cls, node: Any) -> bool:
        """Return True iff ``node`` resolves to a ``COSStream``.

        Mirrors upstream static ``isStream(Object)``.
        """
        return cls._is_stream(node)

    @classmethod
    def is_string(cls, node: Any) -> bool:
        """Return True iff ``node`` resolves to a ``COSString``.

        Mirrors upstream static ``isString(Object)``.
        """
        return cls._is_string(node)

    @classmethod
    def is_font(cls, node: Any) -> bool:
        """Return True iff ``node`` is a non-CID Font dictionary.

        Mirrors upstream static ``isFont(Object)``.
        """
        return cls._is_font(node)

    @classmethod
    def is_font_descriptor(cls, node: Any) -> bool:
        """Return True iff ``node`` is a ``/FontDescriptor`` dictionary.

        Mirrors upstream static ``isFontDescriptor(Object)``.
        """
        return cls._is_font_descriptor(node)

    @classmethod
    def is_annot(cls, node: Any) -> bool:
        """Return True iff ``node`` is an ``/Annot`` dictionary.

        Mirrors upstream static ``isAnnot(Object)``.
        """
        return cls._is_annot(node)

    @classmethod
    def is_encrypt(cls, node: Any) -> bool:
        """Return True iff ``node`` is the ``/Encrypt`` map entry.

        Mirrors upstream static ``isEncrypt(Object)``.
        """
        return cls._is_encrypt(node)

    @classmethod
    def is_signature(cls, node: Any, parent_node: Any) -> bool:
        """Return True iff ``node`` is a ``/Sig`` dictionary inside an AcroForm.

        Mirrors upstream static ``isSignature(Object, Object)``.
        """
        return cls._is_signature(node, parent_node)

    @classmethod
    def is_special_color_space(cls, node: Any) -> bool:
        """Return True iff ``node`` names a Pattern / Indexed / Separation / DeviceN colour space.

        Mirrors upstream static ``isSpecialColorSpace(Object)``.
        """
        return cls._is_special_colorspace(node)

    @classmethod
    def is_other_color_space(cls, node: Any) -> bool:
        """Return True iff ``node`` names a CalGray / CalRGB / Lab / ICCBased colour space.

        Mirrors upstream static ``isOtherColorSpace(Object)``.
        """
        return cls._is_other_colorspace(node)

    @classmethod
    def is_flag_node(cls, node: Any, parent_node: Any) -> bool:
        """Return True iff ``node`` is a flag-typed map entry.

        Mirrors upstream static ``isFlagNode(Object, Object)``.
        """
        return cls._is_flag_node(node, parent_node)


# ----------------------------------------------------------------------
# Module-level helpers
# ----------------------------------------------------------------------


def _ensure_default_root() -> tk.Tk:
    """Return an existing implicit Tk root, or create one."""
    # ``tk._default_root`` is a private but stable Tkinter API.
    existing = getattr(tk, "_default_root", None)
    if existing is not None:
        return cast("tk.Tk", existing)
    return tk.Tk()


def _node_label(node: Any) -> str:
    """Render ``node`` as a Treeview row label."""
    if isinstance(node, MapEntry):
        key = node.get_key()
        if key is not None:
            return key.get_name()
        return "(null)"
    if isinstance(node, ArrayEntry):
        return f"[{node.get_index()}]"
    if isinstance(node, PageEntry):
        return str(node)
    if isinstance(node, XrefEntry):
        return str(node)
    return str(node)


def _convert_to_string(node: Any) -> str | None:
    """Render ``node`` as a one-line string for the generic detail panel."""
    if isinstance(node, COSBoolean):
        return "true" if node.get_value() else "false"
    if isinstance(node, COSFloat):
        return str(node.float_value())
    if isinstance(node, COSNull):
        return "null"
    if isinstance(node, COSInteger):
        return str(node.long_value() if hasattr(node, "long_value") else int(cast("Any", node)))
    if isinstance(node, COSName):
        return node.get_name()
    if isinstance(node, COSString):
        text = node.get_string()
        for char in text:
            code = ord(char)
            if code <= 0x1F or 0x7F <= code <= 0x9F:
                return "<" + node.to_hex_string() + ">"
        return text
    if isinstance(node, COSStream):
        try:
            return _read_stream_bytes(node).decode("latin-1", errors="replace")
        except OSError:
            return None
    if isinstance(node, COSDictionary):
        return "COSDictionary"
    if isinstance(node, COSArray):
        return "COSArray"
    if isinstance(node, MapEntry):
        return _convert_to_string(node.get_value())
    if isinstance(node, ArrayEntry):
        return _convert_to_string(node.get_value())
    if isinstance(node, XrefEntry):
        return str(node)
    return None


def _read_stream_bytes(stream: COSStream, *, raw: bool = False) -> bytes:
    """Read ``stream`` fully into bytes."""
    creator_name = "create_raw_input_stream" if raw else "create_input_stream"
    creator = getattr(stream, creator_name, None)
    if creator is None:
        return b""
    try:
        with creator() as data:
            if hasattr(data, "read"):
                payload: bytes = data.read()
                return payload
            return bytes(data)
    except OSError:
        return b""


class DocumentOpener:
    """Helper that retries :class:`PDDocument.load` after a password prompt.

    Port of the abstract inner class
    ``org.apache.pdfbox.debugger.PDFDebugger.DocumentOpener`` (PDFBox 3.0).

    Upstream the abstract :meth:`open` is implemented by an anonymous
    subclass per input type (file / URL / stream); :meth:`parse` drives
    the password-retry loop, popping a Swing ``JPasswordField`` dialog on
    each :class:`InvalidPasswordException`. Here :meth:`open` is left
    abstract for the same reason and :meth:`parse` either asks for a
    password via :func:`tkinter.simpledialog.askstring` (when a ``master``
    is supplied) or via the standard library :func:`getpass.getpass` so
    headless CLI callers (``pypdfbox.tools``) can still benefit.

    The original behaviour mutates the instance's ``password`` field on
    each retry; we preserve that — ``password`` is part of the public
    surface so callers can inspect what the user typed.
    """

    def __init__(
        self,
        password: str | bytes = "",
        master: tk.Misc | None = None,
    ) -> None:
        """Initialise the opener.

        :param password: the initial password to try (mirrors upstream's
            constructor arg).
        :param master: optional ``tk.Misc`` master for the password
            dialog. ``None`` falls back to :func:`getpass.getpass`.
        """
        self.password: str | bytes = password
        self._master = master

    def open(self) -> PDDocument:  # mirrors upstream method name
        """Load the underlying input and return a :class:`PDDocument`.

        Subclasses must override; the base implementation raises
        :class:`NotImplementedError` to mirror upstream's
        ``abstract PDDocument open()``.
        """
        raise NotImplementedError("DocumentOpener.open must be overridden")

    def parse(self) -> PDDocument:
        """Call :meth:`open`, retrying with a new password on each
        :class:`InvalidPasswordException` until one succeeds or the
        user cancels (which re-raises the original exception).
        """
        # Local import: encryption pulls a large module subtree; loading
        # it eagerly would bloat unrelated debugger workflows.
        from pypdfbox.pdmodel.encryption import (
            InvalidPasswordException,
        )

        while True:
            try:
                return self.open()
            except InvalidPasswordException:
                new_password = self._prompt_password()
                if new_password is None:
                    raise
                self.password = new_password

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _prompt_password(self) -> str | None:
        """Ask the user for a fresh password. ``None`` = user cancelled."""
        if self._master is not None:
            try:
                return simpledialog.askstring(
                    "Enter password",
                    "Password:",
                    show="*",
                    parent=self._master,
                )
            except tk.TclError:
                # Tk not available; fall through to the stdin prompt.
                pass
        try:
            import getpass

            return getpass.getpass("Password: ")
        except (EOFError, KeyboardInterrupt):
            return None


__all__ = ["DocumentOpener", "PDFDebugger"]
