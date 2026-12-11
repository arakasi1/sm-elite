"""RX level meter on repeater tiles (arakasi1/sm-elite#36).

``RxMeter`` is driven with a fake clock and a sleep that only yields, so
nothing here waits on wall-clock time.
"""

import asyncio
import tempfile
import textwrap
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from smelite import demo_network
from smelite.ami import AmiError
from smelite.config import RX_METER_DRIVERS, Settings, load_settings
from smelite.monitor import Engine, Hub
from smelite.rxmeter import COMMANDS, HOLD, INTERVAL, REFUSED_RETRY, SETTLE, STALE, RxLevel, RxMeter, parse_rx_stats

# The line as chan_usbradio prints it (res_usbradio.c ast_radio_print_audio_stats), and as the gate passes it on.
TICKET_LINE = "RxAudioStats: Pk  -2.1  Avg Pwr -32  Min -60  Max -12  dBFS  ClipCnt 0"
LIVE_REPLY = (
    "Response: Success\r\nActionID: 1\r\n"
    "Output: RxAudioStats: Pk  -1.1  Avg Pwr  -9  Min -10  Max  -8  dBFS  ClipCnt 0\r\n\r\n"
)
GATE_REFUSAL = (
    "Response: Error\r\nActionID: 1\r\nMessage: refused: rx_audio_stats is off\r\n"
    "Output: refused: rx_audio_stats is off\r\n\r\n"
)
UNKNOWN_COMMAND = "Response: Success\r\nActionID: 1\r\nOutput: No such command 'susb tune menu-support Y' (type 'core show help susb' for other possible commands)\r\n\r\n"
NO_DEVICE = "Response: Success\r\nOutput: Device usb_1990 is selected, the associated USB device string 1-1.2 was not found\r\n\r\n"
HUB_DEMO = Path(__file__).resolve().parent.parent / "config" / "hub-demo" / "smelite.ini"
LOGIN = {"host": "ridge.demo.invalid", "port": 5038, "user": "demo", "password": ""}


class ParserTests(unittest.TestCase):
    def test_the_ticket_line(self):
        self.assertEqual(parse_rx_stats(TICKET_LINE), RxLevel(peak=-2.1, avg=-32.0, low=-60.0, high=-12.0, clips=0))

    def test_a_live_reply_through_the_gate(self):
        self.assertEqual(parse_rx_stats(LIVE_REPLY), RxLevel(peak=-1.1, avg=-9.0, low=-10.0, high=-8.0, clips=0))

    def test_silence_and_clipping(self):
        line = "RxAudioStats: Pk -96.0  Avg Pwr -96  Min -96  Max -96  dBFS  ClipCnt 0"
        self.assertEqual(parse_rx_stats(line).avg, -96.0)
        hot = "RxAudioStats: Pk  -0.0  Avg Pwr  -4  Min  -9  Max  -2  dBFS  ClipCnt 37"
        self.assertEqual(parse_rx_stats(hot), RxLevel(peak=-0.0, avg=-4.0, low=-9.0, high=-2.0, clips=37))

    def test_replies_without_a_stats_line_are_none(self):
        for raw in (GATE_REFUSAL, UNKNOWN_COMMAND, NO_DEVICE, "", "Response: Success\r\n\r\n",
                    "RxAudioStats: Pk  x  Avg Pwr -32  Min -60  Max -12  dBFS  ClipCnt 0"):
            with self.subTest(raw=raw):
                self.assertIsNone(parse_rx_stats(raw))

    def test_the_payload_names_its_fields(self):
        self.assertEqual(parse_rx_stats(TICKET_LINE).payload(-61.0),
                         {"peak": -2.1, "avg": -32.0, "min": -60.0, "max": -12.0, "clips": 0, "floor": -61.0})
        self.assertIsNone(parse_rx_stats(TICKET_LINE).payload(None)["floor"])

    def test_only_the_exact_commands_the_gate_passes(self):
        self.assertEqual(COMMANDS, {"usbradio": "radio tune menu-support Y", "simpleusb": "susb tune menu-support Y"})
        self.assertEqual(set(COMMANDS), set(RX_METER_DRIVERS))


