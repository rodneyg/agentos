#!/usr/bin/env python3
"""Daily refresh of ~/agent-queue/agents/CAPABILITIES.md and capabilities.json."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import capabilities
if __name__ == "__main__":
    sys.exit(capabilities.main(sys.argv[1:]))
