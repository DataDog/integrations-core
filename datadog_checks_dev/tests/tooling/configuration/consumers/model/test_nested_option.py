# (C) Datadog, Inc. 2021-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
import sys
import types

import pytest

from datadog_checks.dev.tooling.configuration.consumers.model.model_consumer import VALIDATORS_DOCUMENTATION
from datadog_checks.dev.tooling.configuration.consumers.model.model_file import _fix_defaults

from ...utils import get_model_consumer, normalize_yaml


def test():
    consumer = get_model_consumer(
        """
        name: test
        version: 0.0.0
        files:
        - name: test.yaml
          options:
          - template: instances
            options:
            - name: foo
              required: true
              description: words
              value:
                type: string
            - name: settings
              description: words
              options:
              - name: setting1
                description: words
                value:
                  type: string
              - name: setting2
                description: words
                value:
                  type: object
                  required:
                  - bar
                  properties:
                  - name: bar
                    type: string
                  - name: baz
                    type: array
                    items:
                      type: string
        """
    )

    model_definitions = consumer.render()
    assert len(model_definitions) == 1

    files = model_definitions['test.yaml']
    assert len(files) == 3

    validators_contents, validators_errors = files['validators.py']
    assert not validators_errors
    assert validators_contents == VALIDATORS_DOCUMENTATION

    package_root_contents, package_root_errors = files['__init__.py']
    assert not package_root_errors
    assert package_root_contents == normalize_yaml(
        """
        from .instance import InstanceConfig


        class ConfigMixin:
            _config_model_instance: InstanceConfig

            @property
            def config(self) -> InstanceConfig:
                return self._config_model_instance
        """
    )

    instance_model_contents, instance_model_errors = files['instance.py']
    assert not instance_model_errors
    assert instance_model_contents == normalize_yaml(
        """
        from __future__ import annotations

        from typing import Optional

        from pydantic import BaseModel, ConfigDict, field_validator, model_validator

        from datadog_checks.base.utils.functions import identity
        from datadog_checks.base.utils.models import validation

        from . import validators


        class Setting2(BaseModel):
            model_config = ConfigDict(
                arbitrary_types_allowed=True,
                frozen=True,
            )
            bar: str
            baz: Optional[tuple[str, ...]] = None


        class Settings(BaseModel):
            model_config = ConfigDict(
                arbitrary_types_allowed=True,
                frozen=True,
            )
            setting1: Optional[str] = None
            setting2: Optional[Setting2] = None


        class InstanceConfig(BaseModel):
            model_config = ConfigDict(
                validate_default=True,
                arbitrary_types_allowed=True,
                frozen=True,
            )
            foo: str
            settings: Optional[Settings] = None

            @model_validator(mode='before')
            def _initial_validation(cls, values):
                return validation.core.initialize_config(getattr(validators, 'initialize_instance', identity)(values))

            @field_validator('*', mode='before')
            def _validate(cls, value, info):
                field = cls.model_fields[info.field_name]
                field_name = field.alias or info.field_name
                if field_name in info.context['configured_fields']:
                    value = getattr(validators, f'instance_{info.field_name}', identity)(value, field=field)

                return validation.utils.make_immutable(value)

            @model_validator(mode='after')
            def _final_validation(cls, model):
                return validation.core.check_model(getattr(validators, 'check_instance', identity)(model))
        """
    )


def test_deeply_nested_options_without_defaults():
    consumer = get_model_consumer(
        """
        name: test
        version: 0.0.0
        files:
        - name: test.yaml
          options:
          - template: instances
            options:
            - name: aws
              description: words
              options:
              - name: region
                description: words
                value:
                  type: string
              - name: managed_authentication
                description: words
                options:
                - name: enabled
                  description: words
                  value:
                    type: boolean
                    example: false
                    default: false
                - name: role_arn
                  description: words
                  value:
                    type: string
        """
    )

    files = consumer.render()['test.yaml']
    assert 'defaults.py' not in files

    instance_model_contents, instance_model_errors = files['instance.py']
    assert not instance_model_errors
    assert instance_model_contents == normalize_yaml(
        """
        from __future__ import annotations

        from typing import Optional

        from pydantic import BaseModel, ConfigDict, field_validator, model_validator

        from datadog_checks.base.utils.functions import identity
        from datadog_checks.base.utils.models import validation

        from . import validators


        class ManagedAuthentication(BaseModel):
            model_config = ConfigDict(
                arbitrary_types_allowed=True,
                frozen=True,
            )
            enabled: Optional[bool] = None
            role_arn: Optional[str] = None


        class Aws(BaseModel):
            model_config = ConfigDict(
                arbitrary_types_allowed=True,
                frozen=True,
            )
            managed_authentication: Optional[ManagedAuthentication] = None
            region: Optional[str] = None


        class InstanceConfig(BaseModel):
            model_config = ConfigDict(
                validate_default=True,
                arbitrary_types_allowed=True,
                frozen=True,
            )
            aws: Optional[Aws] = None

            @model_validator(mode='before')
            def _initial_validation(cls, values):
                return validation.core.initialize_config(getattr(validators, 'initialize_instance', identity)(values))

            @field_validator('*', mode='before')
            def _validate(cls, value, info):
                field = cls.model_fields[info.field_name]
                field_name = field.alias or info.field_name
                if field_name in info.context['configured_fields']:
                    value = getattr(validators, f'instance_{info.field_name}', identity)(value, field=field)

                return validation.utils.make_immutable(value)

            @model_validator(mode='after')
            def _final_validation(cls, model):
                return validation.core.check_model(getattr(validators, 'check_instance', identity)(model))
        """
    )


