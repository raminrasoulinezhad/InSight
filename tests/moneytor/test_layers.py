# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""The engine knows nothing about the app around it, or any web or window toolkit."""

from __future__ import annotations

import ast
from pathlib import Path

import moneytor

FORBIDDEN = {"insight", "fastapi", "starlette", "uvicorn", "PySide6", "plotly"}


def test_the_engine_imports_nothing_of_the_app() -> None:
    files = list(Path(moneytor.__file__).parent.rglob("*.py"))
    assert len(files) > 30
    for path in files:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            else:
                continue
            found = {name.split(".")[0] for name in names} & FORBIDDEN
            assert not found, f"{path.name}:{node.lineno} imports {found}"


def test_nothing_is_read_from_the_folder_the_app_starts_in() -> None:
    # FIX-34: a relative default path means other data from another start folder.
    for path in Path(moneytor.__file__).parent.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert 'Path(".' not in text and '= ".env"' not in text, path.name
