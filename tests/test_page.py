"""What is where on the editor's web page (app/static), read from the files without a browser.

The tests are a description of the layout the author asked for: a later change that moves or drops a part of it fails
one of them.  index.html is parsed into a small tree; the Dust tab button sits in an HTML comment and is not part of it.
"""
import ast
import re
import sys
import unittest
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "app" / "static"
VOID = {"br", "hr", "img", "input", "link", "meta", "source", "area", "base", "col", "embed", "wbr"}


class Node:
    def __init__(self, tag, attrs, parent):
        self.tag, self.attrs, self.parent = tag, dict(attrs), parent
        self.children, self.parts = [], []
        self.index = 0

    @property
    def classes(self):
        return (self.attrs.get("class") or "").split()

    @property
    def text(self):
        """All the text inside, children included, spaces folded."""
        out = []
        for p in self.parts:
            out.append(p if isinstance(p, str) else p.text)
        return " ".join("".join(out).split())

    def walk(self):
        yield self
        for c in self.children:
            yield from c.walk()

    def inside(self, other):
        n = self.parent
        while n:
            if n is other:
                return True
            n = n.parent
        return False


class Tree(HTMLParser):
    def __init__(self, source):
        super().__init__(convert_charrefs=True)
        self.root = Node("#root", [], None)
        self.cur = self.root
        self.count = 0
        self.feed(source)

    def handle_starttag(self, tag, attrs):
        node = Node(tag, attrs, self.cur)
        self.count += 1
        node.index = self.count
        self.cur.children.append(node)
        self.cur.parts.append(node)
        if tag not in VOID:
            self.cur = node

    def handle_endtag(self, tag):
        n = self.cur
        while n is not self.root and n.tag != tag:
            n = n.parent
        if n is not self.root:
            self.cur = n.parent

    def handle_data(self, data):
        self.cur.parts.append(data)
    # comments are dropped on purpose: handle_comment is not overridden


def read(name):
    return (STATIC / name).read_text(encoding="utf-8")


HTML = read("index.html")
TREE = Tree(HTML)
ALL = list(TREE.root.walk())
SCRIPTS = {p.name: p.read_text(encoding="utf-8") for p in sorted(STATIC.glob("*.js"))}
SHEETS = {p.name: p.read_text(encoding="utf-8") for p in sorted(STATIC.glob("*.css"))}


def by_id(i):
    found = [n for n in ALL if n.attrs.get("id") == i]
    return found[0] if found else None


def need(test, i):
    n = by_id(i)
    test.assertIsNotNone(n, f"#{i} is not on the page")
    return n


def under(node, tag=None, pred=None):
    return [n for n in node.walk() if n is not node and (tag is None or n.tag == tag) and (pred is None or pred(n))]


def in_order(test, nodes, what):
    idx = [n.index for n in nodes]
    test.assertEqual(idx, sorted(idx), f"{what}: not in this order in the file")


class TopBarTests(unittest.TestCase):
    def test_title(self):
        """The window title starts with the product's name."""
        title = [n for n in ALL if n.tag == "title"][0]
        self.assertTrue(title.text.startswith("NordicLab OptiScan 135"))

    def test_logo_reads_the_name_in_order(self):
        """The logo says NordicLab, OptiScan, 135, left to right."""
        logo = need(self, "logo")
        self.assertEqual([c.text for c in logo.children], ["NordicLab", "OptiScan", "135"])
        self.assertTrue(logo.inside(need(self, "tabs")))

    def test_logo_is_set_in_impact(self):
        """The author asked for the logo in Impact."""
        rules = re.findall(r"#logo[^{]*\{([^}]*)\}", SHEETS["style.css"])
        self.assertTrue(any(re.search(r"font-family[^;]*Impact", r) for r in rules))

    def test_tabs_follow_the_work(self):
        """Scan, Cut table, Edit, Export: the order a film goes through, and no Dust button while it is put away."""
        nav = need(self, "tabs")
        buttons = under(nav, "button")
        self.assertEqual([b.attrs.get("data-tab") for b in buttons], ["scan", "cut", "edit", "export"])
        self.assertEqual([b.text for b in buttons], ["Scan", "Cut table", "Edit", "Export"])
        self.assertFalse([n for n in ALL if n.attrs.get("data-tab") == "dust"])


