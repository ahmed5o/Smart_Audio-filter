# Smart Audio DSP System

## Project Overview

This project records mono audio from either a computer microphone or an ESP32 with an INMP441 microphone. Python applies spectral noise reduction, saves the original and processed audio, and provides playback, estimated measurements, and waveform/spectrogram comparisons.

## Features

- Laptop microphone recording and ESP32 audio capture.
- STFT-based spectral noise reduction using a noise-only opening segment, a smoothed Wiener-style gain, and inverse STFT reconstruction.
- Save original audio as 16-bit PCM WAV and processed audio as 8-bit PCM WAV.
- Playback comparison, estimated noise/SNR measurements, file-size comparison, and waveform/spectrogram plots.
- ESP32 serial identity checks, binary audio framing, and CRC32 validation.

## Hardware Requirements

- Computer with a microphone for laptop recording, or an ESP32 board for hardware recording.
- INMP441 I2S microphone: WS GPIO 25, BCLK/SCK GPIO 26, DOUT GPIO 33.
- Active-low push button on GPIO 27 and status LED on GPIO 22.
- MicroSD card and SPI wiring: CS GPIO 5, MOSI GPIO 23, MISO GPIO 19, SCK GPIO 18. Firmware stages captured PCM on the card before transfer.
- USB serial connection between ESP32 and computer.

## Software Requirements

- Python 3 with NumPy, SciPy, SoundDevice, PySerial, and Matplotlib.
- Arduino IDE/toolchain with ESP32 support and the Arduino `SPI` and `SD` libraries; firmware also uses the ESP32 I2S driver.

## Project Structure

| Path | Purpose |
| --- | --- |
| `MAIN.PY` | Python menu, recording, DSP, output, visualization, and serial transfer. |
| `DSP_ESP32.ino` | ESP32 firmware sketch at the project root. |
| `DSP_ESP32/DSP_ESP32.ino` | Duplicate firmware sketch in the Arduino project folder. |
| `PROTOCOL.md` | Serial command, audio framing, hardware, and timeout details. |
| `recordings/` | Python-created WAV files and comparison plots. |

## Installation & Setup

1. Install the Python packages: `python -m pip install numpy scipy sounddevice pyserial matplotlib`.
2. Open `DSP_ESP32/DSP_ESP32.ino` in the Arduino IDE, select the connected ESP32 board and port, and upload it.
3. Wire the microphone, button, LED, and MicroSD module to the GPIOs listed above. Insert a working MicroSD card for ESP32 capture.
4. Connect the ESP32 by USB. Close any serial monitor that may have the port open before running the Python application.

## How to Run

Run `python MAIN.PY` from the project directory. Choose `1` for laptop microphone recording, `2` for ESP32 recording, or `0` to exit. Laptop recording requires the first three seconds to contain background noise without speech. For ESP32 recording, press the GPIO 27 button when prompted.

Outputs are written to `recordings/`. The application clears existing contents of this folder when a new recording begins.

## DSP Workflow

Python uses 16 kHz, mono, signed 16-bit samples. For each recording, it estimates noise power from the first three seconds, computes an STFT with 1024-sample segments and 768-sample overlap, derives a clipped and time-smoothed spectral gain, then reconstructs audio with the inverse STFT. It saves the original 16-bit WAV and processed 8-bit WAV, compares their file sizes, estimates noise reduction and SNR, plays both recordings, and saves comparison plots.

## Communication Protocol

Python scans serial ports at 115200 baud and accepts the device only after `PING` receives both `PONG` and `DEVICE:SMART_AUDIO_DSP:2`. It sends `START`; firmware responds `READY`, waits for the debounced active-low button, then captures audio and stages it on MicroSD. Firmware sends an `AUDIO_START` metadata line, exactly the declared number of raw signed 16-bit little-endian mono PCM bytes, and an `AUDIO_END` trailer. Python validates metadata, byte count, sample count, and CRC32 before returning `ACK`. Errors use `ERROR:<message>` lines. See [`PROTOCOL.md`](PROTOCOL.md) for framing details.

**Configuration note:** The inspected firmware and `PROTOCOL.md` specify 20 seconds (320,000 samples / 640,000 bytes), while `MAIN.PY` is configured for 10 seconds (160,000 samples / 320,000 bytes) and requires the received metadata to match. Update these settings consistently before using ESP32 recording; as currently configured, their payload expectations do not match.
