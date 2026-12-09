import asyncio
import unittest
from types import SimpleNamespace
from unittest import mock

from smelite import ami


class AmiPoolDropTests(unittest.IsolatedAsyncioTestCase):
    HOST = {"host": "192.0.2.1", "port": 5038, "user": "admin", "password": "x"}

    async def call_with(self, error):
        pool = ami.AmiPool()
        client = SimpleNamespace(alive=True, abort=mock.Mock(), close=mock.AsyncMock())
        with mock.patch.object(ami.AmiClient, "connect", mock.AsyncMock(return_value=client)):
            with self.assertRaises(type(error)):
                await pool.call(self.HOST, mock.AsyncMock(side_effect=error))
        return pool, client

    async def test_cancelled_request_drops_the_connection(self):
        pool, client = await self.call_with(asyncio.CancelledError())
        self.assertEqual(pool._clients, {})
        client.abort.assert_called_once()

    async def test_unexpected_error_drops_the_connection(self):
        pool, client = await self.call_with(RuntimeError("boom"))
        self.assertEqual(pool._clients, {})
        client.abort.assert_called_once()

    async def test_ami_error_closes_politely(self):
        pool, client = await self.call_with(ami.AmiError("dropped"))
        self.assertEqual(pool._clients, {})
        client.close.assert_awaited_once()
        client.abort.assert_not_called()


class AmiRequestTests(unittest.IsolatedAsyncioTestCase):
    async def test_line_breaks_in_a_header_are_refused(self):
        writer = mock.Mock()
        client = ami.AmiClient(mock.Mock(), writer)
        for bad in ("rpt localplay 1998 x\n", "core show uptime\rAction: Logoff"):
            with self.assertRaises(ValueError):
                await client.command(bad)
        writer.write.assert_not_called()


if __name__ == "__main__":
    unittest.main()