class ScannerPanelTests(unittest.TestCase):
    def setUp(self):
        self.panel = need(self, "controls")
        self.scanner = need(self, "scanner")

    def test_panel_is_an_aside_with_side_tabs(self):
        """Scanner, Scans, Calibration are the side tabs of the left panel, in this order."""
        self.assertEqual(self.panel.tag, "aside")
        tabs = under(need(self, "side-tabs"), "button")
        self.assertEqual([b.attrs.get("data-v") for b in tabs], ["scanner", "scans", "calibration"])
        self.assertEqual([b.text for b in tabs], ["Scanner", "Scans", "Calibration"])
        self.assertTrue(need(self, "side-tabs").inside(self.panel))

    def test_step_headings_in_order(self):
        """The scanner's four steps read top to bottom as the work goes."""
        heads = [h for h in under(self.scanner, "h3") if "step" in h.classes]
        self.assertEqual([h.text for h in heads],
                         ["1 · Connect", "2 · Settings", "3 · Preview and scan", "4 · Frame by frame"])
        in_order(self, heads, "step headings")

    def test_step_1_connect(self):
        """Step 1: the status, then the large Connect button, before Eject and New strip."""
        status, conn = need(self, "sc-status"), need(self, "sc-connect")
        eject, new = need(self, "sc-eject"), need(self, "sc-new-strip")
        self.assertIn("big", conn.classes)
        in_order(self, [status, conn, eject, new], "status, Connect, Eject, New strip")
        h1 = [h for h in under(self.scanner, "h3") if h.text.startswith("1")][0]
        h2 = [h for h in under(self.scanner, "h3") if h.text.startswith("2")][0]
        for n in (status, conn, eject, new):
            self.assertTrue(h1.index <= n.index < h2.index, n.attrs["id"])

    def test_step_2_options(self):
        """Step 2: resolution, exposure, sensor width, emulsion side and the film segment are in #sc-options."""
        opts = need(self, "sc-options")
        for i in ("sc-dpi", "sc-exposure", "sc-width", "sc-side", "film"):
            self.assertTrue(need(self, i).inside(opts), i)
        self.assertEqual([b.attrs.get("data-v") for b in under(need(self, "film"), "button")], ["colour", "bw"])

    def test_step_3_preview_then_scan(self):
        """Step 3: Preview comes before Scan, between the options and the frame list."""
        pre, scan = need(self, "sc-preview"), need(self, "sc-scan")
        in_order(self, [need(self, "sc-options"), pre, scan, need(self, "sc-frames")], "options, Preview, Scan, frames")

    def test_step_4_frame_by_frame(self):
        """Step 4: Optimal and OptiScan all above the list, the large Scan these frames last."""
        frames = need(self, "sc-frames")
        parts = [need(self, i) for i in ("sc-frames-best", "sc-frames-colours", "sc-frame-list", "sc-frames-go")]
        for p in parts:
            self.assertTrue(p.inside(frames), p.attrs["id"])
        in_order(self, parts, "step 4")
        self.assertIn("big", parts[-1].classes)
        last = [n for n in under(frames, "button")][-1]
        self.assertIs(last, parts[-1])

    def test_quality_follows_the_scanner(self):
        """Scan quality sits right after the scanner section, in the same panel."""
        q = need(self, "quality")
        self.assertEqual(q.tag, "section")
        siblings = [c for c in self.panel.children if c.tag == "section"]
        self.assertEqual(siblings.index(q), siblings.index(self.scanner) + 1)


class WordsTests(unittest.TestCase):
    def test_scan_tab_buttons_are_words(self):
        """The buttons of the Scan tab's panels (scanner, scans, calibration) are words, not icons: the author could not
        tell what the old icons did."""
        for panel in ("scanner", "scans", "calibration"):
            for n in under(need(self, panel), "button"):
                self.assertNotIn("data-icon", n.attrs, f"#{panel}: {n.attrs.get('id') or n.text}")
                self.assertTrue(n.text, f"#{panel}: a button without words: {n.attrs.get('id')}")

    def test_scan_strip_says_what_it_scans(self):
        """Step 3's scan is of the whole strip; step 4's is of the chosen frames: the two names tell them apart."""
        self.assertEqual(need(self, "sc-scan").text, "Scan strip")
        self.assertEqual(need(self, "sc-frames-go").text, "Scan these frames")

    def test_export_says_which_scan(self):
        """The Export tab names the scan its frames come from: the open scan is not shown anywhere else there."""
        self.assertRegex(SCRIPTS["export.js"], r'\$\("ex-count"\)\.textContent = scan \? `[^`]*\$\{scan\.name\}')


