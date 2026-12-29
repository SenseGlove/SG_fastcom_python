# SG_FastCom (Python shared memory)

C++ `_sgfastcom` extensions live in `SG_FastCom/_sgfastcom_cpp_libs/` (built by fastcom CMake / `build_pybind_multi.py`).

SG_FastCom is the standalone Python shared-memory library intended to match the C++ FastCom layout and naming.

## FastCom (shared memory, Python ↔ C++)

Treat FastCom as a separate library inside this repo:

- **Python entrypoint**: this file (`SG_FastCom/README.md`)
- **C++ entrypoint**: `Rembrandt_CPP_SDK/SGFastCom/README.md`

Related:

- **C++ headers**: `Rembrandt_CPP_SDK/SGFastCom/include/*.hpp`
- **C++ examples**: `Rembrandt_CPP_SDK/SGFastCom/examples/`
- **C++ tests**: `Rembrandt_CPP_SDK/tests/fastcom/`
- **Python examples**: `internal/internal_dev_scripts/FastCom_*.py`

## Minimal build and test commands

From the repo root:

```powershell
pytest Tests_SG_API/test_shared_memory.py
pytest Tests_SG_API/test_bidirectional_shared_memory.py
pytest Tests_SG_API/test_rx_buffer.py
```

For the matching C++ FastCom tests and examples, see:

- `Rembrandt_CPP_SDK/SGFastCom/README.md`

## Run the C++ example (after build)

From the repo root:

```powershell
.\Rembrandt_CPP_SDK\build\examples\fastcom\Debug\fastcom-r1-usb-writer.exe
```

In another terminal:

```powershell
.\Rembrandt_CPP_SDK\build\examples\fastcom\Debug\fastcom-r1-usb-reader.exe
```

## What can you do with this?

This shared memory system allows **lock-free, low-latency data exchange** between processes (or languages). You can:

- **Write data from Python** and **read it from C++/Rust/any language** (and vice versa)
- **Share real-time data at >1000Hz** (angles, forces, positions)
- **Track freshness** using per-variable version numbers and timestamps
- **Define custom variables** by editing the JSON base config
- **Use a single writer + one or multiple readers** without explicit locks

## Logging and error retrieval (C++-style)

SG_FastCom uses an internal `sg_logger` by default (`SG_FastCom/SG_logger.py`).

- **Set a log callback** (receive messages outside the library):

```python
from SG_FastCom.SG_logger import sg_logger

def on_log(msg: str, level: int):
    print("FASTCOM_LOG", level, msg)

sg_logger.set_log_callback(on_log)
```

- **Retrieve last error**:

```python
from SG_FastCom.SG_logger import sg_logger

print(sg_logger.get_last_error())
```

## Config location (SG_API default + override)

- **Default configs used by SG_API** live in `SG_API/configs/FastCom/`.
- If you want to override where SG_API/your app loads configs from, do it **once at startup**:

```python
import SG_FastCom

SG_FastCom.set_default_config_dir("D:/my_project/fastcom_configs")
```

SG_API will then use that directory automatically. Enable FastCom with `SG_T.Config(use_fastcom=True)` on `SG_main.init()`.

## Multi-device API (recommended for multiple gloves / SG_API)

For **per-device slots**, registry, and the same layout as the C++ helpers `FastComDevicesWriter.hpp` / `FastComDevicesReader.hpp`, use the Python classes:

- **`FastComDevicesWriter`** — writer process: pass a **base** `*.json` path (generates `*_full.json`, creates shared memory, `register_device`, `write`, …).
- **`FastComDevicesReader`** — reader process: pass **`shm_name`** only (must match `"shm_name"` in the full config); layout loads from the **embedded path** in shared memory, same as `FastComReader`.

See `SG_FastCom/USAGE_GUIDE.md` for longer snippets (Python + C++).
Internal scripts: `internal/internal_dev_scripts/FastCom_multi_device_writer_example.py` and `FastCom_multi_device_reader_example.py`.

`SG_API` uses `FastComDevicesWriter` for tracking/force shared memory (see `SG_API/SG_Rx_buffer.py`).

## Example: writing data (single slot, low-level `FastComWriter`)

For a **single global slot** (no per-device registry), you can use `FastComWriter` / `FastComReader` directly:

```python
from SG_FastCom import FastComConfigGenerator, FastComWriter

# Step 1: Generate full config from base config (one-time or when variables change)
FastComConfigGenerator("SG_API/configs/FastCom/r1_tracking_data_config.json").export_full_config(
    "SG_API/configs/FastCom/r1_tracking_data_config_full.json"
)

# Step 2: Create writer using full config
writer = FastComWriter("SG_API/configs/FastCom/r1_tracking_data_config_full.json", create=True)

writer.start_frame()

# Write exo_angles (5 fingers × 8 angles = 40 floats)
exo_angles = [[0.1] * 8] * 5
writer.write("exo_angles_rad_raw", [x for finger in exo_angles for x in finger])

# Write forces (5 floats)
writer.write("forces_sensed", [10.0, 20.0, 30.0, 40.0, 50.0])
```

Readers attach by **segment name**; the writer embeds the full-config path in the segment:

```python
from SG_FastCom import FastComReader
reader = FastComReader(writer.shm_name, block_wait_for_writer=True)
```

