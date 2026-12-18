import time
import zlib
import traceback
import shutil
from pathlib import Path
from datetime import datetime

import numpy as np
import sounddevice as sd
import serial
import matplotlib.pyplot as plt

from serial.tools import list_ports
from scipy.io import wavfile
from scipy.signal import stft, istft


# ============================================================
# 1. CONFIGURATION
# ============================================================

SAMPLE_RATE = 16000
CHANNELS = 1
RECORDING_SECONDS = 10
NOISE_DURATION = 3

NPERSEG = 1024
NOVERLAP = 768

BAUD_RATE = 115200
DEVICE_ID = "DEVICE:SMART_AUDIO_DSP:2"

EXPECTED_SAMPLES = SAMPLE_RATE * RECORDING_SECONDS
EXPECTED_BYTES = EXPECTED_SAMPLES * 2

PING_TIMEOUT = 5
BUTTON_TIMEOUT = 180
TRANSFER_TIMEOUT = 120

BASE_DIR = Path(__file__).resolve().parent
OUTPUT_DIR = BASE_DIR / "recordings"

OUTPUT_DIR.mkdir(parents=True, exist_ok=True)


# ============================================================
# 2. GENERAL HELPERS
# ============================================================

def print_header(title):

    print("\n" + "=" * 55)
    print(title.center(55))
    print("=" * 55)


def timestamp():

    return datetime.now().strftime("%Y%m%d_%H%M%S_%f")


def save_audio(audio, filename):

    path = OUTPUT_DIR / filename

    audio = np.asarray(audio, dtype=np.int16)

    wavfile.write(path, SAMPLE_RATE, audio)

    print(f"[SAVED - ORIGINAL/16-BIT] {path}")

    return path


def save_compressed_audio(audio, filename):

    """
    Convert processed audio from 16-bit PCM to 8-bit PCM.
    This reduces the raw audio data size by approximately 50%.
    """

    audio_float = np.asarray(
        audio,
        dtype=np.float32
    ) / 32768.0

    compressed_audio = np.round(
        (audio_float + 1.0) * 127.5
    )

    compressed_audio = np.clip(
        compressed_audio,
        0,
        255
    ).astype(np.uint8)

    path = OUTPUT_DIR / filename

    wavfile.write(
        path,
        SAMPLE_RATE,
        compressed_audio
    )

    print(f"[SAVED - COMPRESSED/8-BIT] {path}")

    return path


def get_file_size(path):

    size_bytes = Path(path).stat().st_size

    size_kb = size_bytes / 1024
    size_mb = size_kb / 1024

    return size_bytes, size_kb, size_mb


def compare_file_sizes(original_path, processed_path):

    original_bytes, original_kb, original_mb = get_file_size(
        original_path
    )

    processed_bytes, processed_kb, processed_mb = get_file_size(
        processed_path
    )

    difference = original_bytes - processed_bytes

    reduction_percent = (
        difference / original_bytes * 100
        if original_bytes > 0 else 0
    )

    print_header("FILE SIZE COMPARISON")

    print(
        f"Original Recording Size  : "
        f"{original_kb:.2f} KB ({original_mb:.3f} MB)"
    )

    print(
        f"Processed Recording Size : "
        f"{processed_kb:.2f} KB ({processed_mb:.3f} MB)"
    )

    if difference > 0:

        print(
            f"Saved Space              : "
            f"{difference / 1024:.2f} KB"
        )

        print(
            f"Size Reduction           : "
            f"{reduction_percent:.2f}%"
        )

    elif difference < 0:

        print(
            f"Size Increase            : "
            f"{abs(difference) / 1024:.2f} KB"
        )

        print(
            f"Size Change              : "
            f"{reduction_percent:.2f}%"
        )

    else:

        print("Size Change              : 0.00%")

    print("\n[INFO] File size comparison completed.")


