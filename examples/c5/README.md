# Reproduce the C5 example

From the repository root, use Python 3.12 and install the locked dependencies. The example was checked with Python 3.12.13 on Windows. The version lock also selects the CAD, meshing, and numerical libraries.

```powershell
uv sync --locked --python 3.12 --extra cad --extra cae --extra ui
uv run --no-sync python -m scripts.run_c5_example
```

The command runs M4–M8 with only `C5_gusseted_L_2p8` as the candidate and writes a new `runs/c5-example/`. It takes several minutes and requires no model server or CalculiX executable. Expect one screening candidate, 10 DFMEA modes, 94 linked requirements, and eight decks. Check `m8_cae/preflight_report.json` for their constraint checks. Mesh face numbering, hashes, counts, and numerical outputs can vary with the platform and library version.

Start the [Workbench](http://127.0.0.1:8876) with `uv run --no-sync python -m workbench.server` and choose the new demo run. From the shell, use `--out runs/c5-example-2` for a separate run. The default and sample output directories are ignored by Git.

## Optional CalculiX run

Put CalculiX `ccx` on `PATH` or set `CCX_BIN` to its executable. The observed C5 Windows runs used CalculiX 2.24. Example on PowerShell:

```powershell
$env:CCX_BIN = 'C:\path\to\ccx.exe'
uv run --no-sync python -m scripts.run_c5_example --out runs/c5-stiffness-example --solve DVP-04-STIFF-X
```

The optional solve uses the nominal exploratory deck. Its evidence JSON and available `.dat`, `.sta`, and `.frd` outputs are under `verification_evidence/`. Read the acceptance status and engineering validity in the JSON before interpreting the metrics. This example leaves engineering approval pending.

## Small parser fixture

[`working-load-synthetic.dat`](working-load-synthetic.dat) is a hand-authored CalculiX-style excerpt using representative C5 values. It contains one loaded displacement vector, a 72.67 MPa stress example, and a zero unload reading. It is suitable for a fast M9 parser test. Real C5's elastic model cannot predict permanent set, so a zero unload reading from that model remains **Not evaluated** as evidence for the 0.1 mm residual limit.

```powershell
uv run --no-sync python -m unittest tests.test_c5_example -v
```

See [the M9–M13 integration notes](../../docs/m9-m13-handoff.md) for the output files and evidence contract.