class SettingTests(unittest.TestCase):
    def load(self, nodes_ini):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "nodes.ini").write_text(textwrap.dedent(nodes_ini))
            (root / "smelite.ini").write_text("[nodes]\nfile = nodes.ini\n")
            return load_settings(root / "smelite.ini")

    def test_off_unless_a_driver_is_named_in_the_stanza_or_a_multinode_section(self):
        settings = self.load("""
            [1990]
            host = a
            role = repeater
            rx_meter = usbradio
            multinodes = 1991,1992
            [1991]
            role = repeater
            rx_meter = SimpleUSB
            [1992]
            role = repeater
            [1996]
            host = b
            role = repeater
            rx_meter = no
        """)
        self.assertEqual({number: settings.node_info(number).rx_meter for number in ("1990", "1991", "1992", "1996")},
                         {"1990": "usbradio", "1991": "simpleusb", "1992": "", "1996": ""})

    def test_an_unknown_driver_is_off_with_a_warning(self):
        with self.assertLogs("smelite", "WARNING"):
            settings = self.load("""
                [1990]
                host = a
                role = repeater
                rx_meter = yes
            """)
        self.assertEqual(settings.node_info("1990").rx_meter, "")


class FakeClock:
    def __init__(self):
        self.now = 1000.0
        self.slept = []

    def __call__(self):
        return self.now

    async def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += max(seconds, 0.0)
        await asyncio.sleep(0)


class MeterTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.clock = FakeClock()
        self.published = []
        self.asked = []
        self.replies = {}
        self.meter = RxMeter(self.publish, ask=self.ask, clock=self.clock, sleep=self.clock.sleep)

    async def asyncTearDown(self):
        await self.meter.close()

    async def publish(self, node, level):
        self.published.append((node, level))

    async def ask(self, node, login, command):
        self.asked.append((node, command))
        reply = self.replies.get(node, LIVE_REPLY)
        if isinstance(reply, Exception):
            raise reply
        return reply

    async def settle(self, rounds=20):
        for _ in range(rounds):
            await asyncio.sleep(0)

    def keyed(self, node="1990", on=True, driver="usbradio"):
        self.meter.update(node, LOGIN, COMMANDS[driver], on)

    async def test_polls_while_keyed_and_clears_the_tile_when_rx_drops(self):
        self.keyed()
        await self.settle()
        self.assertGreater(len(self.asked), 2)
        self.assertEqual(self.asked[0], ("1990", "radio tune menu-support Y"))
        self.assertEqual(self.published[0],
                         ("1990", {"peak": -1.1, "avg": -9.0, "min": -10.0, "max": -8.0, "clips": 0, "floor": -10.0}))
        self.keyed(on=False)
        await self.settle()
        asked = len(self.asked)
        self.assertEqual(self.published[-1], ("1990", None))
        await self.settle()
        self.assertEqual(len(self.asked), asked)
        self.assertNotIn("1990", self.meter.running)

    async def test_the_first_second_of_a_key_up_is_not_shown(self):
        # The driver's figures cover the last second, so at first they hold the noise from before the key-up.
        start = self.clock.now
        published_at = []

        async def publish(node, level):
            published_at.append(self.clock.now - start)
        self.meter.publish = publish
        self.keyed()
        await self.settle(40)
        self.assertGreater(len(self.asked), 3)
        self.assertTrue(published_at)
        self.assertGreaterEqual(min(published_at), SETTLE)

    async def test_readings_from_the_last_moment_before_rx_drops_are_not_shown(self):
        # Between the carrier dropping and a poll seeing RX off, the window fills with squelch noise.
        taken = {}

        async def ask(node, login, command):
            number = len(taken) + 1
            taken[-float(number)] = self.clock.now
            return f"RxAudioStats: Pk -5.0  Avg Pwr -{number}  Min -30  Max -10  dBFS  ClipCnt 0"
        self.meter._ask = ask
        for _ in range(12):  # Polls keep seeing RX for about 2.4 s.
            self.keyed()
            await self.settle(2)
            self.clock.now += 0.2
        dropped = self.clock.now
        self.keyed(on=False)
        await self.settle()
        shown = [level["avg"] for _node, level in self.published if level]
        self.assertTrue(shown)
        self.assertTrue(all(dropped - taken[avg] >= HOLD for avg in shown), (dropped, shown, taken))
        self.assertTrue([avg for avg, when in taken.items() if dropped - when < HOLD and avg not in shown])
        self.assertEqual(self.published[-1], ("1990", None))

    async def test_the_floor_is_the_quietest_frame_of_the_key_up_including_readings_held_back(self):
        # The carrier's own level (CTCSS tone and noise, before the DSP) shows in the quietest 20 ms frame, through speech too.
        start = self.clock.now
        later = iter([-20, -24, -22, -25, -23] + [-21] * 20)

        async def ask(node, login, command):
            # The first second holds squelch noise, whose quietest frame is still loud.
            low = -12 if self.clock.now - start < SETTLE else next(later)
            return f"RxAudioStats: Pk -5.0  Avg Pwr -18  Min {low}  Max -12  dBFS  ClipCnt 0"
        self.meter._ask = ask
        for _ in range(10):
            self.keyed()
            await self.settle(2)
            self.clock.now += INTERVAL
        shown = [level for _node, level in self.published if level]
        self.assertTrue(shown)
        # The first reading shown already counts one behind it (-24), though that one isn't shown yet.
        self.assertEqual((shown[0]["min"], shown[0]["floor"]), (-20.0, -24.0))
        floors = [level["floor"] for level in shown]
        self.assertEqual(floors, sorted(floors, reverse=True))
        self.assertEqual(floors[-1], -25.0)

    async def test_silence_doesn_t_set_the_floor(self):
        # A window of digital silence (-96) mid-key-up would pin the floor far below the carrier.
        start = self.clock.now

        async def ask(node, login, command):
            if self.clock.now - start < SETTLE + 2.0:
                return "RxAudioStats: Pk -96.0  Avg Pwr -96  Min -96  Max -96  dBFS  ClipCnt 0"
            return "RxAudioStats: Pk -5.0  Avg Pwr -18  Min -24  Max -12  dBFS  ClipCnt 0"
        self.meter._ask = ask
        for _ in range(16):
            self.keyed()
            await self.settle(2)
            self.clock.now += INTERVAL
        floors = [level["floor"] for _node, level in self.published if level]
        self.assertIsNone(floors[0])
        self.assertEqual(floors[-1], -24.0)
        self.assertNotIn(-96.0, floors)

    async def test_each_key_up_starts_a_new_floor(self):
        self.replies["1990"] = "RxAudioStats: Pk -5.0  Avg Pwr -30  Min -40  Max -20  dBFS  ClipCnt 0"
        self.keyed()
        await self.settle(40)
        self.keyed(on=False)
        await self.settle()
        self.assertEqual(self.published[-1], ("1990", None))
        count = len(self.published)
        self.replies["1990"] = "RxAudioStats: Pk -5.0  Avg Pwr -18  Min -24  Max -12  dBFS  ClipCnt 0"
        self.keyed()
        await self.settle(40)
        later = [level["floor"] for _node, level in self.published[count:] if level]
        self.assertTrue(later)
        self.assertEqual(set(later), {-24.0})

    async def test_a_key_up_shorter_than_a_second_shows_nothing(self):
        self.keyed()
        await self.settle(4)
        self.keyed(on=False)
        await self.settle()
        self.assertTrue(self.asked)
        self.assertEqual(self.published, [])

    async def test_paces_requests_to_the_interval_with_one_in_flight(self):
        self.keyed()
        await self.settle(6)
        self.assertTrue(self.clock.slept)
        self.assertTrue(all(abs(seconds - INTERVAL) < 1e-9 for seconds in self.clock.slept))
        self.keyed()  # Another poll seeing RX keyed starts no second loop.
        self.assertEqual(len(self.meter.running), 1)

    async def test_a_refusal_publishes_nothing_logs_once_and_waits_before_asking_again(self):
        self.replies["1992"] = GATE_REFUSAL
        with self.assertLogs("smelite.rxmeter", "INFO") as logs:
            self.keyed("1992", driver="simpleusb")
            await self.settle()
            for _ in range(10):  # Polls at 0.4 s keep seeing RX keyed.
                self.clock.now += 0.4
                self.keyed("1992", driver="simpleusb")
                await self.settle()
        self.assertEqual(len(self.asked), 1)
        self.assertEqual(self.published, [])
        self.assertEqual(len(logs.records), 1)
        self.clock.now += REFUSED_RETRY
        with self.assertNoLogs("smelite.rxmeter", "INFO"):  # Still refused: not logged again.
            self.keyed("1992", driver="simpleusb")
            await self.settle()
        self.assertEqual(len(self.asked), 2)
        self.assertEqual(self.published, [])

    async def test_a_refusal_mid_key_up_clears_the_tile(self):
        self.keyed()
        for _ in range(100):  # Until the first reading past SETTLE is shown.
            if self.published:
                break
            await self.settle(1)
        self.assertTrue(self.published)
        self.replies["1990"] = UNKNOWN_COMMAND
        await self.settle()
        self.assertEqual(self.published[-1], ("1990", None))
        self.assertNotIn("1990", self.meter.running)

    async def test_a_dropped_connection_is_quiet_and_held_off(self):
        self.replies["1990"] = AmiError("AMI connection dropped")
        with self.assertNoLogs("smelite.rxmeter", "INFO"):
            self.keyed()
            await self.settle()
            self.keyed()
            await self.settle()
        self.assertEqual(len(self.asked), 1)
        self.assertEqual(self.published, [])

    async def test_stops_when_polls_stop_reporting(self):
        self.keyed()
        await self.settle()
        self.clock.now += STALE + 1
        await self.settle()
        self.assertEqual(self.published[-1], ("1990", None))
        self.assertNotIn("1990", self.meter.running)

    async def test_no_login_is_held_off_quietly(self):
        meter = RxMeter(self.publish, clock=self.clock, sleep=self.clock.sleep)
        with self.assertNoLogs("smelite.rxmeter", "INFO"):
            meter.update("1990", None, COMMANDS["usbradio"], True)
            await self.settle()
        self.assertEqual(self.published, [])
        self.assertNotIn("1990", meter.running)
        await meter.close()

    async def test_a_failing_publish_is_logged_once_and_held_off(self):
        async def broken(node, level):
            raise RuntimeError("socket gone")
        meter = RxMeter(broken, ask=self.ask, clock=self.clock, sleep=self.clock.sleep)
        with self.assertLogs("smelite.rxmeter", "ERROR") as logs:
            meter.update("1990", LOGIN, COMMANDS["usbradio"], True)
            await self.settle()
            meter.update("1990", LOGIN, COMMANDS["usbradio"], True)
            await self.settle()
        self.assertEqual(len(logs.records), 1)
        await meter.close()

    async def test_close_stops_the_loops(self):
        self.keyed()
        self.keyed("1991")
        await self.settle(4)
        await self.meter.close()
        self.assertEqual(self.meter.running, {})



