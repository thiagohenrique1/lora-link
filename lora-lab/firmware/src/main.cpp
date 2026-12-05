// LoRa link test firmware for the LilyGO T3-S3 (SX1262).
//
// The radio listens all the time and is driven by text commands on USB serial,
// one per line. Arguments are key=value pairs, all optional:
//   id                              who am I and is the radio healthy
//   cfg f=915.0 bw=125 sf=12 cr=8 pw=22 pre=12 sync=18
//   tx <text>                       send one packet
//   beacon n=10 gap=1000 len=16     send n numbered packets, gap ms apart
//   stop                            cancel a running beacon
//   rssi n=100                      measure the noise level on the current channel
//   scan a=902 b=928 step=0.5 n=30  measure the noise level across a band
//   stat                            packet counters
// Every command answers with a line starting "ok <cmd>" or "err <cmd>".
// Radio events are reported as they happen: "rx", "pre", "hdr", "hdrerr".
#include <Arduino.h>
#include <SPI.h>
#include <Wire.h>
#include <RadioLib.h>
#include <U8g2lib.h>

static const int PIN_SCK = 5, PIN_MISO = 3, PIN_MOSI = 6, PIN_CS = 7;
static const int PIN_RST = 8, PIN_DIO1 = 33, PIN_BUSY = 34;
static const int PIN_SDA = 18, PIN_SCL = 17, PIN_LED = 37;
static const float TCXO_VOLTS = 1.8;

static SX1262 radio = new Module(PIN_CS, PIN_DIO1, PIN_RST, PIN_BUSY);
static U8G2_SSD1306_128X64_NONAME_F_HW_I2C oled(U8G2_R0, U8X8_PIN_NONE);

struct Config {
    float freq = 915.0;  // MHz
    float bw = 125.0;    // kHz
    int sf = 12;
    int cr = 8;          // coding rate 4/cr
    int pw = 22;         // dBm
    int pre = 12;        // preamble symbols
    int sync = 0x12;
};

static Config cfg;
static int16_t radio_state = RADIOLIB_ERR_UNKNOWN;
static char node_id[5];
static volatile bool dio1_fired;

static uint32_t n_tx, n_rx_ok, n_rx_bad, n_pre, n_hdr_err;
static float last_rssi, last_snr;
static char last_event[24] = "boot";
static bool screen_dirty = true;

static struct {
    uint32_t total, sent, gap_ms, next_at;
    size_t len;
} beacon;

static const uint32_t IRQ_ON_RX = (1UL << RADIOLIB_IRQ_RX_DONE) | (1UL << RADIOLIB_IRQ_HEADER_VALID) |
                                  (1UL << RADIOLIB_IRQ_HEADER_ERR) | (1UL << RADIOLIB_IRQ_PREAMBLE_DETECTED);
static const uint32_t IRQ_FLAGS_RX = IRQ_ON_RX | (1UL << RADIOLIB_IRQ_CRC_ERR) | (1UL << RADIOLIB_IRQ_TIMEOUT);

static void IRAM_ATTR on_dio1() { dio1_fired = true; }

static void set_event(const char *text) {
    strlcpy(last_event, text, sizeof(last_event));
    screen_dirty = true;
}

static int16_t start_rx() {
    dio1_fired = false;
    return radio.startReceive(RADIOLIB_SX126X_RX_TIMEOUT_INF, IRQ_FLAGS_RX, IRQ_ON_RX, 0);
}

// Applies cfg to the radio. Returns the name of the setting that was rejected, or NULL.
static const char *apply_config(int16_t *code) {
    radio.standby();
    if ((*code = radio.setFrequency(cfg.freq))) return "f";
    if ((*code = radio.setBandwidth(cfg.bw))) return "bw";
    if ((*code = radio.setSpreadingFactor(cfg.sf))) return "sf";
    if ((*code = radio.setCodingRate(cfg.cr))) return "cr";
    if ((*code = radio.setOutputPower(cfg.pw))) return "pw";
    if ((*code = radio.setPreambleLength(cfg.pre))) return "pre";
    if ((*code = radio.setSyncWord(cfg.sync))) return "sync";
    if ((*code = start_rx())) return "rx";
    return NULL;
}

