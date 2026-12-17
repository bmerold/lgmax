#!/usr/bin/env python3
"""decomp_paths.decomp_path keeps decomp-supplied paths inside the checkout.

Run: python3 -m unittest test_decomp_paths
"""
import os, tempfile, unittest
from decomp_paths import decomp_path, DecompPathError


class DecompPathTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        # realpath: macOS puts the temp dir behind the /var -> /private/var link
        top = os.path.realpath(self.tmp.name)
        self.root = os.path.join(top, "pokefirered")
        self.outside = os.path.join(top, "secret")
        os.makedirs(os.path.join(self.root, "data/layouts/Route1"))
        os.makedirs(self.outside)
        open(os.path.join(self.outside, "id_ed25519"), "w").close()

    def tearDown(self):
        self.tmp.cleanup()

    def test_path_inside_the_checkout_resolves(self):
        got = decomp_path("data/layouts/Route1/map.bin", self.root)
        self.assertEqual(got, os.path.join(self.root, "data/layouts/Route1/map.bin"))

    def test_dotdot_escape_is_refused(self):
        with self.assertRaises(DecompPathError):
            decomp_path("../../etc/passwd", self.root)
        with self.assertRaises(DecompPathError):
            decomp_path("data/../../secret/id_ed25519", self.root)

    def test_absolute_path_outside_is_refused(self):
        with self.assertRaises(DecompPathError):
            decomp_path("/etc/passwd", self.root)

    def test_symlink_escaping_the_checkout_is_refused(self):
        link = os.path.join(self.root, "data/layouts/Route1/map.bin")
        os.symlink(os.path.join(self.outside, "id_ed25519"), link)
        with self.assertRaises(DecompPathError):
            decomp_path("data/layouts/Route1/map.bin", self.root)

    def test_sibling_with_a_shared_prefix_is_refused(self):
        # "pokefirered-evil" starts with "pokefirered": a string-prefix check
        # would wave it through, a path-component check must not.
        os.makedirs(self.root + "-evil")
        with self.assertRaises(DecompPathError):
            decomp_path("../pokefirered-evil/x", self.root)


if __name__ == "__main__":
    unittest.main()
