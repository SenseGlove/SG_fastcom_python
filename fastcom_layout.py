"""
Fixed layout constants for FastCom shared memory (Python ↔ C++ compatible).

The buffer begins with a zero-padded UTF-8 path to the full config JSON used by the writer,
followed by the existing 24-byte control header and device registry.
"""

# Reserve enough space for very long paths (UNC, deep trees, future-proofing).
CONFIG_PATH_SHM_BYTES = 4096

# global_version (u32) | timestamp_us (u64) | num_variables (u32) | max_devices (u32) |
# num_active_devices (u32) | then registry[]
HEADER_CONTROL_BYTES = 24

__all__ = ["CONFIG_PATH_SHM_BYTES", "HEADER_CONTROL_BYTES"]