static void print_config(const char *prefix) {
    Serial.printf("%s f=%.4f bw=%.2f sf=%d cr=%d pw=%d pre=%d sync=%d\n", prefix, cfg.freq, cfg.bw,
                  cfg.sf, cfg.cr, cfg.pw, cfg.pre, cfg.sync);
}

static void draw_screen() {
    char line[32];
    oled.clearBuffer();
    oled.setFont(u8g2_font_6x10_tf);
    snprintf(line, sizeof(line), "LoRa lab %s %s", node_id, radio_state == 0 ? "" : "RADIO ERR");
    oled.drawStr(0, 9, line);
    snprintf(line, sizeof(line), "%.3fMHz SF%d", cfg.freq, cfg.sf);
    oled.drawStr(0, 20, line);
    snprintf(line, sizeof(line), "BW%.1f CR4/%d %ddBm", cfg.bw, cfg.cr, cfg.pw);
    oled.drawStr(0, 31, line);
    snprintf(line, sizeof(line), "tx%lu rx%lu bad%lu", (unsigned long)n_tx, (unsigned long)n_rx_ok,
             (unsigned long)n_rx_bad);
    oled.drawStr(0, 42, line);
    if (n_rx_ok + n_rx_bad) {
        snprintf(line, sizeof(line), "%.0fdBm SNR %.1f", last_rssi, last_snr);
        oled.drawStr(0, 53, line);
    }
    oled.drawStr(0, 64, last_event);
    oled.sendBuffer();
    screen_dirty = false;
}

static void send_packet(const uint8_t *data, size_t len) {
    uint32_t air_ms = radio.getTimeOnAir(len) / 1000;
    digitalWrite(PIN_LED, HIGH);
    int16_t st = radio.transmit(data, len);
    digitalWrite(PIN_LED, LOW);
    start_rx();
    if (st == RADIOLIB_ERR_NONE) {
        n_tx++;
        Serial.printf("ok tx len=%u air_ms=%lu\n", (unsigned)len, (unsigned long)air_ms);
        set_event("sent");
    } else {
        Serial.printf("err tx code=%d\n", st);
        set_event("tx failed");
    }
}

static void print_payload(const uint8_t *data, size_t len) {
    Serial.print(" hex=");
    for (size_t i = 0; i < len; i++) Serial.printf("%02x", data[i]);
    Serial.print(" txt=");
    for (size_t i = 0; i < len; i++) Serial.write(data[i] >= 0x21 && data[i] < 0x7f ? data[i] : '.');
    Serial.println();
}

static void handle_radio_irq() {
    dio1_fired = false;
    uint32_t irq = radio.getIrqFlags();

    if (irq & RADIOLIB_SX126X_IRQ_RX_DONE) {
        uint8_t data[256];
        size_t len = radio.getPacketLength();
        int16_t st = radio.readData(data, len);
        last_rssi = radio.getRSSI();
        last_snr = radio.getSNR();
        float freq_err = radio.getFrequencyError();
        bool crc_ok = st == RADIOLIB_ERR_NONE;
        if (crc_ok) n_rx_ok++; else n_rx_bad++;
        Serial.printf("rx len=%u rssi=%.1f snr=%.2f fe=%.0f crc=%d", (unsigned)len, last_rssi, last_snr,
                      freq_err, crc_ok ? 1 : 0);
        print_payload(data, len);
        set_event(crc_ok ? "received" : "received, bad crc");
        digitalWrite(PIN_LED, HIGH);
        delay(20);
        digitalWrite(PIN_LED, LOW);
        start_rx();
    } else if (irq & RADIOLIB_SX126X_IRQ_HEADER_ERR) {
        n_hdr_err++;
        Serial.printf("hdrerr rssi=%.1f\n", radio.getRSSI(false));
        set_event("header error");
        start_rx();
    } else if (irq & RADIOLIB_SX126X_IRQ_HEADER_VALID) {
        Serial.println("hdr");
        radio.clearIrqFlags(RADIOLIB_SX126X_IRQ_HEADER_VALID | RADIOLIB_SX126X_IRQ_PREAMBLE_DETECTED);
        set_event("header seen");
    } else if (irq & RADIOLIB_SX126X_IRQ_PREAMBLE_DETECTED) {
        n_pre++;
        Serial.printf("pre rssi=%.1f\n", radio.getRSSI(false));
        radio.clearIrqFlags(RADIOLIB_SX126X_IRQ_PREAMBLE_DETECTED);
    }
}

