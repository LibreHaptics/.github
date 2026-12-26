# Contributing to LibreHaptics Repositories

Thank you for contributing to the **LibreHaptics** organization.

Repositories with their own `CONTRIBUTING.md` (such as `LibreHaptics` and `LibreHaptics-Catalog`) add repository-specific rules on top of this default policy.

## Language Policy

Keep all code, comments, documentation, issue templates, commit messages, and Pull Request descriptions in **English**.

## Developer Certificate of Origin (DCO)

Every non-merge, non-bot commit in a Pull Request must include a `Signed-off-by:` trailer certifying the [Developer Certificate of Origin v1.1](https://developercertificate.org/):

```bash
git commit -s -m "fix: concise description"
```

If you forgot to sign off existing commits on your branch:

```bash
git rebase --signoff origin/main
git push --force-with-lease
```

## License Overview Across the Organization

Contributions follow an **Inbound = Outbound** policy under the license of the target repository (no CLA required):

- **`LibreHaptics` (Player, Relay, Creator):** `AGPL-3.0-only` with additional Section 7 terms in `NOTICE`.
- **`LibreHaptics-Docs`, `LibreHaptics-Catalog`, `.github`, `pc-CS2`, `pc-HL2VR`:** dual-licensed under `MIT OR Apache-2.0`.
- **`mod-BladeAndSorcery`, `mod-Minecraft`, `standalone-BeatSaber`, `standalone-GT2VR`:** `MIT`.
- **Open-source game ports (`standalone-CSVR`, `standalone-JKXR`, `pcvr-JKXRL`, `standalone-Lambda1VR`, `standalone-Doom3Quest`, `standalone-PreyVR`):** retain their upstream licenses (`GPL-2.0`, `GPL-3.0`, or `GPL-3.0` with id Software additional terms).

Never copy `AGPL-3.0-only` code from `LibreHaptics` into permissively licensed SDKs or game mods without explicit permission from all copyright holders.

## Clean-Room and Binary Policy

- **Never commit build artifacts or keystores** (`.apk`, `.aab`, `.dll`, `.exe`, `.so`, `.jar`, `.AppImage`, `.keystore`, `.jks`, `.p12`, `.pfx`). Publish binaries only via GitHub Releases with `.sha256` checksums.
- **Never commit copyrighted retail game files** or assets.
- **Never copy proprietary or source-available vendor SDK code** or decompiled game sources.

## Submitting a Community Mod to the Catalog

Third-party mods live in their author's own repository and are added via Pull Request to `LibreHaptics/LibreHaptics-Catalog`. See [`LibreHaptics-Catalog/CONTRIBUTING.md`](https://github.com/LibreHaptics/LibreHaptics-Catalog/blob/main/CONTRIBUTING.md) for the required pinned format (`tag`, `commit`, `sha256`) and license rules.

## Security Issues

For security vulnerabilities or actively harmful catalog mods, follow [`SECURITY.md`](SECURITY.md) instead of filing a public issue.
