"""extractor/ (or PYFAC_EXTRACTOR) provides the node agent, the orchestrator and the fakes."""

import os
import sys
from pathlib import Path

EXTRACTOR = Path(os.environ.get("PYFAC_EXTRACTOR") or Path(__file__).resolve().parents[1] / "extractor")
sys.path.insert(0, str(EXTRACTOR))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