def clean_output_folder():

    """
    Delete all previous files and folders inside recordings.
    The project files outside recordings are never touched.
    """

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    deleted = 0

    for item in OUTPUT_DIR.iterdir():

        try:

            if item.is_file() or item.is_symlink():

                item.unlink()

            elif item.is_dir():

                shutil.rmtree(item)

            deleted += 1

        except OSError as error:

            raise RuntimeError(
                f"Could not delete old file: {item}\n{error}"
            )

    print(f"[CLEANUP] Deleted {deleted} previous items.")
    print("[CLEANUP] Output folder is ready.")


# ============================================================
# 3. NOISE REDUCTION
# ============================================================

def smooth_gain(gain, alpha=0.75):

    """
    Smooth gain across time frames.
    Helps reduce sudden changes and audio artifacts.
    """

    smoothed = np.empty_like(gain)

    smoothed[:, 0] = gain[:, 0]

    for t in range(1, gain.shape[1]):

        smoothed[:, t] = (
            alpha * smoothed[:, t - 1]
            + (1.0 - alpha) * gain[:, t]
        )

    return smoothed


def reduce_noise(audio, over_subtraction=1.8, floor=0.08):

    print("\n[INFO] Applying Spectral Noise Reduction...")

    x = np.asarray(audio, dtype=np.float32) / 32768.0

    noise_samples = SAMPLE_RATE * NOISE_DURATION

    if len(x) <= noise_samples:

        raise ValueError(
            "Audio is too short for noise calibration."
        )

    if not np.all(np.isfinite(x)):

        raise ValueError("Audio contains invalid samples.")

    # STFT of complete audio
    _, _, spec = stft(
        x,
        fs=SAMPLE_RATE,
        nperseg=NPERSEG,
        noverlap=NOVERLAP
    )

    # STFT of noise-only section
    _, _, noise_spec = stft(
        x[:noise_samples],
        fs=SAMPLE_RATE,
        nperseg=NPERSEG,
        noverlap=NOVERLAP
    )

    mag = np.abs(spec)

    phase = np.angle(spec)

    # Estimate background noise power
    noise_power = (
        np.mean(np.abs(noise_spec) ** 2, axis=1, keepdims=True)
        + 1e-12
    )

    signal_power = mag ** 2

    # Wiener-style spectral gain
    epsilon = 1e-10

    gain = (
        signal_power - over_subtraction * noise_power
    ) / np.maximum(signal_power, epsilon)

    # Limit gain to avoid amplification
    gain = np.clip(gain, floor, 1.0)

    gain = np.nan_to_num(
        gain,
        nan=floor,
        posinf=1.0,
        neginf=floor
    )

    # Smooth gain
    gain = smooth_gain(gain, alpha=0.75)

    # Apply noise reduction
    clean_spec = (mag * gain) * np.exp(1j * phase)

    _, y = istft(
        clean_spec,
        fs=SAMPLE_RATE,
        nperseg=NPERSEG,
        noverlap=NOVERLAP,
        boundary=True
    )

    # Restore original duration
    y = y[:len(x)]

    if len(y) < len(x):

        y = np.pad(
            y,
            (0, len(x) - len(y))
        )

    y = np.clip(y, -1.0, 1.0)

    processed = (y * 32767).astype(np.int16)

    print("[SUCCESS] Noise reduction completed.")

    return processed


# ============================================================
# 4. SNR ESTIMATION
# ============================================================

def estimate_snr(audio):

    x = np.asarray(audio, dtype=np.float64) / 32768.0

    noise_samples = SAMPLE_RATE * NOISE_DURATION

    if len(x) <= noise_samples:

        return None

    noise_power = np.mean(
        x[:noise_samples] ** 2
    )

    total_power = np.mean(
        x[noise_samples:] ** 2
    )

    signal_power = total_power - noise_power

    if noise_power <= 1e-12 or signal_power <= 1e-12:

        return None

    return float(
        10.0 * np.log10(signal_power / noise_power)
    )


