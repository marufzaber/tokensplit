# SPDX-License-Identifier: Apache-2.0
"""Record docs/images/demo.gif: a one-minute walkthrough of `tokensplit demo` (synthetic data only).

    python3 -I scripts/demo_gif.py [--out docs/images/demo.gif] [--keep DIR]

Runs the real commands on this checkout in a temporary folder, draws each terminal step and
each view of the report with headless Chrome, and stitches the frames with ffmpeg. Needs
`google-chrome` (or $CHROME) and `ffmpeg` on PATH; standard library otherwise. The install
step only shows the command: its output is trimmed, and `tokensplit --version` runs from
this checkout. Look at the GIF before committing: it must show only the demo's made-up agents.
"""
import argparse
import html
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
W, H = 1000, 640          # frame size; the GIF is scaled to GIF_WIDTH
GIF_WIDTH = 860
FPS = 10
TYPE_STEP = 3             # characters typed per frame

def install_line(readme=ROOT / "README.md"):
    """The first command in the README's "Step 1: Install" block, so the GIF shows what the README says."""
    text = Path(readme).read_text()
    m = re.search(r"^#+ *Step 1\b.*?^```\w*\n(.+?)\n", text, re.M | re.S)
    if not m:
        sys.exit("README.md has no 'Step 1' heading with a code block: cannot find the install command")
    return m.group(1).strip()


TERM_CSS = """
body{margin:0;background:#1e1f24;color:#d8dee9;font:15px/1.5 'DejaVu Sans Mono',monospace}
.top{height:30px;background:#2c2e35;display:flex;align-items:center;padding-left:12px}
.top i{width:12px;height:12px;border-radius:50%;margin-right:8px;display:inline-block}
pre{margin:0;padding:14px 18px;white-space:pre-wrap;word-break:break-word;font:inherit;height:520px;overflow:hidden}
.p{color:#8fbcbb} .c{color:#6b7280} .cur{background:#d8dee9;color:#1e1f24}
"""
CAPTION_CSS = """
.cap{position:fixed;left:0;right:0;bottom:0;height:60px;background:#111827;color:#f9fafb;z-index:99;
display:flex;align-items:center;padding:0 22px;font:600 18px/1.3 system-ui,sans-serif}
.cap b{color:#fbbf24;margin-right:12px;font-weight:700}
"""


def caption(step, text):
    return f'<div class=cap><b>{step}</b>{html.escape(text)}</div>'


def term_page(lines, step, cap):
    """A terminal window. `lines` is a list of (kind, text): 'cmd', 'out', 'comment', 'cursor'."""
    out = []
    for kind, text in lines:
        t = html.escape(text)
        if kind == "cmd":
            out.append(f'<span class=p>$</span> {t}')
        elif kind == "cursor":
            out.append(f'<span class=p>$</span> {t}<span class=cur> </span>')
        elif kind == "comment":
            out.append(f'<span class=c>{t}</span>')
        else:
            out.append(t)
    dots = "".join(f'<i style="background:{c}"></i>' for c in ("#ef4444", "#f59e0b", "#22c55e"))
    return (f"<!doctype html><meta charset=utf-8><style>{TERM_CSS}{CAPTION_CSS}</style>"
            f"<div class=top>{dots}</div><pre>{chr(10).join(out)}</pre>{caption(step, cap)}")


def report_page(src, anchor, opened, step, cap):
    """The report with a caption, moved up so the section whose title starts with `anchor` is on top,
    with the sections whose titles start with one of `opened` expanded."""
    doc = Path(src).read_text()
    script = f"""<script>
for (const d of document.querySelectorAll('details'))
  d.open = {list(opened)!r}.some(t => d.querySelector('summary').textContent.startsWith(t));
const a = {anchor!r};
if (a) {{  // headless screenshots ignore scrolling: move the page up instead
  const el = [...document.querySelectorAll('summary,h3')].find(e => e.textContent.startsWith(a));
  document.body.style.marginTop = (24 - el.getBoundingClientRect().top + 24) + 'px';
}}
</script>"""
    return doc + f"<style>{CAPTION_CSS}</style>{caption(step, cap)}{script}"


