"""UE 5.8 compact class registration records (synthetic only; no game data).

UE 5.8 FClassRegisterCompiledInInfo is {Register, Name, Info, VersionInfo} (0x20 bytes, the shape of
an enum record); 4.x-5.7 records are {OuterRegister, InnerRegister, Name, Info, VersionInfo}. The
one function pointer of a compact record is the class's FClassParams.ClassNoRegisterFunc.
"""
import os, struct, tempfile, unittest
from pathlib import Path
from test_ue_usmap import Img, BASE, synth
from usmap_generator.engine.genusmap import generate, version_estimate
from usmap_generator.engine.scan import Image, Scanner
from usmap_generator.engine import version_markers

T = lambda off: BASE + 0x1000 + off
FILLERS = [f"Filler{k}" for k in range(9)]


def prop(im, name, gen, off):
    return im.put(".rdata", struct.pack("<QQQBxxxIQQHHxxxxQQ", im.cstr(name), 0, 0, gen, 0x45, 0, 0, 1, off, 0, 0))


def class_params(im, noreg, deps, props):
    arr = im.put(".rdata", b"".join(struct.pack("<Q", p) for p in props))
    dl = im.put(".rdata", b"".join(struct.pack("<Q", d) for d in deps))
    cpp = im.put(".data", bytes(16))
    bits = len(deps) | len(props) << 15
    return im.put(".data", struct.pack("<QQQQQQQII", noreg, 0, cpp, dl, 0, arr, 0, bits, 0x10000000))


def code(im, va, data):
    o = va - BASE - 0x1000
    im.buf[".text"][o:o + len(data)] = data


def jmp(src, dst, prefix=b""):
    return prefix + b"\xe9" + struct.pack("<i", dst - (src + len(prefix) + 5))


def image(shape, folded=True):
    """Classes Base {A}, Child : Base {B} and nine fillers {V}, registered in one table.
    shape "compact": UE 5.8 records, preceded by an unrelated code pointer (the table-boundary
    window); shape "legacy": 4.x-5.7 records. folded: the super dependency of Child is Base's
    StaticClass itself; otherwise a distinct thunk into the same function."""
    im = synth("P5x")
    names = ["Base", "Child"] + FILLERS
    statics = {n: T(0x800 + 0x20 * k) for k, n in enumerate(names)}      # StaticClass thunks
    bodies = {n: T(0xC00 + 0x10 * k) for k, n in enumerate(names)}        # their shared targets
    outers = {n: T(0xE00 + 0x10 * k) for k, n in enumerate(names)}        # 5.7 OuterRegister
    for n in names:
        code(im, statics[n], jmp(statics[n], bodies[n], b"\x31\xc9"))      # xor ecx, ecx; jmp body
        code(im, bodies[n], b"\xc3"); code(im, outers[n], b"\xc3")
    dep = T(0xFF0)
    code(im, dep, jmp(dep, bodies["Base"], b"\xb9\x01\x00\x00\x00"))       # mov ecx, 1; jmp body
    obj = T(0x10)
    if shape == "legacy": child_dep = outers["Base"]
    else: child_dep = statics["Base"] if folded else dep
    class_params(im, statics["Base"], [obj], [prop(im, "A", 3, 0)])
    class_params(im, statics["Child"], [child_dep], [prop(im, "B", 3, 4)])
    for n in FILLERS: class_params(im, statics[n], [obj], [prop(im, "V", 3, 0)])
    info = im.put(".data", bytes(32))
    wide = {n: im.wstr(("A" if n == "Base" else "U") + n) for n in names}
    if shape == "compact":
        table = struct.pack("<Q", T(0x30)) + b"".join(struct.pack("<QQQQ", statics[n], wide[n], info, 0) for n in names)
    else:
        table = b"".join(struct.pack("<QQQQQ", outers[n], statics[n], wide[n], info, 0) for n in names)
    im.put(".rdata", table)
    return im


def unwrapped(im, path):
    im.build(path)
    data = Path(path).read_bytes()
    Path(path).write_bytes(data.replace(b".bind\0\0\0", b".safe\0\0\0", 1))


def run(im, code_links=False):
    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "synth.exe")
        if code_links: unwrapped(im, p)
        else: im.build(p)
        return generate(p, code_links=code_links)


