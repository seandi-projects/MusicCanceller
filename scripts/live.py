"""Live music cancellation: capture card in -> engine -> output device.

usage:
  python scripts/live.py --list                    # show audio devices
  python scripts/live.py                           # WARRKY capture card -> Sonar Gaming
  python scripts/live.py --in "WARRKY" --out "Sonar - Gaming"
  python scripts/live.py --swap                    # also play swap-out songs (custom-music/)
  python scripts/live.py --swap --no-align         # swap songs start from the top instead

While running, press a key: b = bypass (A/B), s = swap songs on/off,
+ / - = swap volume, q = quit.
"""
import argparse
import os
import sys
import threading
import time

import sounddevice as sd

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from musiccancel.audio_io import BLOCK, LiveSession, find_device, list_devices, raise_priority  # noqa: E402
from musiccancel.engine import Engine, MatcherThread  # noqa: E402
from musiccancel.folders import CUSTOM_MUSIC, migrate  # noqa: E402
from musiccancel.refs import SR, load_library  # noqa: E402
from musiccancel.swap import load_swaps  # noqa: E402
from musiccancel.tuning import TUNE_DIR  # noqa: E402

KEYS_HELP = """
==================== running ====================
 Press a key (no Enter needed):
   b   bypass on/off   (hear the original game audio)
   s   swap songs on/off   (now {swap}, {n} loaded)
   +   swap songs louder
   -   swap songs quieter
   q   quit
=================================================
"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--in", dest="inp", default="WARRKY")
    ap.add_argument("--out", default="Sonar - Gaming")
    ap.add_argument("--swap", action="store_true", help="start with swap-out songs on")
    ap.add_argument("--swaps-dir", default=CUSTOM_MUSIC)
    ap.add_argument("--no-align", action="store_true",
                    help="don't line swap songs up with the original; start them from the top")
    ap.add_argument("--swap-volume", type=float, default=1.5625)  # = 1.25^2, so +/- steps still hit 1.0
    ap.add_argument("--no-tune", action="store_true", help="don't learn / use per-song fine-tuning")
    ap.add_argument("--no-fill", action="store_true",
                    help="don't fill in capture audio lost while the PC is busy (for comparison)")
    ap.add_argument("--seconds", type=float, default=0, help="stop after N seconds (testing)")
    args = ap.parse_args()

    if args.list:
        for kind in ("input", "output"):
            print(f"{kind} devices:")
            for i, name in list_devices(kind):
                print(f"  {i:3d}  {name}")
        return

    raise_priority()
    dev_in, dev_out = find_device(args.inp, "input"), find_device(args.out, "output")
    if dev_in is None or dev_out is None:
        sys.exit(f"no WASAPI {'input' if dev_in is None else 'output'} device matching "
                 f"'{args.inp if dev_in is None else args.out}' (use --list)")
    print(f"input : {sd.query_devices(dev_in)['name']}")
    print(f"output: {sd.query_devices(dev_out)['name']}")

    migrate()                              # old folder names -> game-music / custom-music / ...
    cues = load_library()
    eng = Engine(cues, block=BLOCK, log=lambda s: print("\n" + s),
                 tune_dir=None if args.no_tune else TUNE_DIR)
    if not args.no_tune:
        print(f"fine-tuning: {eng.tuned_songs} of {len(cues)} songs already tuned "
              f"(learns while you play, saved in {TUNE_DIR}/)")
    if os.path.isdir(args.swaps_dir):
        eng.swaps = load_swaps(cues, args.swaps_dir, do_align=not args.no_align)
    eng.swap_on = args.swap and bool(eng.swaps)
    eng.swap_volume = args.swap_volume
    if args.swap and not eng.swaps:
        print(f"(--swap: no swap songs found in {args.swaps_dir}/)")
    from musiccancel.swapconfig import peek
    eng.set_search(peek("search"))         # song-search settings from the UI (data/config.json)
    mt = MatcherThread(eng)
    eng.dispatch = mt.submit
    mt.start()

    sess = LiveSession(eng, fill=not args.no_fill, log=lambda s: print("\n" + s))
    state = {"running": True}

    def say(msg):
        print("\n>>> " + msg)

    def handle(c):
        c = c.lower()
        if c == "b":
            sess.bypass = not sess.bypass
            say(f"bypass {'ON (original audio)' if sess.bypass else 'OFF (music cancelled)'}")
        elif c == "s":
            if not eng.swaps:
                say(f"no swap songs loaded (put files in {args.swaps_dir}/ and restart)")
            else:
                eng.swap_on = not eng.swap_on
                say(f"swap songs {'ON' if eng.swap_on else 'OFF'}")
        elif c in ("+", "="):
            eng.swap_volume = min(4.0, eng.swap_volume * 1.25)
            say(f"swap volume {eng.swap_volume:.2f}")
        elif c in ("-", "_"):
            eng.swap_volume = max(0.05, eng.swap_volume / 1.25)
            say(f"swap volume {eng.swap_volume:.2f}")
        elif c == "q":
            state["running"] = False

    def keys():
        if os.name == "nt" and sys.stdin.isatty():
            import msvcrt                       # single key presses, no Enter needed
            while state["running"]:
                if msvcrt.kbhit():
                    handle(msvcrt.getwch())
                else:
                    time.sleep(0.03)
        else:                                   # piped / other OS: one or more keys per line
            for line in sys.stdin:
                for c in line.strip():
                    handle(c)
                if not state["running"]:
                    return

    threading.Thread(target=keys, daemon=True).start()
    sess.start(dev_in, dev_out)
    print(KEYS_HELP.format(swap="ON" if eng.swap_on else "OFF", n=len(eng.swaps)))
    t_start = time.time()
    try:
        while state["running"]:
            time.sleep(1.0)
            if args.seconds and time.time() - t_start > args.seconds:
                break
            locked = [(n, tr) for n, tr in eng.trackers.items() if tr.locked]
            cues_s = "  ".join(
                f"{n} [{'CANCELLING' if tr.gate else 'waiting'}"
                f" g={eng.cancellers[n].num.mean() / max(eng.cancellers[n].den.mean(), 1e-12):.2f}]"
                for n, tr in locked) or "no music matched"
            print(f"\r{cues_s}  buf={sess.fifo.level() / SR * 1000:4.0f}ms  matcher={mt.busy_ms:4.0f}ms"
                  f"  underruns={sess.fifo.underruns} overflows={sess.overflows}"
                  f"  lost={sess.gaps.gaps}x/{sess.gaps.filled / SR * 1000:.0f}ms"
                  f"{'(not filled)' if args.no_fill and sess.gaps.gaps else ''}"
                  f"{'  [BYPASS]' if sess.bypass else ''}"
                  f"{'  [SWAP ' + format(eng.swap_volume, '.2f') + ']' if eng.swap_on else ''}   ",
                  end="", flush=True)
    finally:
        sess.stop()
    eng.save_tuning()
    print()


if __name__ == "__main__":
    main()
