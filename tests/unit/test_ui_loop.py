import asyncio
import importlib
import os

import pytest
import uvicorn
from click.testing import CliRunner

from traderharness.cli import main


@pytest.mark.skipif(os.name != 'nt', reason='Windows socket reset teardown contract')
def test_ui_uses_owned_selector_loop_without_changing_global_policy(monkeypatch):
    monkeypatch.setenv('PYTHONHASHSEED', '0')
    observed = {}
    policy = asyncio.get_event_loop_policy()

    class Server:
        def __init__(self, config):
            self.config = config
            self.started = True

        async def serve(self, sockets=None):
            observed.update(selector=isinstance(asyncio.get_running_loop(), asyncio.SelectorEventLoop),
                            host=self.config.host, port=self.config.port, factory=self.config.factory)

        def run(self, sockets=None):
            asyncio.run(self.serve(sockets=sockets))

    monkeypatch.setattr(uvicorn, 'Server', Server)
    monkeypatch.setattr(importlib.import_module('uvicorn.main'), 'Server', Server)
    result = CliRunner().invoke(main, ['ui', '--port', '18001'])
    assert result.exit_code == 0, result.output
    assert observed == {'selector': True, 'host': '127.0.0.1', 'port': 18001, 'factory': True}
    assert asyncio.get_event_loop_policy() is policy
