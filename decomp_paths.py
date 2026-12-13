"""Confine file paths the decomp hands us to the decomp checkout.

Some paths are not ours but the decomp's: layouts.json's `blockdata_filepath`,
the INCBIN strings in src/data/graphics/*.h and object_events/*.h, directory
names under data/tilesets/. A tampered checkout could aim one at `../../.ssh/…`
or an absolute path, and render_maps.py would encode the bytes it read (map.bin
is raw, up to W*H*2 of them) into a published map PNG. Every such read goes
through `decomp_path`, which resolves symlinks before deciding, so a link inside
the checkout that points out of it is refused too.
"""
import os


class DecompPathError(ValueError):
    """A decomp-supplied path that resolves outside the checkout."""


def decomp_path(path, root):
    """`path` (relative to `root`, or absolute) -> its real path, provided that
    lies inside `root`; raises DecompPathError otherwise. Only the location is
    checked: a missing file is the caller's business, as before."""
    real_root = os.path.realpath(root)
    real = os.path.realpath(os.path.join(real_root, path))
    if os.path.commonpath([real_root, real]) != real_root:
        raise DecompPathError(
            f"decomp path {path!r} resolves to {real}, outside the checkout "
            f"{real_root}; refusing to read it")
    return real
