#include <Arduino.h>
#include <SPI.h>
#include <SD.h>
#include <driver/i2s.h>

// Hardware assignments retained from the project firmware:
// INMP441: WS=25, SCK/BCLK=26, SD/DOUT=33. Active-low button: GPIO 27.
#define I2S_WS 25
#define I2S_SCK 26
#define I2S_SD 33
#define I2S_PORT I2S_NUM_0
#define BTN_PIN 27
#define LED_PIN 22
#define SD_CS 5
#define SD_MOSI 23
#define SD_MISO 19
#define SD_SCK 18

static const uint32_t SAMPLE_RATE = 16000;
static const uint32_t RECORDING_SECONDS = 20;
static const uint32_t SAMPLE_COUNT = SAMPLE_RATE * RECORDING_SECONDS;
static const uint32_t PAYLOAD_BYTES = SAMPLE_COUNT * 2;
static const size_t DMA_BUF_LEN = 256;
static const int DMA_BUF_COUNT = 8;
static const uint32_t DEBOUNCE_MS = 50;
static const char DEVICE_ID[] = "DEVICE:SMART_AUDIO_DSP:2";

enum State { IDLE, WAITING_FOR_BUTTON, CAPTURING };
State state = IDLE;
int lastReading = HIGH;
int stableReading = HIGH;
uint32_t debounceAt = 0;
char commandBuffer[32];
size_t commandLength = 0;
bool discardCommand = false;
bool i2sReady = false;
bool sdReady = false;
const char TEMP_AUDIO_PATH[] = "/audio_transfer.tmp";

bool setupI2S() {
  i2s_config_t config = {};
  config.mode = (i2s_mode_t)(I2S_MODE_MASTER | I2S_MODE_RX);
  config.sample_rate = SAMPLE_RATE;
  config.bits_per_sample = I2S_BITS_PER_SAMPLE_32BIT;
  config.channel_format = I2S_CHANNEL_FMT_ONLY_LEFT;
  config.communication_format = I2S_COMM_FORMAT_STAND_I2S;
  config.intr_alloc_flags = ESP_INTR_FLAG_LEVEL1;
  config.dma_buf_count = DMA_BUF_COUNT;
  config.dma_buf_len = DMA_BUF_LEN;
  config.use_apll = false;
  config.tx_desc_auto_clear = false;
  config.fixed_mclk = 0;
  i2s_pin_config_t pins = {};
  pins.bck_io_num = I2S_SCK;
  pins.ws_io_num = I2S_WS;
  pins.data_out_num = I2S_PIN_NO_CHANGE;
  pins.data_in_num = I2S_SD;
  if (i2s_driver_install(I2S_PORT, &config, 0, nullptr) != ESP_OK) return false;
  if (i2s_set_pin(I2S_PORT, &pins) != ESP_OK) {
    i2s_driver_uninstall(I2S_PORT);
    return false;
  }
  return i2s_zero_dma_buffer(I2S_PORT) == ESP_OK;
}

uint32_t crc32Update(uint32_t crc, const uint8_t *data, size_t length) {
  for (size_t i = 0; i < length; ++i) {
    crc ^= data[i];
    for (uint8_t bit = 0; bit < 8; ++bit)
      crc = (crc >> 1) ^ (0xEDB88320UL & (-(int32_t)(crc & 1)));
  }
  return crc;
}

void sendError(const char *message) {
  Serial.print("ERROR:");
  Serial.println(message);
}

