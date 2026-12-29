"""
Shared helpers for FastComDevicesReader / FastComDevicesWriter (slot math, reads, shapes).
"""

from __future__ import annotations

import re
import struct
from typing import Any, Dict, List, Optional, Tuple

__all__ = [
    "STRUCT_U32",
    "STRUCT_U64",
    "calculate_slot_offsets",
    "calculate_slot_timestamp_offset",
    "flatten_data_for_shape",
    "get_cached_struct",
    "is_already_flat",
    "pack_variable_payload",
    "parse_homogeneous_format",
    "try_pack_homogeneous",
    "homogeneous_shm_array",
    "reshape_data",
    "read_with_version_check",
    "load_registry_from_buf",
    "is_nested_sequence",
    "pack_type_error_message",
]

# Reused every frame for seqlock version / timestamp writes.
STRUCT_U32 = struct.Struct("I")
STRUCT_U64 = struct.Struct("Q")
_struct_cache: Dict[str, struct.Struct] = {"I": STRUCT_U32, "Q": STRUCT_U64}


def get_cached_struct(fmt: str) -> struct.Struct:
    s = _struct_cache.get(fmt)
    if s is None:
        s = struct.Struct(fmt)
        _struct_cache[fmt] = s
    return s

_FORMAT_TYPE_NAME = {
    "f": "float",
    "d": "float",
    "e": "float",
    "b": "int",
    "B": "int",
    "h": "int",
    "H": "int",
    "i": "int",
    "I": "int",
    "l": "int",
    "L": "int",
    "q": "int",
    "Q": "int",
    "n": "int",
    "N": "int",
    "P": "int",
    "?": "bool",
    "s": "bytes",
    "c": "bytes",
}

# Native-endian dtypes matching struct format chars (no endian prefix).
_FORMAT_TO_DTYPE = {
    "f": "float32",
    "d": "float64",
    "b": "int8",
    "B": "uint8",
    "h": "int16",
    "H": "uint16",
    "i": "int32",
    "I": "uint32",
    "q": "int64",
    "Q": "uint64",
    "?": "bool",
}

_HOMOGENEOUS_FORMAT_RE = re.compile(r"^(\d+)([fdIbBhHqQ?])$")
_homogeneous_format_cache: Dict[str, Optional[Tuple[int, str]]] = {}


def parse_homogeneous_format(fmt: str) -> Optional[Tuple[int, str]]:
    """Return (element_count, numpy_dtype_name) for ``Nf``-style formats, else None. Cached per fmt."""
    if fmt in _homogeneous_format_cache:
        return _homogeneous_format_cache[fmt]
    match = _HOMOGENEOUS_FORMAT_RE.match(fmt)
    if not match:
        _homogeneous_format_cache[fmt] = None
        return None
    dtype_name = _FORMAT_TO_DTYPE.get(match.group(2))
    if dtype_name is None:
        _homogeneous_format_cache[fmt] = None
        return None
    spec = (int(match.group(1)), dtype_name)
    _homogeneous_format_cache[fmt] = spec
    return spec


def calculate_slot_offsets(
    slot_index: int, base_offsets: Tuple[int, int, int], size_per_device: int
) -> Tuple[int, int, int]:
    base_version1, base_data, base_version2 = base_offsets
    slot_offset = (slot_index * size_per_device) if slot_index > 0 else 0
    return (base_version1 + slot_offset, base_data + slot_offset, base_version2 + slot_offset)


def calculate_slot_timestamp_offset(slot_index: int, base_timestamp_offset: int, size_per_device: int) -> int:
    slot_offset = (slot_index * size_per_device) if slot_index > 0 else 0
    return base_timestamp_offset + slot_offset


def pack_type_error_message(variable_name: str, fmt: str, data: Any) -> str:
    """Clear message when struct.pack fails due to wrong element types/count."""
    match = re.match(r"^(\d*)([a-zA-Z?])$", fmt)
    if match:
        count_str, type_char = match.groups()
        expected_type = _FORMAT_TYPE_NAME.get(type_char, type_char)
        size = int(count_str) if count_str else 1
    else:
        expected_type = fmt
        size = "?"

    if isinstance(data, (list, tuple)):
        got = list(data)
    else:
        got = data

    return f"writer expected [{expected_type}], size {size}, got {got} for variable '{variable_name}' (format '{fmt}')"


def is_nested_sequence(obj: Any) -> bool:
    if isinstance(obj, (str, bytes, bytearray)):
        return False
    try:
        import numpy as np

        if isinstance(obj, np.ndarray):
            return obj.ndim > 0
    except ImportError:
        pass
    return isinstance(obj, (list, tuple))


def is_already_flat(data: Any) -> bool:
    """True if ``data`` is a 1D sequence of scalars (no nested list/tuple/ndarray elements)."""
    try:
        import numpy as np

        if isinstance(data, np.ndarray):
            return data.ndim <= 1 and data.dtype != object
    except ImportError:
        pass
    if not isinstance(data, (list, tuple)):
        return True
    if not data:
        return True
    return not is_nested_sequence(data[0])


