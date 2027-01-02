"""Zero-dependency pure-stdlib YAML subset loader for reproducible configuration files.

Supports the structured key-value YAML subset used by `configs/default.yaml`:
- Nested mappings by indentation
- Full-line and inline `#` comments (respecting quoted strings)
- Scalar typing: int, float (including scientific notation such as `1.0e-5`), bool, null, str
- Simple inline sequences `[a, b, c]`
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union


def _strip_inline_comment(line: str) -> str:
    """Remove trailing `# ...` comment outside single or double quotes."""
    in_single = False
    in_double = False
    for idx, ch in enumerate(line):
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "#" and not in_single and not in_double:
            if idx == 0 or line[idx - 1].isspace():
                return line[:idx].rstrip()
    return line.rstrip()


def _parse_scalar(raw: str) -> Any:
    """Parse a single YAML scalar or simple inline sequence into Python native types."""
    val = raw.strip()
    if not val:
        return ""

    # Inline list: [a, b, c]
    if val.startswith("[") and val.endswith("]"):
        inner = val[1:-1].strip()
        if not inner:
            return []
        return [_parse_scalar(item) for item in inner.split(",")]

    # Quoted strings
    if len(val) >= 2 and ((val[0] == '"' and val[-1] == '"') or (val[0] == "'" and val[-1] == "'")):
        return val[1:-1]

    low = val.lower()
    if low in ("null", "~"):
        return None
    if low == "true":
        return True
    if low == "false":
        return False

    # Integer check (before float so `42` stays int, not float)
    try:
        if val.lstrip("+-").isdigit():
            return int(val)
    except ValueError:
        pass

    # Float check (including scientific notation like 1.0e-5)
    try:
        return float(val)
    except ValueError:
        return val


def parse_simple_yaml(text: str) -> Dict[str, Any]:
    """Parse a clean nested-mapping YAML subset into a Python dict using stdlib only."""
    root: Dict[str, Any] = {}
    stack: List[Tuple[int, Dict[str, Any]]] = [(-1, root)]

    for lineno, raw_line in enumerate(text.splitlines(), start=1):
        cleaned = _strip_inline_comment(raw_line)
        if not cleaned.strip():
            continue

        indent = len(cleaned) - len(cleaned.lstrip(" "))
        if "\t" in cleaned[:indent]:
            raise ValueError(f"Tabs are not allowed in YAML indentation (line {lineno})")

        content = cleaned.strip()
        if ":" not in content:
            raise ValueError(f"Expected 'key: value' mapping entry at line {lineno}: {raw_line!r}")

        key, sep, rest = content.partition(":")
        key = key.strip()
        if not key:
            raise ValueError(f"Empty YAML key at line {lineno}")
        val_str = rest.strip()

        while len(stack) > 1 and indent <= stack[-1][0]:
            stack.pop()

        current_map = stack[-1][1]
        if val_str == "":
            nested: Dict[str, Any] = {}
            current_map[key] = nested
            stack.append((indent, nested))
        else:
            current_map[key] = _parse_scalar(val_str)

    return root


def default_config_path() -> Path:
    """Locate `configs/default.yaml` relative to the repository root or working directory."""
    candidates = [
        Path(__file__).resolve().parents[2] / "configs" / "default.yaml",
        Path.cwd() / "configs" / "default.yaml",
        Path(__file__).resolve().parent / "configs" / "default.yaml",
    ]
    for path in candidates:
        if path.is_file():
            return path
    return candidates[0]


DEFAULT_CONFIG_PATH = default_config_path()


def load_config(path: Optional[Union[str, os.PathLike[str]]] = None) -> Dict[str, Any]:
    """Load a YAML configuration file using the pure-stdlib YAML subset parser."""
    cfg_path = Path(path) if path is not None else default_config_path()
    if not cfg_path.is_file():
        raise FileNotFoundError(f"Configuration file not found: {cfg_path}")
    text = cfg_path.read_text(encoding="utf-8")
    return parse_simple_yaml(text)
