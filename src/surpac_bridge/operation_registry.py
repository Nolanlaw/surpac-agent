"""Static, versioned operations that can be discovered without touching Surpac."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import re

from jsonschema import Draft202012Validator

from .diagnostics import EnvelopeLevel, OperationRejected


@dataclass(frozen=True)
class OperationSpec:
    op_id: str
    group: str
    description: str
    input_schema: dict
    side_effects: tuple[str, ...]
    native_pitfalls: tuple[str, ...]
    tool_name: str
    envelope_level: EnvelopeLevel = EnvelopeLevel.L1_FULL_NATIVE
    wrapped_params: bool = True
    status_tool: str | None = None

    def describe(self):
        return dict(op_id=self.op_id, group=self.group, description=self.description,
                    input_schema=deepcopy(self.input_schema), side_effects=list(self.side_effects),
                    native_pitfalls=list(self.native_pitfalls), envelope_level=self.envelope_level.value)


class OperationRegistry:
    def __init__(self, operations=()):
        self._operations = {}
        for operation in operations:
            self.register(operation)

    def register(self, operation):
        if not re.fullmatch(r"[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+@[1-9][0-9]*", operation.op_id):
            raise ValueError("Use a versioned operation ID such as deposit.composite@1.")
        if operation.op_id in self._operations:
            raise ValueError(f"Operation already registered: {operation.op_id}")
        Draft202012Validator.check_schema(operation.input_schema)
        self._operations[operation.op_id] = operation

    def get(self, op_id):
        try:
            return self._operations[op_id]
        except KeyError:
            raise OperationRejected("SURPAC_E404_OPERATION_KIND", "Discover and select an exact operation ID.") from None

    def discover(self, *, query=None, group=None, offset=0, limit=30):
        words = (query or "").casefold().split()
        matching = [
            op for op in self._operations.values()
            if (group is None or op.group == group)
            and all(word in f"{op.op_id} {op.description}".casefold() for word in words)
        ]
        return dict(operations=[dict(op_id=op.op_id, group=op.group, description=op.description)
                                for op in matching[offset:offset + limit]],
                    count=len(matching), next_offset=offset + limit if offset + limit < len(matching) else None)

    def prepare(self, op_id, arguments):
        spec = self.get(op_id)
        validator = Draft202012Validator(spec.input_schema)
        error = next(validator.iter_errors(arguments), None)
        if error:
            path = ".".join(map(str, error.absolute_path)) or "arguments"
            raise OperationRejected("SURPAC_E422_OPERATION_ARGUMENTS",
                                    f"Arguments failed {error.validator} validation at {path}.")
        return spec, ({"params": arguments} if spec.wrapped_params else arguments)

    async def dispatch(self, op_id, arguments, invoke):
        op, params = self.prepare(op_id, arguments)
        return await invoke(op.tool_name, params)