class GoneStaysGoneTests(unittest.TestCase):
    def test_no_cancel_button(self):
        """Eject also stops a pass, so the separate Cancel button stays removed."""
        self.assertIsNone(by_id("sc-cancel"))
        for name, src in SCRIPTS.items():
            self.assertNotIn("sc-cancel", src, name)

    def test_footer_holds_only_saved(self):
        """The footer is the Saved note alone; Export lives on its own tab."""
        footer = [n for n in ALL if n.tag == "footer" and n.inside(need(self, "controls"))]
        self.assertEqual(len(footer), 1)
        self.assertEqual([n.attrs.get("id") for n in under(footer[0])], ["saved"])
        self.assertIsNone(by_id("export"))

    def test_footer_only_where_corrections_are_made(self):
        """"Saved" is about the corrections of Edit: the footer is hidden in Scan, Cut table and Export."""
        self.assertRegex(SHEETS["style.css"], r"#app:is\(\.tab-scan, \.tab-cut, \.tab-export\) footer \{ display: none; \}")

    def test_export_go_is_large(self):
        """The Export tab's button is the large one and the only one that writes."""
        self.assertIn("big", need(self, "ex-go").classes)
        self.assertTrue(need(self, "ex-go").inside(need(self, "export-section")))

    def test_message_card_sits_over_the_picture(self):
        """The scanner's message card is outside the left panel: it lies over the picture."""
        slot = need(self, "sc-slot")
        self.assertFalse(slot.inside(need(self, "controls")))
        self.assertTrue(slot.inside(need(self, "app")))


class HygieneTests(unittest.TestCase):
    def test_ids_are_unique(self):
        """A repeated id makes getElementById and the style sheets pick the wrong element."""
        ids = [n.attrs["id"] for n in ALL if "id" in n.attrs]
        dup = sorted({i for i in ids if ids.count(i) > 1})
        self.assertEqual(dup, [])

    def test_buttons_say_what_they_are(self):
        """A button has visible text or a title, so that a person (or a screen reader) can tell what it does."""
        bad = [n.attrs.get("id") or n.attrs.get("data-v") or n.attrs.get("data-tab")
               for n in ALL if n.tag == "button" and not n.text and not n.attrs.get("title")]
        self.assertEqual(bad, [])

    def test_scanner_buttons_have_tooltips(self):
        """Every button on the scanner panel has a title: the tooltip says what it does."""
        bad = [n.attrs.get("id") or n.text for n in under(need(self, "scanner"), "button") if not n.attrs.get("title")]
        self.assertEqual(bad, [])

    def known_ids(self):
        ids = {n.attrs["id"] for n in ALL if "id" in n.attrs}
        for src in SCRIPTS.values():
            ids.update(re.findall(r"""\bid=\\?["']([\w-]+)""", src))
            ids.update(re.findall(r"""\.id\s*=\s*["']([\w-]+)["']""", src))
            ids.update(re.findall(r"""\bmake\(\s*["'][\w-]+["']\s*,\s*["']([\w-]+)["']""", src))  # scanview.js's helper
            ids.update(re.findall(r"""setAttribute\(\s*["']id["']\s*,\s*["']([\w-]+)["']""", src))
        return ids

    def test_scripts_look_up_ids_that_exist(self):
        """A script that asks for a removed element breaks at run time: every static lookup must name a real id."""
        known = self.known_ids()
        missing = []
        for name, src in SCRIPTS.items():
            for i in re.findall(r"""(?<![\w.])\$\(\s*["']([\w-]+)["']\s*\)""", src):
                if i not in known:
                    missing.append((name, i))
            for i in re.findall(r"""getElementById\(\s*["']([\w-]+)["']\s*\)""", src):
                if i not in known:
                    missing.append((name, i))
        self.assertEqual(sorted(set(missing)), [])

    # Ids made by dust.html, the Dust window's own page, which the main sheets also style.
    OTHER_PAGES = set(re.findall(r"""\bid=["']([\w-]+)["']""", read("dust.html")))

    def test_style_sheets_name_ids_that_exist(self):
        """A rule for an id that is gone is a leftover: every #id in a selector is on the page or made by a script."""
        known = self.known_ids() | self.OTHER_PAGES
        missing = []
        for name, css in SHEETS.items():
            css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
            for prelude in re.findall(r"([^{};]+)\{", css):
                if prelude.strip().startswith("@"):
                    continue
                prelude = re.sub(r"""\[[^\]]*\]|"[^"]*"|'[^']*'""", "", prelude)
                for i in re.findall(r"#([A-Za-z_][\w-]*)", prelude):
                    if i not in known:
                        missing.append((name, i))
        self.assertEqual(sorted(set(missing)), [])


