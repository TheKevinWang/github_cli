import pytest
from website_cli import RunLogger
from website_cli.browser.models import BrowserSnapshot
from website_cli.errors import OperationError
from website_cli.run_logging import inspect_run, read_events

from github_cli.site import Page


async def test_missing_input_logs_target_and_original_failure_with_snapshot(tmp_path):
    class Browser:
        async def snapshot(self):
            return BrowserSnapshot('textbox "Changed name"', 'snapshot-1')

    page = Page(Browser())
    with pytest.raises(OperationError):
        async with RunLogger(tmp_path).operation('github', 'login', 'alice'):
            await page.fill('textbox "Username"', 'alice')
    run_id = next(tmp_path.iterdir()).name
    failure = inspect_run(tmp_path, run_id)['failure']
    assert failure['step_path'] == 'github.login.fill'
    assert failure['data']['target'] == 'textbox "Username"'
    assert failure['data']['matches'] == 0
    assert failure['artifacts']


async def test_absent_optional_control_is_logged_as_skipped(tmp_path):
    class Browser:
        async def snapshot(self):
            return BrowserSnapshot('heading "Account"', 'snapshot-1')

    async with RunLogger(tmp_path).operation('github', 'login', 'alice'):
        assert not await Page(Browser()).click('button "Optional"', optional=True)
    rows = read_events(tmp_path, next(tmp_path.iterdir()).name)['events']
    assert any(row['event'] == 'step.skipped' for row in rows)


async def test_readiness_polls_are_aggregated_without_action_noise(tmp_path, monkeypatch):
    class Browser:
        calls = 0
        async def evaluate_json(self, expression):
            self.calls += 1
            return {'url': 'https://github.com/', 'ready': self.calls >= 3}
    async def sleep(seconds):
        pass
    monkeypatch.setattr('github_cli.site.asyncio.sleep', sleep)
    async with RunLogger(tmp_path).operation('github', 'login', 'alice'):
        await Page(Browser()).wait(lambda state: state['ready'])
    rows = read_events(tmp_path, next(tmp_path.iterdir()).name)['events']
    actions = [row for row in rows if row['event'] == 'step.started']
    assert [row['step_path'] for row in actions] == ['github.login.wait_for_state']
    completed = next(row for row in rows if row['event'] == 'step.completed')
    assert completed['data']['polls'] == 3
