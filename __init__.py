"""
SG_FastCom

Python facade over C++ FastCom (``_sgfastcom`` pybind module).
Config generation / packing stay in Python; SHM hot path is C++ only.
"""

from .fastcom_config_generator import FastComConfigGenerator, VariableInfo
from .fastcom_layout import CONFIG_PATH_SHM_BYTES, HEADER_CONTROL_BYTES
from .config_locator import set_default_config_dir, get_default_config_dir, get_repo_default_config_dir
from .config_from_dataclass import generate_variable_config_from_dataclass

try:
    from ._sgfastcom_cpp_libs import _sgfastcom as _native  # noqa: F401
except ImportError as e:
    raise ImportError(
        "SG_FastCom requires `_sgfastcom_cpp_libs/_sgfastcom` "
        "(build fastcom with FASTCOM_BUILD_PYTHON=ON, target `_sgfastcom`)."
    ) from e


from .fastcom_native_facade import FastComDevicesWriter, FastComDevicesReader

__all__ = [
    "FastComDevicesWriter",
    "FastComDevicesReader",
    "FastComConfigGenerator",
    "VariableInfo",
    "CONFIG_PATH_SHM_BYTES",
    "HEADER_CONTROL_BYTES",
    "set_default_config_dir",
    "get_default_config_dir",
    "get_repo_default_config_dir",
    "generate_variable_config_from_dataclass",
]
