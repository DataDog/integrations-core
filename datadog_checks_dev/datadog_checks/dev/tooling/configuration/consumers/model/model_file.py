# (C) Datadog, Inc. 2021-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from __future__ import annotations

import ast
from typing import Any

from datadog_checks.dev.tooling.configuration.consumers.model.code_formatter import format_with_ruff
from datadog_checks.dev.tooling.configuration.consumers.model.model_info import ModelInfo


def build_model_file(
    parsed_document: str,
    model_id: str,
    section_name: str,
    model_info: ModelInfo,
):
    """
    :param parsed_document: OpenApi parsed document
    :param model_id: instance or shared
    :param section_name: init or instances
    :param model_info: Information to build the model file
    """
    # Whether or not there are options with default values
    options_with_defaults = len(model_info.defaults_file_lines) > 0
    model_file_lines = parsed_document.splitlines()
    _add_imports(model_file_lines, options_with_defaults, len(model_info.deprecation_data))
    _fix_types(model_file_lines)
    _fix_defaults(model_file_lines)

    # Add constant for secure fields requiring trusted provider validation
    if model_info.require_trusted_providers:
        _add_secure_fields_constant(model_file_lines, model_info.require_trusted_providers)

    if model_id in model_info.deprecation_data:
        model_file_lines += _define_deprecation_functions(model_id, section_name)

    model_file_lines += _define_validator_functions(
        model_id, model_info.validator_data, options_with_defaults, bool(model_info.require_trusted_providers)
    )

    config_lines = []
    for i, line in enumerate(model_file_lines):
        if line.startswith('    model_config = ConfigDict('):
            config_lines.append(i)

    extra_config_lines = ['        arbitrary_types_allowed=True,']
    for i, line_number in enumerate(config_lines):
        index = line_number + (len(extra_config_lines) * i) + 1
        for line in extra_config_lines:
            model_file_lines.insert(index, line)

        if i == len(config_lines) - 1:
            model_file_lines.insert(index, '        validate_default=True,')

    model_file_lines.append('')
    model_file_contents = '\n'.join(model_file_lines)
    if any(len(line) > 120 for line in model_file_lines):
        model_file_contents = format_with_ruff(model_file_contents)
    return model_file_contents


def _add_imports(model_file_lines, need_defaults, need_deprecations):
    import_lines = []
    mapping_found = False
    typing_location = -1

    for i, line in enumerate(model_file_lines):
        if line.startswith('from '):
            import_lines.append(i)
            if line.startswith('from typing '):
                typing_location = i
        elif 'dict[' in line:
            mapping_found = True

    # pydantic imports
    final_import_line = import_lines[-1]
    for index in reversed(import_lines):
        line = model_file_lines[index]
        if line.startswith('from pydantic '):
            model_file_lines[index] += ', field_validator, model_validator'
            break

    if mapping_found:
        if typing_location == -1:
            insertion_index = import_lines[0] + 1
            model_file_lines.insert(insertion_index, 'from types import MappingProxyType')
            model_file_lines.insert(insertion_index, '')
            final_import_line += 2
        else:
            model_file_lines.insert(typing_location, 'from types import MappingProxyType')
            final_import_line += 1

    local_imports = ['validators']
    if need_defaults:
        local_imports.append('defaults')
    if need_deprecations:
        local_imports.append('deprecations')

    local_import_start_location = final_import_line + 1
    for line in reversed(
        (
            '',
            'from datadog_checks.base.utils.functions import identity',
            'from datadog_checks.base.utils.models import validation',
            '',
            f'from . import {", ".join(sorted(local_imports))}',
        )
    ):
        model_file_lines.insert(local_import_start_location, line)


def _fix_types(model_file_lines):
    # Operate on the joined document (as UTF-8 bytes) so the bracket-tracking
    # pass below works even when the upstream parser pre-wraps `list[...]`
    # across multiple lines. Iterating bytes keeps the algorithm safe for
    # non-ASCII content (descriptions, examples) since `[`, `]`, and `list`
    # are all single-byte ASCII while UTF-8 continuation bytes never collide
    # with them.
    content = '\n'.join(model_file_lines).replace('dict[', 'MappingProxyType[')
    if 'list[' not in content:
        model_file_lines[:] = content.split('\n')
        return

    encoded = content.encode('utf-8')
    buffer = bytearray()
    containers = []
    open_bracket = ord(b'[')
    close_bracket = ord(b']')
    whitespace = (ord(b' '), ord(b'\t'), ord(b'\n'))

    for byte in encoded:
        if byte == open_bracket:
            if buffer[-4:] == b'list':
                containers.append(True)
                buffer[-4:] = b'tuple'
            else:
                containers.append(False)
        elif byte == close_bracket and containers and containers.pop():
            # Insert `, ...` after the last non-whitespace byte already in the
            # buffer so the sentinel sits on the same line as the previous
            # content (`tuple[X], ...` style) even when the parser wrapped the
            # closing `]` onto its own line.
            insert_at = len(buffer)
            while insert_at > 0 and buffer[insert_at - 1] in whitespace:
                insert_at -= 1
            buffer[insert_at:insert_at] = b', ...'

        buffer.append(byte)

    model_file_lines[:] = buffer.decode('utf-8').split('\n')


