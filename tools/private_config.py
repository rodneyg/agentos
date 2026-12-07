"""Load optional machine-private settings without committing them."""
import json, os
from pathlib import Path

def load_private_config(code_root=None):
    root=Path(code_root or os.environ.get('AQ_ROOT') or Path(__file__).resolve().parents[1])
    path=Path(os.environ.get('AQ_PRIVATE_CONFIG') or root/'config'/'private.local.json')
    try:
        value=json.loads(path.read_text(encoding='utf-8'))
        return value if isinstance(value,dict) else {}
    except (OSError,ValueError):
        return {}
