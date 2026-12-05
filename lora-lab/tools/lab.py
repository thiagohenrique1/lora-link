"""Drives two boards running the lora-lab firmware: one on a local serial port,
one behind an esp-bridge. Everything both boards say is timestamped into a log."""
import base64
import os
import queue
import re
import socket
import ssl
import struct
import threading
import time
import urllib.parse

import serial

LOG_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "logs")
_log_file = None
_log_lock = threading.Lock()
T0 = time.time()


def log(who, text):
    global _log_file
    with _log_lock:
        if _log_file is None:
            os.makedirs(LOG_DIR, exist_ok=True)
            _log_file = open(os.path.join(LOG_DIR, time.strftime("%Y%m%d-%H%M%S") + ".log"), "a")
        _log_file.write(f"{time.strftime('%H:%M:%S')} {time.time() - T0:9.3f} {who:7s} {text}\n")
        _log_file.flush()


def say(text):
    print(text, flush=True)
    log("#", text)


class Node:
    """A board we can send command lines to and read lines back from."""

    def __init__(self, name):
        self.name = name
        self.lines = queue.Queue()
        self.node_id = None
        self._partial = b""

    def _feed(self, data):
        self._partial += data
        *done, self._partial = self._partial.split(b"\n")
        for raw in done:
            text = raw.decode("utf-8", "replace").strip()
            if text:
                log(self.name, "< " + text)
                self.lines.put((time.time(), text))

    def write(self, data):
        raise NotImplementedError

    def send(self, cmd):
        log(self.name, "> " + cmd)
        self.write((cmd + "\n").encode())

    def drain(self):
        """Returns and forgets every line received so far."""
        out = []
        while True:
            try:
                out.append(self.lines.get_nowait())
            except queue.Empty:
                return out

    def wait(self, pattern, timeout, keep=None):
        """Waits for a line matching pattern. Other lines seen meanwhile go into keep."""
        end = time.time() + timeout
        while True:
            left = end - time.time()
            if left <= 0:
                return None
            try:
                stamp, text = self.lines.get(timeout=left)
            except queue.Empty:
                return None
            if re.search(pattern, text):
                return text
            if keep is not None:
                keep.append((stamp, text))

    def cmd(self, cmd, timeout=5.0, keep=None):
        """Sends a command and returns its "ok ..." answer, or raises."""
        name = cmd.split()[0]
        self.send(cmd)
        end = time.time() + timeout
        reply = self.wait(rf"^(ok|err) {name}\b", min(1.5, timeout), keep)
        while reply is None and time.time() < end:
            # A command or its answer sometimes sits in a USB buffer until more
            # traffic passes. A harmless extra command pushes it through.
            self.write(b"stat\n")
            reply = self.wait(rf"^(ok|err) {name}\b", min(1.5, max(end - time.time(), 0.01)), keep)
        if reply is None:
            raise TimeoutError(f"{self.name}: no answer to '{cmd}'")
        if reply.startswith("err"):
            raise RuntimeError(f"{self.name}: {reply}")
        return reply

    def hello(self):
        reply = self.cmd("id")
        self.node_id = re.search(r"node=(\w+)", reply).group(1)
        radio = int(re.search(r"radio=(-?\d+)", reply).group(1))
        if radio != 0:
            raise RuntimeError(f"{self.name}: radio failed to start (code {radio})")
        return self.node_id


class LocalNode(Node):
    def __init__(self, name, port="/dev/ttyACM0"):
        super().__init__(name)
        self.ser = serial.Serial()
        self.ser.port = port
        self.ser.baudrate = 115200
        self.ser.timeout = 0.1
        self.ser.dtr = False
        self.ser.rts = False
        self.ser.open()
        threading.Thread(target=self._reader, daemon=True).start()
        # Opening the port resets the board, so wait for it to come back up.
        if self.wait(r"^boot ", 8) is None:
            raise RuntimeError(f"{name}: board did not boot")

    def _reader(self):
        while True:
            data = self.ser.read(4096)
            if data:
                self._feed(data)

    def write(self, data):
        self.ser.write(data)