def _unwrap_optional_model(annotation: ast.expr, model_names: set[str]) -> str | None:
    if isinstance(annotation, ast.Name) and annotation.id in model_names:
        return annotation.id
    if (
        isinstance(annotation, ast.Subscript)
        and isinstance(annotation.value, ast.Name)
        and annotation.value.id == 'Optional'
        and isinstance(annotation.slice, ast.Name)
        and annotation.slice.id in model_names
    ):
        return annotation.slice.id
    return None


def _is_tuple_annotation(annotation: ast.expr) -> bool:
    if isinstance(annotation, ast.Subscript) and isinstance(annotation.value, ast.Name):
        if annotation.value.id == 'tuple':
            return True
        if annotation.value.id == 'Optional':
            return _is_tuple_annotation(annotation.slice)
    return False


def _to_immutable_tuples(value: Any) -> Any:
    if isinstance(value, list):
        return tuple(_to_immutable_tuples(item) for item in value)
    return value


def _list_node_to_tuple_source(node: ast.List) -> str | None:
    try:
        evaluated = ast.literal_eval(node)
    except (ValueError, TypeError):
        return None
    return repr(_to_immutable_tuples(evaluated))


def _is_field_call(node: ast.expr) -> bool:
    return isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == 'Field'


def _fix_defaults(model_file_lines: list[str]) -> None:
    """Normalize generated field defaults to match immutable model types.

    - Converts list literal defaults on `tuple[...]` fields to immutable tuple literals.
    - Converts empty-dict defaults (`{}`) on nested `BaseModel` fields to
      `Field(default_factory=<SubModel>)` so Pydantic constructs the nested model rather
      than leaving a raw dict as the default.
    """
    content = '\n'.join(model_file_lines)
    encoded = content.encode('utf-8')
    tree = ast.parse(encoded)

    model_names = {node.name for node in tree.body if isinstance(node, ast.ClassDef)}
    if not model_names:
        return

    line_starts: list[int] = [0]
    for raw_line in encoded.splitlines(keepends=True):
        line_starts.append(line_starts[-1] + len(raw_line))

    def span(node: ast.AST) -> tuple[int, int]:
        start = line_starts[node.lineno - 1] + node.col_offset
        end = line_starts[node.end_lineno - 1] + node.end_col_offset
        return start, end

    replacements: list[tuple[int, int, bytes]] = []
    need_field_import = False

    for cls in tree.body:
        if not isinstance(cls, ast.ClassDef):
            continue
        for stmt in cls.body:
            if not isinstance(stmt, ast.AnnAssign) or stmt.value is None:
                continue

            sub_model = _unwrap_optional_model(stmt.annotation, model_names)
            if sub_model is not None:
                if isinstance(stmt.value, ast.Dict) and not stmt.value.keys:
                    start, end = span(stmt.value)
                    replacements.append((start, end, f'Field(default_factory={sub_model})'.encode('utf-8')))
                    need_field_import = True
                elif (
                    _is_field_call(stmt.value)
                    and len(stmt.value.args) == 1
                    and isinstance(stmt.value.args[0], ast.Dict)
                    and not stmt.value.args[0].keys
                ):
                    start, end = span(stmt.value.args[0])
                    replacements.append((start, end, f'default_factory={sub_model}'.encode('utf-8')))
                continue

            if _is_tuple_annotation(stmt.annotation):
                target: ast.List | None = None
                if isinstance(stmt.value, ast.List):
                    target = stmt.value
                elif _is_field_call(stmt.value) and stmt.value.args and isinstance(stmt.value.args[0], ast.List):
                    target = stmt.value.args[0]

                if target is not None:
                    tuple_src = _list_node_to_tuple_source(target)
                    if tuple_src is not None:
                        start, end = span(target)
                        replacements.append((start, end, tuple_src.encode('utf-8')))

    if not replacements:
        return

    updated = bytearray(encoded)
    for start, end, replacement in sorted(replacements, key=lambda r: r[0], reverse=True):
        updated[start:end] = replacement

    model_file_lines[:] = updated.decode('utf-8').split('\n')

    if need_field_import:
        _ensure_field_import(model_file_lines)


