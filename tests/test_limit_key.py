"""Per-client limits (fork fix, arakasi1/sm-elite#64): which addresses count as one client."""

import unittest

from smelite.limit_key import limit_key


class LimitKeyTests(unittest.TestCase):
    def test_an_ipv6_address_keys_as_its_64(self):
        self.assertEqual(limit_key("2001:db8:1:2:3:4:5:6"), "2001:db8:1:2::/64")
        self.assertEqual(limit_key("2001:db8:1:2::1"), limit_key("2001:db8:1:2:ffff:ffff:ffff:ffff"))

    def test_the_64_boundary_splits_neighbours(self):
        self.assertNotEqual(limit_key("2001:db8:1:2:ffff:ffff:ffff:ffff"), limit_key("2001:db8:1:3::"))

    def test_spellings_of_one_address_share_a_key(self):
        self.assertEqual(limit_key("2001:0DB8:0001:0002:0000:0000:0000:0005"), limit_key("2001:db8:1:2::5"))

    def test_ipv4_keys_as_itself(self):
        self.assertEqual(limit_key("127.0.0.1"), "127.0.0.1")
        self.assertEqual(limit_key("203.0.113.5"), "203.0.113.5")

    def test_an_ipv4_mapped_address_keys_as_the_ipv4_address(self):
        self.assertEqual(limit_key("::ffff:203.0.113.5"), "203.0.113.5")

    def test_anything_else_keys_as_given(self):
        for raw in ("local", "", "not an address", "fe80::1%eth0", "2001:db8::/64"):
            self.assertEqual(limit_key(raw), raw)


if __name__ == "__main__":
    unittest.main()
