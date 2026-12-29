"""
FastCom configuration generator.

Generates full config files with calculated offsets from base config files.
Shared memory starts with a fixed UTF-8 path slot for the full config JSON, then the control
header and registry, then per-variable blocks. Per-variable layout is C++-compatible:
    version1 (u32) | pad-to-8 | timestamp_us (u64, Unix epoch μs) | data (aligned) | version2 (u32)
"""

import json
import os
from typing import Dict, Any, Optional, List
from dataclasses import dataclass, field

from .fastcom_layout import CONFIG_PATH_SHM_BYTES, HEADER_CONTROL_BYTES


@dataclass
class VariableInfo:
    """Information about a variable."""

    name: str
    data_size: int
    version1_offset: int
    timestamp_offset: int
    data_offset: int
    version2_offset: int
    format: Optional[str] = None
    shape: Optional[List[int]] = None
    # Filled in __post_init__ from format (e.g. "40f" -> 40, "float32"). Avoids per-frame regex.
    homogeneous_count: Optional[int] = field(default=None, compare=False, repr=False)
    homogeneous_dtype: Optional[str] = field(default=None, compare=False, repr=False)
    pack_struct: Optional[Any] = field(default=None, compare=False, repr=False, init=False)

    def __post_init__(self):
        if self.format:
            from .fastcom_devices_common import get_cached_struct, parse_homogeneous_format

            self.pack_struct = get_cached_struct(self.format)
            if self.homogeneous_count is None:
                spec = parse_homogeneous_format(self.format)
                if spec is not None:
                    self.homogeneous_count, self.homogeneous_dtype = spec


