"""
Thin Python facade over ``_sgfastcom`` (C++ DevicesWriter/Reader).

Packing/unpacking and device_info stay in Python; SHM hot path is C++.
"""

from __future__ import annotations

import json
import struct
import time
from typing import Any, Dict, List, Optional

from ._sgfastcom_cpp_libs import _sgfastcom as native

from .fastcom_config_generator import FastComConfigGenerator, VariableInfo
from .fastcom_devices_common import homogeneous_shm_array, pack_variable_payload, reshape_data
from .SG_logger import sg_logger

# Match C++ Liveness::kCheckIntervalSeconds. Refresh the cached dead flag this often.
_WRITER_DEAD_CHECK_INTERVAL_S = 0.2


def _load_variable_infos(full_config_path: str) -> Dict[str, VariableInfo]:
    with open(full_config_path, "r", encoding="utf-8") as f:
        full = json.load(f)
    out: Dict[str, VariableInfo] = {}
    for var in full.get("variables", []):
        info = VariableInfo(
            name=var["name"],
            data_size=int(var["data_size"]),
            version1_offset=int(var["version1_offset"]),
            timestamp_offset=int(var["timestamp_offset"]),
            data_offset=int(var["data_offset"]),
            version2_offset=int(var["version2_offset"]),
            format=var.get("format"),
            shape=var.get("shape"),
        )
        out[info.name] = info
    return out


def _load_full_meta(full_config_path: str) -> Dict[str, Any]:
    with open(full_config_path, "r", encoding="utf-8") as f:
        return json.load(f)


class FastComDevicesWriter:
    def __init__(
        self,
        config_json_path: str,
        *,
        config_path_verify_interval_seconds: Optional[float] = 1.0,
        config_path_verify_stride_frames: int = 128,
    ):
        del config_path_verify_interval_seconds, config_path_verify_stride_frames  # C++ owns verify
        self.config_json_path = config_json_path
        self.full_config_path = config_json_path.replace(".json", "_full.json")
        # Python expands device_info_dataclass; open C++ on the full file (no C++ regenerate).
        FastComConfigGenerator(self.config_json_path).export_full_config(self.full_config_path)
        meta = _load_full_meta(self.full_config_path)
        self._vars = _load_variable_infos(self.full_config_path)
        self.max_devices = int(meta.get("max_devices", 1))
        self._impl = native.DevicesWriter(self.full_config_path)
        self._device_id_to_slot: Dict[int, int] = {}
        self._slot_to_device_id: Dict[int, int] = {}
        self._write_versions: Dict[str, int] = {}
        self._frame_started = False
        self._peer_reader: Optional[FastComDevicesReader] = None

    @property
    def writer(self):
        """Compatibility shim for code that touches ``.writer.base_variables`` / ``shm_name``."""
        return self

    @property
    def base_variables(self) -> Dict[str, VariableInfo]:
        return self._vars

    @property
    def shm_name(self) -> str:
        return self._impl.shm_name()

    @property
    def shm(self):
        """Compatibility: old Python writer exposed the SharedMemory object."""
        return self._impl if self._impl.is_open() else None

    @property
    def writer_appears_dead(self) -> bool:
        return False

    def register_device(self, device_id: int) -> int:
        slot = self._impl.register_device(device_id)
        self._device_id_to_slot[device_id] = slot
        self._slot_to_device_id[slot] = device_id
        return slot

    def unregister_device(self, device_id: int) -> None:
        slot = self._device_id_to_slot.get(device_id)
        self._impl.unregister_device(device_id)
        self._device_id_to_slot.pop(device_id, None)
        if slot is not None:
            self._slot_to_device_id.pop(slot, None)

    def get_slot_index(self, device_id: int) -> Optional[int]:
        return self._device_id_to_slot.get(device_id)

    def get_device_id_from_slot(self, slot_index: int) -> Optional[int]:
        return self._slot_to_device_id.get(slot_index)

    def get_active_device_ids(self) -> List[int]:
        return list(self._device_id_to_slot.keys())

    def get_num_active_devices(self) -> int:
        return len(self._device_id_to_slot)

    def start_frame(self) -> None:
        self._impl.start_frame()
        self._frame_started = True

    def _validate_write(self, variable_name: str, data: bytes) -> VariableInfo:
        var = self._vars.get(variable_name)
        if var is None:
            raise ValueError(
                f"Variable '{variable_name}' not found in config. "
                f"Available variables: {list(self._vars.keys())}"
            )
        if len(data) != var.data_size:
            raise ValueError(
                f"Data size mismatch for variable '{variable_name}': "
                f"expected {var.data_size} bytes, got {len(data)} bytes"
            )
        return var

    def write_bytes(self, variable_name: str, data: bytes, device_id: int, slot_index: Optional[int] = None) -> None:
        del slot_index
        self._validate_write(variable_name, data)
        # C++ stamps variable versions from global_version_; readers reject v1==0.
        # Pure Python increments per-variable without start_frame — match that UX.
        if not self._frame_started:
            self.start_frame()
        self._impl.write_bytes(variable_name, data, device_id)
        self._write_versions[variable_name] = self._write_versions.get(variable_name, 0) + 1

    def _write_shm_array(self, variable_name: str, arr, device_id: int) -> None:
        if not self._frame_started:
            self.start_frame()
        write_ptr = getattr(self._impl, "write_ptr", None)
        if write_ptr is None:
            self._impl.write_bytes(variable_name, arr.tobytes(), device_id)
        else:
            write_ptr(variable_name, int(arr.ctypes.data), int(arr.nbytes), device_id)
        self._write_versions[variable_name] = self._write_versions.get(variable_name, 0) + 1

    def write(self, variable_name: str, data, device_id: int, timeout_ms: int = 1000) -> None:
        del timeout_ms
        var = self._vars.get(variable_name)
        if var is None:
            raise ValueError(f"Variable '{variable_name}' not found in config")
        arr = homogeneous_shm_array(var, data)
        if arr is not None and arr.nbytes == var.data_size:
            self._write_shm_array(variable_name, arr, device_id)
            return
        packed = pack_variable_payload(var, data)
        self.write_bytes(variable_name, packed, device_id)

    def write_device_info(self, device_info, device_id: int) -> None:
        from SG_API.SG_transcode import device_info_to_bytes

        if "device_info" not in self._vars:
            raise ValueError("device_info not found in config.")
        self.write_bytes("device_info", device_info_to_bytes(device_info), device_id)

    def _ensure_peer_reader(self) -> "FastComDevicesReader":
        if self._peer_reader is None:
            self._peer_reader = FastComDevicesReader(self.shm_name, block_wait_for_writer=False)
        return self._peer_reader

    def read_bytes(
        self, variable_name: str, device_id: int, timeout_ms: int = 1000, max_retries: int = 10
    ) -> Optional[bytes]:
        if variable_name not in self._vars:
            raise ValueError(
                f"Variable '{variable_name}' not found in config. "
                f"Available variables: {list(self._vars.keys())}"
            )
        if device_id not in self._device_id_to_slot:
            raise ValueError(f"Device ID {device_id} is not registered")
        return self._ensure_peer_reader().read_bytes(variable_name, device_id, timeout_ms, max_retries)

    def read(self, variable_name: str, device_id: int, timeout_ms: int = 1000, max_retries: int = 10):
        if variable_name not in self._vars:
            raise ValueError(
                f"Variable '{variable_name}' not found in config. "
                f"Available variables: {list(self._vars.keys())}"
            )
        var = self._vars[variable_name]
        if not var.format:
            raise ValueError(
                f"Variable '{variable_name}' does not have a 'format' specified in config. "
                f"Use read_bytes() for raw bytes, or add 'format' to config for typed operations."
            )
        if device_id not in self._device_id_to_slot:
            raise ValueError(f"Device ID {device_id} is not registered")
        return self._ensure_peer_reader().read(variable_name, device_id, timeout_ms, max_retries)

    def read_device_info(self, device_id: int):
        from SG_API.SG_transcode import bytes_to_device_info

        data = self.read_bytes("device_info", device_id)
        if data is None:
            return None
        return bytes_to_device_info(data)

    def get_variable_version(self, variable_name: str) -> Optional[int]:
        """Compatibility for tests/callers of ``.writer.get_variable_version`` (write-count shim)."""
        v = self._write_versions.get(variable_name)
        return v if v else None

    def close(self) -> None:
        self.cleanup()

    def cleanup(self) -> None:
        self._peer_reader = None
        self._impl.close()

    def destroy(self) -> None:
        self.cleanup()


