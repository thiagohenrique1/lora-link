# lora-link

Experiments on a LoRa link between two LilyGO T3-S3 boards a few km apart, with
one building in between. One board is plugged into this PC. The other is plugged
into Gustavo's PC and reached over the internet through his
[esp-bridge](https://github.com/gustavomoura628/esp-bridge), which exposes the
board's serial port and flashing, and nothing else on his machine.

The link works in both directions. See [Results](#results-2026-12-04).

## Layout

| Path | What it is |
|---|---|
| `lora-lab/firmware/` | Test firmware: the radio listens all the time and takes commands over USB serial |
| `lora-lab/tools/lab.py` | Talks to both boards at once (local serial + bridge WebSocket) and logs everything |
| `lora-lab/tools/experiments.py` | The experiments: noise, sf, power, bandwidth, channels, payload |
| `lora-lab/tools/chart_channels.py` | Draws signal quality per channel from a `channels` run |
| `lora-lab/results/` | Numbers, raw logs and the chart from each test session |
| `rickroll/` | Firmware that loops a 1-bit video on the board's OLED, and its encoder |

## The boards

Both are the T3-S3 with an SX1262 for 868/915 MHz (ESP32-S3, 4 MB flash, 2 MB
PSRAM, native USB serial). The firmware names each board by the last two bytes
of its MAC: `2BC8` is the local one, `6590` is Gustavo's.

| Function | Pins |
|---|---|
| Radio SPI | SCK 5, MISO 3, MOSI 6, CS 7 |
| Radio control | RESET 8, DIO1 33, BUSY 34 |
| OLED (SSD1306, 128x64, address 0x3C) | SDA 18, SCL 17 |
| LED | 37 |

The radio needs its TCXO powered from DIO3 at 1.8 V, and DIO2 set as the antenna
switch. Both are done in `lora-lab/firmware/src/main.cpp`.

## Setup

```bash
uv sync
export ESP_REMOTE_URL="https://<bridge address>"
export ESP_REMOTE_TOKEN="<token>"
```

`uv sync` installs PlatformIO, esptool, the bridge client (`esp-remote`) and the
Python libraries the tools use. The bridge address and token come from Gustavo
and must stay out of this repo.

## Building and flashing

```bash
uv run pio run -d lora-lab/firmware
B=lora-lab/firmware/.pio/build/t3s3

# Local board
uv run esptool --chip esp32s3 --port /dev/ttyACM0 write-flash \
    0x0 $B/bootloader.bin 0x8000 $B/partitions.bin 0x10000 $B/firmware.bin

# Gustavo's board, through the bridge
uv run esp-remote flash --pio $B --verify
```

Always try a new firmware on the local board first. A firmware that breaks USB on
the remote board can only be fixed by someone pressing its buttons.

## lora-lab firmware

One command per line on USB serial, arguments as `key=value`, all optional.
Every command answers with `ok <cmd> ...` or `err <cmd> ...`.

| Command | What it does |
|---|---|
| `id` | Board name, radio health, current settings |
| `cfg f=915.0 bw=125 sf=12 cr=8 pw=22 pre=12 sync=18` | Change radio settings (MHz, kHz, 4/cr, dBm) |
| `tx <text>` | Send one packet |
| `beacon n=10 gap=1000 len=16` | Send `n` numbered packets, `gap` ms apart |
| `stop` | Cancel a running beacon |
| `rssi n=100` | Noise level on the current channel |
| `scan a=902 b=928 step=0.5 n=30` | Noise level across a band |
| `stat` | Packet counters |

Radio events are printed as they happen:

- `rx len=.. rssi=.. snr=.. fe=.. crc=.. hex=.. txt=..` for a received packet (`fe` is the frequency offset in Hz)
- `pre` when a preamble is detected, `hdr` when a header decodes, `hdrerr` when it does not

`pre` and `hdrerr` also fire now and then on noise alone, so compare against an
idle period before reading anything into them.

## Running experiments

```bash
cd lora-lab/tools
uv run python experiments.py noise
uv run python experiments.py sf --freq 916.0
uv run python experiments.py channels
uv run python experiments.py payload 922.0 924.4
uv run python chart_channels.py ../logs/channels-<time>.json channels.html
```

Each trial sets both radios the same way, sends numbered packets one way, counts
what arrived, then does the other direction. Output goes to `lora-lab/logs/`.

## Results (2026-12-04)

One evening, both antennas indoors, stock antennas, 22 dBm unless noted. Data and
raw logs are in `lora-lab/results/2026-12-04/`. Columns are packets received out
of packets sent, local → remote and remote → local.

**It works.** At SF12, 125 kHz the first attempt got every packet through both ways.

**Spreading factor at 916.0 MHz** (125 kHz, CR 4/8, 16-byte packets)

| SF | → remote | → local | SNR of received packets |
|---|---|---|---|
| 12 | 10/10 | 10/10 | about -13 dB |
| 11 | 9/10 | 10/10 | |
| 10 | 8/10 | 10/10 | about -15 dB |
| 9 | 3/10 | 6/10 | |
| 8 | 1/10 | 2/10 | |
| 7 | 0/10 | 0/10 | |

**Transmit power at 916.0 MHz** (SF12, 125 kHz): fine at 20 and 17 dBm (8/8 both
ways), mostly failing at 14 dBm (1/8 and 5/8), dead at 10 dBm.

**Narrower bandwidth helps** at 916.0 MHz: SF9 at 62.5 kHz got 8/8 both ways and
SF7 at 15.6 kHz got 8/8 both ways, while SF12 at 500 kHz got nothing.

**The channel matters more than anything else.** Signal quality changes by 10 dB
or more between channels a few hundred kHz apart, the same way in both
directions, which points to reflections adding up or cancelling. 916.0 MHz
turned out to be one of the poor ones. The best that evening were 922.0, 924.4,
925.6 and 920.0 MHz. Chart: `lora-lab/results/2026-12-04/channels.html`.

**Message-sized packets on the best channels** (48 bytes, CR 4/5, 125 kHz, 20 packets)

| Channel | SF | → remote | → local |
|---|---|---|---|
| 922.0 | 10 | 20/20 | 17/20 |
| 922.0 | 9 | 20/20 | 12/20 |
| 922.0 | 8 | 20/20 | 11/20 |
| 922.0 | 7 | 16/20 | 6/20 |
| 924.4 | 10 | 18/20 | 20/20 |
| 924.4 | 9 | 15/20 | 20/20 |
| 924.4 | 8 | 17/20 | 15/20 |
| 924.4 | 7 | 17/20 | 13/20 |
| 925.6 | 10 | 14/20 | 20/20 |
| 925.6 | 9 | 16/20 | 18/20 |
| 925.6 | 8 | 16/20 | 15/20 |
| 925.6 | 7 | 16/20 | 6/20 |

Packets were lost here even with the signal well above what each setting needs,
so these losses look like interference rather than a weak signal. The noise scan
agrees: the local end sees bursts up to about -80 dBm across 917–926 MHz.

**Other observations**

- Noise in 125 kHz is around -101 to -108 dBm at the local end and -105 to -108 dBm at the remote end.
- Both boards show steady tones at 907, 912, 916.5, 919, 924 and 928 MHz that are probably their own.
- The two radios are about 400 Hz apart in frequency, which is negligible down to the narrowest bandwidth.
- Good channels drift: 924.4 MHz measured about 4 dB worse an hour after the sweep.

**A setting that works today:** SF10, 125 kHz, CR 4/5, 22 dBm on 924.4 or
922.0 MHz. About 1 kbit/s, with 85–100% of 48-byte packets arriving.

The channel sweep used only 4 packets per channel per direction, and all of this
is a single evening, so treat the ranking of channels as a snapshot.

## Things that will trip you up

- **Opening the local serial port resets the board.** `lab.py` waits for the boot line and the experiments set the radio up again each run.
- **A command or its answer sometimes sits in a USB buffer** until more traffic passes. `lab.py` sends a harmless `stat` to push it through.
- **Do not give U8g2 the I2C pins if `Wire.begin()` was already called with them.** The display init hangs forever.
- **The bridge and any other program cannot share the remote serial port.** Whoever holds it has the board.
- **Frequencies.** These tests transmitted in 902–907.5 and 915–928 MHz at up to 22 dBm.

## rickroll

`rickroll/firmware` plays a packed 1-bit video on the OLED in a loop, 128x64 at
25 fps. The whole 3.5-minute video fits in the 4 MB flash at about 1.9 MB:
frames are dithered with a fixed blue-noise pattern so that unchanged areas stay
identical, stored as the difference from the previous frame, and deflated in
chunks of 32 frames. The board inflates them with the decompressor in its ROM.

The video itself is not in the repo. To rebuild it:

```bash
mkdir -p rickroll/video
uv run yt-dlp -f "bv*[height<=480]" -o rickroll/video/src.mp4 "<video url>"
uv run python rickroll/tools/encode.py rickroll/video/src.mp4 \
    --out rickroll/firmware/data/video.bin --sheet rickroll/video/sheet.png
uv run pio run -d rickroll/firmware
```

The default `--crop` assumes a 4:3 picture inside a 854x480 frame and keeps the
top two thirds, so that faces stay on screen.

## Next

Build a custom link layer and keep [Reticulum](https://reticulum.network/) on
top of it. The firmware would handle what these tests showed the link needs:

- keep measuring channels and move to a good one
- pick the speed per packet from the measured signal
- resend only what was lost, quickly

It would present itself to Reticulum as an ordinary serial radio, so encryption,
file copy, remote shell and chat come from Reticulum unchanged.