class Recorder:
    def __init__(self, work, chrome):
        self.work, self.chrome = work, chrome
        self.frames = []  # (png path, seconds)

    def shot(self, page_html, seconds):
        n = len(self.frames)
        page = self.work / f"f{n:04d}.html"
        png = self.work / f"f{n:04d}.png"
        page.write_text(page_html)
        subprocess.run([self.chrome, "--headless", "--disable-gpu", "--hide-scrollbars", "--no-sandbox",
                        f"--window-size={W},{H}", "--virtual-time-budget=2000", f"--screenshot={png}",
                        page.as_uri()], check=True, capture_output=True, cwd=self.work)
        self.frames.append((png, seconds))

    def type_command(self, history, cmd, step, cap):
        for i in range(0, len(cmd) + 1, TYPE_STEP):
            self.shot(term_page(history + [("cursor", cmd[:i])], step, cap), 1 / FPS)
        self.shot(term_page(history + [("cursor", cmd)], step, cap), 0.5)
        return history + [("cmd", cmd)]

    def gif(self, out):
        lst = self.work / "frames.txt"
        with open(lst, "w") as fh:
            for png, sec in self.frames:
                fh.write(f"file '{png}'\nduration {sec:.3f}\n")
            fh.write(f"file '{self.frames[-1][0]}'\n")  # the concat demuxer drops the last duration
        vf = (f"fps={FPS},scale={GIF_WIDTH}:-1:flags=lanczos,split[a][b];"
              "[a]palettegen=max_colors=128:stats_mode=diff[p];[b][p]paletteuse=dither=none:diff_mode=rectangle")
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(lst),
                        "-vf", vf, "-loop", "0", str(out)], check=True)


def run(work, *args):
    """Run `tokensplit ARGS` from this checkout in `work`; its stdout lines."""
    env = dict(os.environ, PYTHONPATH=str(ROOT))
    p = subprocess.run([sys.executable, "-m", "tokensplit", *args], cwd=work, env=env,
                       capture_output=True, text=True, check=True)
    return [("out", line) for line in p.stdout.rstrip("\n").split("\n")]


def record(out, keep=None):
    chrome = os.environ.get("CHROME") or shutil.which("google-chrome") or shutil.which("chromium")
    if not chrome or not shutil.which("ffmpeg"):
        sys.exit("needs google-chrome (or $CHROME) and ffmpeg on PATH")
    work = Path(keep or tempfile.mkdtemp(prefix="tokensplit-gif-"))
    work.mkdir(parents=True, exist_ok=True)
    rec = Recorder(work, chrome)

    cap = "Install: one command, standard library only"
    install = install_line()
    h = rec.type_command([], install, "1/5", cap)
    h += [("comment", "# (pipx output trimmed)")]
    h = rec.type_command(h, "tokensplit --version", "1/5", cap)
    h += run(work, "--version")
    rec.shot(term_page(h + [("cursor", "")], "1/5", cap), 1.5)

    cap = "No office needed: a synthetic week of made-up agents"
    cmd = "tokensplit demo --json demo.json --out demo.html"
    h = rec.type_command(h, cmd, "2/5", cap)
    h += run(work, *cmd.split()[1:])
    rec.shot(term_page(h + [("cursor", "")], "2/5", cap), 2.5)

    report = work / "demo.html"
    rec.shot(report_page(report, "", (), "3/5", "The report: how much of the spend was coordination"), 8)
    rec.shot(report_page(report, "Top findings", (), "3/5", "Findings: the biggest patterns, in dollars"), 10)
    rec.shot(report_page(report, "Agents", ("Agents", "Who causes whom"), "4/5",
                         "Per agent, and who causes whom: spend started by another agent's message"), 10)

    cap = "Five lines for chat, from the same report"
    h = rec.type_command([], "tokensplit summary demo.json", "5/5", cap)
    h += run(work, "summary", "demo.json")
    rec.shot(term_page(h + [("cursor", "")], "5/5", cap), 10)

    rec.shot(term_page([("comment", "# Try it on your own agents:"), ("cmd", install),
                        ("cmd", "tokensplit doctor"),
                        ("comment", "# finds your data: an Isomux office, else ~/.claude"),
                        ("cmd", "tokensplit report --out report.html"),
                        ("comment", "# or --otel traces.jsonl, --openai-agents FILE")],
                       "tokensplit", "github.com/marufzaber/tokensplit"), 4)
    rec.gif(out)
    if not keep:
        shutil.rmtree(work)
    total = sum(s for _, s in rec.frames)
    print(f"wrote {out} ({Path(out).stat().st_size / 1e6:.1f} MB, {len(rec.frames)} frames, {total:.0f} s)")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", default=str(ROOT / "docs" / "images" / "demo.gif"))
    ap.add_argument("--keep", help="keep the frames in this folder (for checking them)")
    a = ap.parse_args()
    record(a.out, a.keep)


if __name__ == "__main__":
    main()