class FastComDevicesReader:
    def __init__(
        self,
        shm_name: str,
        block_wait_for_writer: bool = False,
        wait_timeout_seconds: Optional[float] = None,
    ):
        # Always soft-open in C++ so we do not hold the GIL for up to 60s.
        # Blocking wait (with timeout) is done here in Python.
        self._impl = native.DevicesReader(shm_name, False)
        self._vars: Dict[str, VariableInfo] = {}
        self.max_devices = 0
        self._writer_appears_dead_cached = False
        self._writer_appears_dead_checked_at: Optional[float] = None
        if block_wait_for_writer:
            timeout = 60.0 if wait_timeout_seconds is None else float(wait_timeout_seconds)
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                if self._impl.try_connect(False):
                    break
                time.sleep(0.05)
            else:
                raise RuntimeError(
                    f"Shared memory '{shm_name}' not found after waiting {timeout} seconds. "
                    "Make sure writer is running."
                )
        self._try_load_vars()

    def _try_load_vars(self) -> None:
        if not self._impl.try_connect(False):
            return
        path = self._impl.config_json_path()
        if not path:
            return
        try:
            meta = _load_full_meta(path)
            self._vars = _load_variable_infos(path)
            self.max_devices = int(meta.get("max_devices", 0))
        except Exception as e:
            sg_logger.log(f"native reader: failed to load layout from {path}: {e}", level=sg_logger.WARNING)

    @property
    def is_open(self) -> bool:
        return bool(self._impl.try_connect(False))

    @property
    def config_json_path(self) -> str:
        if not self.try_connect(False):
            return ""
        return self._impl.config_json_path() or ""

    def refresh_registry(self) -> None:
        """Compatibility: registry is read live from SHM on get_active_device_ids()."""
        self.try_connect(False)

    @property
    def reader(self):
        """Compatibility shim for ``.reader.base_variables`` (self)."""
        return self

    @property
    def base_variables(self) -> Dict[str, VariableInfo]:
        if not self._vars:
            self._try_load_vars()
        return self._vars

    @property
    def writer_appears_dead(self) -> bool:
        now = time.monotonic()
        checked_at = self._writer_appears_dead_checked_at
        if checked_at is not None and (now - checked_at) < _WRITER_DEAD_CHECK_INTERVAL_S:
            return self._writer_appears_dead_cached
        self._writer_appears_dead_cached = bool(self._impl.writer_appears_dead())
        self._writer_appears_dead_checked_at = now
        return self._writer_appears_dead_cached

    def try_connect(self, wait: bool = False) -> bool:
        ok = bool(self._impl.try_connect(wait))
        if ok and not self._vars:
            self._try_load_vars()
        return ok

    def get_max_devices(self) -> int:
        if not self.try_connect(False):
            return 0
        n = int(self._impl.get_max_devices())
        if n > 0:
            self.max_devices = n
            return n
        return int(self.max_devices)

    def get_active_device_ids(self) -> List[int]:
        return [int(x) for x in self._impl.get_active_device_ids()]

    @property
    def _device_id_to_slot(self) -> Dict[int, int]:
        """Compatibility: old Python reader kept a local device→slot map."""
        out: Dict[int, int] = {}
        if not self.try_connect(False):
            return out
        for device_id in self.get_active_device_ids():
            slot = self.get_slot_index(device_id)
            if slot is not None:
                out[device_id] = slot
        return out

    def unregister_device(self, device_id: int) -> None:
        """Reader does not own slots (the tracking writer does)."""
        return None

    def get_num_active_devices(self) -> int:
        return int(self._impl.get_num_active_devices())

    def get_slot_index(self, device_id: int) -> Optional[int]:
        slot = int(self._impl.get_slot_index(device_id))
        return None if slot < 0 else slot

    def get_device_id_from_slot(self, slot_index: int) -> Optional[int]:
        for device_id in self.get_active_device_ids():
            if self.get_slot_index(device_id) == slot_index:
                return device_id
        return None

    def read_bytes(
        self, variable_name: str, device_id: int, timeout_ms: int = 1000, max_retries: int = 10
    ) -> Optional[bytes]:
        del timeout_ms
        if not self.try_connect(False):
            return None
        if self._vars and variable_name not in self._vars:
            raise ValueError(
                f"Variable '{variable_name}' not found in config. "
                f"Available variables: {list(self._vars.keys())}"
            )
        raw = self._impl.read_bytes(device_id, variable_name, max_retries)
        if raw is None or len(raw) == 0:
            return None
        return bytes(raw)

    def read(
        self, variable_name: str, device_id: int, timeout_ms: int = 1000, max_retries: int = 10
    ):
        raw = self.read_bytes(variable_name, device_id, timeout_ms, max_retries)
        if raw is None:
            return None
        # Prefer format from cached vars; fall back to homogeneous float/int heuristics via struct.
        var = self._vars.get(variable_name)
        if var is None or not var.format:
            # Best-effort: 4-byte elements
            n = len(raw) // 4
            try:
                return list(struct.unpack(f"{n}f", raw))
            except struct.error:
                return list(struct.unpack(f"{n}i", raw))
        flat = list(struct.unpack(var.format, raw))
        if len(flat) == 1 and not var.shape:
            return flat[0]
        if var.shape:
            return reshape_data(flat, var.shape)
        return flat

    def read_2d(self, variable_name: str, device_id: int, timeout_ms: int = 1000, max_retries: int = 10):
        if not self._vars:
            self._try_load_vars()
        var = self._vars.get(variable_name)
        if var is None or not var.shape or len(var.shape) != 2:
            shape = None if var is None else var.shape
            raise ValueError(
                f"Variable '{variable_name}' is not 2D-shaped (shape={shape}). "
                f"Use read() or read_3d() as appropriate."
            )
        return self.read(variable_name, device_id, timeout_ms, max_retries)

    def read_3d(self, variable_name: str, device_id: int, timeout_ms: int = 1000, max_retries: int = 10):
        if not self._vars:
            self._try_load_vars()
        var = self._vars.get(variable_name)
        if var is None or not var.shape or len(var.shape) != 3:
            shape = None if var is None else var.shape
            raise ValueError(
                f"Variable '{variable_name}' is not 3D-shaped (shape={shape}). "
                f"Use read() or read_2d() as appropriate."
            )
        return self.read(variable_name, device_id, timeout_ms, max_retries)

    def read_device_info(self, device_id: int):
        from SG_API.SG_transcode import bytes_to_device_info

        data = self.read_bytes("device_info", device_id)
        if data is None:
            return None
        return bytes_to_device_info(data)

    def close(self) -> None:
        self.cleanup()

    def cleanup(self) -> None:
        pass


__all__ = ["FastComDevicesWriter", "FastComDevicesReader"]
