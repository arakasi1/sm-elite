"""Last heard by origin: per-node key-ups grouped into transmissions."""

import unittest

from smelite.history import Keyup
from smelite.network import transmissions

HUB, EVENT_1 = "1993", "1994"
RIDGE, MESA, CANYON = "1990", "1991", "1992"
WATCHED = [HUB, EVENT_1, RIDGE, MESA, CANYON]
HUBS = [HUB, EVENT_1]
OUTSIDE = "1981"


class Rows:
    """Stored and live key-ups the way the history store and key tracker hand them out."""

    def __init__(self):
        self.rows = []

    def add(self, node, source, started, ended=None, desc=""):
        keyup = Keyup(node=node, source=source, desc=desc, started=started, ended=ended, id=len(self.rows) + 1)
        self.rows.append(keyup.as_dict(now=1000.0))
        return self.rows[-1]["id"]


def merge(rows, watched=WATCHED, hubs=HUBS, **kwargs):
    return transmissions(rows.rows, watched, hubs, now=1000.0, **kwargs)


class TransmissionTests(unittest.TestCase):
    def test_rf_key_up_heard_across_the_hub_is_one_transmission_at_its_origin(self):
        rows = Rows()
        origin = rows.add(RIDGE, "local", 100.2, 104.2, desc="Local radio")
        rows.add(HUB, RIDGE, 100.0, 104.1)
        rows.add(MESA, HUB, 100.1, 104.3)
        rows.add(CANYON, HUB, 100.1, 104.2)
        [one] = merge(rows)
        self.assertEqual(one["id"], origin)
        self.assertEqual((one["node"], one["source"], one["kind"]), (RIDGE, "local", "local"))
        self.assertEqual(one["hubs"], [HUB])
        self.assertEqual(one["heard_on"], [RIDGE, HUB, MESA, CANYON])
        self.assertEqual((one["started"], one["seconds"]), (100.2, 4.0))

    def test_outside_talker_on_the_hub_is_one_transmission_with_its_callsign(self):
        rows = Rows()
        rows.add(HUB, OUTSIDE, 200.0, 205.0, desc="W7TKG Home station Elsewhere")
        rows.add(RIDGE, HUB, 200.0, 205.1)
        rows.add(MESA, HUB, 200.1, 205.0)
        [one] = merge(rows)
        self.assertEqual((one["node"], one["source"], one["kind"]), (HUB, OUTSIDE, "link"))
        self.assertEqual(one["desc"], "W7TKG Home station Elsewhere")
        self.assertEqual(one["hubs"], [HUB])
        self.assertEqual(one["heard_on"], [HUB, RIDGE, MESA])
        self.assertEqual(one["seconds"], 5.0)

    def test_a_talker_on_a_hub_counts_for_that_hub_only_when_another_hub_is_linked_to_it(self):
        rows = Rows()
        rows.add(HUB, OUTSIDE, 200.0, 205.0)
        rows.add(EVENT_1, HUB, 200.0, 205.0)
        [one] = merge(rows)
        self.assertEqual(one["hubs"], [HUB])
        self.assertEqual(one["heard_on"], [HUB, EVENT_1])

    def test_a_one_second_rf_key_up_is_a_kerchunk_and_a_two_second_one_is_not(self):
        rows = Rows()
        rows.add(RIDGE, "local", 300.0, 301.0)
        rows.add(MESA, "local", 310.0, 312.0)
        rows.add(CANYON, "local", 320.0)  # still keyed: its length isn't known yet
        merged = {item["node"]: item["kerchunk"] for item in merge(rows)}
        self.assertEqual(merged, {RIDGE: True, MESA: False, CANYON: False})

    def test_kerchunk_threshold_is_a_setting(self):
        rows = Rows()
        rows.add(RIDGE, "local", 300.0, 302.0)
        [one] = merge(rows, kerchunk_seconds=2.5)
        self.assertTrue(one["kerchunk"])

    def test_with_roles_only_a_repeaters_own_key_ups_are_kerchunks(self):
        rows = Rows()
        rows.add(RIDGE, "local", 300.0, 301.0)
        rows.add(HUB, "local", 310.0, 311.0)
        merged = {item["node"]: item["kerchunk"] for item in merge(rows, repeaters=[RIDGE, MESA, CANYON])}
        self.assertEqual(merged, {RIDGE: True, HUB: False})

    def test_short_link_key_ups_are_never_kerchunks(self):
        rows = Rows()
        rows.add(HUB, OUTSIDE, 300.0, 300.4)
        [one] = merge(rows)
        self.assertFalse(one["kerchunk"])

    def test_overlapping_talkers_on_two_repeaters_stay_two_transmissions(self):
        rows = Rows()
        rows.add(RIDGE, "local", 40.0, 44.0)
        rows.add(MESA, "local", 43.0, 46.0)
        rows.add(HUB, RIDGE, 40.0, 44.0)
        rows.add(HUB, MESA, 43.0, 46.0)
        # Canyon Point hears both through the hub as one long link key-up.
        rows.add(CANYON, HUB, 40.0, 46.0)
        rows.add(MESA, HUB, 40.0, 44.0)
        rows.add(RIDGE, HUB, 43.0, 46.0)
        merged = merge(rows)
        self.assertEqual([(item["node"], item["source"]) for item in merged], [(MESA, "local"), (RIDGE, "local")])
        self.assertEqual([item["hubs"] for item in merged], [[HUB], [HUB]])
        self.assertEqual([item["heard_on"] for item in merged], [[MESA, HUB, RIDGE, CANYON], [RIDGE, HUB, MESA, CANYON]])

    def test_talker_in_another_hub_is_not_heard_on_the_first_hubs_repeaters(self):
        rows = Rows()
        rows.add(RIDGE, "local", 40.0, 44.0)
        rows.add(HUB, RIDGE, 40.0, 44.0)
        rows.add(MESA, HUB, 40.0, 44.0)
        rows.add(EVENT_1, "1983", 41.0, 45.0)
        merged = merge(rows)
        self.assertEqual([item["heard_on"] for item in merged], [[EVENT_1], [RIDGE, HUB, MESA]])
        self.assertEqual([item["hubs"] for item in merged], [[EVENT_1], [HUB]])

    def test_an_echo_from_another_time_does_not_join(self):
        rows = Rows()
        rows.add(RIDGE, "local", 100.0, 104.0)
        rows.add(HUB, RIDGE, 130.0, 134.0)  # its origin was never seen
        later, first = merge(rows)
        self.assertEqual(first["heard_on"], [RIDGE])
        self.assertEqual(first["hubs"], [])
        self.assertEqual((later["node"], later["source"], later["heard_on"]), (HUB, RIDGE, [HUB]))

    def test_an_echo_whose_source_has_no_row_then_is_its_own_transmission(self):
        # The repeater can't be read, so the hub's link from it is all there is.
        rows = Rows()
        echo = rows.add(HUB, RIDGE, 100.0, 104.0, desc="Ridge Hill")
        rows.add(MESA, HUB, 100.1, 104.1)
        [one] = merge(rows)
        self.assertEqual((one["id"], one["node"], one["source"], one["kind"]), (echo, HUB, RIDGE, "link"))
        self.assertEqual(one["heard_on"], [HUB, MESA])
        self.assertEqual(one["hubs"], [HUB])

    def test_a_live_echo_waits_a_moment_for_its_origin(self):
        # A receiver is only seen keyed at a poll, so its row can start a little after the hub's link.
        rows = Rows()
        rows.add(HUB, RIDGE, 999.5)
        self.assertEqual(merge(rows), [])
        rows = Rows()
        rows.add(HUB, RIDGE, 990.0)
        [one] = merge(rows)
        self.assertEqual((one["node"], one["source"], one["live"]), (HUB, RIDGE, True))

    def test_a_live_origin_is_a_live_transmission_with_its_live_echoes(self):
        rows = Rows()
        rows.add(RIDGE, "local", 990.0)
        rows.add(HUB, RIDGE, 989.8)
        [one] = merge(rows)
        self.assertTrue(one["live"])
        self.assertEqual(one["heard_on"], [RIDGE, HUB])
        self.assertEqual(one["hubs"], [HUB])


