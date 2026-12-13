# SPDX-License-Identifier: Apache-2.0
"""Record docs/images/watch.gif: about 20 seconds of `tokensplit watch` on `tokensplit demo --live`
(made-up agents only).

    python3 -I scripts/watch_clip.py [--out docs/images/watch.gif] [--keep DIR]

Starts the live demo office from this checkout in a temporary folder, then draws `tokensplit watch`
frames as the made-up team keeps working. The clip is sped up: 30 seconds of the office per frame
(said in the caption). Same tools as scripts/demo_gif.py: `google-chrome` and `ffmpeg` on PATH.
Look at the GIF before committing.
"""
import argparse
import shutil
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import demo_gif  # noqa: E402  (the recorder and terminal page of the walkthrough GIF)

from tokensplit import demo_live, live  # noqa: E402

FRAMES = 6
STEP = timedelta(seconds=30)  # office time per frame


def record(out, keep=None):
    import os
    chrome = os.environ.get("CHROME") or shutil.which("google-chrome") or shutil.which("chromium")
    if not chrome or not shutil.which("ffmpeg"):
        sys.exit("needs google-chrome (or $CHROME) and ffmpeg on PATH")
    work = Path(keep or tempfile.mkdtemp(prefix="tokensplit-clip-"))
    work.mkdir(parents=True, exist_ok=True)
    root = tempfile.mkdtemp(prefix="tokensplit-live-")
    rec = demo_gif.Recorder(work, chrome)

    def stop(_seconds):
        raise KeyboardInterrupt  # the clip draws the office's next minutes itself, faster than real time

    lines = []
    start = datetime.now(timezone.utc)
    office = demo_live.run(root, minutes=60, out=lines.append, sleep=stop, clock=lambda: start)
    cap = "A made-up team that keeps working: no data of your own needed"
    h = rec.type_command([], "tokensplit demo --live", "1/2", cap)
    h += [("out", ln) for ln in lines[:-1]]  # not the "stopped" line: in a real run it keeps going
    rec.shot(demo_gif.term_page(h, "1/2", cap), 3)

    cap = "Another terminal: working, coordinating, stalled, idle (sped up: 30 s per frame)"
    cmd = f"tokensplit watch --claude-code {root} --every 5"
    rec.type_command([], cmd, "2/2", cap)
    w = live.Watch("claude_code", minutes=60, claude_dir=root)
    now = start
    for i in range(FRAMES):
        office.step(now)
        text = live.frame_text(w.tick(int(now.timestamp() * 1000)))
        rec.shot(demo_gif.term_page([("cmd", cmd)] + [("out", ln) for ln in text.split("\n")], "2/2", cap),
                 2.2 if i < FRAMES - 1 else 3.5)
        now += STEP
    rec.gif(out)
    shutil.rmtree(root)
    if not keep:
        shutil.rmtree(work)
    total = sum(s for _, s in rec.frames)
    print(f"wrote {out} ({Path(out).stat().st_size / 1e6:.2f} MB, {len(rec.frames)} frames, {total:.0f} s)")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", default=str(demo_gif.ROOT / "docs" / "images" / "watch.gif"))
    ap.add_argument("--keep", help="keep the frames in this folder (for checking them)")
    a = ap.parse_args()
    record(a.out, a.keep)


if __name__ == "__main__":
    main()
