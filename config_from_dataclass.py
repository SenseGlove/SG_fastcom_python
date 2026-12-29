"""
Dataclass -> FastCom variable config helper.

This is intentionally kept inside SG_FastCom so the package can be used standalone
in any project. The config can point `device_info_dataclass` to any importable
dataclass path (e.g. "my_project.types.InfoDev").
"""

import importlib
import inspect
from enum import IntEnum, Enum
from typing import Any, Dict, List, Optional, get_args, get_origin

DEFAULT_STRING_SIZE = 32

# FastCom wire layout is 68 bytes (see SG_transcode.DEVICE_INFO_FORMAT).
# Rich Device_Info fields beyond this are not in shared memory.
_DEVICE_INFO_WIRE_FIELDS = (
    "device_id",
    "hand",
    "nr_fingers_tracking",
    "nr_fingers_force",
    "firmware_version",
    "device_type",
    "communication_type",
    "exo_linkage_type",
    "exo_linkage_types",
    "encoding_type",
    "data_origin",
)


def get_enum_values(enum_class):
    if issubclass(enum_class, IntEnum):
        return {name: int(member.value) for name, member in enum_class.__members__.items()}
    return {name: idx for idx, name in enumerate(enum_class.__members__.keys())}


def _unwrap_list(field_type):
    origin = get_origin(field_type)
    if origin in (list, List):
        args = get_args(field_type)
        return (args[0] if args else int), True
    return field_type, False


def get_field_type_info(field_type, string_size: Optional[int] = None):
    field_type, _is_list = _unwrap_list(field_type)
    if inspect.isclass(field_type) and issubclass(field_type, Enum):
        return {"is_enum": True, "enum_class": field_type, "enum_name": field_type.__name__}
    if field_type == int:
        return {"is_enum": False, "type": "int", "size": 4}
    if field_type == str or getattr(field_type, "__name__", "") == "Version_type":
        size = string_size or DEFAULT_STRING_SIZE
        return {"is_enum": False, "type": "string", "size": size}
    raise ValueError(f"Unsupported field type: {field_type}")


def load_dataclass_from_path(dataclass_path: str):
    parts = dataclass_path.split(".")
    module_path = ".".join(parts[:-1])
    class_name = parts[-1]
    module = importlib.import_module(module_path)
    return getattr(module, class_name)


def generate_variable_config_from_dataclass(
    dataclass_path: str, variable_name: Optional[str] = None, string_size: Optional[int] = None
) -> Dict[str, Any]:
    dataclass = load_dataclass_from_path(dataclass_path)
    if variable_name is None:
        variable_name = dataclass.__name__.lower()

    fields = dataclass.__dataclass_fields__
    use_wire = "exo_linkage_types" in fields or "hardware_version" in fields

    format_parts = []
    fields_config = []
    current_offset = 0

    for field_name, field_info in fields.items():
        if use_wire and field_name not in _DEVICE_INFO_WIRE_FIELDS:
            continue
        field_type = field_info.type
        type_info = get_field_type_info(field_type, string_size=string_size)

        field_config = {"name": field_name, "offset": current_offset}

        if type_info["is_enum"]:
            field_config["type"] = "int"
            field_config["size"] = 4
            field_config["enum"] = type_info["enum_name"]
            field_config["values"] = get_enum_values(type_info["enum_class"])
            format_parts.append("I")
        elif type_info["type"] == "int":
            field_config["type"] = "int"
            field_config["size"] = 4
            format_parts.append("I")
        elif type_info["type"] == "string":
            field_config["type"] = "string"
            field_config["size"] = type_info["size"]
            field_config["null_terminated"] = True
            format_parts.append(f'{type_info["size"]}s')

        fields_config.append(field_config)
        current_offset += field_config["size"]

    total_size = current_offset
    format_string = " ".join(format_parts)

    return {
        "name": variable_name,
        "data_size": total_size,
        "format": format_string,
        "description": f"{dataclass.__name__} structure serialized as integers",
        "fields": fields_config,
    }

