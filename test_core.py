import os
import random
import tempfile

import diskmap_core as c


def test_squarify_invariants():
    random.seed(7)
    for trial in range(200):
        n = random.randint(1, 60)
        values = sorted((random.random() ** 3 * 1000 + 0.01 for _ in range(n)),
                        reverse=True)
        items = [(v, i) for i, v in enumerate(values)]
        W, H = random.uniform(10, 900), random.uniform(10, 700)
        out = c.squarify(items, 0, 0, W, H)
        assert len(out) == n, (len(out), n)

        total_area = sum(w * h for _, _, _, w, h in out)
        assert abs(total_area - W * H) < 1e-6 * W * H, (total_area, W * H)

        scale = W * H / sum(values)
        for payload, x, y, w, h in out:
            assert -1e-9 <= x and -1e-9 <= y
            assert x + w <= W + 1e-6 and y + h <= H + 1e-6
            assert abs(w * h - values[payload] * scale) < 1e-6 * W * H

        # Ueberlappungsfreiheit (nur fuer kleine n, O(n^2))
        if n <= 25:
            for i in range(n):
                for j in range(i + 1, n):
                    _, ax, ay, aw, ah = out[i]
                    _, bx, by, bw, bh = out[j]
                    overlap_x = min(ax + aw, bx + bw) - max(ax, bx)
                    overlap_y = min(ay + ah, by + bh) - max(ay, by)
                    assert overlap_x < 1e-6 or overlap_y < 1e-6
    print("squarify: ok")


def test_squarify_edge_cases():
    assert c.squarify([], 0, 0, 100, 100) == []
    assert c.squarify([(0, "a")], 0, 0, 100, 100) == []
    assert c.squarify([(5, "a")], 0, 0, 0, 100) == []
    single = c.squarify([(5, "a")], 3, 4, 100, 50)
    assert single == [("a", 3, 4, 100, 50)], single
    print("squarify edge cases: ok")


def test_scanner():
    with tempfile.TemporaryDirectory() as tmp:
        os.makedirs(os.path.join(tmp, "media"))
        os.makedirs(os.path.join(tmp, "media", "clips"))
        os.makedirs(os.path.join(tmp, "Foo.app", "Contents"))
        with open(os.path.join(tmp, "media", "a.mov"), "wb") as fh:
            fh.write(b"x" * 300_000)
        with open(os.path.join(tmp, "media", "clips", "b.png"), "wb") as fh:
            fh.write(b"x" * 100_000)
        with open(os.path.join(tmp, "Foo.app", "Contents", "bin"), "wb") as fh:
            fh.write(b"x" * 50_000)
        os.symlink(os.path.join(tmp, "media"), os.path.join(tmp, "link"))
        os.link(os.path.join(tmp, "media", "a.mov"),
                os.path.join(tmp, "hardlink.mov"))

        res = c.scan(tmp, allocated=False)
        root = res.root
        assert root.size == 450_000, root.size          # Hardlink nur 1x
        assert res.files == 3, res.files
        assert root.file_count == 3, root.file_count

        names = {n.name: n for n in root.children}
        assert "link" not in names                       # Symlink ignoriert
        bundle = names["Foo.app"]
        assert bundle.is_bundle and not bundle.children
        assert bundle.size == 50_000

        assert [n.name for n in root.children][0] == "media"   # sortiert
        assert c.category_for(bundle).key == "binary"
        clip = names["media"].children[0]
        assert c.category_for(clip).key == "video"

        biggest = c.largest_leaves(root, 3)
        assert biggest[0].name == "a.mov"
        assert biggest[0].path == os.path.join(tmp, "media", "a.mov")

        # Detach korrigiert alle Elterngroessen
        biggest[0].detach()
        assert root.size == 150_000, root.size
        assert root.file_count == 2

        alloc = c.scan(tmp, allocated=True)
        assert alloc.root.size >= 150_000
    print("scanner: ok")


def test_format_and_guards():
    assert c.format_size(999) == "999 B"
    assert c.format_size(1500) == "1.5 kB"
    assert c.format_size(2_400_000_000) == "2.4 GB"
    assert c.deletion_blocked_reason("/") is not None
    assert c.deletion_blocked_reason("/System/Library") is not None
    assert c.deletion_blocked_reason(os.path.expanduser("~")) is not None
    assert c.deletion_blocked_reason("/tmp/whatever.mov") is None
    print("helpers: ok")


if __name__ == "__main__":
    test_squarify_invariants()
    test_squarify_edge_cases()
    test_scanner()
    test_format_and_guards()
    print("alle Tests bestanden")