## How it works

The shared memory acts as a **structured data buffer**. Each variable has:

1. **Version numbers** (before and after data) to detect mid-read updates
2. **Per-variable timestamp** (`uint64_t`, Unix epoch microseconds)
3. **Data payload**
4. **Device slots** (multi-device): each device gets its own slot, configured via `max_devices`

### Why version numbers?

When reading data, you check both version numbers. If they match, the read was consistent (no writer updated it mid-read). If they differ, retry. This provides lock-free consistency checking.

## Memory layout visualization

The memory layout is unified: the same structure works for any number of devices. `max_devices` determines how many slots exist.

```
┌─────────────────────────────────────────────────────────────┐
│ Global Header (24 bytes)                                    │
│   [global_version][timestamp_us][num_variables][max_devices]│
│   [num_active_devices]                                      │
├─────────────────────────────────────────────────────────────┤
│ Registry (max_devices × 4 bytes)                            │
│   [device_id_slot0][device_id_slot1]...[device_id_slotN]    │
│   (0 = empty slot, non-zero = active device ID)             │
├─────────────────────────────────────────────────────────────┤
│ Slot 0: [Var0: v1|pad|ts|data|v2][Var1: v1|pad|ts|data|v2]...│
├─────────────────────────────────────────────────────────────┤
│ Slot 1: [Var0: v1|pad|ts|data|v2][Var1: v1|pad|ts|data|v2]...│
├─────────────────────────────────────────────────────────────┤
│ ...                                                         │
└─────────────────────────────────────────────────────────────┘
```

## Global header structure (always 24 bytes)

| Offset | Size | Type | Name | Description |
|--------|------|------|------|-------------|
| 0 | 4 | `uint32_t` | `global_version` | Increments each frame (wraps at 2^31) |
| 4 | 8 | `uint64_t` | `timestamp_us` | **Unix epoch microseconds** |
| 12 | 4 | `uint32_t` | `num_variables` | Number of variables in config |
| 16 | 4 | `uint32_t` | `max_devices` | Maximum number of device slots |
| 20 | 4 | `uint32_t` | `num_active_devices` | Current number of active devices |

## Device registry

Location: offset 24  
Size: `max_devices × 4` bytes  
Type: array of `uint32_t device_id`

## Variable storage pattern (per slot)

Each variable follows this pattern:

```
┌──────────┬──────────┬──────────────┬──────────────┬──────────┐
│ version1 │   pad    │ timestamp_us │    data      │ version2 │
│ (4 bytes)│ (0..?)   │ (8 bytes)    │  (N bytes)   │ (4 bytes)│
└──────────┴──────────┴──────────────┴──────────────┴──────────┘
```

The `*_full.json` contains the exact offsets:
- `version1_offset`
- `timestamp_offset`
- `data_offset`
- `version2_offset`

## Configuration files

### Base config (`..._config.json`)

You edit this file to define variables:

```json
{
  "shm_name": "r1_tracking_data",
  "max_devices": 4,
  "variables": [
    { "name": "exo_angles_rad_raw", "data_size": 160, "format": "40f", "shape": [5, 8] },
    { "name": "forces_sensed",  "data_size": 20,  "format": "5f" }
  ]
}
```

### Full config (`..._config_full.json`)

Auto-generated by `FastComConfigGenerator`, contains calculated offsets:

```json
{
  "header_size": 24,
  "total_size": 6832,
  "size_per_device": 1704,
  "variables": [
    {
      "name": "exo_angles_rad_raw",
      "data_size": 160,
      "version1_offset": 104,
      "timestamp_offset": 112,
      "data_offset": 120,
      "version2_offset": 280,
      "format": "40f",
      "shape": [5, 8]
    }
  ]
}
```

## Device info (generic)

You can include a generic `device_info` structure by setting:

```json
{ "device_info_dataclass": "SG_API.SG_types.Device_Info" }
```

The generator/writer will include `device_info` as the first variable and add a detailed schema to the full config.

### Custom projects / custom structs

Yes — this is fully customizable **as long as the dataclass path is importable** in the Python environment where you run `FastComConfigGenerator`.

Example:

```json
{ "device_info_dataclass": "my_project.types.InfoDev" }
```

Supported field types:
- `int` → 4 bytes (`"I"`)
- `str` → fixed-size string (`"32s"`, null-terminated)
- `Enum` / `IntEnum` → stored as `uint32`

## Reading data (language-agnostic)

1) Parse the `*_full.json` (for offsets + sizes).  
2) Map/open the shared memory region by `shm_name` and `total_size`.  
3) Find device slot via registry.  
4) For a variable:
   - read `v1`, copy/read `timestamp` + `data`, read `v2`
   - accept if `v1 == v2` (retry otherwise)

## Format strings reference

Format strings follow Python `struct` conventions:

| Code | Type | Size |
|------|------|------|
| `f` | `float` | 4 |
| `d` | `double` | 8 |
| `i` | `int32_t` | 4 |
| `I` | `uint32_t` | 4 |
| `Q` | `uint64_t` | 8 |
| `s` | `char[]` | N |

## Notes

- **Byte order**: native little-endian on x86/x64
- **One writer** per `shm_name` at a time

