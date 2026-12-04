"""Coded agents and apps: bring-your-own code deployed to Azure Container Apps (plan Phase 2).

Everything here is behind CODED_APPS_ENABLED and is never imported by the canvas flow.
"""
import sys
from pathlib import Path

try:
    import agenthelix  # noqa: F401  -- helix.yaml parsing, validation and Dockerfile templates
except ImportError:
    # ponytail: a dev checkout imports the SDK from the repo, so the backend's lockfile and image (which
    # also run canvas agents) stay untouched. Package it into the image before coded apps run elsewhere.
    sys.path.append(str(Path(__file__).resolve().parents[6] / "sdk" / "agenthelix" / "src"))