def try_pack_homogeneous(
    data: Any,
    fmt: str,
    *,
    count: Optional[int] = None,
    dtype_name: Optional[str] = None,
) -> Optional[bytes]:
    """
    Pack contiguous numpy arrays for simple ``Nf``-style formats via ``tobytes``.

    For Python list/tuple inputs this returns None — callers should use cached
    ``struct.Struct.pack`` instead (numpy asarray+tobytes is slower for lists).
    """
    try:
        import numpy as np
    except ImportError:
        return None
    if not isinstance(data, np.ndarray):
        return None
    if count is None or dtype_name is None:
        spec = parse_homogeneous_format(fmt)
        if spec is None:
            return None
        count, dtype_name = spec
    try:
        if data.dtype == object:
            return None
        arr = data if data.dtype == np.dtype(dtype_name) else data.astype(dtype_name, copy=False)
        flat = np.ascontiguousarray(arr).ravel()
        if flat.size != count:
            return None
        return flat.tobytes()
    except (TypeError, ValueError):
        return None


def homogeneous_shm_array(var: Any, data: Any):
    """Contiguous SHM-dtype ndarray for ``Nf``-style formats, else None."""
    count = var.homogeneous_count
    dtype_name = var.homogeneous_dtype
    if count is None or dtype_name is None:
        return None
    try:
        import numpy as np
    except ImportError:
        return None
    try:
        arr = np.ascontiguousarray(data, dtype=dtype_name)
    except (TypeError, ValueError):
        return None
    if arr.size != count:
        return None
    return arr


def pack_variable_payload(var: Any, data: Any) -> bytes:
    """
    Pack ``data`` for a VariableInfo-like object (``format``, ``shape``,
    ``homogeneous_count``, ``pack_struct``). Prefer struct.pack for lists;
    numpy tobytes only for ndarrays.
    """
    if not var.format:
        raise ValueError(f"Variable '{var.name}' has no format")

    packed = try_pack_homogeneous(
        data,
        var.format,
        count=var.homogeneous_count,
        dtype_name=var.homogeneous_dtype,
    )
    if packed is not None:
        return packed

    if var.shape and not is_already_flat(data):
        data = flatten_data_for_shape(data, var.shape)
    else:
        try:
            import numpy as np

            if isinstance(data, np.ndarray):
                data = data.ravel().tolist()
        except ImportError:
            pass

    expected = var.homogeneous_count
    if expected is not None and isinstance(data, (list, tuple)) and len(data) != expected:
        raise ValueError(
            f"Data count mismatch for variable '{var.name}': expected {expected} items, got {len(data)}"
        )

    packer = var.pack_struct or get_cached_struct(var.format)
    try:
        if isinstance(data, (list, tuple)):
            return packer.pack(*data)
        return packer.pack(data)
    except struct.error as e:
        raise ValueError(pack_type_error_message(var.name, var.format, data)) from e


def flatten_data_for_shape(data: Any, var_shape: Optional[List[int]] = None) -> List[Any]:
    """
    Flatten nested list/tuple/ndarray trees into a 1D list for packing.
    ``var_shape`` is accepted for API compatibility; packing size comes from the format string.
    """
    if is_already_flat(data):
        try:
            import numpy as np

            if isinstance(data, np.ndarray):
                return data.ravel().tolist()
        except ImportError:
            pass
        return list(data) if isinstance(data, (list, tuple)) else [data]

    try:
        import numpy as np

        arr = np.asarray(data)
        if arr.dtype != object and arr.ndim > 0:
            return arr.ravel().tolist()
    except (ImportError, TypeError, ValueError):
        np = None

    def _flatten(obj: Any) -> List[Any]:
        if np is not None and isinstance(obj, np.ndarray):
            if obj.dtype != object:
                return obj.ravel().tolist()
            obj = obj.tolist()
        if is_nested_sequence(obj):
            out: List[Any] = []
            for item in obj:
                out.extend(_flatten(item))
            return out
        return [obj]

    return _flatten(data)


def reshape_data(flat_data: List[Any], shape: List[int]) -> List[Any]:
    if len(shape) == 1:
        return flat_data
    result = []
    chunk_size = len(flat_data) // shape[0]
    for i in range(shape[0]):
        chunk = flat_data[i * chunk_size : (i + 1) * chunk_size]
        if len(shape) > 2:
            result.append(reshape_data(chunk, shape[1:]))
        else:
            result.append(chunk)
    return result


def read_with_version_check(
    buf: Any,
    version1_offset: int,
    data_offset: int,
    version2_offset: int,
    data_size: int,
    max_retries: int,
) -> Optional[bytes]:
    for _ in range(max_retries):
        version1 = struct.unpack_from("I", buf, version1_offset)[0]
        if version1 == 0:
            return None
        data = bytes(buf[data_offset : data_offset + data_size])
        version2 = struct.unpack_from("I", buf, version2_offset)[0]
        if version1 == version2:
            return data
    return None


def load_registry_from_buf(
    buf: Any, registry_offset: int, max_devices: int
) -> Tuple[Dict[int, int], Dict[int, int]]:
    device_id_to_slot: Dict[int, int] = {}
    slot_to_device_id: Dict[int, int] = {}
    if buf is None:
        return device_id_to_slot, slot_to_device_id
    for slot in range(max_devices):
        device_id = struct.unpack_from("I", buf, registry_offset + slot * 4)[0]
        if device_id != 0:
            device_id_to_slot[device_id] = slot
            slot_to_device_id[slot] = device_id
    return device_id_to_slot, slot_to_device_id
