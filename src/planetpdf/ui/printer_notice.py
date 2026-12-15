"""Windows: a bar at the top of the window when the PlanetPDF printer is paused by someone other
than its print service (printouts then wait in its queue with nothing saying why).

The bar never stops anyone: it isn't a dialog, PlanetPDF works as usual with it showing, and its
× closes it. **Resume** is offered only in a way this user can finish:

* ``"direct"``: Windows lets them manage the printer as they are: resumed at once, no prompt;
* ``"prompt"``: they are an administrator on a computer that isn't shared or run by an
  organization: Windows' Yes / No prompt, waited for in the background (No changes nothing);
* ``"ask"``: anyone else (a standard user, whose prompt would want someone else's password; every
  terminal server, Remote Desktop session, or managed computer): no button, no prompt, only whom
  to ask.
"""

from __future__ import annotations

import sys
import threading
from typing import TYPE_CHECKING

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QToolButton

if TYPE_CHECKING:
    from planetpdf.ui.main_window import MainWindow

FIRST_CHECK_MS = 30_000  # (after start: the print service may still be settling the printer)
CHECK_EVERY_MS = 5 * 60_000

PAUSED = "The PlanetPDF printer is paused: printouts sent to it wait in its queue."
ASK = " Ask whoever looks after this computer to resume it."


def way(can_manage, managed_reason, remote, can_elevate, refusal) -> str:
    """How this user may resume the printer: "direct", "prompt", or "ask" (each argument a
    callable, asked only when needed)."""
    if can_manage():
        return "direct"
    if managed_reason() or remote() or not can_elevate() or refusal():
        return "ask"
    return "prompt"


def _way() -> str:
    from planetpdf.core import managed
    from planetpdf.core import windows_elevate as E
    from planetpdf.core import windows_printer as W
    from planetpdf.ui import windows_shell

    def refusal() -> str:
        from planetpdf.core import update as U

        root = U.install_root()
        if root is None:  # (from source: nothing installed to run as administrator)
            return "not installed"
        try:
            return U.elevation_refusal(root)
        except Exception:  # noqa: BLE001 (can't be told: counted as open)
            return "unchecked"

    return way(W.can_manage, managed.reason, windows_shell.is_remote_session, E.can_elevate, refusal)


class _Done(QObject):
    finished = Signal(str)  # "" = resumed, "canceled", or what went wrong


class PrinterNotice(QFrame):
    """The bar (one per window). ``check()`` shows or hides it."""

    def __init__(self, window: MainWindow) -> None:
        super().__init__(window)
        self.window_ = window
        self.setObjectName("printerNotice")
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setStyleSheet("#printerNotice { background: #fff4ce; border: 1px solid #e0c060; }"
                           "#printerNotice QLabel { color: #3b3000; }")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 4, 4, 4)
        self.label = QLabel(PAUSED, self)
        self.label.setWordWrap(True)
        self.resume_button = QPushButton("Resume", self)
        self.resume_button.setToolTip("Resume the PlanetPDF printer")
        self.resume_button.clicked.connect(self.resume)
        self.never_button = QPushButton("Don't Tell Me Again", self)
        self.never_button.clicked.connect(self.never)
        close = QToolButton(self)
        close.setText("×")
        close.setAutoRaise(True)
        close.setToolTip("Close this bar")
        close.setAccessibleName("Close the printer notice")
        close.clicked.connect(self.dismiss)
        layout.addWidget(self.label, 1)
        layout.addWidget(self.resume_button)
        layout.addWidget(self.never_button)
        layout.addWidget(close)
        self.hide()
        self.dismissed = False  # (closed for this run)
        self.mode = ""
        self._busy = False
        self._done = _Done(self)
        self._done.finished.connect(self._resumed)
        self.timer = QTimer(self)
        self.timer.setInterval(CHECK_EVERY_MS)
        self.timer.timeout.connect(self.check)

    def start(self) -> None:
        if sys.platform != "win32":
            return
        QTimer.singleShot(FIRST_CHECK_MS, self.check)
        self.timer.start()

    # --- what to show ---------------------------------------------------------------------------

    def printer_paused(self) -> bool:
        """Paused, and not by the print service (it resumes its own pause); tests replace this."""
        from planetpdf.core import update as U
        from planetpdf.core import windows_printer as W

        if not W.paused() or W.paused_by_service():
            return False
        return not U.print_service_stopped()  # (that has its own message: updates.check_install_parts)

    def resume_way(self) -> str:
        """``way()`` for this user (tests replace this)."""
        return _way()

    def check(self) -> None:
        if self._busy:
            return
        if not self.printer_paused():
            self.hide()
            self.dismissed = False  # (paused again later: said again)
            return
        if self.dismissed or not self.window_.settings.printer_paused_notice or self.isVisible():
            return
        self.mode = self.resume_way()
        self.label.setText(PAUSED + (ASK if self.mode == "ask" else ""))
        self.resume_button.setVisible(self.mode != "ask")
        self.resume_button.setEnabled(True)
        self.show()
        from planetpdf.ui.accessibility import announce

        announce(self, PAUSED)

    # --- buttons -------------------------------------------------------------------------------

    def dismiss(self) -> None:
        self.dismissed = True
        self.hide()

    def never(self) -> None:
        self.window_.settings.printer_paused_notice = False
        self.window_.save_settings_now()
        self.dismiss()

    def resume(self) -> None:
        if self._busy or self.mode == "ask":
            return
        self._busy = True
        self.resume_button.setEnabled(False)
        if self.mode == "direct":
            self._done.finished.emit("" if self.resume_directly() else "Windows didn't resume it.")
            return
        self.label.setText("Waiting for Windows' administrator prompt… (PlanetPDF works as usual meanwhile.)")
        threading.Thread(target=self._prompt, daemon=True).start()

    def resume_directly(self) -> bool:
        from planetpdf.core import windows_printer as W

        return W.resume()

    def run_as_administrator(self) -> int:
        """Windows' administrator prompt, then ``--resume-printer`` (tests replace this)."""
        from planetpdf.core import update_helper as H
        from planetpdf.core import windows_elevate as E

        return E.run_elevated(H.resume_printer_command())

    def _prompt(self) -> None:
        """In the background thread: the prompt and the resuming step."""
        try:
            code = self.run_as_administrator()
            said = "" if code == 0 else "Windows didn't resume it."
        except Exception as exc:  # noqa: BLE001 (No at the prompt, or Windows couldn't start it)
            said = "canceled" if type(exc).__name__ == "ElevationCanceled" else \
                f"Windows couldn't start it as administrator ({exc})."
        self._done.finished.emit(said)

    def _resumed(self, said: str) -> None:
        self._busy = False
        if not said and not self.printer_paused():
            self.hide()
            self.window_.statusBar().showMessage("The PlanetPDF printer is resumed.", 8000)
            return
        why = "Windows' administrator prompt was canceled." if said == "canceled" else said
        self.label.setText(f"The PlanetPDF printer is still paused. {why or 'Windows didn’t resume it.'}")
        self.resume_button.setEnabled(True)


def attach(window: MainWindow) -> PrinterNotice:
    """Puts the bar above the document tabs of ``window`` and starts its checks."""
    notice = PrinterNotice(window)
    layout = window.centralWidget().layout()
    layout.insertWidget(0, notice)
    window.printer_notice = notice
    notice.start()
    return notice
