"""
Config directory management for SG_FastCom.

SG_API can rely on a default config folder, while users can override it by calling
`SG_FastCom.set_default_config_dir(...)` early in their program.
"""

from __future__ import annotations

import os
from typing import Optional

_default_config_dir: Optional[str] = None


def set_default_config_dir(path: Optional[str]):
    global _default_config_dir
    _default_config_dir = path


def get_default_config_dir() -> Optional[str]:
    return _default_config_dir


def get_repo_default_config_dir() -> str:
    # Repo default: SG_API/configs/FastCom
    repo_root = os.path.dirname(os.path.dirname(__file__))
    return os.path.join(repo_root, "SG_API", "configs", "FastCom")