class NextStepTests(unittest.TestCase):
    def test_next_step_names_the_three_buttons_in_order(self):
        """The orange button moves Connect, Preview, Scan these frames as the work goes."""
        src = SCRIPTS["scanner.js"]
        m = re.search(r"function nextStep\(\)\s*\{(.*?)\n\}", src, flags=re.S)
        self.assertIsNotNone(m, "nextStep() is gone from scanner.js")
        body = m.group(1)
        pos = [body.find(f'"{i}"') for i in ("sc-connect", "sc-preview", "sc-frames-go")]
        self.assertTrue(all(p >= 0 for p in pos), pos)
        self.assertEqual(pos, sorted(pos))
        self.assertIn("primary", body)

    def test_connect_says_connected_when_ready(self):
        """Once the scanner is ready with a holder in, Connect says so instead of asking to connect again."""
        m = re.search(r"function nextStep\(\)\s*\{(.*?)\n\}", SCRIPTS["scanner.js"], flags=re.S)
        self.assertIsNotNone(m)
        self.assertIn('"Connected"', m.group(1))
        self.assertRegex(SHEETS["style.css"], r"#sc-connect\.ready")

    def test_idle_message_leaves_the_picture(self):
        """The last line of an idle scanner lies over the picture for a while, then goes; an error stays."""
        src = SCRIPTS["scanner.js"]
        self.assertRegex(src, r"const MSG_SECONDS = \d+;")
        self.assertRegex(src, r"const old = !s\.error && !busy && ")

    def test_primary_button_has_a_rule(self):
        """The class nextStep() toggles must be styled, or the orange hint never shows."""
        self.assertRegex(SHEETS["style.css"], r"button\.primary")


class FitTests(unittest.TestCase):
    def test_short_screen_block(self):
        """A MacBook's short screen gets its own compact rules."""
        self.assertIn("@media (max-height: 840px)", SHEETS["style.css"])

    def window_size(self, free):
        """window_size() from the app's source with AppKit stubbed: pywebview is not needed."""
        src = (ROOT / "packaging" / "macos" / "optiscan_app.py").read_text(encoding="utf-8")
        mod = ast.parse(src)
        keep = [n for n in mod.body
                if (isinstance(n, ast.FunctionDef) and n.name == "window_size")
                or (isinstance(n, ast.Assign) and any(getattr(t, "id", "") == "MIN_SIZE" for t in n.targets))]
        ns = {}
        exec(compile(ast.Module(keep, []), "optiscan_app.py", "exec"), ns)
        if free is None:
            appkit = None
        else:
            size = SimpleNamespace(width=free[0], height=free[1])
            screen = SimpleNamespace(visibleFrame=lambda: SimpleNamespace(size=size))
            appkit = SimpleNamespace(NSScreen=SimpleNamespace(mainScreen=lambda: screen))
        with mock.patch.dict(sys.modules, {"AppKit": appkit}):
            return ns["window_size"](), ns["MIN_SIZE"]

    def test_macbook_window_fits_the_free_area(self):
        """On a 1470 x 860 free area the window, with its title bar on top, is no larger than that."""
        (w, h), _ = self.window_size((1470, 860))
        self.assertLessEqual(w, 1470)
        self.assertLessEqual(h, 860 - 28)

    def test_large_screen_gets_the_full_size(self):
        """A large screen opens the window at 1500 x 950."""
        (size, _) = self.window_size((2560, 1400))
        self.assertEqual(size, (1500, 950))

    def test_never_below_the_minimum(self):
        """A tiny free area still gives the minimum size the window allows."""
        (size, mn) = self.window_size((600, 400))
        self.assertEqual(size, tuple(mn))
        self.assertEqual(self.window_size(None)[0], (1500, 950))


if __name__ == "__main__":
    unittest.main()