def evaluate_results(original, processed):

    print_header("EVALUATION RESULTS")

    orig_f = np.asarray(
        original,
        dtype=np.float64
    ) / 32768.0

    proc_f = np.asarray(
        processed,
        dtype=np.float64
    ) / 32768.0

    noise_samples = SAMPLE_RATE * NOISE_DURATION

    orig_noise_power = (
        np.mean(orig_f[:noise_samples] ** 2) + 1e-12
    )

    proc_noise_power = (
        np.mean(proc_f[:noise_samples] ** 2) + 1e-12
    )

    noise_reduction_pct = (
        1.0 - proc_noise_power / orig_noise_power
    ) * 100.0

    orig_snr = estimate_snr(original)

    proc_snr = estimate_snr(processed)

    print(
        f"Noise power reduction  : "
        f"{noise_reduction_pct:.2f}%"
    )

    if orig_snr is not None and proc_snr is not None:

        diff = proc_snr - orig_snr

        print(
            f"Original estimated SNR : {orig_snr:.2f} dB"
        )

        print(
            f"Processed estimated SNR: {proc_snr:.2f} dB"
        )

        print(
            f"SNR change             : {diff:+.2f} dB"
        )

    else:

        print(
            "[INFO] SNR could not be reliably estimated."
        )

    print("\n[INFO] These are estimated measurements,")
    print("[INFO] not a reference-quality SNR test.")


# ============================================================
# 5. AUDIO COMPARISON
# ============================================================

def play_comparison(original, processed):

    print_header("AUDIO QUALITY COMPARISON")

    orig_f = np.asarray(
        original,
        dtype=np.float32
    ) / 32768.0

    proc_f = np.asarray(
        processed,
        dtype=np.float32
    ) / 32768.0

    print("[INFO] Playing original recording...")

    sd.play(orig_f, SAMPLE_RATE)
    sd.wait()

    print("[INFO] Playing processed recording...")

    sd.play(proc_f, SAMPLE_RATE)
    sd.wait()

    print("[SUCCESS] Audio comparison completed.")


# ============================================================
# 6. GENERATE COMPARISON GRAPHS
# ============================================================

def generate_graphs(original, processed, source, run_id):

    print("\n[INFO] Generating comparison graphs...")

    orig_f = np.asarray(
        original,
        dtype=np.float32
    ) / 32768.0

    proc_f = np.asarray(
        processed,
        dtype=np.float32
    ) / 32768.0

    t = np.arange(len(orig_f)) / SAMPLE_RATE

    freqs, times, orig_spec = stft(
        orig_f,
        fs=SAMPLE_RATE,
        nperseg=NPERSEG,
        noverlap=NOVERLAP
    )

    _, _, proc_spec = stft(
        proc_f,
        fs=SAMPLE_RATE,
        nperseg=NPERSEG,
        noverlap=NOVERLAP
    )

    orig_db = 20 * np.log10(
        np.abs(orig_spec) + 1e-10
    )

    proc_db = 20 * np.log10(
        np.abs(proc_spec) + 1e-10
    )

    fig, axes = plt.subplots(
        2,
        2,
        figsize=(14, 8)
    )

    # Original waveform
    axes[0, 0].plot(
        t,
        orig_f,
        linewidth=0.5
    )

    axes[0, 0].set_title("Original Waveform")
    axes[0, 0].set_xlabel("Time (seconds)")
    axes[0, 0].set_ylabel("Amplitude")
    axes[0, 0].grid(True)

    # Processed waveform
    axes[0, 1].plot(
        t,
        proc_f,
        linewidth=0.5
    )

    axes[0, 1].set_title("Processed Waveform")
    axes[0, 1].set_xlabel("Time (seconds)")
    axes[0, 1].set_ylabel("Amplitude")
    axes[0, 1].grid(True)

    # Original spectrogram
    im1 = axes[1, 0].pcolormesh(
        times,
        freqs,
        orig_db,
        shading="auto"
    )

    axes[1, 0].set_title("Original Spectrogram")
    axes[1, 0].set_xlabel("Time (seconds)")
    axes[1, 0].set_ylabel("Frequency (Hz)")

    fig.colorbar(
        im1,
        ax=axes[1, 0],
        label="Magnitude (dB)"
    )

    # Processed spectrogram
    im2 = axes[1, 1].pcolormesh(
        times,
        freqs,
        proc_db,
        shading="auto"
    )

    axes[1, 1].set_title("Processed Spectrogram")
    axes[1, 1].set_xlabel("Time (seconds)")
    axes[1, 1].set_ylabel("Frequency (Hz)")

    fig.colorbar(
        im2,
        ax=axes[1, 1],
        label="Magnitude (dB)"
    )

    fig.suptitle(
        f"{source.upper()} - BEFORE AND AFTER NOISE REDUCTION",
        fontsize=14
    )

    fig.tight_layout()

    out_path = OUTPUT_DIR / (
        f"{source}_comparison_{run_id}.png"
    )

    fig.savefig(
        out_path,
        dpi=150,
        bbox_inches="tight"
    )

    print(f"[SAVED] {out_path}")

    plt.show()

    plt.close(fig)


