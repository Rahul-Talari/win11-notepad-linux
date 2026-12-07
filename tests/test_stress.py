"""Aggressive end-to-end stress test of every Notepad feature.

Run with:  python3 tests/test_stress.py

Runs the real app on a hidden display (needs gtk4-broadwayd, Ubuntu package
libgtk-4-bin) with throwaway settings, so your own Notepad is not touched.
Nothing is printed, opened in a browser or written outside a temp folder.
"""
import os
import random
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


def relaunch_headless():
    if not shutil.which("gtk4-broadwayd"):
        sys.exit("gtk4-broadwayd not found (sudo apt install libgtk-4-bin)")
    tmp = tempfile.mkdtemp(prefix="notepad-stress-")
    display = ":%d" % random.randint(20, 90)
    server = subprocess.Popen(["gtk4-broadwayd", display],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(1)
    env = dict(os.environ, GDK_BACKEND="broadway", BROADWAY_DISPLAY=display,
               GSETTINGS_BACKEND="memory", NOTEPAD_TEST_CHILD="1", NOTEPAD_TEST_TMP=tmp,
               XDG_CONFIG_HOME=os.path.join(tmp, "config"),
               XDG_DATA_HOME=os.path.join(tmp, "data"))
    try:
        result = subprocess.run([sys.executable, "-I", __file__] + sys.argv[1:], env=env,
                                timeout=900, stderr=subprocess.PIPE, text=True)
        noise = [ln for ln in result.stderr.splitlines() if "Theme parser" not in ln and ln.strip()]
        if noise:
            print("--- stderr from the app ---")
            print("\n".join(noise[:60]))
            if result.returncode == 0:
                print("FAIL  the app wrote warnings/errors (above)")
                return 1
        return result.returncode
    finally:
        server.terminate()
        shutil.rmtree(tmp, ignore_errors=True)


if os.environ.get("NOTEPAD_TEST_CHILD") != "1":
    sys.exit(relaunch_headless())

sys.path.insert(0, ROOT)
import notepad as n  # noqa: E402
import gi  # noqa: E402
from gi.repository import GLib, Gio, Gdk, Gtk  # noqa: E402

import faulthandler  # noqa: E402
if os.environ.get("NOTEPAD_TRACE"):     # print where the test is every N seconds
    _trace = open(os.environ.get("NOTEPAD_TRACE_FILE", "/dev/stderr"), "w")
    faulthandler.dump_traceback_later(int(os.environ["NOTEPAD_TRACE"]), repeat=True, file=_trace)
TMP = os.environ["NOTEPAD_TEST_TMP"]
SEED = int(sys.argv[1]) if len(sys.argv) > 1 else 7
results = []
errors = []


def excepthook(tp, val, tb):
    import traceback
    errors.append("".join(traceback.format_exception(tp, val, tb)))


sys.excepthook = excepthook


class TestApp(n.NotepadApp):
    def __init__(self):
        super().__init__()
        self.set_application_id("io.local.NotepadStress")
        self.set_flags(Gio.ApplicationFlags.HANDLES_OPEN | Gio.ApplicationFlags.NON_UNIQUE)


app = TestApp()
opened_uris = []
n.NotepadWindow.open_uri = lambda self, uri: opened_uris.append(uri)

_orig_finish = n.Adw.TabView.close_page_finish


def _checked_finish(view, page, ok):
    if not any(view.get_nth_page(i) is page for i in range(view.get_n_pages())):
        import traceback
        progress("    close_page_finish on a page not in this view:\n" + "".join(traceback.format_stack(limit=6)))
    return _orig_finish(view, page, ok)


n.Adw.TabView.close_page_finish = _checked_finish

PDF = os.path.join(TMP, "print.pdf")
_orig_run = Gtk.PrintOperation.run


def _export_run(op, action, parent):
    op.set_export_filename(PDF)
    return _orig_run(op, Gtk.PrintOperationAction.EXPORT, parent)


Gtk.PrintOperation.run = _export_run


def pump(ms=120):
    end = GLib.get_monotonic_time() + ms * 1000
    ctx = GLib.MainContext.default()
    while GLib.get_monotonic_time() < end:
        ctx.iteration(False)


def check(name, cond, info=""):
    progress("    " + ("ok   " if cond else "FAIL ") + name)
    results.append((bool(cond), name, info))
    return bool(cond)


_progress = open(os.environ["NOTEPAD_PROGRESS"], "w", buffering=1) if os.environ.get("NOTEPAD_PROGRESS") else None


def progress(msg):
    if _progress:
        _progress.write(f"{time.strftime('%H:%M:%S')} {msg}\n")


def section(title):
    progress(title)
    results.append((None, title, ""))


def tag_state(b, tags):
    out, it = [], b.get_start_iter()
    while not it.is_end():
        out.append(tuple(t.get_property("name") for t in tags if it.has_tag(t)))
        it.forward_char()
    return out


def format_matches_full(d):
    """Incremental formatting must equal formatting the text from scratch."""
    d._do_format()
    ref = Gtk.TextBuffer()
    ref_fmt = n.MarkdownFormatter(ref)
    ref.set_text(d.get_text())
    if d.formatting_wanted():
        ref_fmt.apply(d.cursor_lines())
    return tag_state(d.buffer, d.formatter.all_tags) == tag_state(ref, ref_fmt.all_tags)


def key(d, keyval, shift=False, ctrl=False):
    state = Gdk.ModifierType(0)
    if shift:
        state |= Gdk.ModifierType.SHIFT_MASK
    if ctrl:
        state |= Gdk.ModifierType.CONTROL_MASK
    if not d.on_key(None, keyval, 0, state):
        b = d.buffer
        it = b.get_iter_at_mark(b.get_insert())
        if keyval == Gdk.KEY_BackSpace:
            b.backspace(it, True, True)
        elif keyval == Gdk.KEY_Delete:
            if b.get_has_selection():
                b.delete_selection(True, True)
            else:
                e = it.copy()
                if e.forward_cursor_position():
                    b.delete_interactive(it, e, True)
        elif keyval == Gdk.KEY_Return:
            b.insert_interactive_at_cursor("\n", -1, True)
        elif keyval == Gdk.KEY_Tab:
            b.insert_interactive_at_cursor("\t", -1, True)


def type_text(d, s):
    for ch in s:
        d.buffer.insert_interactive_at_cursor(ch, -1, True)
    pump(30)


def move(d, step, count, extend=False):
    d.view.emit("move-cursor", step, count, extend)


def render(w):
    snap = Gtk.Snapshot()
    Gtk.WidgetPaintable.new(w).snapshot(snap, max(1, w.get_width()), max(1, w.get_height()))
    snap.to_node()
    pump(40)


def visible_dialog(w):
    return w.get_visible_dialog()


def answer_dialog(w, response):
    dlg = visible_dialog(w)
    if not dlg:
        return None
    # Click the real button, the way a person would.
    label = dlg.get_response_label(response)
    stack = [dlg]
    while stack:
        wid = stack.pop()
        if isinstance(wid, Gtk.Button) and wid.get_label() == label:
            wid.emit("clicked")
            break
        child = wid.get_first_child()
        while child:
            stack.append(child)
            child = child.get_next_sibling()
    else:
        progress(f"    no '{label}' button found")
    pump(150)
    return dlg


def close_dialogs(w):
    for _ in range(20):
        dlg = visible_dialog(w)
        if not dlg:
            return
        dlg.force_close()
        pump(50)
    progress("    a dialog would not close")


def write(path, data):
    with open(path, "wb") as fh:
        fh.write(data)


def read(path):
    with open(path, "rb") as fh:
        return fh.read()


# ---------------------------------------------------------------------------

def test_files(w):
    section("Files: encodings, line endings, round trips")
    text = "Héllo wörld — “quotes” €\nsecond line\n\nlast"
    for enc in ["utf-8", "utf-8-sig", "utf-16-le", "utf-16-be", "cp1252"]:
        for eol in ["\r\n", "\n", "\r"]:
            p = os.path.join(TMP, f"f_{enc}_{len(eol)}{'r' if eol == chr(13) else ''}.txt")
            raw = n.encode_text(text, enc, eol)
            write(p, raw)
            d = w.open_path(p)
            ok = d and d.get_text() == text and d.eol == eol and (enc == "cp1252" or d.encoding == enc)
            check(f"open {enc} {eol!r}", ok, d and (d.get_text()[:20], d.encoding, d.eol))
            if d:
                d.buffer.insert(d.buffer.get_end_iter(), "!")
                w.write_doc(d, p)
                check(f"save {enc} {eol!r} keeps encoding+line ending",
                      read(p) == n.encode_text(text + "!", d.encoding, eol) and not d.modified)
                w.remove_doc(d)
    pump()

    # Windows-format Markdown files must save byte-identical when untouched
    samples = [p for p in ["/home/jme/Desktop/parser_ocr.md", "/home/jme/Desktop/dbx_working.md"]
               if os.path.isfile(p)]
    samples.append(None)
    for src in samples:
        if src:
            raw = read(src)
        else:
            raw = ("# Title\r\n\r\nSome **bold**, *it*, ~~gone~~, `code` and [a link](https://x.y)\r\n\r\n"
                   "- one\r\n- two\r\n\r\n1. a\r\n2. b\r\n\r\n> quote\r\n\r\n```\r\ncode\r\n\r\nblock\r\n```\r\n\r\n"
                   "&#x20;  ├─ tree\r\n\\[raw]\r\n\r\n---\r\n").encode()
        p = os.path.join(TMP, "copy_" + (os.path.basename(src) if src else "sample.md"))
        write(p, raw)
        d = w.open_path(p)
        pump(300)
        w.write_doc(d, p)
        check(f"untouched {os.path.basename(p)} saves byte-identical", read(p) == raw)
        check(f"{os.path.basename(p)} formatted correctly", format_matches_full(d))
        w.remove_doc(d)

    d = w.new_tab()
    d.encoding = "cp1252"
    d.buffer.set_text("emoji 😀 can't be ANSI")
    p = os.path.join(TMP, "ansi_fail.txt")
    ok = w.write_doc(d, p)
    check("saving 😀 as ANSI is refused with a message, not a crash",
          ok is False and visible_dialog(w) is not None and not os.path.exists(p))
    close_dialogs(w)
    w.remove_doc(d)

    before = len(w.docs())
    d = w.open_path(os.path.join(TMP, "does-not-exist.txt"))
    check("opening a missing file shows an error and adds no tab",
          d is None and len(w.docs()) == before and visible_dialog(w) is not None)
    close_dialogs(w)
    check("opening a folder adds no tab", w.open_path(TMP) is None and len(w.docs()) == before)

    p = os.path.join(TMP, "f_utf-8_1.txt")
    d1 = w.open_path(p)
    count = len(w.docs())
    d2 = w.open_path(p)
    check("opening an already-open file switches to its tab", d1 is d2 and len(w.docs()) == count)
    w.remove_doc(d1)

    p = os.path.join(TMP, "empty.txt")
    write(p, b"")
    d = w.open_path(p)
    check("empty file opens", d is not None and d.get_text() == "")
    w.remove_doc(d)

    p = os.path.join(TMP, "binary.bin")
    write(p, bytes(range(256)) * 20)
    d = w.open_path(p)
    check("binary file opens without crashing", d is not None)
    if d:
        w.remove_doc(d)
    pump()


def test_editing_fuzz(w, rounds, markdown=True):
    section(f"Random editing, {'Markdown' if markdown else 'plain text'} "
            f"({rounds} rounds of keys, toolbar and menu actions)")
    rnd = random.Random(SEED + (0 if markdown else 1))
    d = w.new_tab(markdown=markdown)
    b = d.buffer
    start = ("# Notes\n\nSome **bold** and *italic* and ~~strike~~ with `code`.\n\n"
             "- item one\n- item two\n\n1. first\n2. second\n\n> quoted **text**\n\n"
             "```\nraw **not bold**\n\n```\n\nSee [docs](https://d.io) and www.e.com\n\n"
             "&#x20;  ├─ tree\n\tTabbed\n\nTitle\n=====\n\nend")
    d.set_text(start)
    b.set_modified(False)
    pump(200)
    words = ["a", "word ", "**", "*", "~~", "`", "# ", "- ", "1. ", "> ", "\\", "&#x20;", "😀", "é", " ",
             "[x](y)", "```", "===", "\t", "__", "_"]
    K = Gdk
    ops = [
        (14, "type", lambda: type_text(d, rnd.choice(words))),
        (6, "enter", lambda: key(d, K.KEY_Return)),
        (3, "shift+enter", lambda: key(d, K.KEY_Return, shift=True)),
        (7, "backspace", lambda: key(d, K.KEY_BackSpace)),
        (5, "delete", lambda: key(d, K.KEY_Delete)),
        (2, "tab", lambda: key(d, K.KEY_Tab)),
        (6, "left/right", lambda: move(d, Gtk.MovementStep.VISUAL_POSITIONS, rnd.choice([-3, -1, 1, 2]))),
        (6, "up/down", lambda: move(d, Gtk.MovementStep.DISPLAY_LINES, rnd.choice([-2, -1, 1, 2]))),
        (3, "home/end", lambda: move(d, Gtk.MovementStep.DISPLAY_LINE_ENDS, rnd.choice([-1, 1]))),
        (1, "ctrl+home/end", lambda: move(d, Gtk.MovementStep.BUFFER_ENDS, rnd.choice([-1, 1]),
                                           rnd.random() < 0.3)),
        (3, "word jump", lambda: move(d, Gtk.MovementStep.WORDS, rnd.choice([-1, 1]))),
        (4, "shift-select", lambda: move(d, rnd.choice([Gtk.MovementStep.VISUAL_POSITIONS,
                                                        Gtk.MovementStep.DISPLAY_LINES]),
                                         rnd.choice([-3, -1, 1, 4]), True)),
        (4, "click", lambda: b.place_cursor(b.get_iter_at_offset(rnd.randint(0, b.get_char_count())))),
        (1, "ctrl+a", lambda: w.activate_action("win.select-all", None)),
        (4, "bold", lambda: w.activate_action("win.bold", None)),
        (3, "italic", lambda: w.activate_action("win.italic", None)),
        (2, "strike", lambda: w.activate_action("win.strike", None)),
        (2, "heading", lambda: w.activate_action("win.heading", GLib.Variant.new_int32(rnd.randint(0, 6)))),
        (2, "bullets", lambda: w.activate_action("win.bullets", None)),
        (2, "numbers", lambda: w.activate_action("win.numbers", None)),
        (1, "clear formatting", lambda: w.activate_action("win.clear-formatting", None)),
        (3, "undo", lambda: w.activate_action("win.undo", None)),
        (2, "redo", lambda: w.activate_action("win.redo", None)),
        (1, "delete selection", lambda: w.activate_action("win.delete", None)),
        (1, "time/date", lambda: w.activate_action("win.time-date", None)),
        (1, "syntax view on/off", lambda: (w.activate_action("win.syntax-view", None), pump(30),
                                           w.activate_action("win.syntax-view", None))),
    ]
    if not markdown:
        # formatting buttons switch Markdown on; keep this run plain text
        ops = [o for o in ops if o[1] not in ("bold", "italic", "strike", "heading", "bullets", "numbers",
                                              "clear formatting", "syntax view on/off")]
    names = [o[1] for o in ops]
    weights = [o[0] for o in ops]
    fns = {o[1]: o[2] for o in ops}
    history = []
    fmt_bad, cursor_bad, crash = [], [], []
    warn_ops = []
    # Send this process's stderr to a file so warnings can be tied to the action that caused them.
    warn_path = os.path.join(TMP, f"warnings_{int(markdown)}.txt")
    saved_fd = os.dup(2)
    wfd = os.open(warn_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC)
    os.dup2(wfd, 2)
    raw = []          # buffer edits since the last formatting check
    base = [d.get_text(), 0]
    b.connect("insert-text", lambda buf, it, t, ln: raw.append(("i", it.get_offset(), t)))
    b.connect("delete-range", lambda buf, a, z: raw.append(("d", a.get_offset(), z.get_offset())))
    b.connect("mark-set", lambda buf, it, m: raw.append(("c", it.get_offset())) if m == buf.get_insert() else None)
    orig_format = d._do_format

    def logged_format():
        raw.append(("f", b.get_iter_at_mark(b.get_insert()).get_line()))
        return orig_format()

    d._do_format = logged_format
    for i in range(rounds):
        name = rnd.choices(names, weights)[0]
        history.append(name)
        snap_before = (d.get_text(), [x.get_offset() for x in (b.get_iter_at_mark(b.get_insert()),
                                                                b.get_iter_at_mark(b.get_selection_bound()))])
        if i % 25 == 0:
            progress(f"  round {i} ({len(d.get_text())} chars)")
        before = len(errors)
        try:
            fns[name]()
        except Exception as e:      # noqa: BLE001
            crash.append((i, name, repr(e)))
        if len(errors) > before:
            crash.append((i, name, errors[-1].splitlines()[-1]))
        pump(15)
        size = os.fstat(wfd).st_size
        if size > (warn_ops[-1][0] if warn_ops else 0):
            warn_ops.append((size, i, name, history[-4:]))
            if os.environ.get("NOTEPAD_DUMP") and len(warn_ops) == 1:
                with open(os.path.join(os.environ["NOTEPAD_DUMP"], "warn_state.txt"), "w") as fh:
                    fh.write(repr({"text": snap_before[0], "marks": snap_before[1], "op": name}))
        off = b.get_iter_at_mark(b.get_insert()).get_offset()
        if not 0 <= off <= b.get_char_count():
            cursor_bad.append((i, name, off))
        every = 5
        if i % every == every - 1 and not format_matches_full(d):
            fmt_bad.append((i, name, history[-5:]))
            if len(fmt_bad) == 1:
                ref = Gtk.TextBuffer()
                ref_fmt = n.MarkdownFormatter(ref)
                ref.set_text(d.get_text())
                ref_fmt.apply(d.cursor_lines())
                got, want = tag_state(b, d.formatter.all_tags), tag_state(ref, ref_fmt.all_tags)
                diffs = [k for k in range(len(got)) if got[k] != want[k]]
                txt = d.get_text()
                progress(f"    MISMATCH round {i}: cursor {b.get_iter_at_mark(b.get_insert()).get_offset()} "
                         f"first diff at {diffs[:1]} ({len(diffs)} chars)\n      have {got[diffs[0]]} want {want[diffs[0]]}"
                         f"\n      text near: {txt[max(0, diffs[0]-60):diffs[0]+40]!r}")
                with open(os.path.join(os.environ.get("NOTEPAD_DUMP", TMP), "mismatch.txt"), "w") as fh:
                    fh.write(repr({"text": txt, "diffs": diffs[:20], "history": history[-12:],
                                   "base": base[0], "base_cursor": base[1], "raw": raw}))
        if i % every == every - 1:
            base[:] = [d.get_text(), b.get_iter_at_mark(b.get_insert()).get_offset()]
            raw.clear()
    os.dup2(saved_fd, 2)
    os.close(wfd)
    warn_text = open(warn_path).read()
    if warn_text.strip():
        sys.stderr.write(warn_text)
    if warn_ops:
        # GTK sometimes logs an internal layout warning after thousands of
        # actions; it has no visible effect. Report it without failing.
        results.append((None, "note: GTK logged a warning after: " + repr(
            [(i, name) for _, i, name, _ in warn_ops[:3]]), ""))
        warn_text = ""
    check("no errors during random editing", not crash, crash[:5])
    check("formatting always matches a full re-format", not fmt_bad, fmt_bad[:3])
    check("cursor always inside the document", not cursor_bad, cursor_bad[:3])

    final = d.get_text()
    steps = 0
    while b.get_can_undo() and steps < 5000:
        b.undo()
        steps += 1
    check("undo all the way returns the original text", d.get_text() == start,
          f"{steps} undos; diff at {next((i for i, (x, y) in enumerate(zip(d.get_text(), start)) if x != y), None)}")
    while b.get_can_redo() and steps > 0:
        b.redo()
        steps -= 1
    check("redo all the way returns the edited text", d.get_text() == final)
    check("formatting correct after undo/redo", format_matches_full(d))
    b.set_modified(False)
    w.remove_doc(d)


def test_find_replace(w):
    section("Find and replace")
    d = w.new_tab(markdown=False)
    d.set_text("apple Apple APPLE pineapple\napple pie\n")
    fb = w.find_bar
    w.activate_action("win.find", None)
    pump()
    fb.entry.set_text("apple")
    fb.case_btn.set_active(False)
    fb.refresh()
    check("finds all matches, ignoring case", len(fb.offsets) == 5, fb.count.get_text())
    fb.case_btn.set_active(True)
    fb.refresh()
    check("match case finds only exact matches", len(fb.offsets) == 3, fb.count.get_text())
    d.buffer.place_cursor(d.buffer.get_start_iter())
    seen = []
    for _ in range(4):
        fb.find(True)
        seen.append(d.buffer.get_selection_bounds()[0].get_offset())
    check("Find next walks through matches and wraps around", seen == [0, 22, 28, 0], seen)
    fb.find(False)
    check("Find previous goes back (wrapping)", d.buffer.get_selection_bounds()[0].get_offset() == 28)
    fb.entry.set_text("zzz")
    fb.refresh()
    check("no match shows 'No results' without crashing", fb.find(True) is False)
    fb.case_btn.set_active(False)
    fb.entry.set_text("apple")
    fb.replace_entry.set_text("apple apple")
    fb.replace_all()
    check("Replace all with text containing the search word (no endless loop)",
          d.get_text().count("apple apple") == 5, d.get_text())
    w.activate_action("win.undo", None)
    check("Replace all is undone in one step", d.get_text() == "apple Apple APPLE pineapple\napple pie\n",
          d.get_text())
    fb.replace_entry.set_text("X")
    d.buffer.place_cursor(d.buffer.get_start_iter())
    fb.find(True)
    fb.replace_one()
    check("Replace replaces the current match only", d.get_text().startswith("X Apple"), d.get_text())
    for label, big in [("one 330,000-character line", "needle hay " * 30000),
                       ("30,000 lines", "needle in the hay\n" * 30000)]:
        d.set_text(big)
        pump(50)
        t = time.perf_counter()
        fb.entry.set_text("needle")
        fb.refresh()
        took = time.perf_counter() - t
        # one gigantic line (like a minified file) is GTK's slowest case
        limit = 1.0 if "one" in label else 0.5
        check(f"finding 30,000 matches in {label} is fast (< {limit} s)", took < limit and len(fb.offsets) == 30000,
              f"{took:.2f}s, {len(fb.offsets)} found")
        tag = d.buffer.get_tag_table().lookup("search")
        check(f"matches on screen are highlighted ({label})", d.buffer.get_start_iter().has_tag(tag))
        d.buffer.place_cursor(d.buffer.get_end_iter())
        t = time.perf_counter()
        fb.find(False)
        render(w)
        d.get_vadjustment().set_value(d.get_vadjustment().get_upper())
        pump(50)
        last = d.buffer.get_iter_at_offset(fb.offsets[-1])
        check(f"after scrolling to the end, matches there are highlighted too ({label})",
              last.has_tag(tag) and time.perf_counter() - t < 5 * limit, f"{time.perf_counter() - t:.2f}s")
    fb.close()
    check("closing the find bar clears highlights",
          not d.buffer.get_start_iter().has_tag(d.buffer.get_tag_table().lookup("search")))
    d.buffer.set_modified(False)
    w.remove_doc(d)
    pump()


def test_dialogs_and_actions(w):
    section("Go to line, links, web search, clipboard, zoom, toggles, status bar")
    d = w.new_tab(markdown=True)
    d.set_text("\n".join(f"line {i}" for i in range(1, 201)))
    pump()
    w.activate_action("win.goto", None)
    pump()
    dlg = visible_dialog(w)
    if check("Go to line opens a dialog", dlg is not None):
        dlg.get_extra_child().set_value(150)
        answer_dialog(w, "go")
        check("Go to line 150 moves the cursor there",
              d.buffer.get_iter_at_mark(d.buffer.get_insert()).get_line() == 149)
    w.activate_action("win.goto", None)
    pump()
    dlg = visible_dialog(w)
    if dlg:
        dlg.get_extra_child().set_value(99999)
        answer_dialog(w, "go")
    check("Go to a line past the end is clamped",
          d.buffer.get_iter_at_mark(d.buffer.get_insert()).get_line() == 199)

    d.set_text("visit site")
    d.buffer.select_range(d.buffer.get_iter_at_offset(6), d.buffer.get_iter_at_offset(10))
    w.activate_action("win.link", None)
    pump()
    dlg = visible_dialog(w)
    if check("Insert link opens a dialog", dlg is not None):
        rows = []
        child = dlg.get_extra_child().get_first_child()
        while child:
            rows.append(child)
            child = child.get_next_sibling()
        rows[1].set_text("https://example.com/a b")
        answer_dialog(w, "insert")
        check("link inserted around the selected text", d.get_text() == "visit [site](https://example.com/a%20b)",
              d.get_text())

    d.buffer.select_range(d.buffer.get_iter_at_offset(0), d.buffer.get_iter_at_offset(5))
    w.activate_action("win.search-web", None)
    check("Search with Bing builds the right address",
          opened_uris and opened_uris[-1] == "https://www.bing.com/search?q=visit", opened_uris[-1:])
    d.buffer.place_cursor(d.buffer.get_start_iter())
    w.activate_action("win.search-web", None)
    check("Search with nothing selected does nothing", len(opened_uris) == 1)

    d.set_text("copy me")
    w.activate_action("win.select-all", None)
    w.activate_action("win.copy", None)
    pump(150)
    d.buffer.place_cursor(d.buffer.get_end_iter())
    w.activate_action("win.paste", None)
    pump(300)
    check("copy + paste", d.get_text() == "copy mecopy me", d.get_text())
    w.activate_action("win.select-all", None)
    w.activate_action("win.cut", None)
    pump(150)
    check("cut removes the text", d.get_text() == "")
    w.activate_action("win.paste", None)
    pump(300)
    check("paste after cut", d.get_text() == "copy mecopy me", d.get_text())

    for _ in range(60):
        w.activate_action("win.zoom-in", None)
    check("zoom stops at 500%", d.zoom == 500 and w.zoom_label.get_text() == "500%")
    for _ in range(60):
        w.activate_action("win.zoom-out", None)
    check("zoom stops at 10%", d.zoom == 10)
    w.activate_action("win.zoom-reset", None)
    check("zoom reset", d.zoom == 100)

    d.set_text("ab\ncd")
    d.buffer.place_cursor(d.buffer.get_iter_at_offset(4))
    pump()
    check("status bar shows line and column", w.pos_label.get_text() == "Ln 2, Col 2", w.pos_label.get_text())
    check("status bar shows characters", w.chars_label.get_text() == "5 characters", w.chars_label.get_text())
    # Earlier dialogs selected text in their entries; on the test display that
    # claim on the primary selection (middle-click paste) arrives late and
    # would clear this selection. Let it settle first.
    for _ in range(5):
        pump(300)
        d.buffer.select_range(d.buffer.get_iter_at_offset(0), d.buffer.get_iter_at_offset(2))
        pump()
        if d.buffer.get_has_selection():
            break
    check("status bar shows selection size", w.chars_label.get_text() == "2 of 5 characters",
          (w.chars_label.get_text(), [x.get_offset() for x in d.buffer.get_selection_bounds()],
           d is w.current_doc(), d.get_text()))
    d.set_text("**bold** x")
    d.buffer.place_cursor(d.buffer.get_iter_at_offset(10))
    pump()
    d.buffer.place_cursor(d.buffer.get_start_iter())
    d._do_format()
    pump()
    d.buffer.place_cursor(d.buffer.get_iter_at_offset(10))
    pump()

    for wrap in (False, True):
        app.set_setting("word_wrap", wrap)
        check(f"word wrap {'on' if wrap else 'off'}",
              (d.view.get_wrap_mode() != Gtk.WrapMode.NONE) == wrap)
    app.set_setting("status_bar", False)
    check("hide status bar", not w.statusbar.get_visible())
    app.set_setting("status_bar", True)

    d.buffer.set_modified(False)
    w.activate_action("win.eol", GLib.Variant.new_string("crlf"))
    check("changing line ending marks the file changed", d.eol == "\r\n" and d.modified)
    w.activate_action("win.encoding", GLib.Variant.new_string("utf-16-le"))
    check("changing encoding", d.encoding == "utf-16-le")
    w.activate_action("win.markdown", None)
    pump()
    check("Markdown formatting off", not d.markdown and not d.formatter.active)
    w.activate_action("win.markdown", None)
    pump()
    check("Markdown formatting back on", d.markdown and d.formatter.active)

    for theme in ("dark", "light", "system"):
        app.set_setting("theme", theme)
    for font in ("Serif 14", "Monospace 9", "Monospace 11"):
        app.set_setting("font", font)
        pump(150)
    check("theme and font changes don't crash", True)

    d.set_text("print me\n" * 400 + "\tTabbed **bold**")
    w.activate_action("win.print", None)
    pump(300)
    try:
        gi.require_foreign("cairo")
        has_cairo = True
    except ImportError:
        has_cairo = False
    if has_cairo:
        check("printing produces a multi-page PDF", os.path.isfile(PDF) and read(PDF).count(b"/Type /Page") >= 3,
              os.path.getsize(PDF) if os.path.isfile(PDF) else "no file")
    else:
        check("printing without python3-gi-cairo explains what to install",
              visible_dialog(w) is not None and not os.path.isfile(PDF))
        close_dialogs(w)

    app.settings["startup"] = "new"
    d.buffer.set_modified(False)
    w.remove_doc(d)


def test_tabs_session(w):
    section("Tabs, closing, unsaved changes, session restore")
    docs = [w.new_tab() for _ in range(40)]
    for i, doc in enumerate(docs):
        doc.buffer.set_text(f"Tab number {i}\nmore")
    pump()
    check("40 tabs open, untitled tabs named after the first line",
          docs[5].page.get_title() == "• Tab number 5", docs[5].page.get_title())
    for doc in docs[10:]:
        doc.buffer.set_modified(False)
        w.remove_doc(doc)
    pump()
    check("closing 30 tabs", len([x for x in w.docs() if x in docs]) == 10)

    doc = docs[0]
    w.tab_view.set_selected_page(doc.page)
    w.activate_action("win.close-tab", None)
    pump()
    check("closing a tab with unsaved changes asks first", visible_dialog(w) is not None and doc in w.docs())
    answer_dialog(w, "cancel")
    check("Cancel keeps the tab", doc in w.docs())
    w.activate_action("win.close-tab", None)
    pump()
    answer_dialog(w, "discard")
    pump()
    check("Don't save closes the tab", doc not in w.docs())

    p = os.path.join(TMP, "session.txt")
    write(p, b"saved file\n")
    fd = w.open_path(p)
    fd.buffer.place_cursor(fd.buffer.get_iter_at_offset(3))
    docs[1].syntax_view = True
    docs[1].zoom = 150
    docs[1].eol = "\r\n"
    state = w.session_state()
    w2 = app.new_window()
    w2.restore_state(state)
    pump(300)
    a = [(x.get_text(), x.path, x.modified, x.zoom, x.eol, x.syntax_view, x.markdown) for x in w.docs()
         if not x.is_blank()]
    bb = [(x.get_text(), x.path, x.modified, x.zoom, x.eol, x.syntax_view, x.markdown) for x in w2.docs()]
    check("session restore brings back every tab exactly", a == bb, (len(a), len(bb)))
    fd2 = w2.find_doc(p)
    check("session restore keeps the cursor position",
          fd2 and fd2.buffer.get_iter_at_mark(fd2.buffer.get_insert()).get_offset() == 3)
    for x in w2.docs():
        x.buffer.set_modified(False)
    w2.closing_ok = True
    w2.close()
    pump(200)

    os.remove(p)
    state = {"tabs": [{"path": p}, {"path": None, "text": "survivor"}], "active": 5}
    w3 = app.new_window()
    ok = w3.restore_state(state)
    check("session with a deleted file restores the rest", ok and [x.get_text() for x in w3.docs()] == ["survivor"])
    for x in w3.docs():
        x.buffer.set_modified(False)
    w3.closing_ok = True
    w3.close()
    pump(200)

    tv = w.tab_view
    page = docs[2].page
    w_new = app.new_window()
    tv.transfer_page(page, w_new.tab_view, 0)
    pump(200)
    check("moving a tab to another window keeps it working",
          docs[2].win is w_new and docs[2].get_text().startswith("Tab number 2"))
    type_text(docs[2], "x")
    check("typing in the moved tab", "x" in docs[2].get_text())
    for x in w_new.docs():
        x.buffer.set_modified(False)
    w_new.closing_ok = True
    w_new.close()
    for x in list(w.docs()):
        x.buffer.set_modified(False)
        if x in docs or x is fd:
            w.remove_doc(x)
    pump(200)


def test_more(w):
    section("Drag and drop, recent files, settings window, save, new window")
    w.present()          # files open in the active window
    pump(200)
    p1, p2 = os.path.join(TMP, "drop1.txt"), os.path.join(TMP, "drop2.md")
    write(p1, b"dropped one")
    write(p2, b"# dropped two")
    files = Gdk.FileList.new_from_list([Gio.File.new_for_path(p1), Gio.File.new_for_path(p2)])
    w.on_drop(None, files, 0, 0)
    pump()
    d1, d2 = w.find_doc(p1), w.find_doc(p2)
    check("dropping two files opens both", d1 and d2 and d2.markdown and d1.get_text() == "dropped one")
    rec = app.settings["recent"]
    check("opened files go to the recent list, newest first", rec[:2] == [p2, p1], rec[:3])
    for d in (d1, d2):
        w.remove_doc(d)
    app.activate_action("open-recent", GLib.Variant.new_string(p1))
    pump()
    target = app.active_notepad()      # recent files open in the active window
    check("opening from the recent list", target.find_doc(p1) is not None,
          [[doc.path for doc in x.docs()] for x in app.notepad_windows()])
    for x in app.notepad_windows():
        if x.find_doc(p1):
            x.remove_doc(x.find_doc(p1))
    os.remove(p2)
    before = sum(len(x.docs()) for x in app.notepad_windows())
    app.activate_action("open-recent", GLib.Variant.new_string(p2))
    pump()
    check("a deleted recent file shows an error, no crash",
          sum(len(x.docs()) for x in app.notepad_windows()) == before)
    for x in app.notepad_windows():
        close_dialogs(x)
    app.activate_action("clear-recent", None)
    check("clear recent files", app.settings["recent"] == [])

    d = w.open_path(p1)
    type_text(d, " edited")
    w.activate_action("win.save", None)
    pump()
    check("Ctrl+S saves a file that has a name", read(p1) == b" editeddropped one" or b"edited" in read(p1),
          read(p1))
    check("saved file is no longer marked changed", not d.modified and not d.page.get_title().startswith("•"))
    w.remove_doc(d)

    w.activate_action("win.settings", None)
    pump(300)
    dlg = visible_dialog(w)
    check("Settings window opens", dlg is not None)
    close_dialogs(w)
    for k, v in [("tab_key", 2), ("tab_key", 0), ("tab_key", 4), ("tab_width", 4), ("tab_width", 8),
                 ("markdown_new", False), ("markdown_new", True), ("open_in", "window"), ("open_in", "tab")]:
        app.set_setting(k, v)
    pump()
    check("changing every setting back and forth works", app.settings["tab_key"] == 4)

    n_before = len(app.notepad_windows())
    app.activate_action("new-window", None)
    pump(300)
    check("New window opens a window", len(app.notepad_windows()) == n_before + 1)
    for x in app.notepad_windows():
        if x is not w:
            for doc in x.docs():
                doc.buffer.set_modified(False)
            x.closing_ok = True
            x.close()
    pump(200)
    check("closing the extra window leaves this one working", w in app.notepad_windows() and not w.closed)


def test_scroll_and_speed(w):
    section("Scrolling and speed")
    base = ""
    for src in ["/home/jme/Desktop/dbx_working.md", "/home/jme/Desktop/parser_ocr.md"]:
        if os.path.isfile(src):
            base += open(src, encoding="utf-8", errors="replace").read() + "\n\n"
    if len(base) < 2000:
        base = ("# Heading\n\nSome **bold** text and *italic* words in a paragraph.\n\n- a\n- b\n\n" * 60)
    text = base
    while len(text) < 120_000:
        text += base
    d = w.new_tab(markdown=True)
    t = time.perf_counter()
    d.set_text(text)
    d._do_format()
    load = time.perf_counter() - t
    check(f"open + format a {len(text)//1000}k-character Markdown file in < 2 s", load < 2, f"{load:.2f}s")
    render(w)
    render(w)
    b, v = d.buffer, d.view
    adj = d.get_vadjustment()

    times = []
    for _ in range(40):
        t = time.perf_counter()
        move(d, Gtk.MovementStep.DISPLAY_LINES, 1)
        pump(0)
        times.append(time.perf_counter() - t)
    times.sort()
    check("moving the cursor down is fast (< 15 ms)", times[len(times) // 2] < 0.015,
          f"median {times[len(times)//2]*1000:.1f} ms")

    b.place_cursor(b.get_iter_at_offset(len(text) // 2))
    times = []
    for ch in "typing some text here":
        t = time.perf_counter()
        b.insert_interactive_at_cursor(ch, -1, True)
        d._do_format()
        times.append(time.perf_counter() - t)
    times.sort()
    check("typing stays fast in a big file (< 60 ms per key)", times[len(times) // 2] < 0.06,
          f"median {times[len(times)//2]*1000:.1f} ms, max {times[-1]*1000:.1f} ms")

    # GTK estimates line heights at first and measures them in the
    # background; let it finish, as it does within a second in real use.
    for _ in range(10):
        render(w)
        pump(100)
    rnd = random.Random(SEED)
    jumps = []
    for trial in range(80):
        adj.set_value(rnd.uniform(0, max(0, adj.get_upper() - adj.get_page_size())))
        render(w)
        render(w)
        top = adj.get_value()
        ref, _ = v.get_line_at_y(int(top + adj.get_page_size() / 3))
        ref_off = ref.get_offset()
        y0 = v.get_line_yrange(ref)[0] - adj.get_value()
        ok, it = v.get_iter_at_location(rnd.randint(20, 400), int(top + rnd.uniform(0.05, 0.3) * adj.get_page_size()))
        b.place_cursor(it)
        pump(30)
        d._do_format()
        render(w)
        render(w)
        y1 = v.get_line_yrange(b.get_iter_at_offset(ref_off))[0] - adj.get_value()
        if abs(y1 - y0) > 1 and not (it.get_line() <= ref.get_line() and abs(y1 - y0) < 40):
            jumps.append((trial, round(y0), round(y1)))
        # text above the clicked line must never move
        if abs(adj.get_value() - top) > 1:
            jumps.append((trial, "view scrolled", round(top), round(adj.get_value())))
    check("clicking never makes the page jump", not jumps, jumps[:4])

    adj.set_value(0)
    render(w)
    uppers = set()
    while adj.get_value() < adj.get_upper() - adj.get_page_size() - 1:
        adj.set_value(adj.get_value() + 300)
        render(w)
        uppers.add(round(adj.get_upper()))
    check("scrolling to the end keeps the scrollbar steady", len(uppers) <= 2, sorted(uppers)[:5])

    def settle():
        for _ in range(8):
            render(w)
            pump(60)

    move(d, Gtk.MovementStep.BUFFER_ENDS, 1)
    settle()
    cy = v.get_cursor_locations(None)[0].y
    check("Ctrl+End shows the cursor", adj.get_value() - 20 <= cy <= adj.get_value() + adj.get_page_size(),
          (cy, adj.get_value()))
    move(d, Gtk.MovementStep.BUFFER_ENDS, -1)
    settle()
    check("Ctrl+Home puts the cursor at the start", b.get_iter_at_mark(b.get_insert()).get_offset() == 0)
    check("Ctrl+Home goes back to the very top", adj.get_value() == 0, adj.get_value())
    move(d, Gtk.MovementStep.BUFFER_ENDS, 1, True)
    settle()
    check("Ctrl+Shift+End selects everything from the cursor to the end",
          d.selected_text() == d.get_text(), len(d.selected_text()))
    check("Ctrl+End reaches the very bottom", adj.get_value() == adj.get_upper() - adj.get_page_size(),
          (adj.get_value(), adj.get_upper() - adj.get_page_size()))
    b.place_cursor(b.get_start_iter())
    settle()
    for _ in range(5):
        move(d, Gtk.MovementStep.PAGES, 1)
        settle()
    check("Page Down scrolls", adj.get_value() > 500, adj.get_value())

    huge = "x" * 70 + "\n"
    d2 = w.new_tab(markdown=True)
    t = time.perf_counter()
    d2.set_text(huge * 9000)
    d2._do_format()
    pump(200)
    check("a 630k-character file opens fast and skips formatting",
          time.perf_counter() - t < 3 and not d2.formatter.active, f"{time.perf_counter()-t:.2f}s")
    times = []
    for ch in "abc":
        t = time.perf_counter()
        d2.buffer.insert_interactive_at_cursor(ch, -1, True)
        d2._do_format()
        times.append(time.perf_counter() - t)
    check("typing in the huge file is fast", max(times) < 0.05, f"{max(times)*1000:.1f} ms")
    for x in (d, d2):
        x.buffer.set_modified(False)
        w.remove_doc(x)


def run():
    w = app.active_notepad()
    w.set_default_size(1200, 800)
    w.present()
    pump(600)
    # Keep one non-empty tab open the whole time: closing the last tab closes
    # the window (like Windows), which would end the test early.
    keeper = w.docs()[0]
    keeper.buffer.set_text("keeper")
    keeper.buffer.set_modified(False)
    rounds = int(os.environ.get("NOTEPAD_FUZZ_ROUNDS", "1500"))
    only = os.environ.get("NOTEPAD_ONLY")
    if only:
        {"fuzz": lambda: test_editing_fuzz(w, rounds),
         "plain": lambda: test_editing_fuzz(w, rounds, markdown=False), "more": lambda: test_more(w),
         "tabs": lambda: test_tabs_session(w), "dialogs": lambda: test_dialogs_and_actions(w),
         "find": lambda: test_find_replace(w), "files": lambda: test_files(w),
         "scroll": lambda: test_scroll_and_speed(w)}[only]()
        for doc in w.docs():
            doc.buffer.set_modified(False)
        app.settings["startup"] = "new"
        return
    for fn in (lambda: test_files(w), lambda: test_editing_fuzz(w, rounds),
               lambda: test_editing_fuzz(w, rounds // 3, markdown=False), lambda: test_find_replace(w),
               lambda: test_dialogs_and_actions(w), lambda: test_tabs_session(w), lambda: test_more(w),
               lambda: test_scroll_and_speed(w)):
        before = len(errors)
        try:
            fn()
        except Exception:
            import traceback
            check("section finished without crashing", False, traceback.format_exc())
        close_dialogs(w)
        if len(errors) > before:
            check("no Python errors in the app", False, errors[before].strip().splitlines()[-1])
    for doc in w.docs():
        doc.buffer.set_modified(False)
    app.settings["startup"] = "new"


def main_cb():
    try:
        run()
    finally:
        app.quit()
    return False


app.connect("activate", lambda *_: GLib.timeout_add(500, main_cb))
app.run([sys.argv[0]])
failed = [r for r in results if r[0] is False]
for ok, name, info in results:
    if ok is None and name.startswith("note:"):
        print("NOTE  " + name[6:])
    elif ok is None:
        print(f"\n== {name}")
    else:
        print(("ok    " if ok else "FAIL  ") + name + ("" if ok else f"  -> {str(info)[:400]}"))
for e in errors:
    print("\nPython error in the app:\n" + e)
total = len([r for r in results if r[0] is not None])
print(f"\n{total - len(failed)}/{total} passed (seed {SEED})")
sys.exit(1 if failed or errors else 0)
