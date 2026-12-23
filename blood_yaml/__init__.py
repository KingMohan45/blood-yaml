"""Fast YAML 1.2.2 Core Schema parser and serializer powered by Blood."""

from ._blood_yaml import (
    YAMLDecodeError,
    dumps,
    loads,
    loads_all,
)

__version__ = "0.1.0"
__all__ = [
    "YAMLDecodeError",
    "__version__",
    "dump",
    "dumps",
    "load",
    "loads",
    "loads_all",
]


def load(fp):
    """Read and parse a single YAML document from a file-like object."""
    return loads(fp.read())


def dump(obj, fp) -> None:
    """Serialize a Python object as YAML UTF-8 bytes and write it to fp."""
    fp.write(dumps(obj))