class NoRolesTests(unittest.TestCase):
    def test_unlinked_nodes_keep_every_row_as_it_was(self):
        rows = Rows()
        rows.add("1998", "local", 10.0, 16.0, desc="Local radio")
        rows.add("1998", "27339", 20.0, 26.0, desc="W2CRA East Coast Reflector")
        rows.add("1999", "local", 30.0, 30.3, desc="Local radio")
        merged = transmissions(rows.rows, ["1998", "1999"], now=1000.0)
        plain = [{key: item[key] for key in rows.rows[0]} for item in merged]
        self.assertEqual(plain, sorted(rows.rows, key=lambda row: row["started"], reverse=True))
        self.assertEqual([item["heard_on"] for item in merged], [["1999"], ["1998"], ["1998"]])
        self.assertEqual([item["hubs"] for item in merged], [[], [], []])
        self.assertEqual([item["kerchunk"] for item in merged], [True, False, False])

    def test_two_linked_nodes_without_roles_merge_echoes_but_name_no_hub(self):
        rows = Rows()
        rows.add("1998", "local", 10.0, 16.0)
        rows.add("1999", "1998", 10.0, 16.0)
        [one] = transmissions(rows.rows, ["1998", "1999"], now=1000.0)
        self.assertEqual((one["node"], one["heard_on"], one["hubs"]), ("1998", ["1998", "1999"], []))

    def test_two_linked_nodes_keep_the_row_when_one_of_them_cant_be_read(self):
        rows = Rows()
        rows.add("1999", "1998", 150.0, 160.0, desc="Demo repeater")
        [one] = transmissions(rows.rows, ["1998", "1999"], now=1000.0)
        self.assertEqual((one["node"], one["source"], one["heard_on"], one["hubs"]), ("1999", "1998", ["1999"], []))
        self.assertFalse(one["kerchunk"])


if __name__ == "__main__":
    unittest.main()
