# SG_FastCom usage guide

## Overview

- **`FastComDevicesWriter`**: owns the segment (creates shared memory from a base `*.json`), writes the header and device registry, and can read/write variables in-process.
- **`FastComDevicesReader`**: attaches by **`shm_name`** only; layout is loaded from the **embedded full-config path** written by the writer (same as `FastComReader`).

Workflow (writer process):

1. Create a `FastComDevicesWriter` (one per config/direction).
2. Register a device when it connects.
3. Call `start_frame()` and write variables with `device_id`.

Workflow (reader process):

1. Create a `FastComDevicesReader(shm_name=...)` (must match `shm_name` in the full config).
2. Optionally call `refresh_registry()` if devices can register after you connect.
3. Read variables with `device_id`.

## Writer: initialize

```python
from SG_FastCom import FastComDevicesWriter

config_path = "SG_API/configs/FastCom/r1_tracking_data_config.json"
manager = FastComDevicesWriter(config_path)
```

The writer automatically:

- generates the `_full.json` config if needed
- creates the shared memory segment
- initializes header + device registry

## Reader: initialize

```python
from SG_FastCom import FastComDevicesReader

# Soft-open by default (non-blocking). Auto-attaches on read / try_connect().
force_rd = FastComDevicesReader("r1_force_feedback")
# force_rd.is_open  -> False until writer appears
# force_rd.read(...) / force_rd.try_connect()  -> attaches when SHM is ready (cheap one-shot)

# Optional: block until writer exists. Use wait_timeout_seconds=… to cap the wait.
reader = FastComDevicesReader("my_segment_name", block_wait_for_writer=True)
print(reader.config_json_path)  # resolved from embedded path in SHM
```

## Register a glove (writer)

```python
device_id = 12345
slot_index = manager.register_device(device_id)
```

## Write data (writer)

```python
exo_angles = [[0.1] * 8] * 5

manager.start_frame()
manager.write("exo_angles_rad_raw", exo_angles, device_id=device_id)
```

## Read data (writer or reader)

```python
angles = manager.read("exo_angles_rad_raw", device_id=device_id, timeout_ms=100)
print(angles)

# Explicit shape helpers (same layout as C++ read_2d_fast / read_3d_fast):
tips = manager.read_2d("fingertips_pos", device_id=device_id)       # shape [5, 3]
exo = manager.read_3d("exo_joints_poss", device_id=device_id)        # shape [5, 9, 3]
# tip_y = tips[0][1] / exo_z = exo[0][1][2]
```

## Write multiple variables in one frame

```python
manager.start_frame()
manager.write("exo_angles_rad_raw", exo_angles, device_id=device_id)
manager.write("forces_sensed", [1, 2, 3, 4, 5], device_id=device_id)
```

## Read active devices

```python
reader.refresh_registry()  # reader: re-scan registry if devices change
print(reader.get_active_device_ids())
print(reader.get_num_active_devices())
```

## Error handling

```python
try:
    manager.register_device(device_id)
except RuntimeError as e:
    if "already registered" in str(e):
        pass
    elif "slots are full" in str(e):
        print("Maximum number of devices reached!")
    else:
        raise
```

## Cleanup

```python
manager.cleanup()  # writer: closes and unlinks if this process created the segment
reader.cleanup()     # reader: closes attachment only
```

## Build and test

### Python tests

From the repo root:

```powershell
pytest Tests_SG_API/test_shared_memory.py
pytest Tests_SG_API/test_bidirectional_shared_memory.py
pytest Tests_SG_API/test_rx_buffer.py
```

### C++ tests

See the C++ FastCom README for verified CMake build/run commands:

- `Rembrandt_CPP_SDK/SGFastCom/README.md`

## Repo examples (internal scripts)

| Script | Role |
|--------|------|
| `internal/internal_dev_scripts/FastCom_multi_device_writer_example.py` | `FastComDevicesWriter` + multiple devices |
| `internal/internal_dev_scripts/FastCom_multi_device_reader_example.py` | `FastComDevicesReader` + `refresh_registry()` |
| `internal/internal_dev_scripts/FastCom_r1_usb_incoming_reader_example.py` | Reader for C++ USB / `r1_usb_incoming` layout |
| `internal/internal_dev_scripts/FastCom_minimal_example_writer_1device.py` | Low-level `FastComWriter` (single slot) |
| `internal/internal_dev_scripts/FastCom_minimal_example_reader_1device.py` | Low-level `FastComReader` |
| `internal/internal_dev_scripts/FastCom_performance_test_*_1device.py` | Throughput tests for `FastComWriter` / `FastComReader` |

