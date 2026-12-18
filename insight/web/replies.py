# Copyright (c) 2026 Seyedramin Rasoulinezhad
# SPDX-License-Identifier: Apache-2.0
# Licensed under the Apache License, Version 2.0. You may obtain a copy at
# http://www.apache.org/licenses/LICENSE-2.0. Provided "AS IS", WITHOUT
# WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.

"""Small helpers the route files share."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import Body
from pydantic import BaseModel
from starlette.responses import JSONResponse

# A body the module behind the route checks field by field itself.
Fields = Annotated[dict[str, Any], Body(default_factory=dict)]


class Form(BaseModel):
    """A request body. Unknown fields are ignored, missing ones are empty."""


def reply(status: int = 200, **fields: Any) -> JSONResponse:
    # Returned as a response, not a dict: FastAPI would re-check every value of
    # a view that can hold 20,000 trades.
    return JSONResponse(fields, status)
