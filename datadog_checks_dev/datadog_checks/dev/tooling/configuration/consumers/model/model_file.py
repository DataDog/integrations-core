# (C) Datadog, Inc. 2021-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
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

    # Add constant for secure fields requiring trusted provider validation
    if model_info.require_trusted_providers:
        _add_secure_fields_constant(model_file_lines, model_info.require_trusted_providers)

    # Add constant for nested secure fields addressed by dotted paths
    if model_info.require_trusted_provider_paths:
        _add_secure_field_paths_constant(model_file_lines, model_info.require_trusted_provider_paths)

    if model_id in model_info.deprecation_data:
        model_file_lines += _define_deprecation_functions(model_id, section_name)

    if model_info.require_trusted_provider_paths:
        model_file_lines += _define_secure_field_paths_function()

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


def _add_secure_field_paths_constant(model_file_lines, require_trusted_provider_paths):
    """Add SECURE_FIELD_PATHS constant before the first class definition."""
    class_line_index = next((i for i, line in enumerate(model_file_lines) if line.startswith('class ')), None)
    if class_line_index is not None:
        paths_str = ', '.join(f'{path!r}' for path in sorted(require_trusted_provider_paths))
        model_file_lines[class_line_index:class_line_index] = [
            '',
            f'SECURE_FIELD_PATHS = frozenset([{paths_str}])',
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


def _define_secure_field_paths_function():
    # Check the raw config, before nested options are parsed into sub-models.
    return [
        '',
        "    @model_validator(mode='before')",
        '    def _validate_secure_field_paths(cls, values, info):',
        '        validation.security.check_secure_field_paths('
        "values, SECURE_FIELD_PATHS, info.context.get('security_config'))",
        '        return values',
    ]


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
