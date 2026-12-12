#!/usr/bin/env python3
"""GUI-Einstiegspunkt fuer willhaben-dealbot (Doppelklick / PyInstaller --windowed).

Der Crash-Handler wird VOR allen anderen Imports installiert, damit auch
ein Absturz waehrend des Importierens (z. B. fehlendes tzdata) im Log landet.
"""
from willhaben_dealbot.crashlog import install_crash_handler

install_crash_handler()

from willhaben_dealbot.gui import main

if __name__ == "__main__":
    main()