def _ensure_field_import(model_file_lines: list[str]) -> None:
    tree = ast.parse('\n'.join(model_file_lines))
    pydantic_import: ast.ImportFrom | None = None
    last_import_end = 0

    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            last_import_end = node.end_lineno or node.lineno
            if isinstance(node, ast.ImportFrom) and node.module == 'pydantic':
                if any(alias.name == 'Field' for alias in node.names):
                    return
                pydantic_import = node

    if pydantic_import is not None:
        names = [
            alias.name if alias.asname is None else f'{alias.name} as {alias.asname}' for alias in pydantic_import.names
        ]
        names.append('Field')
        names.sort(key=lambda name: (name[:1].islower(), name))
        start = pydantic_import.lineno - 1
        end = pydantic_import.end_lineno or pydantic_import.lineno
        model_file_lines[start:end] = [f'from pydantic import {", ".join(names)}']
    else:
        model_file_lines.insert(last_import_end, 'from pydantic import Field')


def _add_secure_fields_constant(model_file_lines, require_trusted_providers):
    """Add SECURE_FIELD_NAMES constant before the first class definition."""
    class_line_index = next((i for i, line in enumerate(model_file_lines) if line.startswith('class ')), None)
    if class_line_index is not None:
        fields_str = ', '.join(f'{name!r}' for name in sorted(require_trusted_providers))
        model_file_lines[class_line_index:class_line_index] = [
            '',
            f'SECURE_FIELD_NAMES = frozenset([{fields_str}])',
            '',
        ]


def _define_deprecation_functions(model_id, section_name):
    model_file_lines = ['']
    model_file_lines.append("    @model_validator(mode='before')")
    model_file_lines.append('    def _handle_deprecations(cls, values, info):')
    model_file_lines.append("        fields = info.context['configured_fields']")
    model_file_lines.append(
        f'        validation.utils.handle_deprecations('
        f'{section_name!r}, deprecations.{model_id}(), fields, info.context)'
    )
    model_file_lines.append('        return values')
    return model_file_lines


def _define_validator_functions(model_id, validator_data, need_defaults, has_require_trusted_providers=False):
    model_file_lines = ['']
    model_file_lines.append("    @model_validator(mode='before')")
    model_file_lines.append('    def _initial_validation(cls, values):')
    model_file_lines.append(
        f"        return validation.core.initialize_config("
        f"getattr(validators, 'initialize_{model_id}', identity)(values))"
    )

    model_file_lines.append('')
    model_file_lines.append("    @field_validator('*', mode='before')")
    model_file_lines.append('    def _validate(cls, value, info):')
    model_file_lines.append('        field = cls.model_fields[info.field_name]')
    model_file_lines.append('        field_name = field.alias or info.field_name')
    model_file_lines.append("        if field_name in info.context['configured_fields']:")
    model_file_lines.append(
        f"            value = getattr(validators, f'{model_id}_{{info.field_name}}', identity)(value, field=field)"
    )

    for option_name, import_paths in sorted(validator_data):
        model_file_lines.append('')
        model_file_lines.append(f'            if info.field_name == {option_name!r}:')
        for import_path in import_paths:
            model_file_lines.append(f'                value = validators.{import_path}(value, field=field)')

    # Add security validation for fields requiring trusted provider
    if has_require_trusted_providers:
        model_file_lines.append('')
        model_file_lines.append('            if info.field_name in SECURE_FIELD_NAMES:')
        model_file_lines.append(
            "                validation.security.check_field_trusted_provider("
            "info.field_name, value, info.context.get('security_config'))"
        )

    if need_defaults:
        model_file_lines.append('        else:')
        model_file_lines.append(
            f"            value = getattr(defaults, f'{model_id}_{{info.field_name}}', lambda: value)()"
        )

    model_file_lines.append('')
    model_file_lines.append('        return validation.utils.make_immutable(value)')

    model_file_lines.append('')
    model_file_lines.append("    @model_validator(mode='after')")
    model_file_lines.append('    def _final_validation(cls, model):')
    model_file_lines.append(
        f"        return validation.core.check_model(getattr(validators, 'check_{model_id}', identity)(model))"
    )
    return model_file_lines