// Reads "key=value" out of a command line. Leaves *out alone when the key is absent.
static bool arg(const char *line, const char *key, float *out) {
    size_t klen = strlen(key);
    for (const char *p = line; (p = strstr(p, key)); p += klen) {
        if ((p == line || p[-1] == ' ') && p[klen] == '=') {
            *out = atof(p + klen + 1);
            return true;
        }
    }
    return false;
}

static int arg_int(const char *line, const char *key, int fallback) {
    float v;
    return arg(line, key, &v) ? (int)lroundf(v) : fallback;
}

// Averages the received power while nothing is being decoded.
static void measure_noise(int samples, float *avg, float *lo, float *hi) {
    float sum = 0;
    *lo = 0;
    *hi = -200;
    for (int i = 0; i < samples; i++) {
        float r = radio.getRSSI(false);
        sum += r;
        if (r < *lo) *lo = r;
        if (r > *hi) *hi = r;
        delay(2);
    }
    *avg = sum / samples;
}

static void cmd_cfg(const char *line) {
    Config before = cfg;
    arg(line, "f", &cfg.freq);
    arg(line, "bw", &cfg.bw);
    cfg.sf = arg_int(line, "sf", cfg.sf);
    cfg.cr = arg_int(line, "cr", cfg.cr);
    cfg.pw = arg_int(line, "pw", cfg.pw);
    cfg.pre = arg_int(line, "pre", cfg.pre);
    cfg.sync = arg_int(line, "sync", cfg.sync);
    int16_t code;
    const char *bad = apply_config(&code);
    if (bad) {
        Serial.printf("err cfg rejected=%s code=%d\n", bad, code);
        cfg = before;
        apply_config(&code);
    } else {
        print_config("ok cfg");
    }
    set_event("configured");
}

static void cmd_scan(const char *line) {
    float a = 902, b = 928, step = 0.5;
    arg(line, "a", &a);
    arg(line, "b", &b);
    arg(line, "step", &step);
    int n = arg_int(line, "n", 30);
    if (step <= 0 || b < a) {
        Serial.println("err scan bad range");
        return;
    }
    for (float f = a; f <= b + 0.0001; f += step) {
        radio.standby();
        radio.setFrequency(f);
        start_rx();
        delay(8);
        float avg, lo, hi;
        measure_noise(n, &avg, &lo, &hi);
        Serial.printf("scan f=%.3f avg=%.1f min=%.1f max=%.1f\n", f, avg, lo, hi);
    }
    int16_t code;
    apply_config(&code);
    Serial.println("ok scan");
}

static void beacon_step() {
    if (beacon.sent >= beacon.total || (int32_t)(millis() - beacon.next_at) < 0) return;
    char pkt[256];
    int n = snprintf(pkt, sizeof(pkt), "LL,%s,%lu,%lu,", node_id, (unsigned long)beacon.sent + 1,
                     (unsigned long)beacon.total);
    size_t len = max((size_t)n, beacon.len);
    for (size_t i = n; i < len; i++) pkt[i] = '.';
    beacon.sent++;
    Serial.printf("beacon seq=%lu/%lu\n", (unsigned long)beacon.sent, (unsigned long)beacon.total);
    send_packet((const uint8_t *)pkt, len);
    beacon.next_at = millis() + beacon.gap_ms;
    if (beacon.sent >= beacon.total) Serial.println("ok beacon done");
}