class EngineTests(unittest.IsolatedAsyncioTestCase):
    """What the engine tells the meter after each poll (``Engine._meter_rx``)."""

    def engine(self, settings):
        engine = Engine(settings, auth=None, directory=SimpleNamespace(rows={}))
        engine.rx_meter.update = mock.Mock()
        return engine

    async def asyncTearDown(self):
        await self.built.close()

    def snap(self, node, rx=True, online=True):
        return {"node": node, "online": online, "rx_keyed": rx}

    async def test_a_metered_repeater_is_asked_while_keyed_and_watched(self):
        self.built = engine = self.engine(load_settings(HUB_DEMO))
        update = engine.rx_meter.update
        engine._meter_rx(self.snap("1990"), {"1990"})
        node, login, command, keyed = update.call_args.args
        self.assertEqual((node, command, keyed), ("1990", "radio tune menu-support Y", True))
        self.assertEqual(login, engine.settings.node_by_id("1990").ami())
        for snapshot, watched in ((self.snap("1990", rx=False), {"1990"}), (self.snap("1990", online=False), {"1990"}),
                                  (self.snap("1990"), {"1993"})):
            engine._meter_rx(snapshot, watched)
            self.assertIs(update.call_args.args[3], False, (snapshot, watched))
        engine._meter_rx(self.snap("1992"), {"1992"})
        self.assertEqual(update.call_args.args[2:], ("susb tune menu-support Y", True))

    async def test_hubs_and_repeaters_without_rx_meter_are_never_asked(self):
        self.built = engine = self.engine(load_settings(HUB_DEMO))
        for node in ("1993", "1994", "1996"):
            engine._meter_rx(self.snap(node), {node})
        engine.rx_meter.update.assert_not_called()

    async def test_a_site_with_no_roles_never_meters(self):
        settings = Settings(demo=True)
        self.built = engine = self.engine(settings)
        for node in ("1998", "1999"):
            engine._meter_rx(self.snap(node), {node})
        engine.rx_meter.update.assert_not_called()