class FastComConfigGenerator:
    """
    Generates full FastCom shared memory config files with calculated offsets.
    """

    def __init__(self, base_config_path: str):
        with open(base_config_path, "r") as f:
            self.config = json.load(f)

        self.shm_name = self.config["shm_name"]
        self.max_devices = self.config.get("max_devices", 1)

        # Path slot (UTF-8, zero-padded) then legacy 24-byte control header; then registry.
        HEADER_SIZE = CONFIG_PATH_SHM_BYTES + HEADER_CONTROL_BYTES
        REGISTRY_SIZE = self.max_devices * 4
        self.header_size = HEADER_SIZE

        # Auto-generate device_info if device_info_dataclass is specified
        if "device_info_dataclass" in self.config and "device_info" not in self.config:
            try:
                from .config_from_dataclass import generate_variable_config_from_dataclass

                dataclass_path = self.config["device_info_dataclass"]
                print(f"SG_Fastcom: Auto-generating device_info from {dataclass_path}...")
                self.config["device_info"] = generate_variable_config_from_dataclass(
                    dataclass_path, variable_name="device_info"
                )
                # print(
                #     f"  SG_Fastcom: Generated {len(self.config['device_info']['fields'])} fields, "
                #     f"total size: {self.config['device_info']['data_size']} bytes"
                # )
            except Exception as e:
                print(
                    f"SG_Fastcom: WARNING: Failed to auto-generate device_info from {self.config.get('device_info_dataclass')}: {e}"
                )
                print("SG_Fastcom: Falling back to manual device_info config if present.")

        variables_list = list(self.config["variables"])
        if "device_info" in self.config:
            device_info_config = self.config["device_info"].copy()
            device_info_config["name"] = "device_info"
            variables_list.insert(0, device_info_config)

        def align_up(value: int, alignment: int) -> int:
            return ((value + alignment - 1) // alignment) * alignment

        def infer_element_size(data_type: str) -> int:
            dt = (data_type or "").lower()
            if dt in ("uint8", "int8"):
                return 1
            if dt in ("uint16", "int16"):
                return 2
            if dt in ("uint32", "int32", "float32", "float"):
                return 4
            if dt in ("uint64", "int64", "float64", "double"):
                return 8
            return 4

        base_variables: Dict[str, VariableInfo] = {}
        base_offset = HEADER_SIZE + REGISTRY_SIZE

        for var_config in variables_list:
            name = var_config["name"]
            data_size = var_config["data_size"]
            data_type = var_config.get("data_type", "float32")
            element_size = infer_element_size(data_type)

            format_str = var_config.get("format")
            shape = var_config.get("shape")

            version1_offset = base_offset
            after_v1 = base_offset + 4
            timestamp_offset = align_up(after_v1, 8)
            after_ts = timestamp_offset + 8
            data_offset = align_up(after_ts, element_size)
            version2_offset = align_up(data_offset + data_size, 4)
            total_size = (version2_offset + 4) - base_offset

            base_variables[name] = VariableInfo(
                name=name,
                data_size=data_size,
                version1_offset=version1_offset,
                timestamp_offset=timestamp_offset,
                data_offset=data_offset,
                version2_offset=version2_offset,
                format=format_str,
                shape=shape,
            )

            base_offset += total_size

        self.base_variables = base_variables
        self.size_per_device = base_offset - (HEADER_SIZE + REGISTRY_SIZE)
        self.size_per_device = align_up(self.size_per_device, 8)
        self.total_size = HEADER_SIZE + REGISTRY_SIZE + (self.size_per_device * self.max_devices)

    def export_full_config(self, output_path: str):
        config = {
            "_comment": "AUTO-GENERATED FILE - DO NOT EDIT MANUALLY. "
            "Offsets are generated by FastComConfigGenerator.export_full_config().",
            "shm_name": self.shm_name,
            "header_size": self.header_size,
            "total_size": self.total_size,
            "max_devices": self.max_devices,
            "size_per_device": self.size_per_device,
            "header": {
                "config_path_offset": 0,
                "config_path_bytes": CONFIG_PATH_SHM_BYTES,
                "global_version_offset": CONFIG_PATH_SHM_BYTES + 0,
                "timestamp_us_offset": CONFIG_PATH_SHM_BYTES + 4,
                "num_variables_offset": CONFIG_PATH_SHM_BYTES + 12,
                "max_devices_offset": CONFIG_PATH_SHM_BYTES + 16,
                "num_active_devices_offset": CONFIG_PATH_SHM_BYTES + 20,
                "registry_offset": CONFIG_PATH_SHM_BYTES + 24,
            },
            "variables": [],
        }

        if "device_info" in self.config:
            config["device_info"] = self.config["device_info"]
        if "device_info_dataclass" in self.config:
            config["device_info_dataclass"] = self.config["device_info_dataclass"]

        for name, var in sorted(self.base_variables.items()):
            var_info: Dict[str, Any] = {
                "name": name,
                "data_size": var.data_size,
                "data_offset": var.data_offset,
                "version1_offset": var.version1_offset,
                "timestamp_offset": var.timestamp_offset,
                "version2_offset": var.version2_offset,
            }
            if var.format:
                var_info["format"] = var.format
            if var.shape:
                var_info["shape"] = var.shape
            config["variables"].append(var_info)

        with open(output_path, "w") as f:
            json.dump(config, f, indent=2)
            f.flush()
            os.fsync(f.fileno())

        print(f"SG_Fastcom: Configuration exported to {output_path}")

    def get_full_config(self) -> Dict[str, Any]:
        config = {
            "shm_name": self.shm_name,
            "header_size": self.header_size,
            "total_size": self.total_size,
            "max_devices": self.max_devices,
            "size_per_device": self.size_per_device,
            "header": {
                "config_path_offset": 0,
                "config_path_bytes": CONFIG_PATH_SHM_BYTES,
                "global_version_offset": CONFIG_PATH_SHM_BYTES + 0,
                "timestamp_us_offset": CONFIG_PATH_SHM_BYTES + 4,
                "num_variables_offset": CONFIG_PATH_SHM_BYTES + 12,
                "max_devices_offset": CONFIG_PATH_SHM_BYTES + 16,
                "num_active_devices_offset": CONFIG_PATH_SHM_BYTES + 20,
                "registry_offset": CONFIG_PATH_SHM_BYTES + 24,
            },
            "variables": [],
        }

        if "device_info" in self.config:
            config["device_info"] = self.config["device_info"]
        if "device_info_dataclass" in self.config:
            config["device_info_dataclass"] = self.config["device_info_dataclass"]

        for name, var in sorted(self.base_variables.items()):
            var_info: Dict[str, Any] = {
                "name": name,
                "data_size": var.data_size,
                "data_offset": var.data_offset,
                "version1_offset": var.version1_offset,
                "timestamp_offset": var.timestamp_offset,
                "version2_offset": var.version2_offset,
            }
            if var.format:
                var_info["format"] = var.format
            if var.shape:
                var_info["shape"] = var.shape
            config["variables"].append(var_info)

        return config


__all__ = ["FastComConfigGenerator", "VariableInfo"]