# ============================================================
# 7. COMPLETE AUDIO PROCESSING AND COMPRESSION
# ============================================================

def process_and_save(audio, source):

    print_header("AUDIO PROCESSING AND COMPRESSION")

    run_id = timestamp()

    # Step 1: Save original audio in 16-bit
    original_path = save_audio(
        audio,
        f"{source}_original_{run_id}.wav"
    )

    # Step 2: Apply noise reduction
    processed = reduce_noise(audio)

    # Step 3: Save processed audio with 8-bit compression
    compressed_path = save_compressed_audio(
        processed,
        f"{source}_processed_compressed_{run_id}.wav"
    )

    # Step 4: Compare actual file sizes
    compare_file_sizes(
        original_path,
        compressed_path
    )

    # Step 5: Evaluate noise reduction
    evaluate_results(
        audio,
        processed
    )

    # Step 6: Play original and processed audio
    play_comparison(
        audio,
        processed
    )

    # Step 7: Generate comparison graphs
    generate_graphs(
        audio,
        processed,
        source,
        run_id
    )

    print("\n[SUCCESS] Noise reduction and compression completed.")

    return processed


# ============================================================
# 8. LAPTOP MICROPHONE RECORDING
# ============================================================

def record_from_laptop():

    print_header("LAPTOP MICROPHONE RECORDING")

    print(
        f"[INFO] Duration: {RECORDING_SECONDS} seconds"
    )

    print(
        f"[INFO] First {NOISE_DURATION} seconds = Noise Calibration"
    )

    input("\nPress Enter to start recording...")

    # Delete old recordings before starting a new one
    clean_output_folder()

    print(
        "\n[IMPORTANT] Keep the first 3 seconds free from speech."
    )

    print("[INFO] Record your background noise first,")
    print("[INFO] then start speaking.")

    rec = sd.rec(
        EXPECTED_SAMPLES,
        samplerate=SAMPLE_RATE,
        channels=CHANNELS,
        dtype="int16"
    )

    for sec in range(RECORDING_SECONDS):

        print(
            f"\r[RECORDING] {sec + 1}/{RECORDING_SECONDS}",
            end="",
            flush=True
        )

        time.sleep(1)

    sd.wait()

    print("\n[SUCCESS] Recording completed.")

    process_and_save(
        rec.flatten(),
        "laptop"
    )


# ============================================================
# 9. ESP32 SERIAL COMMUNICATION
# ============================================================

def read_line(conn):

    try:

        raw = conn.readline()

        return (
            raw.decode(
                "utf-8",
                errors="replace"
            ).strip()
            if raw else None
        )

    except serial.SerialException as err:

        raise ConnectionError(
            f"Serial error: {err}"
        )


