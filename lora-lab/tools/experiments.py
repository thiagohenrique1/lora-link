"""Link experiments between the local board and the one behind the bridge.

Both boards must run the lora-lab firmware. The bridge address and token come
from ESP_REMOTE_URL and ESP_REMOTE_TOKEN. Every run prints one line per
direction and saves its numbers to logs/<experiment>-<time>.json.

  noise      noise level and band scan at both ends, plus idle false detections
  sf         spreading factor sweep
  power      transmit power sweep
  bandwidth  bandwidth and spreading factor combinations
  channels   short packet test on every channel across the legal bands
  payload    longer runs with message-sized packets
"""
import argparse
import json
import os
import time

import lab

BASE = dict(bw=125, sf=12, cr=8, pw=22, pre=12)


class Session:
    def __init__(self, name, port):
        self.name = name
        self.mine, self.his = lab.connect(port)
        self.results = []

    def run(self, cfg, **kw):
        # A trial is retried once, because a board occasionally misses a command.
        for _ in range(2):
            try:
                self.results.append((cfg, lab.both_ways(self.mine, self.his, cfg, **kw)))
                return
            except (TimeoutError, RuntimeError) as e:
                lab.say(f"trial failed: {e}")

    def save(self):
        if not self.results:
            return
        path = os.path.join(lab.LOG_DIR, f"{self.name}-{time.strftime('%Y%m%d-%H%M%S')}.json")
        with open(path, "w") as f:
            json.dump(self.results, f, indent=1)
        lab.say(f"saved {os.path.normpath(path)}")


def noise(s, a):
    for node in (s.mine, s.his):
        node.cmd(f"cfg f={a.freq} bw=125 sf=12")
        lab.say(f"{node.name} noise at {a.freq} MHz: " + node.cmd("rssi n=300", timeout=10))
    for node in (s.mine, s.his):
        keep = []
        node.cmd("scan a=902 b=928 step=0.5 n=60", timeout=60, keep=keep)
        rows = [lab.fields(t) for _, t in keep if t.startswith("scan ")]
        lab.say(f"{node.name} scan (MHz: average/peak dBm): " + "  ".join(
            f"{float(r['f']):.1f}:{float(r['avg']):.0f}/{float(r['max']):.0f}" for r in rows))
    for node in (s.mine, s.his):
        node.drain()
    time.sleep(a.idle)
    for node in (s.mine, s.his):
        events = [t.split()[0] for _, t in node.drain()]
        lab.say(f"{node.name} events in {a.idle}s with nobody sending: "
                + str({k: events.count(k) for k in sorted(set(events))}))


def sf(s, a):
    for value in (12, 11, 10, 9, 8, 7):
        s.run(dict(BASE, f=a.freq, sf=value), n=a.n, gap_ms=500)


def power(s, a):
    for value in (22, 20, 17, 14, 10, 5):
        s.run(dict(BASE, f=a.freq, pw=value), n=a.n, gap_ms=500)


def bandwidth(s, a):
    combos = ((500, 12), (250, 12), (250, 11), (62.5, 10), (62.5, 9), (62.5, 8),
              (31.25, 9), (31.25, 8), (31.25, 7), (15.6, 7))
    for bw, value in combos:
        s.run(dict(BASE, f=a.freq, bw=bw, sf=value), n=a.n, gap_ms=500)


def channels(s, a):
    upper = [round(915.2 + 0.4 * i, 1) for i in range(32)]
    lower = [902.2, 903.0, 903.8, 904.6, 905.4, 906.2, 907.0]
    for f in upper + lower:
        s.run(dict(BASE, f=f, sf=10), n=a.n, gap_ms=250)


def payload(s, a):
    for f in a.freqs:
        for bw, value in ((125, 10), (125, 9), (125, 8), (125, 7), (250, 8)):
            s.run(dict(BASE, f=f, bw=bw, sf=value, cr=5), n=a.n, length=a.length, gap_ms=250)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", default="/dev/ttyACM0", help="serial port of the local board")
    sub = ap.add_subparsers(dest="experiment", required=True)

    p = sub.add_parser("noise")
    p.add_argument("--freq", type=float, default=916.0)
    p.add_argument("--idle", type=int, default=20, help="seconds to count false detections")
    p.set_defaults(func=noise)

    for name, func, n in (("sf", sf, 10), ("power", power, 8), ("bandwidth", bandwidth, 8)):
        p = sub.add_parser(name)
        p.add_argument("--freq", type=float, default=916.0)
        p.add_argument("-n", type=int, default=n, help="packets per direction")
        p.set_defaults(func=func)

    p = sub.add_parser("channels")
    p.add_argument("-n", type=int, default=4, help="packets per direction")
    p.set_defaults(func=channels)

    p = sub.add_parser("payload")
    p.add_argument("freqs", type=float, nargs="*", default=[922.0, 924.4, 925.6])
    p.add_argument("-n", type=int, default=20, help="packets per direction")
    p.add_argument("--length", type=int, default=48, help="packet size in bytes")
    p.set_defaults(func=payload)

    a = ap.parse_args()
    s = Session(a.experiment, a.port)
    try:
        a.func(s, a)
    finally:
        s.save()


if __name__ == "__main__":
    main()
