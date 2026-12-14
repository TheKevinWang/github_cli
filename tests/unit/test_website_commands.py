"""Every website binding must be reachable through the registered typed client."""

import inspect

import pytest

from github_cli import GitHubClient
from github_cli.operations import OPERATIONS, WEBSITE_WORKFLOWS


@pytest.mark.parametrize("name", sorted(WEBSITE_WORKFLOWS))
def test_binding_inputs_match_typed_client_and_authenticated_workflow(name):
    binding = OPERATIONS[name]
    method = getattr(GitHubClient, name.replace(".", "_").replace("-", "_"))
    workflow = WEBSITE_WORKFLOWS[name]
    assert inspect.iscoroutinefunction(method) and inspect.iscoroutinefunction(workflow)
    fields = set(binding.argument_codec.model.model_fields)
    given = dict.fromkeys(fields)
    # Match the way the CLI calls the client and the way the runtime calls the site.
    inspect.signature(method).bind(None, **given)
    inspect.signature(workflow).bind(None, None, **given)