class BridgeNode(Node):
    """Talks to a board through the esp-bridge serial WebSocket."""

    def __init__(self, name, url, token):
        super().__init__(name)
        u = urllib.parse.urlsplit(url)
        raw = socket.create_connection((u.hostname, u.port or 443), timeout=20)
        self.sock = ssl.create_default_context().wrap_socket(raw, server_hostname=u.hostname)
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall((
            f"GET {u.path.rstrip('/')}/serial?scrollback=0 HTTP/1.1\r\nHost: {u.hostname}\r\n"
            "Upgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n"
            f"Authorization: Bearer {token}\r\n\r\n").encode())
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = self.sock.recv(1)
            if not chunk:
                break
            head += chunk
        if b" 101 " not in head.split(b"\r\n", 1)[0]:
            raise RuntimeError(f"{name}: bridge refused the connection: {head[:80]!r}")
        self.sock.settimeout(None)
        self._send_lock = threading.Lock()
        threading.Thread(target=self._reader, daemon=True).start()

    def _recv_exact(self, n):
        buf = b""
        while len(buf) < n:
            chunk = self.sock.recv(n - len(buf))
            if not chunk:
                raise ConnectionError("bridge closed the connection")
            buf += chunk
        return buf

    def _frame(self, opcode, payload):
        mask = os.urandom(4)
        n = len(payload)
        if n < 126:
            head = struct.pack("!BB", 0x80 | opcode, 0x80 | n)
        elif n < 65536:
            head = struct.pack("!BBH", 0x80 | opcode, 0x80 | 126, n)
        else:
            head = struct.pack("!BBQ", 0x80 | opcode, 0x80 | 127, n)
        body = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        with self._send_lock:
            self.sock.sendall(head + mask + body)

    def _reader(self):
        try:
            while True:
                b0, b1 = self._recv_exact(2)
                n = b1 & 0x7F
                if n == 126:
                    n = struct.unpack("!H", self._recv_exact(2))[0]
                elif n == 127:
                    n = struct.unpack("!Q", self._recv_exact(8))[0]
                payload = self._recv_exact(n)
                opcode = b0 & 0x0F
                if opcode == 0x2:
                    self._feed(payload)
                elif opcode == 0x1:
                    log(self.name, "bridge: " + payload.decode("utf-8", "replace"))
                elif opcode == 0x9:
                    self._frame(0xA, payload)
                elif opcode == 0x8:
                    raise ConnectionError("bridge sent close")
        except Exception as e:
            log(self.name, f"reader stopped: {e}")
            self.lines.put((time.time(), f"err link {e}"))

    def write(self, data):
        self._frame(0x2, data)


def connect(port="/dev/ttyACM0"):
    """Returns (mine, his): the local board and the one behind the bridge."""
    his = BridgeNode("gustavo", os.environ["ESP_REMOTE_URL"], os.environ["ESP_REMOTE_TOKEN"])
    mine = LocalNode("thiago", port)
    mine.hello()
    his.hello()
    return mine, his


def airtime_ms(sf, bw, cr, pre, length):
    """Time one LoRa packet spends on air (explicit header, CRC on)."""
    t_sym = (2 ** sf) / (bw * 1000.0) * 1000.0
    ldro = 1 if t_sym >= 16.0 else 0
    n = max(-(-(8 * length - 4 * sf + 28 + 16) // (4 * (sf - 2 * ldro))) * cr, 0)
    return (pre + 4.25 + 8 + n) * t_sym


def fields(line):
    return {k: v for k, v in re.findall(r"(\w+)=(\S+)", line)}


def configure(nodes, **cfg):
    args = " ".join(f"{k}={v}" for k, v in cfg.items())
    for node in nodes:
        node.cmd("cfg " + args)


def one_way(sender, receiver, cfg, n=5, length=16, gap_ms=600):
    """Sender transmits n numbered packets. Returns what the receiver made of them."""
    air = airtime_ms(cfg["sf"], cfg["bw"], cfg.get("cr", 8), cfg.get("pre", 12), length)
    receiver.drain()
    sender.drain()
    sender.cmd(f"beacon n={n} gap={gap_ms} len={length}")
    seen = []
    done = sender.wait(r"^ok beacon done", n * (air + gap_ms) / 1000.0 + 20)
    time.sleep(1.5)
    seen = receiver.drain()
    good, bad, pre, hdr, hdrerr = [], 0, 0, 0, 0
    for _, text in seen:
        if text.startswith("rx "):
            f = fields(text)
            if f.get("crc") == "1" and f.get("txt", "").startswith(f"LL,{sender.node_id},"):
                good.append((float(f["rssi"]), float(f["snr"]), float(f["fe"])))
            else:
                bad += 1
        elif text.startswith("pre "):
            pre += 1
        elif text.startswith("hdrerr"):
            hdrerr += 1
        elif text == "hdr":
            hdr += 1
    result = dict(sent=n, good=len(good), bad=bad, pre=pre, hdr=hdr, hdrerr=hdrerr,
                  air_ms=round(air), finished=done is not None)
    if good:
        result["rssi"] = round(sum(g[0] for g in good) / len(good), 1)
        result["snr"] = round(sum(g[1] for g in good) / len(good), 1)
        result["snr_min"] = min(g[1] for g in good)
        result["fe"] = round(sum(g[2] for g in good) / len(good))
    return result


def both_ways(mine, his, cfg, n=5, length=16, gap_ms=600):
    configure((mine, his), **cfg)
    label = f"{cfg['f']:.3f}MHz SF{cfg['sf']} BW{cfg['bw']} CR4/{cfg.get('cr', 8)} {cfg.get('pw', 22)}dBm"
    out = {}
    for tag, a, b in (("thiago->gustavo", mine, his), ("gustavo->thiago", his, mine)):
        r = one_way(a, b, cfg, n, length, gap_ms)
        out[tag] = r
        extra = f" rssi={r['rssi']} snr={r['snr']} (min {r['snr_min']}) fe={r['fe']}Hz" if r["good"] else ""
        say(f"{label:44s} {tag}: {r['good']}/{r['sent']} ok, {r['bad']} bad, pre={r['pre']} "
            f"hdr={r['hdr']} hdrerr={r['hdrerr']}{extra}")
    return out
