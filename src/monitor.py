
import csv
import re
import subprocess
import sys
import time
from collections import deque
from datetime import datetime
from pathlib import Path

HOST = sys.argv[1] if len(sys.argv) > 1 else "1.1.1.1"

INTERVAL = 1
TIMEOUT_MS = 1500
WINDOW_SIZE = 60

PROJECT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_DIR / "data"
DATA_DIR.mkdir(exist_ok=True)

CSV_FILE = DATA_DIR / f"monitor_{datetime.now():%Y%m%d_%H%M%S}.csv"

latencies = deque(maxlen=WINDOW_SIZE)
results = deque(maxlen=WINDOW_SIZE)


def ping(host):
    try:
        result = subprocess.run(
            ["ping", "-n", "1", "-w", str(TIMEOUT_MS), host],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=3
        )

        output = result.stdout + result.stderr

        match = re.search(
            r"time[=<]\s*([\d.,]+)\s*ms",
            output,
            re.IGNORECASE
        )

        if match:
            latency = float(match.group(1).replace(",", "."))
            return latency

        return None

    except subprocess.TimeoutExpired:
        return None


def get_stats():
    successful = list(latencies)
    total = len(results)

    if not total:
        return 0, 0, 0, 0

    loss = (results.count(False) / total) * 100

    if not successful:
        return 0, 0, 0, loss

    average = sum(successful) / len(successful)
    maximum = max(successful)

    differences = [
        abs(successful[i] - successful[i - 1])
        for i in range(1, len(successful))
    ]

    jitter = (
        sum(differences) / len(differences)
        if differences else 0
    )

    return average, maximum, jitter, loss


def main():
    print(f"RouteLab - Monitoring {HOST}")
    print(f"Saving results to: {CSV_FILE}")
    print("Press CTRL+C to stop.\n")

    with CSV_FILE.open("w", newline="", encoding="utf-8") as file:
        writer = csv.writer(file)

        writer.writerow([
            "timestamp",
            "host",
            "latency_ms",
            "average_ms",
            "max_ms",
            "jitter_ms",
            "packet_loss_percent"
        ])

        try:
            while True:
                start = time.monotonic()
                timestamp = datetime.now().astimezone().isoformat()

                latency = ping(HOST)

                results.append(latency is not None)

                if latency is not None:
                    latencies.append(latency)
                    status = f"{latency:.2f} ms"
                else:
                    status = "TIMEOUT"

                average, maximum, jitter, loss = get_stats()

                writer.writerow([
                    timestamp,
                    HOST,
                    latency,
                    round(average, 2),
                    round(maximum, 2),
                    round(jitter, 2),
                    round(loss, 2)
                ])

                file.flush()

                print(
                    f"[{timestamp}] "
                    f"Ping: {status:<12} | "
                    f"Avg: {average:.2f} ms | "
                    f"Max: {maximum:.2f} ms | "
                    f"Jitter: {jitter:.2f} ms | "
                    f"Loss: {loss:.1f}%"
                )

                elapsed = time.monotonic() - start
                time.sleep(max(0, INTERVAL - elapsed))

        except KeyboardInterrupt:
            print("\nMonitoring stopped.")
            print(f"Results saved to {CSV_FILE}")


if __name__ == "__main__":
    main()