C++ FastCom unit tests live in `Rembrandt_CPP_SDK/tests/fastcom/`.

---

## C++ (Rembrandt_CPP_SDK)

Headers: `Rembrandt_CPP_SDK/SGFastCom/include/` (`*.hpp`). Behavior matches Python: same JSON layout, embedded path slot, `shm_name`, registry, and variable offsets.

**Writer safeties** (match Python `FastComWriter` / `FastComDevicesWriter`):

- Exclusive create: if the segment name already exists and another writer looks **alive** (shared-memory header `global_version` / `timestamp_us` still changing; see `fastcom_liveness` / `FastComLiveness.hpp`), construction throws `std::runtime_error` (does **not** wipe the live segment).
- If the segment looks **dead** (frozen header — e.g. crashed or stopped writer, even while a reader still holds the mapping), C++ takes over, logs a warning, sets `took_over_from_dead_writer()`, and re-inits the header/registry (same as Python).
- If the existing segment cannot be verified or is too small for the new layout, both Python and C++ remove the stale segment and **create from scratch** (with a warning).
- `FastComDevicesWriter::register_device` / `unregister_device` throw on duplicate / not-registered / full registry (same messages as Python).

**Reader safeties**:

- With `block_wait_for_writer=true`, missing SHM or an invalid embedded config path after ~60s throws `std::runtime_error` (Python raises `RuntimeError`).
- Warns on `shm_name` mismatch; warns if the OS mapping is **smaller** than `total_size`.
- `FastComDevicesReader` soft-detects a stalled writer (`writer_appears_dead()`), with a one-shot warning.

**Writer** (`FastComDevicesWriter.hpp`):

```cpp
#include <FastComDevicesWriter.hpp>
#include <FastComTypes.hpp>
using namespace SGFastCom;

FastComDevicesWriter mgr;
if (!mgr.open("path/to/r1_tracking_data_config.json")) {
    // logged via set_log_callback / stderr
    return;
}
mgr.register_device(12345u);
mgr.start_frame();
float buf[5] = {1,2,3,4,5};
mgr.write_bytes("forces_sensed", buf, sizeof(buf), 12345u);

// One-shot (throws on failure): FastComDevicesWriter mgr("path/to/config.json");
```

**Reader** (`FastComDevicesReader.hpp`): attach by segment name only; layout loads from the path embedded in shared memory (same as `FastComReader`).

```cpp
#include <FastComDevicesReader.hpp>
using namespace SGFastCom;

try {
    FastComDevicesReader rd("my_segment_name", true); // throws after timeout if writer never appears
    auto f = rd->read_fast<float>("forces_sensed", 12345u);
    if (f) { float x0 = f[0]; /* f.length */ }

    // 2D: Python fingertips_pos[row][col] → view(row, col). Do NOT use ptr[row, col] (comma operator).
    auto pos = rd->read_2d_fast<float>("fingertips_pos", 12345u);
    if (!pos.empty()) {
        float z = pos(1, 2);
    }

    // 3D: Python exo_joints_poss[i][j][k] → view(i, j, k).
    auto exo = rd->read_3d_fast<float>("exo_joints_poss", 12345u);
    if (!exo.empty()) {
        float thumb_j1_z = exo(0, 1, 2);
    }

    if (auto frame = rd.read_safe(12345u, "forces_sensed")) {
        auto a = frame->as_array1d<float>();
        // frame->timestamp_us, variable_timestamp_us, global_version, length
    }
    if (auto frame2 = rd.read_2d_safe(12345u, "fingertips_pos")) {
        auto a2 = frame2->as_array2d<float>();
    }
    if (auto frame3 = rd.read_3d_safe(12345u, "exo_joints_poss")) {
        auto a3 = frame3->as_array3d<float>();
    }
} catch (const std::runtime_error& e) {
    // wait / path-ready timeout
}
```