# RouteLab — Self-contained Windows package

RouteLab discovers public VPN Gate relays and manages a VPN connection from one application.

## End-user experience

- Users download and install **one RouteLab setup package**.
- The setup package contains the OpenVPN Community runtime MSI. It installs only the command-line engine, OpenSSL runtime, and signed TAP-Windows6 driver silently as RouteLab components. The separate OpenVPN GUI and its auto-start feature are excluded; users only open RouteLab.
- Windows requests administrator approval because a network driver and VPN routes require elevated privileges.
- RouteLab uses the installed engine internally for Connect, Disconnect, and Quick Swap.

The bundled runtime is OpenVPN Community 2.7.10 (64-bit). The package is currently x64/AMD64 only. ARM64 and 32-bit builds need their matching official MSI and separate build outputs.

## Build the single installer (Windows 10/11 x64)

Build prerequisites for the developer only:

- Python 3.10 or newer
- PowerShell 5.1 or newer
- Internet access to the official OpenVPN and Inno Setup download hosts

The build script automatically downloads the official signed Inno Setup 6.7.4 installer and extracts a portable compiler copy into `vendor\InnoSetup-6.7.4`. It reuses an existing Inno Setup 6 or 7 compiler if one is already installed. No manual Inno Setup installation or PATH configuration is required.

Open PowerShell in this folder and run. The build script prefers the Windows `py -3` launcher and falls back to `python.exe`, so either installation style is supported:

```powershell
Set-ExecutionPolicy -Scope Process Bypass
.\build_windows.ps1
```

The script:

1. Detects Python 3.10+ and builds with that same interpreter.
2. Reuses an installed Inno Setup compiler or downloads and signature-verifies the official Inno Setup 6.7.4 installer, then extracts its portable compiler under `vendor/`.
3. Downloads the official OpenVPN Community 2.7.10 x64 MSI and matching OpenVPN source archive from OpenVPN's official release host.
4. Verifies the OpenVPN MSI's Authenticode signature before bundling it.
5. Builds RouteLab as a one-file Windows executable with PyInstaller.
6. Compiles `installer/RouteLab.iss` into `dist/RouteLab-Setup-x64.exe`.
7. Embeds the OpenVPN MSI and source archive in the one RouteLab setup package.

End users do **not** need Python, PyInstaller, Inno Setup, OpenVPN downloads, or a separate VPN GUI installation.

## Connection behavior

- RouteLab starts the bundled OpenVPN command-line engine directly; the OpenVPN GUI and background service features are not selected by the bundled MSI install.
- VPN Gate profiles are sanitized before use. Scripts, plugins, external includes, and executable hooks are rejected.
- `disable-dco` is added to use the bundled TAP fallback, improving compatibility with older VPN Gate profile ciphers/options.
- Connect, Disconnect, and Quick Swap require administrator privileges. Quick Swap disconnects the old tunnel first and attempts rollback if the new relay fails.
- The OpenVPN management interface listens only on localhost and uses a random per-session password.

## Important limitations

- The VPN Gate volunteer relays are not gaming-optimized and may be unstable or log traffic. Do not use them for sensitive activity.
- VPN Gate profiles may route all internet traffic, not just Valorant. Game-only routing is not implemented.
- ICMP ping is not Valorant ping. Test the actual game.
- The package installs the VPN engine and TAP driver as bundled RouteLab components. This is not a portable/no-install driver: Windows must register the signed kernel driver, and UAC is required.
- The current development environment is not Windows, so the final installer cannot be compiled or live-tested here. Run the build script on a Windows machine with internet access; it bootstraps the compiler automatically. Do not distribute the resulting installer until it has been tested on a clean Windows 10/11 x64 VM and its third-party licensing/source obligations have been reviewed.

## Third-party components and source

- OpenVPN Community 2.7.10: https://github.com/OpenVPN/openvpn (GPLv2)
- OpenVPN Windows build/packaging: https://github.com/OpenVPN/openvpn-build
- OpenVPN DCO Windows driver: https://github.com/OpenVPN/ovpn-dco-win
- TAP-Windows6 driver: https://github.com/OpenVPN/tap-windows6
- The matching OpenVPN source archive is included in the installed `licenses/source` directory by the setup package. Driver source and build metadata must also be made available for any public redistribution of the bundled driver binaries; review the corresponding upstream repositories and license files before publishing.
- GPL-2.0 license text is included in `licenses/GPL-2.0.txt`.

Official runtime download page: https://community.openvpn.net/Downloads
