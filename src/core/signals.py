from enum import Enum

class Signals(Enum):
    """App-level events that widgets send to Application.signal() (widgets/GuiApplication.py).

    This is how the screens talk to the application without knowing about each other:
    a widget calls `self.sendSignal(Signals.X)` and Application decides what to show next.
    Add a new member here, then handle it in the `match` statement in Application.signal().
    """
    GO_TO_START_UP = 2      # ExplorerWidget "Start Up" button -> back to the start-up screen (settings), not auto-skipped
    START_UP_SUCCESS = 1    # StartUpWidget has (or just got) a bot token + chat id -> open the explorer
