# (C) Datadog, Inc. 2026-present
# All rights reserved
# Licensed under a 3-clause BSD style license (see LICENSE)
from ...utils import get_model_consumer


def test_nested_require_trusted_provider_emits_secure_field_paths():
    """Nested options marked with require_trusted_provider are emitted as dotted SECURE_FIELD_PATHS."""
    consumer = get_model_consumer(
        """
        name: test
        version: 0.0.0
        files:
        - name: test.yaml
          options:
          - template: instances
            options:
            - name: ssl
              description: words
              value:
                type: object
                properties:
                - name: ca
                  type: string
                  require_trusted_provider: true
                - name: check_hostname
                  type: boolean
            - name: rest_api_options
              description: words
              options:
              - name: tls_ca_cert
                description: words
                value:
                  type: string
                  require_trusted_provider: true
        """
    )

    model_definitions = consumer.render()
    instance_model_contents, instance_model_errors = model_definitions['test.yaml']['instance.py']

    assert not instance_model_errors
    assert "SECURE_FIELD_PATHS = frozenset(['rest_api_options.tls_ca_cert', 'ssl.ca'])" in instance_model_contents
    # Without the validator, the constant would be declared but never enforced.
    assert (
        "validation.security.check_secure_field_paths(values, SECURE_FIELD_PATHS, info.context.get('security_config'))"
        in instance_model_contents
    )
    # The marker must not leak into the generated model as a field or annotation.
    assert 'require_trusted_provider' not in instance_model_contents
