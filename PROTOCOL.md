# ESP32 to Python Audio Protocol

The Python application and firmware communicate over USB serial at **115200 baud, 8 data bits, no parity, 1 stop bit**. Control lines are ASCII terminated by LF (`\n`). Firmware diagnostics use lines beginning with `INFO:`; audio bytes are never printed as text.

## Identity and command sequence

Python probes each discovered serial port with `PING\n`. A compatible device must return both `PONG` and `DEVICE:SMART_AUDIO_DSP:2`. An unrelated device that only emits `PONG` is rejected. Firmware startup diagnostics may precede these responses.

After verifying identity, Python sends `START\n`. Firmware replies `READY\n` and waits for a debounced active-low physical button press on GPIO 27. It then sends `BUTTON_PRESSED\n`, begins its 20-second microphone capture, and sends `RECORDING_STARTED\n`.

After capture and MicroSD staging, firmware sends the audio metadata line and payload below. On successful validation Python sends `ACK\n`. Firmware reports errors as `ERROR:<message>\n`.

## Audio format and binary framing

The metadata line is:

```text
AUDIO_START,<sample_rate>,<channels>,<bits>,<sample_count>,<payload_bytes>,LE,<crc32_hex>\n
```

Current fixed values are `16000`, `1`, `16`, `320000`, and `640000`. PCM is signed 16-bit little-endian mono. CRC32 is the standard reflected CRC-32/ISO-HDLC over the payload bytes, represented as eight hexadecimal digits.

Exactly `<payload_bytes>` raw bytes follow the metadata LF. The payload has no sentinel and must be read by byte count, never by line. Firmware then sends `\nAUDIO_END,<crc32_hex>\n`. The leading LF cleanly starts the trailer after exactly the payload length, regardless of bytes inside the PCM. Python verifies both CRC values and sample count before acknowledging. Maximum accepted Python payload is 640000 bytes.

## Timeouts and failures

- Identity probe: 3 seconds per port.
- `READY`: 5 seconds.
- Physical button: 120 seconds.
- `RECORDING_STARTED`: 5 seconds.
- Capture: 20 seconds, with a 5-second I2S completion margin.
- Binary transfer: 90 seconds (the 640 KB payload takes about 56 seconds at 115200 baud).
- Trailer: 5 seconds; firmware ACK wait: 5 seconds.

Malformed or unsupported responses, bad metadata, wrong sizes/sample counts, empty audio, bad CRC, incomplete reads, inaccessible ports, unavailable I2S, or MicroSD failures terminate the operation with a specific error. Python closes its serial connection on success and failure.

## Hardware and responsibilities

Firmware uses the existing project wiring: INMP441 I2S WS=GPIO 25, BCLK/SCK=GPIO 26, DOUT/SD=GPIO 33; active-low push button=GPIO 27 with `INPUT_PULLUP`; status LED=GPIO 22. The existing SPI MicroSD wiring is CS=5, MOSI=23, MISO=19, SCK=18. The card stages the 640 KB PCM capture so the firmware does not require a large RAM or PSRAM allocation. A working MicroSD card is therefore required for this protocol implementation.

Firmware owns the physical-button debounce, I2S capture, temporary SD staging and transfer. Python owns port discovery, identity validation, framing, sample and CRC checks, WAV output, resampling to 16 kHz if necessary, and the existing DSP pipeline. Laptop recording, existing WAV loading, and ESP32 recordings all feed the same DSP processing and WAV output path.
