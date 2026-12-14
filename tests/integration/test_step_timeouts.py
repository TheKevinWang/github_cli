import asyncio

import pytest
from website_cli import StepTimeoutError

from github_cli.site import Page


async def test_readiness_deadline_covers_a_blocked_browser_poll():
    closed = []

    class Browser:
        async def evaluate_json(self, expression):
            try:
                await asyncio.Event().wait()
            finally:
                closed.append(True)

    with pytest.raises(StepTimeoutError) as caught:
        await asyncio.wait_for(Page(Browser()).wait(lambda state: False, timeout=0.015), 1)
    assert caught.value.details == {"step": "wait_for_state", "reason": "deadline"}
    assert closed == [True]
