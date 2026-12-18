"""RouteLab - VPN Gate relay discovery and bundled OpenVPN connection manager.

Windows only for VPN connections. The RouteLab Windows installer bundles the
OpenVPN Community runtime and its signed tunnel drivers.
"""
from __future__ import annotations

import base64
import csv
import ipaddress
import os
import queue
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from tkinter import messagebox, ttk
from typing import Optional
from urllib.request import Request, urlopen

API_URLS = (
    # Official VPN Gate feed first.
    "https://www.vpngate.net/api/iphone/",
    # Read-only mirrors of the same public directory, used if the official endpoint is unreachable.
    "https://cdn.jsdelivr.net/gh/GeorgeXie2333/vpngate-list-mirror@latest/data/vpngate.csv",
    "https://fastly.jsdelivr.net/gh/GeorgeXie2333/vpngate-list-mirror@latest/data/vpngate.csv",
    "https://gcore.jsdelivr.net/gh/GeorgeXie2333/vpngate-list-mirror@latest/data/vpngate.csv",
    "https://raw.githubusercontent.com/GeorgeXie2333/vpngate-list-mirror/main/data/vpngate.csv",
)
APP_TITLE = "RouteLab — Relay Discovery & VPN"
MAX_CANDIDATES = 45
PING_TIMEOUT_MS = 1000
CONNECT_TIMEOUT_SECONDS = 65
FETCH_TIMEOUT_SECONDS = 22
MAX_FEED_BYTES = 16 * 1024 * 1024

# Only directives needed by normal VPN Gate client profiles are retained.
# In particular, scripts, plugins, external file paths, management directives,
# and arbitrary executable hooks from downloaded profiles are never accepted.
ALLOWED_DIRECTIVES = {
    "client", "dev", "proto", "port", "resolv-retry", "nobind",
    "persist-key", "persist-tun", "remote-random", "float", "pull",
    "tls-client", "remote-cert-tls", "cipher", "data-ciphers",
    "data-ciphers-fallback", "auth", "key-direction", "reneg-sec",
    "verb", "mute", "auth-nocache", "connect-retry", "connect-timeout",
    "explicit-exit-notify", "tun-mtu", "mssfix", "comp-lzo", "compress",
    "tls-version-min", "tls-cipher", "tls-ciphersuites", "remote-random-hostname",
    "route-delay", "route-metric", "route-nopull", "redirect-gateway",
    "dhcp-option", "route", "route-ipv6", "block-outside-dns", "topology",
    "sndbuf", "rcvbuf", "fast-io", "ping", "ping-restart", "ping-exit",
    "disable-dco",
}
INLINE_BLOCKS = {"ca", "cert", "key", "tls-auth", "tls-crypt", "dh", "extra-certs", "crl-verify"}


@dataclass
class Relay:
    hostname: str
    ip: str
    country: str
    country_code: str
    provider_ping_ms: Optional[float]
    speed_mbps: float
    sessions: int
    score: int
    config_b64: str
    local_ping_ms: Optional[float] = None
    status: str = "Not tested"

    @property
    def display_ping(self) -> str:
        return f"{self.local_ping_ms:.0f} ms" if self.local_ping_ms is not None else "—"


def _number(value: str, default: float = 0) -> float:
    try:
        return float(value.strip())
    except (ValueError, AttributeError):
        return default


def parse_vpngate_csv(raw: str) -> list[Relay]:
    """Parse official VPN Gate CSV and compatible mirror snapshots."""
    raw = raw.lstrip("\ufeff")
    lines = raw.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    header_index = None
    for index, line in enumerate(lines):
        candidate = line.strip()
        if candidate.startswith("#"):
            candidate = candidate[1:]
        if candidate.lower().startswith("hostname,") and ",ip," in candidate.lower():
            header_index = index
            break
    if header_index is None:
        preview = "\n".join(line[:160] for line in lines[:3])
        raise ValueError(
            "The server replied, but RouteLab could not find the VPN Gate CSV header. "
            f"Response preview: {preview or '(empty response)'}"
        )

    header = lines[header_index].strip()
    if header.startswith("#"):
        header = header[1:]
    csv_lines = [header] + [
        line for line in lines[header_index + 1:]
        if line.strip() and not line.lstrip().startswith(("*", "#"))
    ]

    relays: list[Relay] = []
    reader = csv.DictReader(csv_lines)
    for row in reader:
        if not row:
            continue
        row = {
            str(key).strip().lstrip("\ufeff"): value
            for key, value in row.items() if key is not None
        }
        ip = (row.get("IP") or "").strip()
        config = (row.get("OpenVPN_ConfigData_Base64") or "").strip()
        try:
            ipaddress.ip_address(ip)
        except ValueError:
            continue
        if not config:
            continue
        ping_value = (row.get("Ping") or "").strip()
        sessions_value = (row.get("NumVpnSessions") or "").strip()
        speed_value = (row.get("Speed") or "").strip()
        score_value = (row.get("Score") or "").strip()
        relays.append(Relay(
            hostname=(row.get("HostName") or ip).strip(), ip=ip,
            country=(row.get("CountryLong") or "Unknown").strip(),
            country_code=(row.get("CountryShort") or "").strip(),
            provider_ping_ms=_number(ping_value, -1) if ping_value else None,
            speed_mbps=_number(speed_value) / 1_000_000,
            sessions=int(_number(sessions_value)),
            score=int(_number(score_value)), config_b64=config,
        ))
    if not relays:
        raise ValueError(
            "The VPN Gate feed was downloaded, but it contained no usable OpenVPN "
            "relay entries. The directory may be temporarily empty or its format changed."
        )
    return relays