def _load_generated_instance_config(files: dict[str, tuple[str, list[str]]], pkg_name: str):
    pkg = types.ModuleType(pkg_name)
    pkg.__path__ = []
    loaded = [pkg_name]
    sys.modules[pkg_name] = pkg
    try:
        for mod_name in ('defaults', 'validators', 'instance'):
            filename = f'{mod_name}.py'
            if filename not in files:
                continue
            full_name = f'{pkg_name}.{mod_name}'
            mod = types.ModuleType(full_name)
            mod.__package__ = pkg_name
            sys.modules[full_name] = mod
            loaded.append(full_name)
            exec(compile(files[filename][0], filename, 'exec'), mod.__dict__)
            setattr(pkg, mod_name, mod)
        return sys.modules[f'{pkg_name}.instance'].InstanceConfig
    finally:
        for name in loaded:
            sys.modules.pop(name, None)


def test_nested_options_with_defaults():
    consumer = get_model_consumer(
        """
        name: test
        version: 0.0.0
        files:
        - name: test.yaml
          options:
          - template: instances
            options:
            - name: aws
              description: words
              default: {}
              options:
              - name: instance_endpoint
                description: words
                value:
                  type: string
                  example: mydb.example.com
              - name: managed-auth
                description: words
                default: {}
                options:
                - name: enabled
                  description: words
                  value:
                    type: boolean
                    example: false
                    default: false
                - name: patterns
                  description: words
                  value:
                    type: array
                    items:
                      type: string
                    default:
                    - plpgsql%
                    minItems: 1
                - name: timeout
                  description: words
                  value:
                    type: integer
                    minimum: 1
                    default: 30
        """
    )

    files = consumer.render()['test.yaml']

    defaults_contents, defaults_errors = files['defaults.py']
    assert not defaults_errors
    assert defaults_contents == '\n' + normalize_yaml(
        """
        def instance_aws():
            return {'managed-auth': {'enabled': False, 'patterns': ['plpgsql%'], 'timeout': 30}}
        """
    )

    instance_model_contents, instance_model_errors = files['instance.py']
    assert not instance_model_errors
    assert instance_model_contents == normalize_yaml(
        """
        from __future__ import annotations

        from typing import Optional

        from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

        from datadog_checks.base.utils.functions import identity
        from datadog_checks.base.utils.models import validation

        from . import defaults, validators


        class ManagedAuth(BaseModel):
            model_config = ConfigDict(
                arbitrary_types_allowed=True,
                frozen=True,
            )
            enabled: Optional[bool] = False
            patterns: Optional[tuple[str, ...]] = Field(('plpgsql%',), min_length=1)
            timeout: Optional[int] = Field(30, ge=1)


        class Aws(BaseModel):
            model_config = ConfigDict(
                arbitrary_types_allowed=True,
                frozen=True,
            )
            instance_endpoint: Optional[str] = None
            managed_auth: Optional[ManagedAuth] = Field(default_factory=ManagedAuth, alias='managed-auth')


        class InstanceConfig(BaseModel):
            model_config = ConfigDict(
                validate_default=True,
                arbitrary_types_allowed=True,
                frozen=True,
            )
            aws: Optional[Aws] = None

            @model_validator(mode='before')
            def _initial_validation(cls, values):
                return validation.core.initialize_config(getattr(validators, 'initialize_instance', identity)(values))

            @field_validator('*', mode='before')
            def _validate(cls, value, info):
                field = cls.model_fields[info.field_name]
                field_name = field.alias or info.field_name
                if field_name in info.context['configured_fields']:
                    value = getattr(validators, f'instance_{info.field_name}', identity)(value, field=field)
                else:
                    value = getattr(defaults, f'instance_{info.field_name}', lambda: value)()

                return validation.utils.make_immutable(value)

            @model_validator(mode='after')
            def _final_validation(cls, model):
                return validation.core.check_model(getattr(validators, 'check_instance', identity)(model))
        """
    )

    instance_config_cls = _load_generated_instance_config(files, '_test_nested_options_defaults')

    # Omitted parent gets full defaults from defaults.py; example-only fields stay None.
    omitted = instance_config_cls.model_validate({}, context={'configured_fields': set()})
    assert omitted.aws.instance_endpoint is None
    assert omitted.aws.managed_auth.enabled is False
    assert omitted.aws.managed_auth.patterns == ('plpgsql%',)
    assert omitted.aws.managed_auth.timeout == 30

    # Partial outer override preserves nested sub-model defaults via default_factory.
    partial_outer = instance_config_cls.model_validate(
        {'aws': {'instance_endpoint': 'custom.example.com'}},
        context={'configured_fields': {'aws'}},
    )
    assert partial_outer.aws.instance_endpoint == 'custom.example.com'
    assert partial_outer.aws.managed_auth.enabled is False
    assert partial_outer.aws.managed_auth.patterns == ('plpgsql%',)
    assert partial_outer.aws.managed_auth.timeout == 30

    # Partial inner override preserves sibling defaults and immutable tuple type.
    partial_inner = instance_config_cls.model_validate(
        {'aws': {'managed-auth': {'enabled': True}}},
        context={'configured_fields': {'aws'}},
    )
    assert partial_inner.aws.managed_auth.enabled is True
    assert partial_inner.aws.managed_auth.patterns == ('plpgsql%',)
    assert partial_inner.aws.managed_auth.timeout == 30


