"""Fuzz test for the incremental Markdown formatter (no app window needed).

Run with:  python3 tests/test_format_fuzz.py [batches] [seed]

Applies random batches of edits (like fast typing, pastes, deletes, cursor
moves) and checks that the quick incremental update always gives exactly the
same formatting as formatting the whole text from scratch.
"""
import os
import random
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import notepad as n  # noqa: E402
from gi.repository import Gtk  # noqa: E402

SNIPPETS = ["a", "word ", " ", "\n", "\n\n", "\n\n\n", "*", "**", "***", "_", "__", "~~", "`", "```", "~~~",
            "# ", "## ", "- ", "* ", "1. ", "> ", "\\", "&#x20;", "&#x09;", "&amp;", "[t](u)", "<http://a.b>",
            "www.x.com", "===", "---", "\t", "😀", "é", "- [ ] ", "|", "  "]
START = ("# Title\n\nSome **bold** and *it* and ~~gone~~ `code`\n\n- a\n- b\n\n1. one\n\n> q\n\n"
         "```\ncode **x**\n\n```\n\n&#x20;  tree\n\\[raw]\n\nSub\n---\n\n\n\n \n\nend")


def tag_state(b, tags):
    out, it = [], b.get_start_iter()
    while not it.is_end():
        out.append(tuple(t.get_property("name") for t in tags if it.has_tag(t)))
        it.forward_char()
    return out


def run(batches=5000, seed=1):
    rnd = random.Random(seed)
    b = Gtk.TextBuffer()
    f = n.MarkdownFormatter(b)
    b.connect("insert-text", lambda buf, it, t, ln: f.note_insert(it.get_offset(), len(t)))
    b.connect("delete-range", lambda buf, a, z: f.note_delete(a.get_offset(), z.get_offset() - a.get_offset()))
    b.set_text(START)
    f.clear()
    f.apply((0, 0))
    log = []
    for i in range(batches):
        before = (b.get_text(*b.get_bounds(), True), f.reveal)
        log.clear()
        for _ in range(rnd.choice([1, 1, 2, 3, 5, 8])):
            size = b.get_char_count()
            r = rnd.random()
            if size and r < 0.35:
                a = rnd.randint(0, size - 1)
                z = min(size, a + rnd.choice([1, 1, 2, 5, 12]))
                log.append(("d", a, z))
                b.delete(b.get_iter_at_offset(a), b.get_iter_at_offset(z))
            elif r < 0.9:
                a, t = rnd.randint(0, size), rnd.choice(SNIPPETS)
                log.append(("i", a, t))
                b.insert(b.get_iter_at_offset(a), t)
            else:
                # replace a stretch (paste over a selection)
                a = rnd.randint(0, size)
                z = min(size, a + rnd.randint(0, 20))
                t = rnd.choice(SNIPPETS) * rnd.randint(1, 3)
                log += [("d", a, z), ("i", a, t)]
                b.delete(b.get_iter_at_offset(a), b.get_iter_at_offset(z))
                b.insert(b.get_iter_at_offset(a), t)
        if b.get_char_count() > 3000:
            log.append(("d", 2000, b.get_char_count()))
            b.delete(b.get_iter_at_offset(2000), b.get_end_iter())
        line = rnd.randint(0, b.get_line_count() - 1)
        log.append(("apply", line))
        f.apply((line, line))
        # move the cursor now and then, like clicking around
        if rnd.random() < 0.3:
            line = rnd.randint(0, b.get_line_count() - 1)
            log.append(("cursor", line))
            f.update_hidden((line, line))
        ref = Gtk.TextBuffer()
        rf = n.MarkdownFormatter(ref)
        ref.set_text(b.get_text(*b.get_bounds(), True))
        rf.apply((line, line))
        got, want = tag_state(b, f.all_tags), tag_state(ref, rf.all_tags)
        if got != want:
            if os.environ.get("FUZZ_DEBUG"):
                k = next(j for j in range(len(got)) if got[j] != want[j])
                txt = b.get_text(*b.get_bounds(), True)
                print("before:", repr(before[0]), "reveal", before[1])
                print("ops:", log)
                print(f"first diff at {k} {txt[k]!r}: have {got[k]} want {want[k]}; after: {txt!r}")
            return False, i, b.get_text(*b.get_bounds(), True)
    return True, batches, None


if __name__ == "__main__":
    batches = int(sys.argv[1]) if len(sys.argv) > 1 else 3000
    seeds = [int(sys.argv[2])] if len(sys.argv) > 2 else [1, 2, 3]
    ok_all = True
    for seed in seeds:
        ok, i, text = run(batches, seed)
        print(("ok   " if ok else "FAIL ") + f"seed {seed}: {i} edit batches" + ("" if ok else f" -> {text[:200]!r}"))
        ok_all &= ok
    sys.exit(0 if ok_all else 1)
