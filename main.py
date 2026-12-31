"""Source checkout entry point. Installed command: v2x-gateway."""

import sys
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))
    from simulation.cli import main

    main()