def test_child_nested_options_default_without_parent_opt_in():
    consumer = get_model_consumer(
        """
        name: test
        version: 0.0.0
        files:
        - name: test.yaml
          options:
          - template: instances
            options:
            - name: aws
              description: words
              options:
              - name: region
                description: words
                value:
                  type: string
                  default: us-east-1
              - name: managed_authentication
                description: words
                default: {}
                options:
                - name: enabled
                  description: words
                  value:
                    type: boolean
                    example: false
                    default: false
        """
    )

    files = consumer.render()['test.yaml']
    assert 'defaults.py' not in files

    instance_model_contents, instance_model_errors = files['instance.py']
    assert not instance_model_errors
    assert (
        '    managed_authentication: Optional[ManagedAuthentication] = Field(default_factory=ManagedAuthentication)\n'
        in instance_model_contents
    )
    assert '    region: Optional[str] = None\n' in instance_model_contents

    instance_config_cls = _load_generated_instance_config(files, '_test_child_default_without_parent')

    omitted = instance_config_cls.model_validate({}, context={'configured_fields': set()})
    assert omitted.aws is None

    partial = instance_config_cls.model_validate(
        {'aws': {'region': 'eu-west-1'}},
        context={'configured_fields': {'aws'}},
    )
    assert partial.aws.region == 'eu-west-1'
    assert partial.aws.managed_authentication is not None
    assert partial.aws.managed_authentication.enabled is False


def test_nested_option_missing_value_and_options_reports_error():
    consumer = get_model_consumer(
        """
        name: test
        version: 0.0.0
        files:
        - name: test.yaml
          options:
          - template: instances
            options:
            - name: aws
              description: words
              options:
              - name: broken
                description: words
        """
    )

    files = consumer.render()['test.yaml']
    _, errors = files['instance.py']
    assert 'Option `aws.broken` must have a `value` or `options` attribute' in errors


@pytest.mark.parametrize(
    ('import_block', 'expected_import'),
    [
        (
            'from pydantic import (\n    BaseModel,\n    ConfigDict,\n)',
            'from pydantic import BaseModel, ConfigDict, Field',
        ),
        (
            'from typing import Optional',
            'from typing import Optional\nfrom pydantic import Field',
        ),
    ],
)
def test_fix_defaults_ensures_field_import(import_block: str, expected_import: str):
    lines = (
        f'{import_block}\n'
        '\n'
        'class Child(BaseModel):\n'
        '    enabled: Optional[bool] = False\n'
        '\n'
        'class Parent(BaseModel):\n'
        '    child: Optional[Child] = {}\n'
    ).splitlines()

    _fix_defaults(lines)
    out = '\n'.join(lines)
    assert expected_import in out
    assert 'child: Optional[Child] = Field(default_factory=Child)' in out
