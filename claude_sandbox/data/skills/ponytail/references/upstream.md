---
type: Reference
description: The upstream repository and exact git ref that the vendored ponytail skills were copied from.
resource: https://github.com/DietrichGebert/ponytail/tree/ebd8654c2c627f721eb8f9c0d1bd4090a29f9e10/skills
tags: [skills, vendored, ponytail]
sources:
  - id: upstream
    resource: https://github.com/DietrichGebert/ponytail/tree/ebd8654c2c627f721eb8f9c0d1bd4090a29f9e10/skills
    title: DietrichGebert/ponytail at ebd8654, skills/
generated:
  by: "claude-code/claude-sonnet-5-5"
  at: "2026-12-08T06:26:20Z"
---

The skill directories next to this bundle are unmodified copies of the `skills/` directory of DietrichGebert/ponytail (MIT; see `../LICENSE`), taken at git commit `ebd8654c2c627f721eb8f9c0d1bd4090a29f9e10` on `main`.[^upstream]

Vendored (each is `<name>/SKILL.md`, copied byte for byte): `ponytail`, `ponytail-audit`, `ponytail-debt`, `ponytail-gain`, `ponytail-help`, `ponytail-review`.

Left out on purpose: `skills/plugin.json` and everything outside `skills/` upstream, including its Node-based installer and helpers. To update, re-copy the same paths from a newer commit, then change the ref here and in `../log.md`.

[^upstream]: Upstream repository at the pinned ref