def wait_for_expected(conn, expected, timeout):

    deadline = time.monotonic() + timeout

    while time.monotonic() < deadline:

        line = read_line(conn)

        if not line:
            continue

        print(f"[ESP32] {line}")

        if line == expected:

            return True

        if line.startswith("ERROR:"):

            raise RuntimeError(line)

    return False


# ============================================================
# 10. VERIFY ESP32
# ============================================================

def verify_esp32(conn, port_name):

    print(
        f"[INFO] Verifying {port_name}..."
    )

    time.sleep(2)

    conn.reset_input_buffer()
    conn.reset_output_buffer()

    conn.write(b"PING\n")
    conn.flush()

    deadline = time.monotonic() + PING_TIMEOUT

    got_pong = False
    got_id = False

    while time.monotonic() < deadline:

        line = read_line(conn)

        if not line:
            continue

        print(f"[ESP32] {line}")

        if line == "PONG":

            got_pong = True

        elif line == DEVICE_ID:

            got_id = True

        if got_pong and got_id:

            print("[SUCCESS] ESP32 verified.")

            return True

    return False


def connect_esp32():

    print_header("ESP32 CONNECTION")

    ports = list(
        list_ports.comports()
    )

    if not ports:

        raise ConnectionError(
            "No serial ports found."
        )

    for port in ports:

        conn = None
        keep = False

        try:

            conn = serial.Serial(
                port.device,
                baudrate=BAUD_RATE,
                timeout=1,
                write_timeout=5
            )

            if verify_esp32(
                conn,
                port.device
            ):

                keep = True

                return conn

        except (
            serial.SerialException,
            PermissionError
        ) as err:

            print(
                f"[ERROR] {port.device}: {err}"
            )

        finally:

            if conn and conn.is_open and not keep:

                conn.close()

    raise ConnectionError(
        "Could not find a verified ESP32."
    )


# ============================================================
# 11. CRC32 AND AUDIO METADATA
# ============================================================

def parse_crc32(val):

    val = val.strip()

    if (
        val.lower().startswith("0x")
        or len(val) == 8
        or any(c in "abcdefABCDEF" for c in val)
    ):

        return int(val, 16)

    return int(val, 10)


def read_metadata(conn):

    deadline = time.monotonic() + 60

    while time.monotonic() < deadline:

        line = read_line(conn)

        if not line:
            continue

        print(f"[ESP32] {line}")

        if line.startswith("ERROR:"):

            raise RuntimeError(line)

        if not line.startswith("AUDIO_START,"):

            continue

        parts = line.split(",")

        if len(parts) != 8:

            raise ValueError(
                f"Invalid metadata: {line}"
            )

        (
            sr,
            ch,
            bits,
            samples,
            payload_bytes,
            order,
            crc_str
        ) = parts[1:]

        if (
            int(sr) != SAMPLE_RATE
            or int(ch) != CHANNELS
            or int(bits) != 16
            or int(samples) != EXPECTED_SAMPLES
            or int(payload_bytes) != EXPECTED_BYTES
            or order != "LE"
        ):

            raise ValueError(
                "Metadata mismatch with Python configuration."
            )

        return parse_crc32(crc_str)

    raise TimeoutError(
        "Audio metadata timeout."
    )


# ============================================================
# 12. RECEIVE EXACT AUDIO BYTES
# ============================================================

def read_exact_bytes(conn, total_bytes):

    buf = bytearray()

    deadline = time.monotonic() + TRANSFER_TIMEOUT

    while len(buf) < total_bytes:

        if time.monotonic() > deadline:

            raise TimeoutError(
                f"Transfer timeout: "
                f"{len(buf)}/{total_bytes} bytes."
            )

        chunk = conn.read(
            min(4096, total_bytes - len(buf))
        )

        if chunk:

            buf.extend(chunk)

        progress = int(
            len(buf) * 100 / total_bytes
        )

        print(
            f"\r[TRANSFER] {progress}%",
            end="",
            flush=True
        )

    print("\n[SUCCESS] Transfer completed.")

    return bytes(buf)