class DemoTests(unittest.TestCase):
    """The hub demo's replies: levels while the script keys a repeater, silence otherwise, no simpleusb driver."""

    def at(self, second):
        return demo_network.TRAFFIC_CYCLE * 1000 + second

    def test_ridge_hill_is_hot_and_mesa_peak_weak_while_keyed(self):
        ridge = parse_rx_stats(demo_network.rx_stats("1990", COMMANDS["usbradio"], self.at(4)))
        mesa = parse_rx_stats(demo_network.rx_stats("1991", COMMANDS["usbradio"], self.at(44)))
        self.assertGreater(ridge.avg, -12)
        self.assertLess(mesa.avg, -25)
        self.assertGreater(ridge.avg, mesa.avg)

    def test_a_keyed_repeater_has_a_carrier_floor_below_its_talker(self):
        # Like a real usbradio input: the quietest frame sits at the carrier, the loudest well above it.
        for node, second in (("1990", 4), ("1991", 44)):
            with self.subTest(node=node):
                level = parse_rx_stats(demo_network.rx_stats(node, COMMANDS["usbradio"], self.at(second)))
                self.assertGreater(level.low, -60)
                self.assertGreaterEqual(level.high - level.low, 6)
                self.assertGreater(level.avg, level.low)

    def test_mesa_peak_rises_less_above_its_carrier_than_ridge_hill(self):
        ridge = parse_rx_stats(demo_network.rx_stats("1990", COMMANDS["usbradio"], self.at(4)))
        mesa = parse_rx_stats(demo_network.rx_stats("1991", COMMANDS["usbradio"], self.at(44)))
        self.assertGreater(ridge.high - ridge.low, mesa.high - mesa.low)

    def test_silence_while_not_keyed(self):
        quiet = parse_rx_stats(demo_network.rx_stats("1990", COMMANDS["usbradio"], self.at(30)))
        self.assertEqual((quiet.avg, quiet.peak, quiet.clips), (-96.0, -96.0, 0))

    def test_a_simpleusb_command_finds_no_driver(self):
        self.assertIsNone(parse_rx_stats(demo_network.rx_stats("1992", COMMANDS["simpleusb"], self.at(41))))


class HubTests(unittest.IsolatedAsyncioTestCase):
    async def test_levels_go_only_to_pages_watching_the_repeater(self):
        hub = Hub()
        watching, elsewhere = mock.AsyncMock(), mock.AsyncMock()
        hub.add(watching)
        hub.add(elsewhere)
        hub.subscribe(watching, {"1990"})
        hub.subscribe(elsewhere, {"1991"})
        await hub.publish_rx_level("1990", {"avg": -9.0})
        await hub.publish_rx_level("1990", None)
        self.assertEqual([call.args[0] for call in watching.send_json.await_args_list],
                         [{"type": "rx_level", "node": "1990", "data": {"avg": -9.0}},
                          {"type": "rx_level", "node": "1990", "data": None}])
        elsewhere.send_json.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