void captureAndTransfer() {
  state = CAPTURING;
  digitalWrite(LED_PIN, HIGH);
  Serial.println("RECORDING_STARTED");
  Serial.flush();

  static int32_t input[DMA_BUF_LEN];
  static int16_t pcm[DMA_BUF_LEN];
  uint32_t captured = 0;
  uint32_t crc = 0xFFFFFFFFUL;
  // Metadata CRC is filled after capture by retaining PCM in a bounded buffer.
  SD.remove(TEMP_AUDIO_PATH);
  File captureFile = SD.open(TEMP_AUDIO_PATH, FILE_WRITE);
  if (!captureFile) {
    digitalWrite(LED_PIN, LOW);
    state = IDLE;
    sendError("could not create temporary audio capture on MicroSD");
    return;
  }

  i2s_zero_dma_buffer(I2S_PORT);
  const uint32_t started = millis();
  while (captured < SAMPLE_COUNT && millis() - started < RECORDING_SECONDS * 1000UL + 5000UL) {
    size_t bytesRead = 0;
    esp_err_t result = i2s_read(I2S_PORT, input, sizeof(input), &bytesRead, pdMS_TO_TICKS(100));
    if (result != ESP_OK || bytesRead == 0 || bytesRead % sizeof(int32_t) != 0) {
      captureFile.close(); SD.remove(TEMP_AUDIO_PATH);
      digitalWrite(LED_PIN, LOW);
      state = IDLE;
      sendError("I2S read failed or returned incomplete sample");
      return;
    }
    size_t count = bytesRead / sizeof(int32_t);
    if (count > SAMPLE_COUNT - captured) count = SAMPLE_COUNT - captured;
    for (size_t i = 0; i < count; ++i) {
      int32_t sample = input[i] >> 16;
      if (sample > INT16_MAX) sample = INT16_MAX;
      if (sample < INT16_MIN) sample = INT16_MIN;
      pcm[i] = (int16_t)sample;
    }
    size_t bytesToWrite = count * sizeof(int16_t);
    if (captureFile.write((const uint8_t *)pcm, bytesToWrite) != bytesToWrite) {
      captureFile.close(); SD.remove(TEMP_AUDIO_PATH);
      digitalWrite(LED_PIN, LOW); state = IDLE;
      sendError("MicroSD temporary audio write failed");
      return;
    }
    crc = crc32Update(crc, (const uint8_t *)pcm, bytesToWrite);
    captured += count;
  }
  digitalWrite(LED_PIN, LOW);
  if (captured != SAMPLE_COUNT) {
    captureFile.close(); SD.remove(TEMP_AUDIO_PATH);
    state = IDLE;
    sendError("recording timeout before expected sample count");
    return;
  }

  captureFile.flush();
  captureFile.close();
  crc ^= 0xFFFFFFFFUL;
  File transferFile = SD.open(TEMP_AUDIO_PATH, FILE_READ);
  if (!transferFile || transferFile.size() != PAYLOAD_BYTES) {
    if (transferFile) transferFile.close();
    SD.remove(TEMP_AUDIO_PATH); state = IDLE;
    sendError("temporary audio capture is incomplete");
    return;
  }
  char crcText[9];
  snprintf(crcText, sizeof(crcText), "%08lX", (unsigned long)crc);
  Serial.print("AUDIO_START,");
  Serial.print(SAMPLE_RATE); Serial.print(",1,16,");
  Serial.print(SAMPLE_COUNT); Serial.print(",");
  Serial.print(PAYLOAD_BYTES); Serial.print(",LE,");
  Serial.println(crcText);
  Serial.flush();

  uint8_t transferBuffer[1024];
  size_t offset = 0;
  while (offset < PAYLOAD_BYTES) {
   size_t wanted = (sizeof(transferBuffer) < (size_t)(PAYLOAD_BYTES - offset))
                ? sizeof(transferBuffer)
                : (size_t)(PAYLOAD_BYTES - offset);
    size_t readCount = transferFile.read(transferBuffer, wanted);
    if (readCount != wanted || Serial.write(transferBuffer, readCount) != readCount) {
      transferFile.close(); SD.remove(TEMP_AUDIO_PATH);
      state = IDLE;
      sendError("serial audio transfer failed");
      return;
    }
    offset += readCount;
  }
  transferFile.close();
  SD.remove(TEMP_AUDIO_PATH);
  Serial.print("\nAUDIO_END,");
  Serial.println(crcText);
  Serial.flush();

  Serial.setTimeout(5000);
  String response = Serial.readStringUntil('\n');
  response.trim();
  if (response != "ACK") sendError("host did not acknowledge valid audio transfer");
  state = IDLE;
}

void processCommand(char *command) {
  if (strcmp(command, "PING") == 0) {
    Serial.println("PONG");
    Serial.println(DEVICE_ID);
  } else if (strcmp(command, "START") == 0) {
    if (!i2sReady) { sendError("INMP441 microphone is unavailable"); return; }
    if (!sdReady) { sendError("MicroSD is required as the bounded audio transfer buffer"); return; }
    if (state != IDLE) {
      sendError("recording workflow already active");
      return;
    }
    state = WAITING_FOR_BUTTON;
    Serial.println("READY");
  } else if (strcmp(command, "ACK") == 0) {
    // ACK is consumed after transfer; harmless if sent while idle.
  } else if (command[0] != '\0') {
    sendError("unknown command");
  }
}

void handleSerial() {
  while (Serial.available() > 0) {
    char ch = (char)Serial.read();
    if (ch == '\n' || ch == '\r') {
      if (!discardCommand && commandLength > 0) {
        commandBuffer[commandLength] = '\0';
        processCommand(commandBuffer);
      }
      commandLength = 0;
      discardCommand = false;
    } else if (!discardCommand) {
      if (commandLength + 1 < sizeof(commandBuffer)) commandBuffer[commandLength++] = ch;
      else { commandLength = 0; discardCommand = true; sendError("command line too long"); }
    }
  }
}

void setup() {
  Serial.begin(115200);
  Serial.setTimeout(100);
  pinMode(BTN_PIN, INPUT_PULLUP);
  pinMode(LED_PIN, OUTPUT);
  digitalWrite(LED_PIN, LOW);
  delay(300);
  SPI.begin(SD_SCK, SD_MISO, SD_MOSI, SD_CS);
  pinMode(SD_CS, OUTPUT);
  digitalWrite(SD_CS, HIGH);
  sdReady = SD.begin(SD_CS, SPI, 4000000) && SD.cardType() != CARD_NONE;
  if (!sdReady) sendError("MicroSD initialization failed; audio transfer is unavailable");
  i2sReady = setupI2S();
  if (!i2sReady) {
    sendError("INMP441 I2S initialization failed");
  } else {
    Serial.println("INFO:I2S microphone ready");
  }
}

void loop() {
  handleSerial();
  const int reading = digitalRead(BTN_PIN);
  if (reading != lastReading) debounceAt = millis();
  if (millis() - debounceAt >= DEBOUNCE_MS && reading != stableReading) {
    stableReading = reading;
    if (stableReading == LOW && state == WAITING_FOR_BUTTON) {
      Serial.println("BUTTON_PRESSED");
      Serial.flush();
      captureAndTransfer();
    }
  }
  lastReading = reading;
}
