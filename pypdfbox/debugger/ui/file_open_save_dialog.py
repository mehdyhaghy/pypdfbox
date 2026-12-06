"""File open/save chooser backed by :mod:`tkinter.filedialog`.

Ported from ``org.apache.pdfbox.debugger.ui.FileOpenSaveDialog``.

The Swing original wrapped a single static ``JFileChooser`` with an
``approveSelection`` override that prompted on overwrite. We port the same
public contract:

* ``open_file()`` -> path to user-selected file (or ``None``)
* ``save_file(bytes, extension)`` -> ``True`` on save, ``False`` on cancel
* ``save_document(document, extension)`` -> ``True`` on save, ``False`` on cancel

``tkinter.filedialog.asksaveasfilename`` already shows the platform's native
overwrite-confirmation dialog, so the upstream JFileChooser override has no
Python counterpart. When the save helpers append the extension, the
resulting name was never shown to that dialog, so (as upstream does since
PDFBOX-2941) the user is asked whether to overwrite an existing file.
"""

from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

#: Test hook -- replaced via :func:`set_open_impl` to avoid blocking dialogs.
_open_impl: Callable[..., str] | None = None
#: Test hook -- replaced via :func:`set_save_impl` to avoid blocking dialogs.
_save_impl: Callable[..., str] | None = None
#: Test hook -- replaced via :func:`set_confirm_overwrite_impl` to avoid
#: blocking dialogs.
_confirm_overwrite_impl: Callable[..., bool] | None = None

#: Dialog type passed to :meth:`FileOpenSaveDialog.approve_selection` — used
#: to gate the overwrite-confirmation logic that upstream applies only to
#: save dialogs.
SAVE_DIALOG = "save"
OPEN_DIALOG = "open"


def _default_open(**kwargs: Any) -> str:
    from tkinter import filedialog

    return filedialog.askopenfilename(**kwargs)


def _default_save(**kwargs: Any) -> str:
    from tkinter import filedialog

    return filedialog.asksaveasfilename(**kwargs)


def _default_confirm_overwrite(**kwargs: Any) -> bool:
    from tkinter import messagebox

    return bool(
        messagebox.askyesno("File already exists", "Do you want to overwrite?", **kwargs)
    )


#: Tk-style filter spec: ``[("PDF files", "*.pdf"), ("All files", "*.*")]``.
FileFilter = Sequence[tuple[str, str]]


class FileOpenSaveDialog:
    """A small helper class for picking files to open or save."""

    def __init__(
        self,
        parent_ui: Any,
        file_filter: FileFilter | None = None,
    ) -> None:
        """Construct the dialog.

        :param parent_ui: the parent widget; passed to ``filedialog`` via
            ``parent=``. May be ``None`` for headless / scripted contexts.
        :param file_filter: optional list of ``(label, pattern)`` tuples.
        """
        self._parent = parent_ui
        # Defensive copy so callers can mutate their own lists freely.
        self._file_filter: list[tuple[str, str]] | None = (
            list(file_filter) if file_filter else None
        )

    # --- open ------------------------------------------------------------

    def open_file(self) -> str | None:
        """Prompt the user and return the chosen file path, or ``None``."""
        kwargs: dict[str, Any] = {}
        if self._parent is not None:
            kwargs["parent"] = self._parent
        if self._file_filter is not None:
            kwargs["filetypes"] = list(self._file_filter)
        impl = _open_impl if _open_impl is not None else _default_open
        result = impl(**kwargs)
        # ``askopenfilename`` returns "" on cancel; mirror Java's ``null``.
        return result or None

    # --- save bytes ------------------------------------------------------

    def save_file(self, data: bytes, extension: str | None) -> bool:
        """Save ``data`` to a user-selected file. Returns ``True`` on save."""
        chosen = self._ask_save_path()
        if not chosen:
            return False
        filename = self._get_target_filename(chosen, extension)
        if filename is None:
            return False
        Path(filename).write_bytes(data)
        return True

    # --- save document ---------------------------------------------------

    def save_document(self, document: Any, extension: str) -> bool:
        """Save ``document`` to a user-selected ``.pdf`` (or other) file.

        Mirrors the upstream call sequence:
        ``setAllSecurityToBeRemoved(true)`` followed by ``save(filename)``.
        """
        chosen = self._ask_save_path()
        if not chosen:
            return False
        filename = self._get_target_filename(chosen, extension)
        if filename is None:
            return False
        document.set_all_security_to_be_removed(True)
        document.save(filename)
        return True

    # --- approve / cancel selection -------------------------------------

    def approve_selection(
        self,
        selected_file: str | None,
        dialog_type: str = SAVE_DIALOG,
        confirm_overwrite: Callable[[str], bool] | None = None,
    ) -> str | None:
        """Validate a user-picked path before accepting it.

        Ports the upstream ``JFileChooser.approveSelection`` override: when
        the dialog is a save dialog and the chosen file already exists,
        ``confirm_overwrite`` is invoked. Returning ``False`` (or omitting
        the hook entirely) cancels the selection — equivalent to
        ``JFileChooser.cancelSelection``.

        :param selected_file: the path the user picked, or ``None`` /
            empty string when no file was chosen.
        :param dialog_type: :data:`SAVE_DIALOG` (default) or
            :data:`OPEN_DIALOG`. Only save dialogs prompt on overwrite,
            matching upstream behaviour.
        :param confirm_overwrite: optional ``(path) -> bool`` callback
            asking the user whether to overwrite an existing file. When
            ``None``, the selection is cancelled if the file exists.
        :return: the validated path, or ``None`` if the selection was
            cancelled (file missing or overwrite declined).
        """
        if not selected_file:
            return None
        if (
            dialog_type == SAVE_DIALOG
            and Path(selected_file).exists()
            and (confirm_overwrite is None or not confirm_overwrite(selected_file))
        ):
            return None
        return selected_file

    # --- internals -------------------------------------------------------

    def _get_target_filename(self, chosen: str, extension: str | None) -> str | None:
        """Upstream private ``getTargetFilename`` (PDFBOX-2941): the file
        name to write to, with ``.extension`` appended if it is missing. If
        appending it names an existing file, the user is asked whether to
        overwrite it; ``None`` when they decline."""
        if extension is None or chosen.endswith("." + extension):
            # name is unchanged, the save dialog has already asked if necessary
            return chosen
        filename = chosen + "." + extension
        if Path(filename).exists():
            kwargs: dict[str, Any] = {}
            if self._parent is not None:
                kwargs["parent"] = self._parent
            impl = (
                _confirm_overwrite_impl
                if _confirm_overwrite_impl is not None
                else _default_confirm_overwrite
            )
            if not impl(**kwargs):
                return None
        return filename

    def _ask_save_path(self) -> str | None:
        kwargs: dict[str, Any] = {}
        if self._parent is not None:
            kwargs["parent"] = self._parent
        if self._file_filter is not None:
            kwargs["filetypes"] = list(self._file_filter)
        impl = _save_impl if _save_impl is not None else _default_save
        result = impl(**kwargs)
        return result or None


def set_open_impl(impl: Callable[..., str] | None) -> None:
    """Install (or clear) the ``askopenfilename`` implementation."""
    global _open_impl
    _open_impl = impl


def set_save_impl(impl: Callable[..., str] | None) -> None:
    """Install (or clear) the ``asksaveasfilename`` implementation."""
    global _save_impl
    _save_impl = impl


def set_confirm_overwrite_impl(impl: Callable[..., bool] | None) -> None:
    """Install (or clear) the "File already exists" confirmation."""
    global _confirm_overwrite_impl
    _confirm_overwrite_impl = impl
