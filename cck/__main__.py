"""python3 -m cck, or this file run by its path (how R starts cck again)."""
import os
import sys

if not __package__:
    # Run by path: sys.path[0] is this folder; imports need the one above.
    sys.path[0] = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

from cck.cli import main

if __name__ == "__main__":
    sys.exit(main())
