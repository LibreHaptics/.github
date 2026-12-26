# Security Policy

Thank you for helping keep **LibreHaptics** and its community safe.

## Reporting a Vulnerability

Please do **not** open a public GitHub issue for active security vulnerabilities, leaked credentials, or actively exploited malicious mods.

Instead, report the issue privately using **GitHub Private Vulnerability Reporting** on the affected repository:

1. Open the affected repository under `https://github.com/LibreHaptics/<repo>`.
2. Go to **Security** -> **Advisories** -> **Report a vulnerability**.
3. Include reproduction steps, affected version or commit, impact assessment, and any relevant logs.

Maintainers aim to acknowledge private reports within **72 hours** and coordinate a fix or mitigation promptly.

## Scope

- **Core Applications:** `LibreHaptics` (Player Lite for Meta Quest, Player Desktop for Linux and Windows, Android Relay, and Creator tools)
- **Catalog Infrastructure:** `LibreHaptics-Catalog` and its catalog generation and sync workflows
- **Organization CI:** `LibreHaptics/.github` reusable workflows and actions
- **Official Mods:** Repositories maintained directly under the `LibreHaptics` GitHub organization
- **Community Mods in Catalog:** Third-party repositories listed under `communityRepositories` in `LibreHaptics-Catalog`

## Reporting Suspicious or Infringing Catalog Mods

If you discover a mod listed in `LibreHaptics-Catalog` that exhibits:

- tampered or mismatched release binaries,
- unexpected network traffic, credential access, or malicious behavior,
- bundled copyrighted game assets, retail DLLs, or proprietary vendor SDK code,
- package ID impersonation (for example `org.librehaptics.*` or `com.bhaptics.*`),

please report it immediately:

- **Active security threat or malware:** use Private Vulnerability Reporting on `LibreHaptics/LibreHaptics-Catalog`.
- **Broken install, metadata error, or license/copyright concern:** open an issue using the **Report a Mod** template in `LibreHaptics/LibreHaptics-Catalog` (inherited from `LibreHaptics/.github`).

When a report is verified, maintainers can disable or remove the affected `sources.json` entry immediately so it is dropped from the published catalog feeds on the next sync.

## Hardware and EMS Safety

LibreHaptics can drive haptic and Electrical Muscle Stimulation (EMS) hardware. Do not use EMS if you have a pacemaker, implanted medical device, heart condition, epilepsy, or other medical contraindications, and always follow your device manufacturer's safety guidelines. Security reports regarding EMS safety limits (`SafetyGuard`, emergency stop, or timeout logic) are treated as high priority.
