// Plays a packed 1-bit video on the LilyGO T3-S3's SSD1306 OLED, in a loop.
// The file layout is described at the top of tools/encode.py.
#include <Arduino.h>
#include <Wire.h>
#include <esp_timer.h>
#include <esp32s3/rom/miniz.h>

static const int PIN_SDA = 18;
static const int PIN_SCL = 17;
static const uint8_t OLED_ADDR = 0x3C;
static const size_t FRAME_BYTES = 1024;

extern const uint8_t video_start[];
extern const uint8_t video_end[];

struct __attribute__((packed)) VideoHeader {
    char magic[4];
    uint16_t width, height;
    uint16_t fps_num, fps_den;
    uint32_t frame_count;
    uint16_t frames_per_chunk;
    uint16_t chunk_count;
    uint32_t chunk_offset[];
};

static const VideoHeader *video = (const VideoHeader *)video_start;
static tinfl_decompressor inflator;
static uint8_t *chunk_buf;
static uint8_t screen[FRAME_BYTES];
static bool oled_found;

static void oled_commands(const uint8_t *cmds, size_t n) {
    Wire.beginTransmission(OLED_ADDR);
    Wire.write((uint8_t)0x00);
    Wire.write(cmds, n);
    Wire.endTransmission();
}

static void oled_init() {
    static const uint8_t init[] = {
        0xAE,        // display off while configuring
        0xD5, 0x80,  // clock divider
        0xA8, 0x3F,  // 64 rows
        0xD3, 0x00,  // no vertical offset
        0x40,        // start at row 0
        0x8D, 0x14,  // charge pump on
        0x20, 0x00,  // horizontal addressing: one write fills the whole screen
        0xA1, 0xC8,  // orientation
        0xDA, 0x12,  // COM pin layout for 128x64
        0x81, 0xCF,  // contrast
        0xD9, 0xF1,  // pre-charge
        0xDB, 0x40,  // VCOMH level
        0xA4, 0xA6,  // show RAM contents, not inverted
        0x2E,        // no scrolling
        0xAF,        // display on
    };
    oled_commands(init, sizeof(init));
}

static void oled_show(const uint8_t *frame) {
    static const uint8_t window[] = {0x21, 0, 127, 0x22, 0, 7};
    oled_commands(window, sizeof(window));
    Wire.beginTransmission(OLED_ADDR);
    Wire.write((uint8_t)0x40);
    Wire.write(frame, FRAME_BYTES);
    Wire.endTransmission();
}

// Inflates one chunk into chunk_buf and returns how many frames it holds.
static uint32_t load_chunk(uint32_t index) {
    const uint8_t *src = video_start + video->chunk_offset[index];
    size_t in_len = video->chunk_offset[index + 1] - video->chunk_offset[index];
    size_t out_len = (size_t)video->frames_per_chunk * FRAME_BYTES;
    tinfl_init(&inflator);
    tinfl_status st = tinfl_decompress(&inflator, src, &in_len, chunk_buf, chunk_buf, &out_len,
                                       TINFL_FLAG_USING_NON_WRAPPING_OUTPUT_BUF);
    if (st != TINFL_STATUS_DONE) {
        Serial.printf("[rick] chunk %u failed to inflate (status %d)\n", (unsigned)index, (int)st);
        return 0;
    }
    return out_len / FRAME_BYTES;
}

void setup() {
    Serial.begin(115200);
    // Leaves time for USB to come up, so the board stays easy to reflash.
    delay(2000);

    Wire.setBufferSize(FRAME_BYTES + 16);
    Wire.begin(PIN_SDA, PIN_SCL, 400000);
    Wire.beginTransmission(OLED_ADDR);
    oled_found = Wire.endTransmission() == 0;
    Serial.printf("[rick] oled %s at 0x%02X\n", oled_found ? "found" : "NOT found", OLED_ADDR);

    bool valid = memcmp(video->magic, "RICK", 4) == 0;
    Serial.printf("[rick] video %s: %u frames, %u/%u fps, %u chunks, %u bytes\n",
                  valid ? "ok" : "INVALID", (unsigned)video->frame_count, video->fps_num,
                  video->fps_den, video->chunk_count, (unsigned)(video_end - video_start));
    chunk_buf = (uint8_t *)malloc((size_t)video->frames_per_chunk * FRAME_BYTES);
    if (!valid || !chunk_buf) {
        while (true) {
            Serial.println("[rick] cannot play, halting");
            delay(5000);
        }
    }
    oled_init();
}

void loop() {
    const int64_t frame_us = 1000000LL * video->fps_den / video->fps_num;
    int64_t start = esp_timer_get_time();
    uint32_t frame = 0;
    uint32_t worst_us = 0;
    int64_t worst_late_us = 0;
    memset(screen, 0, sizeof(screen));

    for (uint32_t c = 0; c < video->chunk_count; c++) {
        uint32_t count = load_chunk(c);
        for (uint32_t i = 0; i < count && frame < video->frame_count; i++, frame++) {
            // Frames are stored as the difference from the one before.
            const uint8_t *delta = chunk_buf + i * FRAME_BYTES;
            for (size_t b = 0; b < FRAME_BYTES; b++) screen[b] ^= delta[b];

            int64_t due = start + frame * frame_us;
            int64_t wait = due - esp_timer_get_time();
            if (wait > 0) delayMicroseconds(wait);
            int64_t t = esp_timer_get_time();
            oled_show(screen);
            uint32_t took = esp_timer_get_time() - t;
            if (took > worst_us) worst_us = took;
            if (t - due > worst_late_us) worst_late_us = t - due;

            if (frame % 250 == 0) {
                Serial.printf("[rick] frame %u/%u, slowest draw %u us, latest start %lld us\n",
                              (unsigned)frame, (unsigned)video->frame_count, (unsigned)worst_us,
                              (long long)worst_late_us);
                worst_us = 0;
                worst_late_us = 0;
            }
        }
    }
    Serial.println("[rick] loop finished, restarting");
}