def verify_audio_end(conn, expected_crc):

    deadline = time.monotonic() + 15

    while time.monotonic() < deadline:

        line = read_line(conn)

        if not line:
            continue

        print(f"[ESP32] {line}")

        if line.startswith("ERROR:"):

            raise RuntimeError(line)

        if line.startswith("AUDIO_END,"):

            parts = line.split(",")

            if (
                len(parts) != 2
                or parse_crc32(parts[1]) != expected_crc
            ):

                raise ValueError(
                    "AUDIO_END CRC mismatch."
                )

            return

    raise TimeoutError(
        "AUDIO_END timeout."
    )


def receive_audio(conn):

    expected_crc = read_metadata(conn)

    raw = read_exact_bytes(
        conn,
        EXPECTED_BYTES
    )

    calc_crc = zlib.crc32(raw) & 0xFFFFFFFF

    if calc_crc != expected_crc:

        raise ValueError(
            f"CRC32 mismatch: expected {expected_crc:08X}, "
            f"got {calc_crc:08X}"
        )

    verify_audio_end(
        conn,
        expected_crc
    )

    audio = np.frombuffer(
        raw,
        dtype="<i2"
    ).copy()

    if len(audio) != EXPECTED_SAMPLES:

        raise ValueError(
            "Incorrect audio sample count."
        )

    conn.write(b"ACK\n")
    conn.flush()

    print("[SUCCESS] Audio data verified.")

    return audio


# ============================================================
# 13. ESP32 HARDWARE RECORDING
# ============================================================

def record_from_esp32():

    print_header("ESP32 HARDWARE RECORDING")

    conn = None

    try:

        conn = connect_esp32()

        conn.reset_input_buffer()

        conn.write(b"START\n")
        conn.flush()

        if not wait_for_expected(
            conn,
            "READY",
            15
        ):

            raise TimeoutError(
                "ESP32 did not respond with READY."
            )

        print(
            "\n[INFO] Press the physical button on GPIO 27..."
        )

        if not wait_for_expected(
            conn,
            "RECORDING_STARTED",
            BUTTON_TIMEOUT
        ):

            raise TimeoutError(
                "ESP32 recording start timed out."
            )

        # Delete previous outputs when the new recording starts
        clean_output_folder()

        print(
            f"\n[INFO] Recording {RECORDING_SECONDS} seconds..."
        )

        audio = receive_audio(conn)

        print(
            "[SUCCESS] Audio received from ESP32."
        )

        process_and_save(
            audio,
            "esp32"
        )

    except Exception as err:

        print(
            f"\n[FAILED] {type(err).__name__}: {err}"
        )

    finally:

        if conn and conn.is_open:

            conn.close()

            print(
                "[INFO] Serial connection closed."
            )


# ============================================================
# 14. MAIN MENU
# ============================================================

def main():

    OUTPUT_DIR.mkdir(
        parents=True,
        exist_ok=True
    )

    while True:

        print_header(
            "SMART AUDIO DSP SYSTEM"
        )

        print("1. Laptop Microphone Recording")
        print("2. ESP32 Hardware Recording")
        print("0. Exit")

        choice = input(
            "\nSelect an option: "
        ).strip()

        if choice == "1":

            record_from_laptop()

        elif choice == "2":

            record_from_esp32()

        elif choice == "0":

            print("[INFO] Exiting.")

            break

        else:

            print("[ERROR] Invalid option.")


# ============================================================
# 15. PROGRAM ENTRY POINT
# ============================================================

if __name__ == "__main__":

    try:

        main()

    except KeyboardInterrupt:

        print(
            "\n[INFO] Application interrupted."
        )

    except Exception as err:

        print(
            f"\n[FATAL ERROR] {type(err).__name__}: {err}"
        )

        traceback.print_exc()