static void handle_command(char *line) {
    char *rest = strchr(line, ' ');
    if (rest) *rest++ = 0; else rest = line + strlen(line);

    if (!strcmp(line, "id")) {
        Serial.printf("ok id node=%s fw=lora-lab-1 radio=%d uptime_ms=%lu\n", node_id, radio_state,
                      (unsigned long)millis());
        print_config("ok id-cfg");
    } else if (!strcmp(line, "cfg")) {
        cmd_cfg(rest);
    } else if (!strcmp(line, "tx")) {
        send_packet((const uint8_t *)rest, strlen(rest));
    } else if (!strcmp(line, "beacon")) {
        beacon.total = arg_int(rest, "n", 10);
        beacon.gap_ms = arg_int(rest, "gap", 1000);
        beacon.len = constrain(arg_int(rest, "len", 16), 1, 250);
        beacon.sent = 0;
        beacon.next_at = millis();
        Serial.printf("ok beacon started n=%lu\n", (unsigned long)beacon.total);
    } else if (!strcmp(line, "stop")) {
        beacon.total = beacon.sent;
        Serial.println("ok stop");
    } else if (!strcmp(line, "rssi")) {
        float avg, lo, hi;
        measure_noise(arg_int(rest, "n", 100), &avg, &lo, &hi);
        Serial.printf("ok rssi avg=%.1f min=%.1f max=%.1f\n", avg, lo, hi);
    } else if (!strcmp(line, "scan")) {
        cmd_scan(rest);
    } else if (!strcmp(line, "stat")) {
        Serial.printf("ok stat tx=%lu rx_ok=%lu rx_bad=%lu pre=%lu hdrerr=%lu\n", (unsigned long)n_tx,
                      (unsigned long)n_rx_ok, (unsigned long)n_rx_bad, (unsigned long)n_pre,
                      (unsigned long)n_hdr_err);
    } else if (*line) {
        Serial.printf("err unknown command '%s'\n", line);
    }
}

static void read_serial() {
    static char line[300];
    static size_t used;
    while (Serial.available()) {
        char c = Serial.read();
        if (c == '\n' || c == '\r') {
            line[used] = 0;
            used = 0;
            handle_command(line);
        } else if (used < sizeof(line) - 1) {
            line[used++] = c;
        }
    }
}

void setup() {
    Serial.setTxBufferSize(4096);
    Serial.begin(115200);
    Serial.setTxTimeoutMs(100);
    pinMode(PIN_LED, OUTPUT);
    // Leaves time for USB to come up, so the board stays easy to reflash.
    delay(2000);

    uint8_t mac[6];
    esp_efuse_mac_get_default(mac);
    snprintf(node_id, sizeof(node_id), "%02X%02X", mac[4], mac[5]);

    Wire.begin(PIN_SDA, PIN_SCL, 400000);
    oled.begin();

    SPI.begin(PIN_SCK, PIN_MISO, PIN_MOSI, PIN_CS);
    radio_state = radio.begin(cfg.freq, cfg.bw, cfg.sf, cfg.cr, cfg.sync, cfg.pw, cfg.pre, TCXO_VOLTS, false);
    if (radio_state == RADIOLIB_ERR_NONE) {
        // On this board the radio's DIO2 pin switches the antenna between send and receive.
        radio.setDio2AsRfSwitch(true);
        radio.setCurrentLimit(140);
        radio.setRxBoostedGainMode(true);
        radio.setCRC(2);
        radio.setDio1Action(on_dio1);
        radio_state = start_rx();
    }
    Serial.printf("boot node=%s radio=%d\n", node_id, radio_state);
    draw_screen();
}

void loop() {
    // The pin is checked as well as the interrupt flag, so an event that
    // arrives while another is being handled is not missed.
    if (radio_state == RADIOLIB_ERR_NONE && (dio1_fired || digitalRead(PIN_DIO1))) handle_radio_irq();
    read_serial();
    if (radio_state == RADIOLIB_ERR_NONE) beacon_step();

    static uint32_t last_draw;
    if (screen_dirty && millis() - last_draw > 250) {
        draw_screen();
        last_draw = millis();
    }
}