def _download_feed_with_urllib(url: str) -> bytes:
    request = Request(url, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 RouteLab/0.3",
        "Accept": "text/csv,text/plain,application/octet-stream,*/*",
        "Accept-Encoding": "identity", "Cache-Control": "no-cache",
    })
    with urlopen(request, timeout=FETCH_TIMEOUT_SECONDS) as response:
        status = getattr(response, "status", 200)
        if status != 200:
            raise RuntimeError(f"HTTP {status}")
        data = response.read(MAX_FEED_BYTES + 1)
    if len(data) > MAX_FEED_BYTES:
        raise RuntimeError("The relay feed exceeded the 16 MB safety limit.")
    if not data:
        raise RuntimeError("The server returned an empty response.")
    return data


def _download_feed_with_curl(url: str) -> bytes:
    """Use Windows curl.exe if Python's HTTPS/proxy stack fails."""
    curl = shutil.which("curl.exe") or shutil.which("curl")
    if not curl:
        raise RuntimeError("curl.exe is not available.")
    result = subprocess.run(
        [curl, "--fail", "--location", "--silent", "--show-error",
         "--max-time", str(FETCH_TIMEOUT_SECONDS), "--max-filesize", str(MAX_FEED_BYTES),
         "--proto", "=https", "--proto-redir", "=https",
         "--user-agent", "Mozilla/5.0 RouteLab/0.3", url],
        capture_output=True, timeout=FETCH_TIMEOUT_SECONDS + 3,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(detail or f"curl.exe exited with code {result.returncode}.")
    if not result.stdout:
        raise RuntimeError("curl.exe received an empty response.")
    if len(result.stdout) > MAX_FEED_BYTES:
        raise RuntimeError("The relay feed exceeded the 16 MB safety limit.")
    return result.stdout


def fetch_vpngate() -> list[Relay]:
    """Try the official feed, then HTTPS mirrors; never downgrade to HTTP."""
    failures: list[str] = []
    for url in API_URLS:
        host = re.sub(r"^https://", "", url).split("/", 1)[0]
        for downloader_name, downloader in (
            ("Python HTTPS", _download_feed_with_urllib),
            ("Windows curl", _download_feed_with_curl),
        ):
            try:
                data = downloader(url)
                return parse_vpngate_csv(data.decode("utf-8-sig", errors="replace"))
            except Exception as exc:
                detail = " ".join(str(exc).split())
                failures.append(f"{host} ({downloader_name}): {detail[:220]}")
    raise RuntimeError(
        "RouteLab could not download a valid VPN Gate relay list from the official "
        "feed or its HTTPS mirrors. Check that HTTPS websites are reachable, then try again. "
        "Details:\n\n" + "\n".join(failures[-10:])
    )

def ping_host(ip: str) -> Optional[float]:
    started = time.perf_counter()
    try:
        result = subprocess.run(
            ["ping", "-n", "1", "-w", str(PING_TIMEOUT_MS), ip],
            capture_output=True, text=True, errors="replace", timeout=PING_TIMEOUT_MS / 1000 + 2,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        output = result.stdout.lower()
        if result.returncode != 0 or "ttl=" not in output:
            return None
        match = re.search(r"time[=<]\s*(\d+)\s*ms", output)
        return float(match.group(1)) if match else (time.perf_counter() - started) * 1000
    except (OSError, subprocess.TimeoutExpired):
        return None


def rank_relays(relays: list[Relay]) -> list[Relay]:
    return sorted(relays, key=lambda r: (
        r.local_ping_ms is None,
        r.local_ping_ms if r.local_ping_ms is not None else 999999,
        -r.speed_mbps, r.sessions, -r.score,
    ))


def decode_and_sanitize_profile(relay: Relay) -> str:
    """Decode VPN Gate's profile and keep only safe, known client directives."""
    try:
        raw = base64.b64decode(relay.config_b64, validate=True)
    except Exception as exc:
        raise ValueError("The selected relay supplied an invalid OpenVPN profile.") from exc
    if len(raw) > 256 * 1024:
        raise ValueError("The OpenVPN profile is unexpectedly large; refusing it.")
    text = raw.decode("utf-8-sig", errors="strict")
    lines = text.replace("\r", "").split("\n")
    remote_port, remote_proto = "1194", "udp"
    profile_proto = None
    remote_proto_found = False
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", ";")):
            continue
        parts = stripped.split()
        directive = parts[0].lower()
        if directive == "proto" and len(parts) >= 2:
            profile_proto = parts[1].lower()
        elif directive == "remote" and len(parts) >= 2:
            if len(parts) >= 3 and parts[2].isdigit():
                remote_port = parts[2]
            if len(parts) >= 4:
                remote_proto = parts[3].lower()
                remote_proto_found = True
            elif len(parts) >= 3 and parts[2].lower() in {"udp", "tcp", "tcp-client"}:
                remote_proto = parts[2].lower()
                remote_proto_found = True
            break
    if not remote_proto_found and profile_proto:
        remote_proto = profile_proto
    if not remote_port.isdigit() or not (1 <= int(remote_port) <= 65535):
        raise ValueError("The relay profile contains an invalid port.")
    if remote_proto not in {"udp", "tcp", "tcp-client"}:
        remote_proto = "udp"
    remote_proto = "tcp-client" if remote_proto == "tcp" else remote_proto

    output = ["client", "dev tun", f"proto {remote_proto}", f"remote {relay.ip} {remote_port} {remote_proto}"]
    seen_remote = False
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        i += 1
        if not line or line.startswith(("#", ";")):
            continue
        if line.startswith("<") and not line.startswith("</"):
            tag = line[1:-1].strip().lower()
            if tag not in INLINE_BLOCKS:
                raise ValueError(f"Unsupported inline profile block: {tag}. Refusing this profile.")
            block = [line]
            closing = f"</{tag}>"
            found = False
            while i < len(lines):
                part = lines[i]
                i += 1
                block.append(part)
                if part.strip().lower() == closing:
                    found = True
                    break
            if not found:
                raise ValueError(f"The profile has an unfinished <{tag}> block.")
            output.extend(block)
            continue
        if line.startswith("</"):
            raise ValueError("The profile contains an unexpected closing block.")
        parts = line.split()
        directive = parts[0].lower()
        if directive == "remote":
            if not seen_remote:
                seen_remote = True
            continue
        if directive == "auth-user-pass":
            continue  # RouteLab supplies VPN Gate's documented vpn/vpn credentials.
        if directive in {"script-security", "up", "down", "route-up", "ipchange", "plugin", "management", "config", "include", "askpass", "cd", "daemon", "log", "log-append", "writepid", "setenv", "setenv-safe"}:
            raise ValueError(f"The profile contains a prohibited directive ({directive}); refusing it.")
        if directive in ALLOWED_DIRECTIVES:
            output.append(line)
        # Unknown nonessential directives are ignored rather than executed.
    if not any(line.startswith("remote-cert-tls ") for line in output):
        output.append("remote-cert-tls server")
    if not any(line.startswith("resolv-retry ") for line in output):
        output.append("resolv-retry infinite")
    if not any(line.startswith("nobind") for line in output):
        output.append("nobind")
    # VPN Gate profiles may use legacy ciphers/options that are not compatible
    # with OpenVPN DCO. Force the bundled TAP fallback for broad compatibility.
    if not any(line == "disable-dco" for line in output):
        output.append("disable-dco")
    output.extend(["auth-nocache", "verb 3", ""])
    return "\n".join(output)


def find_openvpn() -> Optional[str]:
    """Find the runtime installed by RouteLab's bundled Windows installer."""
    if os.name == "nt":
        candidates = [
            Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "OpenVPN" / "bin" / "openvpn.exe",
            Path(os.environ.get("ProgramW6432", r"C:\Program Files")) / "OpenVPN" / "bin" / "openvpn.exe",
            Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "OpenVPN" / "bin" / "openvpn.exe",
        ]
        for path in candidates:
            if path.is_file():
                return str(path)
    return shutil.which("openvpn")


def is_admin() -> bool:
    if os.name != "nt":
        return False
    try:
        import ctypes
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def elevate_for_relay(relay: Relay) -> bool:
    """Relaunch RouteLab elevated and pass the selected relay via a temp file."""
    if os.name != "nt":
        return False
    import json
    bootstrap_dir = Path(tempfile.gettempdir()) / "RouteLab"
    bootstrap_dir.mkdir(parents=True, exist_ok=True)
    bootstrap = bootstrap_dir / f"connect-{secrets.token_hex(8)}.json"
    payload = {
        "hostname": relay.hostname, "ip": relay.ip, "country": relay.country,
        "country_code": relay.country_code, "provider_ping_ms": relay.provider_ping_ms,
        "speed_mbps": relay.speed_mbps, "sessions": relay.sessions,
        "score": relay.score, "config_b64": relay.config_b64,
    }
    bootstrap.write_text(json.dumps(payload), encoding="utf-8")
    try:
        import ctypes
        executable = str(Path(sys.executable).resolve())
        if getattr(sys, "frozen", False):
            # PyInstaller build: sys.executable is RouteLab.exe itself.
            params = f'--connect-on-start "{bootstrap}"'
        else:
            # Source run: start Python with the script path as argv[1].
            script = str(Path(sys.argv[0]).resolve())
            params = f'"{script}" --connect-on-start "{bootstrap}"'
        result = ctypes.windll.shell32.ShellExecuteW(None, "runas", executable, params, str(Path(executable).parent), 1)
        if result <= 32:
            bootstrap.unlink(missing_ok=True)
            return False
        return True
    except Exception:
        bootstrap.unlink(missing_ok=True)
        return False


class OpenVPNManager:
    """Owns one OpenVPN process and its authenticated local management socket."""

    MANAGEMENT_TIMEOUT_SECONDS = 5

    def __init__(self) -> None:
        self.process: Optional[subprocess.Popen] = None
        self.relay: Optional[Relay] = None
        self.workdir: Optional[Path] = None
        self.management_port: Optional[int] = None
        self.management_password: Optional[str] = None
        self.log_path: Optional[Path] = None
        self._lock = threading.RLock()

    @staticmethod
    def _recv_until(sock: socket.socket, markers: tuple[str, ...],
                    timeout: float) -> str:
        """Read a complete management response until one of the markers appears."""
        deadline = time.monotonic() + timeout
        received = ""
        wanted = tuple(marker.upper() for marker in markers)
        while time.monotonic() < deadline:
            remaining = max(0.1, deadline - time.monotonic())
            sock.settimeout(remaining)
            try:
                chunk = sock.recv(4096)
            except socket.timeout:
                break
            if not chunk:
                break
            received += chunk.decode("utf-8", errors="replace")
            upper = received.upper()
            if any(marker in upper for marker in wanted):
                return received
        raise RuntimeError(
            "Timed out waiting for OpenVPN's management interface. "
            + (f"Last response: {received[-500:]}" if received else "The socket closed without a response.")
        )

    def _open_management_socket(self) -> socket.socket:
        if self.management_port is None or self.management_password is None:
            raise RuntimeError("OpenVPN management connection details are unavailable.")
        sock = socket.create_connection(
            ("127.0.0.1", self.management_port), timeout=self.MANAGEMENT_TIMEOUT_SECONDS
        )
        try:
            greeting = self._recv_until(
                sock, ("ENTER PASSWORD:",), self.MANAGEMENT_TIMEOUT_SECONDS
            )
            if "ENTER PASSWORD:" not in greeting.upper():
                raise RuntimeError("OpenVPN did not request management authentication.")
            sock.sendall((self.management_password + "\n").encode("utf-8"))
            auth_response = self._recv_until(
                sock, ("SUCCESS: PASSWORD IS CORRECT", "ERROR:"), self.MANAGEMENT_TIMEOUT_SECONDS
            )
            if "SUCCESS: PASSWORD IS CORRECT" not in auth_response.upper():
                raise RuntimeError(
                    "OpenVPN rejected authentication to its local management interface. "
                    + auth_response[-300:]
                )
            return sock
        except Exception:
            sock.close()
            raise

    def _management_command(self, command: str, expected: tuple[str, ...] = ("SUCCESS:",)) -> str:
        """Authenticate, issue one command, and wait for its acknowledgement."""
        with self._open_management_socket() as sock:
            sock.sendall((command.strip() + "\n").encode("utf-8"))
            response = self._recv_until(
                sock, expected + ("ERROR:",), self.MANAGEMENT_TIMEOUT_SECONDS
            )
            if "ERROR:" in response.upper():
                raise RuntimeError(f"OpenVPN rejected management command {command!r}: {response[-400:]}")
            if not any(marker.upper() in response.upper() for marker in expected):
                raise RuntimeError(f"OpenVPN did not acknowledge management command {command!r}.")
            return response

    def _read_log(self) -> str:
        try:
            return self.log_path.read_text(encoding="utf-8", errors="replace")[-16000:] if self.log_path else ""
        except OSError:
            return ""

    def connect(self, relay: Relay, progress=None) -> None:
        with self._lock:
            if self.process and self.process.poll() is None:
                raise RuntimeError("A VPN connection is already running. Disconnect it first.")
            if os.name != "nt":
                raise RuntimeError("VPN connections are currently supported on Windows only.")
            if not is_admin():
                raise RuntimeError("Administrator privileges are required. Use Connect again to approve the UAC prompt.")
            openvpn = find_openvpn()
            if not openvpn:
                raise RuntimeError(
                    "RouteLab's bundled VPN engine was not found. Run the RouteLab installer again "
                    "and choose Repair, or reinstall RouteLab."
                )
            config_text = decode_and_sanitize_profile(relay)
            self.workdir = Path(tempfile.mkdtemp(prefix="RouteLab-"))
            config_path = self.workdir / "relay.ovpn"
            auth_path = self.workdir / "credentials.txt"
            password_path = self.workdir / "management.pass"
            self.log_path = self.workdir / "openvpn.log"
            config_path.write_text(config_text, encoding="utf-8")
            auth_path.write_text("vpn\nvpn\n", encoding="ascii")
            self.management_password = secrets.token_urlsafe(32)
            password_path.write_text(self.management_password + "\n", encoding="ascii")
            try:
                os.chmod(auth_path, 0o600)
                os.chmod(password_path, 0o600)
            except OSError:
                pass
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                self.management_port = sock.getsockname()[1]
            args = [
                openvpn, "--config", str(config_path), "--auth-user-pass", str(auth_path),
                "--management", "127.0.0.1", str(self.management_port), str(password_path),
                "--management-hold", "--management-log-cache", "100",
            ]
            log_file = self.log_path.open("w", encoding="utf-8", errors="replace")
            try:
                self.process = subprocess.Popen(
                    args, stdin=subprocess.DEVNULL, stdout=log_file,
                    stderr=subprocess.STDOUT,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            finally:
                log_file.close()
            self.relay = relay
            if progress:
                progress("Starting OpenVPN and preparing the tunnel…")

            # Wait for the local management listener. Authenticate and release
            # the startup hold on this same socket; do not subscribe to state
            # notifications during startup (state on all triggered crashes on
            # the affected OpenVPN build).
            deadline = time.monotonic() + 20
            last_management_error = ""
            hold_released = False
            while time.monotonic() < deadline:
                if self.process.poll() is not None:
                    raise RuntimeError(self._friendly_log_error(
                        "OpenVPN exited before its startup hold could be released."
                    ))
                try:
                    with self._open_management_socket() as sock:
                        sock.sendall(b"hold release\n")
                        response = self._recv_until(
                            sock, ("SUCCESS: HOLD RELEASE", "ERROR:"),
                            self.MANAGEMENT_TIMEOUT_SECONDS,
                        )
                        if "SUCCESS: HOLD RELEASE" not in response.upper():
                            raise RuntimeError(
                                "OpenVPN did not acknowledge the startup hold release: "
                                + response[-300:]
                            )
                        hold_released = True
                    break
                except (OSError, RuntimeError, socket.timeout) as exc:
                    last_management_error = str(exc)
                    time.sleep(0.25)
            if not hold_released:
                raise RuntimeError(
                    "RouteLab could not authenticate to OpenVPN and release its startup hold. "
                    + (last_management_error + "\n\n" if last_management_error else "")
                    + self._friendly_log_error("")
                )

            if progress:
                progress(f"Connecting to {relay.country} ({relay.ip})…")
            deadline = time.monotonic() + CONNECT_TIMEOUT_SECONDS
            while time.monotonic() < deadline:
                if self.process.poll() is not None:
                    raise RuntimeError(self._friendly_log_error("OpenVPN stopped unexpectedly."))
                log = self._read_log()
                if "Initialization Sequence Completed" in log:
                    return
                if "AUTH_FAILED" in log:
                    raise RuntimeError(self._friendly_log_error(
                        "The VPN Gate relay rejected the supplied VPN credentials (AUTH_FAILED)."
                    ))
                if "Assertion failed" in log or "assertion failed" in log.lower():
                    raise RuntimeError(self._friendly_log_error(
                        "OpenVPN crashed locally (assertion failure). This is not evidence that the relay rejected the connection."
                    ))
                if "Exiting due to fatal error" in log:
                    raise RuntimeError(self._friendly_log_error(
                        "OpenVPN terminated because of a local or protocol error. The log below does not establish that the relay rejected the connection."
                    ))
                if progress:
                    progress("Waiting for VPN Gate handshake…")
                time.sleep(0.5)
            raise RuntimeError(self._friendly_log_error(
                "Connection timed out before OpenVPN completed initialization. The relay may be offline or unreachable."
            ))

    def _friendly_log_error(self, fallback: str) -> str:
        log = self._read_log()
        useful = [line.strip() for line in log.splitlines() if any(key in line.lower() for key in (
            "error", "failed", "cannot", "inaccessible", "fatal", "auth_failed",
            "not found", "warning", "assertion", "management", "tls",
            "connection", "socket", "route",
        ))]
        detail = "\n".join(useful[-10:])
        return (fallback + ("\n\nOpenVPN details:\n" + detail if detail else ""))[:2200]

    def disconnect(self) -> None:
        with self._lock:
            process = self.process
            if not process or process.poll() is not None:
                self._cleanup()
                return
            try:
                self._management_command(
                    "signal SIGTERM",
                    expected=("SUCCESS:", "INFO:"),
                )
            except Exception as exc:
                # Do not terminate abruptly: OpenVPN needs to run its cleanup
                # path to remove tunnel routes and restore the normal route table.
                raise RuntimeError(
                    "Could not confirm a graceful disconnect through OpenVPN's management interface. "
                    "The tunnel was left running to avoid an unsafe forced termination.\n\n"
                    + str(exc)
                ) from exc
            try:
                process.wait(timeout=20)
            except subprocess.TimeoutExpired:
                raise RuntimeError(
                    "OpenVPN did not confirm a graceful disconnect within 20 seconds. "
                    "It was not force-killed; check OpenVPN before continuing."
                )
            self._cleanup()

    def _cleanup(self) -> None:
        self.process = None
        self.relay = None
        self.management_port = None
        self.management_password = None
        if self.workdir:
            shutil.rmtree(self.workdir, ignore_errors=True)
        self.workdir = None
        self.log_path = None

    @property
    def connected(self) -> bool:
        return bool(
            self.process and self.process.poll() is None and self.log_path
            and "Initialization Sequence Completed" in self._read_log()
        )


class RouteLabApp(tk.Tk):
    def __init__(self, auto_connect: Optional[Relay] = None) -> None:
        super().__init__()
        self.title(APP_TITLE)
        self.geometry("1080x690")
        self.minsize(900, 560)
        self.configure(bg="#10151d")
        self.relays: list[Relay] = []
        self.visible_relays: list[Relay] = []
        self.selected: Optional[Relay] = None
        self.events: queue.Queue = queue.Queue()
        self.scan_running = False
        self.operation_running = False
        self.vpn = OpenVPNManager()
        self._build_ui()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(100, self._process_events)
        if auto_connect:
            self.selected = auto_connect
            self.after(300, lambda: self._start_connect(auto_connect))

    def _build_ui(self) -> None:
        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure("Treeview", background="#18212c", foreground="#e8edf3", fieldbackground="#18212c", rowheight=29, borderwidth=0)
        style.configure("Treeview.Heading", background="#263445", foreground="#ffffff", relief="flat", font=("Segoe UI", 9, "bold"))
        style.map("Treeview", background=[("selected", "#315d83")])
        style.configure("TButton", font=("Segoe UI", 10), padding=(12, 8))
        outer = tk.Frame(self, bg="#10151d", padx=22, pady=18)
        outer.pack(fill="both", expand=True)
        header = tk.Frame(outer, bg="#10151d")
        header.pack(fill="x")
        tk.Label(header, text="RouteLab", bg="#10151d", fg="#f2f5f8", font=("Segoe UI", 23, "bold")).pack(side="left")
        tk.Label(header, text="RELAY DISCOVERY + VPN", bg="#10151d", fg="#8fa6bb", font=("Segoe UI", 9, "bold")).pack(side="left", padx=(14, 0), pady=(12, 0))
        controls = tk.Frame(outer, bg="#10151d")
        controls.pack(fill="x", pady=(18, 12))
        self.scan_button = ttk.Button(controls, text="Scan relays", command=self.start_scan)
        self.scan_button.pack(side="left")
        self.connect_button = ttk.Button(controls, text="Connect", command=self.connect_selected, state="disabled")
        self.connect_button.pack(side="left", padx=(8, 0))
        self.disconnect_button = ttk.Button(controls, text="Disconnect", command=self.disconnect, state="disabled")
        self.disconnect_button.pack(side="left", padx=8)
        self.swap_button = ttk.Button(controls, text="Quick Swap", command=self.quick_swap, state="disabled")
        self.swap_button.pack(side="left")
        self.status = tk.StringVar(value="Ready — scan to discover VPN Gate relays.")
        tk.Label(controls, textvariable=self.status, bg="#10151d", fg="#aab8c6", font=("Segoe UI", 9)).pack(side="left", padx=12)
        columns = ("rank", "country", "ip", "local_ping", "provider_ping", "speed", "sessions", "state")
        self.table = ttk.Treeview(outer, columns=columns, show="headings", selectmode="browse")
        headings = {"rank": "#", "country": "Country", "ip": "Relay IP", "local_ping": "Your ping", "provider_ping": "Listed ping", "speed": "Listed speed", "sessions": "Sessions", "state": "Reachability"}
        widths = {"rank": 42, "country": 150, "ip": 145, "local_ping": 95, "provider_ping": 100, "speed": 105, "sessions": 85, "state": 145}
        for col in columns:
            self.table.heading(col, text=headings[col])
            self.table.column(col, width=widths[col], anchor="center" if col not in ("country", "ip", "state") else "w")
        self.table.pack(fill="both", expand=True)
        self.table.bind("<<TreeviewSelect>>", self._on_select)
        details = tk.Frame(outer, bg="#18212c", padx=15, pady=12)
        details.pack(fill="x", pady=(12, 0))
        tk.Label(details, text="SELECTED / ACTIVE RELAY", bg="#18212c", fg="#7f9bb4", font=("Segoe UI", 8, "bold")).pack(anchor="w")
        self.detail = tk.StringVar(value="No relay selected")
        tk.Label(details, textvariable=self.detail, bg="#18212c", fg="#e8edf3", font=("Segoe UI", 10), justify="left", wraplength=980).pack(anchor="w", pady=(5, 0))
        note = ("Connections use the VPN engine and signed tunnel driver bundled with RouteLab; Windows administrator approval is required on installation/first connection. "
                "VPN Gate profiles route traffic according to the server profile (often all internet traffic). "
                "Volunteer relays may be unstable and may log traffic. ICMP ping is not Valorant ping. "
                "Quick Swap disconnects the old tunnel first; if the new relay fails, RouteLab attempts to restore the old relay.")
        tk.Label(outer, text=note, bg="#10151d", fg="#8090a0", font=("Segoe UI", 8), wraplength=1020, justify="left").pack(anchor="w", pady=(12, 0))

    def start_scan(self) -> None:
        if self.scan_running or self.operation_running:
            return
        self.scan_running = True
        self.scan_button.configure(state="disabled")
        self.connect_button.configure(state="disabled")
        self.swap_button.configure(state="disabled")
        self.status.set("Fetching relay list (official feed + HTTPS fallbacks)…")
        self.table.delete(*self.table.get_children())
        self.detail.set("Scanning candidates from the public directory…")
        threading.Thread(target=self._scan_worker, daemon=True).start()

    def _scan_worker(self) -> None:
        try:
            relays = fetch_vpngate()
            relays.sort(key=lambda r: (-r.score, -r.speed_mbps, r.sessions))
            candidates = relays[:MAX_CANDIDATES]
            self.events.put(("progress", f"Testing reachability of {len(candidates)} candidates…"))
            with ThreadPoolExecutor(max_workers=12) as pool:
                futures = {pool.submit(ping_host, relay.ip): relay for relay in candidates}
                for future in as_completed(futures):
                    relay = futures[future]
                    try:
                        relay.local_ping_ms = future.result()
                        relay.status = "Reachable" if relay.local_ping_ms is not None else "No ICMP reply"
                    except Exception:
                        relay.status = "Test failed"
            self.events.put(("done", rank_relays(candidates), len(relays)))
        except Exception as exc:
            self.events.put(("error", str(exc)))

    def _process_events(self) -> None:
        try:
            while True:
                event = self.events.get_nowait()
                kind = event[0]
                if kind == "progress":
                    self.status.set(event[1])
                elif kind == "done":
                    _, self.relays, total = event
                    self.visible_relays = self.relays
                    self._populate_table()
                    reachable = sum(r.local_ping_ms is not None for r in self.relays)
                    self.status.set(f"Found {total} servers; tested {len(self.relays)}; {reachable} replied to ping.")
                    self.scan_running = False
                    self.scan_button.configure(state="normal")
                    self._refresh_buttons()
                elif kind == "error":
                    self.status.set("Scan failed")
                    messagebox.showerror("RouteLab scan failed", event[1])
                    self.scan_running = False
                    self.scan_button.configure(state="normal")
                    self._refresh_buttons()
                elif kind == "operation_status":
                    self.status.set(event[1])
                elif kind == "connected":
                    self.operation_running = False
                    self.selected = event[1]
                    self.status.set(f"Connected to {self.selected.country} — {self.selected.ip}.")
                    self.detail.set(f"ACTIVE: {self.selected.hostname} • {self.selected.country} • {self.selected.ip}\nOpenVPN reports Initialization Sequence Completed. Verify actual performance in Valorant.")
                    self._refresh_buttons()
                elif kind == "disconnected":
                    self.operation_running = False
                    self.selected = None
                    self.status.set("Disconnected. OpenVPN completed its cleanup.")
                    self.detail.set("VPN disconnected; your normal network route should be restored.")
                    self._refresh_buttons()
                elif kind == "operation_error":
                    self.operation_running = False
                    self.status.set("VPN operation failed")
                    messagebox.showerror("RouteLab VPN", event[1])
                    self._refresh_buttons()
                elif kind == "swap_done":
                    self.operation_running = False
                    self.selected = event[1]
                    self.status.set(f"Quick Swap complete — {self.selected.country} ({self.selected.ip}).")
                    self.detail.set(f"ACTIVE: {self.selected.hostname} • {self.selected.country} • {self.selected.ip}\nPrevious tunnel was disconnected before this connection started.")
                    self._refresh_buttons()
                elif kind == "swap_restored":
                    self.operation_running = False
                    self.selected = event[1]
                    self.status.set("New relay failed; previous relay restored.")
                    self.detail.set(f"ACTIVE (restored): {self.selected.country} • {self.selected.ip}\nThe attempted relay failed; RouteLab reconnected the previous relay.")
                    messagebox.showwarning("Quick Swap", "The new relay could not connect. RouteLab restored your previous relay.")
                    self._refresh_buttons()
                elif kind == "swap_failed":
                    self.operation_running = False
                    self.selected = None
                    self.status.set("Quick Swap failed; no active VPN tunnel.")
                    self.detail.set("The new relay failed and the previous relay could not be restored. OpenVPN has been asked to disconnect gracefully; check your network connection.")
                    messagebox.showerror("Quick Swap failed", event[1])
                    self._refresh_buttons()
        except queue.Empty:
            pass
        self.after(100, self._process_events)

    def _populate_table(self) -> None:
        self.table.delete(*self.table.get_children())
        for index, relay in enumerate(self.visible_relays, start=1):
            provider_ping = f"{relay.provider_ping_ms:.0f} ms" if relay.provider_ping_ms is not None and relay.provider_ping_ms >= 0 else "—"
            speed = f"{relay.speed_mbps:.1f} Mbps" if relay.speed_mbps else "—"
            self.table.insert("", "end", iid=str(index - 1), values=(
                index, f"{relay.country} ({relay.country_code})", relay.ip,
                relay.display_ping, provider_ping, speed, relay.sessions, relay.status,
            ))
        if self.visible_relays and self.selected is None:
            self.table.selection_set("0")
            self._on_select()

    def _on_select(self, _event=None) -> None:
        selected = self.table.selection()
        if not selected:
            return
        relay = self.visible_relays[int(selected[0])]
        self.selected = relay
        self.detail.set(f"{relay.hostname} • {relay.country} • {relay.ip} • measured ping: {relay.display_ping}\nSelected candidate. This is not yet proof of Valorant route quality.")
        self._refresh_buttons()

    def _refresh_buttons(self) -> None:
        busy = self.operation_running or self.scan_running
        active = self.vpn.connected
        self.connect_button.configure(state="normal" if not busy and not active and self.selected else "disabled")
        self.disconnect_button.configure(state="normal" if not busy and active else "disabled")
        reachable = [r for r in self.visible_relays if r.local_ping_ms is not None]
        self.swap_button.configure(state="normal" if not busy and len(reachable) > 1 else "disabled")
        self.scan_button.configure(state="disabled" if busy else "normal")

    def connect_selected(self) -> None:
        if not self.selected or self.operation_running:
            return
        if os.name == "nt" and not is_admin():
            if messagebox.askyesno("Administrator approval", "Windows needs administrator permission to create the VPN adapter and routes.\n\nRelaunch RouteLab as administrator now?"):
                if elevate_for_relay(self.selected):
                    self.destroy()
                else:
                    messagebox.showerror("Elevation failed", "Windows did not start the elevated RouteLab process.")
            return
        self._start_connect(self.selected)

    def _start_connect(self, relay: Relay) -> None:
        if self.operation_running:
            return
        self.operation_running = True
        self.status.set(f"Connecting to {relay.country}…")
        self._refresh_buttons()
        threading.Thread(target=self._connect_worker, args=(relay,), daemon=True).start()

    def _connect_worker(self, relay: Relay) -> None:
        try:
            self.vpn.connect(relay, lambda msg: self.events.put(("operation_status", msg)))
            self.events.put(("connected", relay))
        except Exception as exc:
            try:
                self.vpn.disconnect()
            except Exception:
                pass
            self.events.put(("operation_error", str(exc)))

    def disconnect(self) -> None:
        if self.operation_running or not self.vpn.connected:
            return
        self.operation_running = True
        self.status.set("Disconnecting gracefully and restoring Windows routes…")
        self._refresh_buttons()
        threading.Thread(target=self._disconnect_worker, daemon=True).start()

    def _disconnect_worker(self) -> None:
        try:
            self.vpn.disconnect()
            self.events.put(("disconnected",))
        except Exception as exc:
            self.events.put(("operation_error", str(exc)))

    def quick_swap(self) -> None:
        if self.operation_running:
            return
        candidates = [r for r in self.visible_relays if r.local_ping_ms is not None]
        if len(candidates) < 2:
            return
        active = self.vpn.relay if self.vpn.connected else None
        if active is None:
            next_relay = candidates[0]
            if self.selected in candidates:
                next_relay = candidates[(candidates.index(self.selected) + 1) % len(candidates)]
            self.selected = next_relay
            idx = self.visible_relays.index(next_relay)
            self.table.selection_set(str(idx)); self.table.focus(str(idx)); self.table.see(str(idx))
            self.status.set(f"Selected next candidate: {next_relay.country} — {next_relay.display_ping}. Not connected.")
            self._refresh_buttons()
            return
        next_relay = candidates[0] if active not in candidates else candidates[(candidates.index(active) + 1) % len(candidates)]
        if next_relay.ip == active.ip:
            return
        if not is_admin():
            messagebox.showerror("Administrator required", "Quick Swap needs RouteLab running as administrator. Disconnect, then relaunch RouteLab as administrator before connecting.")
            return
        self.operation_running = True
        self.status.set(f"Switching from {active.country} to {next_relay.country}…")
        self._refresh_buttons()
        threading.Thread(target=self._swap_worker, args=(active, next_relay), daemon=True).start()

    def _swap_worker(self, old: Relay, new: Relay) -> None:
        try:
            self.events.put(("operation_status", "Disconnecting the current relay first…"))
            self.vpn.disconnect()
        except Exception as exc:
            self.events.put(("operation_error", f"Could not safely disconnect the current relay. No swap was attempted.\n\n{exc}"))
            return
        try:
            self.vpn.connect(new, lambda msg: self.events.put(("operation_status", msg)))
            self.events.put(("swap_done", new))
            return
        except Exception as new_error:
            try:
                self.vpn.disconnect()
            except Exception:
                pass
            self.events.put(("operation_status", "New relay failed. Attempting to restore the previous relay…"))
            try:
                self.vpn.connect(old, lambda msg: self.events.put(("operation_status", "Restoring previous relay…")))
                self.events.put(("swap_restored", old))
            except Exception as restore_error:
                try:
                    self.vpn.disconnect()
                except Exception:
                    pass
                self.events.put(("swap_failed", f"New relay error:\n{new_error}\n\nPrevious relay restore error:\n{restore_error}"))

    def _on_close(self) -> None:
        if self.operation_running:
            if not messagebox.askyesno("RouteLab is busy", "A VPN operation is still running. Close RouteLab anyway?"):
                return
        if self.vpn.connected:
            if not messagebox.askyesno("Disconnect VPN?", "RouteLab is connected. Disconnect now and restore your normal network route before closing?"):
                return
            try:
                self.vpn.disconnect()
            except Exception as exc:
                messagebox.showerror("Disconnect failed", str(exc) + "\n\nRouteLab will remain open so you can retry.")
                return
        self.destroy()


def load_bootstrap(path: str) -> Optional[Relay]:
    import json
    file_path = Path(path)
    try:
        data = json.loads(file_path.read_text(encoding="utf-8"))
        file_path.unlink(missing_ok=True)
        return Relay(**data)
    except Exception:
        file_path.unlink(missing_ok=True)
        return None


if __name__ == "__main__":
    auto = None
    if len(sys.argv) >= 3 and sys.argv[1] == "--connect-on-start":
        auto = load_bootstrap(sys.argv[2])
    RouteLabApp(auto_connect=auto).mainloop()