class CompactClassRecords(unittest.TestCase):
    def check_named(self, s):
        self.assertEqual([x["name"] for x in s["Base"]["props"]], ["A"])
        self.assertEqual([x["name"] for x in s["Child"]["props"]], ["B"])
        for n in FILLERS: self.assertEqual([x["name"] for x in s[n]["props"]], ["V"], n)

    def test_legacy_records_are_unchanged(self):
        e, s, rep = run(image("legacy"))
        self.check_named(s)
        self.assertEqual(s["Child"]["super"], "Base")
        self.assertNotIn("classRecords", rep)
        self.assertEqual(rep["counts"]["classesUnnamed"], 0)

    def test_compact_records_name_every_class(self):
        e, s, rep = run(image("compact"))
        self.check_named(s)
        self.assertEqual(rep["classRecords"]["records"], 11)
        self.assertEqual(rep["counts"]["classesUnnamed"], 0)
        self.assertEqual(rep["counts"]["classRegs"], 11)
        # the boundary window's preceding code pointer never becomes a class constructor
        self.assertEqual(s["Child"]["super"], "Base")
        self.assertEqual(rep["engineVersionEstimate"]["version"], "5.8")
        # compact class records are not enums
        self.assertFalse(any(n in e for n in ["Base", "Child"] + FILLERS))

    def test_without_the_change_compact_classes_go_unnamed(self):
        im = image("compact")
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "synth.exe"); im.build(p)
            sc = Scanner(Image(p)); sc.prepare()
            two, one = sc.registrations()
            noregs = {x["noreg"] for x in sc.classes_raw("C5x")}
            # old join (InnerRegister in noregs): only the table-boundary window, with a wrong Outer
            old = [(a, b, w) for _, (a, b, w) in two if b in noregs]
            self.assertEqual(len(old), 1)
            self.assertEqual(old[0][0], T(0x30))
            self.assertEqual(sc.adopt_compact_class_records(noregs), 11)
            two, one = sc.registrations()
            joined = {w for _, (a, b, w) in two if b in noregs}
            self.assertEqual(len(joined), 11)
            self.assertTrue(all(a == b for _, (a, b, w) in two if b in noregs))
            self.assertFalse(any(a in noregs for _, (a, w) in one))

    def test_legacy_records_are_not_adopted(self):
        im = image("legacy")
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "synth.exe"); im.build(p)
            sc = Scanner(Image(p)); sc.prepare()
            before = sc.registrations()
            noregs = {x["noreg"] for x in sc.classes_raw("C5x")}
            # the one-pointer window inside each legacy record (InnerRegister, Name, Info) exists ...
            self.assertEqual(sum(a in noregs for _, (a, w) in before[1]), 11)
            # ... but every such function is already joined by the two-pointer pattern
            self.assertEqual(sc.adopt_compact_class_records(noregs), 0)
            self.assertIs(sc.registrations(), before)

    def test_super_through_distinct_thunk_needs_code_links(self):
        _, s, rep = run(image("compact", folded=False))
        self.check_named(s)
        self.assertIsNone(s["Child"]["super"])            # data only: no code read, no guess
        _, s, rep = run(image("compact", folded=False), code_links=True)
        self.check_named(s)
        self.assertEqual(s["Child"]["super"], "Base")

    def test_version_floor(self):
        chosen = {"prop": "P5x"}
        self.assertEqual(version_estimate(None, chosen, {}, True)["version"], "5.8")
        self.assertEqual(version_estimate(None, chosen, {})["version"], "5.x")
        self.assertEqual(version_estimate("5.7", chosen, {}, True)["version"], "5.7")   # build string wins
        self.assertTrue(version_markers.older("5.7", "5.8"))
        self.assertFalse(version_markers.older("5.8", "5.8"))


class VersionWarnings(unittest.TestCase):
    def test_compact_records_floor(self):
        from usmap_generator.pipeline import compact_records_floor
        self.assertEqual(compact_records_floor("5.6", False), ("5.6", "type names", None))
        self.assertEqual(compact_records_floor("5.8", True), ("5.8", "type names", None))
        self.assertEqual(compact_records_floor(None, True), ("5.8", "class registration records", None))
        v, basis, warning = compact_records_floor("5.6", True)
        self.assertEqual((v, basis), ("5.8", "class registration records"))
        self.assertIn("suggest 5.6; using 5.8", warning)

    def test_pooled_table_warning(self):
        from usmap_generator.pipeline import pooled_table_warning, spelling_table, table_for_version
        key, _ = table_for_version(spelling_table(), "5.8")
        self.assertEqual(key, "5")
        self.assertIn("pooled 5.x table", pooled_table_warning("5.8", key))
        self.assertIsNone(pooled_table_warning("5.7", table_for_version(spelling_table(), "5.7")[0]))
        self.assertIsNone(pooled_table_warning("5.x", "5"))       # no minor version named
        self.assertIsNone(pooled_table_warning(None, None))


class Markers(unittest.TestCase):
    def test_58_markers_need_58_names(self):
        m = version_markers.load()
        self.assertIn("5.8", m)
        older = {n for v in ("5.6", "5.7") for n in m[v]["introduced"]}
        self.assertNotEqual(version_markers.estimate(older, 5, m), "5.8")
        self.assertEqual(version_markers.estimate(older | set(m["5.8"]["introduced"]), 5, m), "5.8")


class Thunks(unittest.TestCase):
    def test_thunk_target(self):
        from usmap_generator.engine.code_links import CodeLinks
        from usmap_generator.engine.genusmap import im_functions
        im = image("compact", folded=False)
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "synth.exe"); unwrapped(im, p)
            links = CodeLinks(Image(p), im_functions(Image(p)))
            body = T(0xC00)
            self.assertEqual(links.thunk_target(T(0x800)), body)      # xor ecx, ecx; jmp
            self.assertEqual(links.thunk_target(T(0xFF0)), body)      # mov ecx, 1; jmp
            self.assertEqual(links.thunk_target(body), body)          # ret: no thunk
            code(im, T(0x900), b"\x48\x83\xec\x28" + jmp(T(0x904), body))   # sub rsp first: no thunk
            unwrapped(im, p)
            links = CodeLinks(Image(p), im_functions(Image(p)))
            self.assertEqual(links.thunk_target(T(0x900)), T(0x900))


if __name__ == "__main__":
    unittest.main()
