# VAIPER Project 1 · Seat riser bracket workbench

VAIPER takes the **rear-inboard driver-seat riser foot** in `SRB-REQ-001` Rev B from bracket requirements to a meshed CAE input package. The foot connects the seat track to the floor. In the demonstrator’s layout, the buckle is mounted on the inboard track, so the rear-inboard foot carries the governing belt-anchorage load. LC4 uses an estimated **13 kN** for initial sizing. Each concept is checked against the configured sheet-metal rules and the **300 g per foot** target.

The companion documents are *VAIPER Project 1: AI-led Seat Bracket Demonstrator – Pipeline Modules* and *Driver Seat Riser Bracket – Requirements Specification*. The runnable requirements are in [`inputs/srb_req_001.json`](inputs/srb_req_001.json).

Contributors can start with the [reproducible C5 example](examples/c5/README.md) and the [M9–M13 handoff](docs/m9-m13-handoff.md). The example regenerates CAD, the DVP and RTM, and all eight C5 CalculiX decks from the tracked inputs.

## Start locally

From the repository root, install the locked dependencies with [uv](https://docs.astral.sh/uv/) and Python 3.12 or later.

```powershell
uv sync --locked --extra cad --extra cae --extra ui
uv run --no-sync python -m workbench.server
```

Open [VAIPER Workbench](http://127.0.0.1:8876). Choose **Demo run** or **Engineer gates** in the header, then select **Run M4–M8**. At M5, a gated run lets the engineer choose the concept that feeds M6 and M8. **Needs changes** records the feedback and holds the run. **End run at this gate** preserves the completed outputs and allows a new revision.

Choose a concept in **Dimensions**. Orbit its STEP-derived geometry, use **Camera** for standard views, or switch to **Load path**. Move a slider or ask **Assistant** to `raise height to 62 mm`, inspect the draft, and select **Run M4–M8**. The workbench runs the pipeline in a new folder linked to the source run. If M5 selects a different concept after re-screening, the risk and CAE outputs follow that selection.

The command-line demo and original Streamlit interface are also available.

```powershell
uv run --no-sync python orchestrator.py
uv run --no-sync streamlit run app.py
uv run --no-sync python -m unittest discover -s tests -v
```

### Assistant

**Assistant** reads the selected run’s parameters, M4 findings, M5 screening, DFMEA, test plan, mesh report, and saved solver activity. Explicit dimension edits populate the sliders and trigger a local CAD preview.

On the configured Windows workstation, `./Start-VAIPER.ps1` brings up the workbench and the local Qwen2.5 model. The portable llama.cpp runtime and model weights are installed separately under `runs/local-llm/`. With another OpenAI-compatible local endpoint, point the workbench at that service.

```powershell
$env:VAIPER_LLM_PROVIDER = 'local'
$env:VAIPER_LLM_BASE_URL = 'http://127.0.0.1:8899/v1'
$env:VAIPER_LLM_MODEL = 'vaiper-local'
uv run --no-sync python -m workbench.server
```

Set `VAIPER_LLM_API_KEY` if the local endpoint requires a bearer token.

Alternatively use the default local Ollama connection and set `VAIPER_LLM_MODEL` to an installed model. To use OpenRouter as in the TE workbench, set `VAIPER_LLM_PROVIDER=openrouter`, `VAIPER_LLM_MODEL` to the desired model ID and `OPENROUTER_API_KEY` in the server environment. OpenRouter receives the current chat and the relevant run context. The chat labels its rules fallback when the model cannot respond.

**Bracket results** shows the CAD dimensions, mass, and manufacturability. Expand **Tagged interfaces** to highlight a feature in the preview. **Register outline** captures a comparison outline for the current concept. Use **Design → M7 Verification** to search the RTM by requirement or activity ID, and **Physics** for constraint preflight, solver results, and deck downloads. Press **Escape** to close a panel and return focus to its opener.

## How the stages fit together

```mermaid
flowchart TD
    SPEC["SRB-REQ-001 Rev B"] --> M4["M4 · Generate bracket concepts"]
    M4 -->|"STEP models and DFM findings"| M5["M5 · Screen and select"]
    M5 -->|"Selected concept"| M6["M6 · Draft the DFMEA"]
    M6 -->|"Risk controls and detection tests"| M7["M7 · Build the verification plan"]
    M7 -->|"CAE load cases"| M8["M8 · Prepare solver inputs"]
    M5 -->|"Selected CAD and interface tags"| M8
    M8 -->|"Mesh, node sets and decks"| M9["M9 · Solve and assess"]
```

| Stage | What it takes in | What it does | What to inspect before proceeding |
| --- | --- | --- | --- |
| **M4 · Requirements to CAD** | [Bracket specification](inputs/srb_req_001.json), including LC4, envelope and DFM rules | Runs a 2D SIMP load-path study and builds five parametric STEP candidates across four templates. Checks geometry against configured DFM rules and attaches interface selectors. | Check the model, dimensions, mass, tool access and flagged DFM rules. STEP and selector metadata live in `m4_concepts/`. |
| **M5 · Screen and select** | M4 candidates and DFM findings, plus the structural proxy | Ranks concepts using mass, DFM, stress, stiffness and first-mode estimates. The gated run carries the engineer’s selection forward. | Review the trade-offs and record the reason for any override. See `m5_screening/screening_result.json`. |
| **M6 · Draft the DFMEA** | Selected concept and bracket requirements | Drafts failure modes, effects, causes, prevention and detection controls. Flags proposed special characteristics and links risks to verification cases. | Open **Design → M6 DFMEA → Review** for an individual mode. Record ratings, actions, ownership, due dates and related M7 evidence. Review history is saved alongside the draft under `m6_dfmea/`. |
| **M7 · Plan verification** | Requirements, configured load cases and DFMEA detection links | Produces eight single-foot CAE cases, six physical test plans, additional verification activities, and a 94-requirement traceability matrix (RTM). | Check fixtures, load application, acceptance criteria and requirement coverage. See `m7_dvp/dvp_package.json` and `rtm_v1.sdoc`. |
| **M8 · Prepare the CAE model** | Selected STEP and interface tags, M7 CAE cases and the [CAE SOP](inputs/cae_sop.yaml) | Uses Gmsh to produce a C3D10 mesh and node sets, checks configured mesh limits, and writes one CalculiX deck per CAE case. | Review mesh metrics, interface sets and any SOP deviations. Keep the `_mesh.inp` and `_sets.inp` includes beside each exported deck. See `m8_cae/`. |

## Stage internals

### M4 · Generate and check bracket concepts

```mermaid
flowchart TD
    S["Rear-inboard dimensions and LC4 sizing load"] --> G["Discretize the X–Z design area"]
    S --> T["Instantiate five parameter sets across four templates"]
    G --> E["Solve plane-stress displacements"]
    E --> D["Filter sensitivities and update material densities"]
    D --> Q{"SIMP iteration budget reached?"}
    Q -->|"No"| E
    Q -->|"Yes"| P["Write the load-path PNG"]
    T --> C["Build and fillet sheet-metal sections with holes and slots"]
    C --> M["Measure mass and envelope and attach interface tags"]
    M --> F{"Configured DFM checks pass?"}
    F -->|"Yes"| O["Export STEP and add the DFM result to the M5 input"]
    F -->|"No"| W["Export with violations for M5 screening"]
    P --> O
```

Changing a slider or asking the assistant for an explicit dimension change regenerates the active concept and its DFM report as a draft. **Solve** creates a linked run with that draft among the candidates. The 2D topology result is a reference image. The CAD geometry comes from the parametric templates.

### M5 · Screen, rank, and select

```mermaid
flowchart TD
    A["Read M4 artifacts and DFM results"] --> B["Screen working-load stress, stiffness, and first mode"]
    A --> C["Score DFM, mass, and structure"]
    B --> C
    C --> E{"All screening gates clear?"}
    E -->|"Yes"| F["Rank eligible concepts by score"]
    E -->|"No"| H["Flag failed gates or show missing results"]
    F --> R["Recommend the highest eligible concept"]
    H --> J
    R --> J{"Run mode"}
    J -->|"Demo"| K["Carry forward the recommendation"]
    J -->|"Engineer gates"| L["Record selected concept and override rationale"]
    K --> M["Send selected concept to M6 and its STEP and tags to M8"]
    L --> M
```

The built-in coarse C3D10 model screens working-load stress, stiffness and the single-foot first mode. The weights are 25% DFM, 31.25% mass and 43.75% structure. Eligibility takes precedence over score. The matrix shows each check and its margin. M5 uses unrounded values for decisions and compares a 3.6 mm target mesh with the 4.0 mm baseline when a structural result is within 5% of its limit and the other checks are passing or similarly close. The comparison flags outcome changes for review. The baseline still determines eligibility and ranking. Skipped structural analyses have no score. A demo run stops before M6 if no concept is eligible. An engineer can record an override and rationale in a gated run.

### M6 · Turn design risks into verification hooks

Open a failure mode’s review to see provisional 1–10 severity, occurrence and detection ratings and the reasoning behind them. These project-specific starting estimates use the draft effects and controls. A complete set of ratings produces a demo priority suggestion. Engineers can change every rating and enter their own Action Priority and its approved lookup reference. Choose **Draft** for work in progress and **Engineer reviewed** after reviewing all three ratings. Evidence becomes linkable once M7 has a matching saved record. The review keeps a revision history and the original generated DFMEA draft.

```mermaid
flowchart TD
    C["Read selected concept ID and sheet thickness"] --> T["Instantiate the seat-bracket DFMEA rows"]
    T --> X["Bind functions to requirement IDs"]
    X --> F["Describe failure mode, effect, and cause"]
    F --> P["Attach prevention and detection controls"]
    P --> S["Mark safety or fit/function characteristics"]
    S --> R{"All three S/O/D ratings supplied?"}
    R -->|"No"| W["Mark Action Priority pending review"]
    R -->|"Yes"| H["Assign Action Priority using the repository helper"]
    W --> E["Export DFMEA JSON and CSV"]
    H --> E
    E --> V["Hand linked DVP IDs and requirement IDs to M7"]
```

The default generator leaves occurrence and detection pending. The workbench exposes draft rows, their evidence links, and the gate decision. The original Streamlit interface provides the rating editor for the CLI demo run.

### M7 · Assemble verification cases and their traceability

```mermaid
flowchart TD
    R["Load the requirement document ID"] --> C["Build eight single-foot CAE cases"]
    R --> P["Plan rig and external verification activities"]
    C --> D["Attach fixture tags, load vectors, and acceptance criteria"]
    P --> I["Attach sample counts, instrumentation, and acceptance criteria"]
    D --> L["Index requirements by linked DVP ID"]
    I --> L
    F["Read linked DVP and requirement IDs from M6"] --> L
    L --> E["Write DVP JSON and StrictDoc RTM"]
    E --> N["Hand CAE cases to M8"]
```

The RTM uses SRB-REQ-001 Rev B sections 4–14 for requirement IDs and section 15 for verification intent. The pipeline PDF defines module responsibilities and the demonstrator boundary. The catalog excludes the two commercial requirements from the active project, and retains the mass and nesting requirements. Each active requirement has a planned route. Test execution, evidence and approvals are still pending. M7 rejects unknown requirement IDs and broken DFMEA detection links.

| Area | Current implementation | Evidence still needed |
| --- | --- | --- |
| M4 CAD and DFM | Parameterized rear-inboard foot, nominal CAD mass and envelope, partial sheet-metal and tool access checks | OEM interface STEP and vehicle datums, full KOZ sweep, complete stamped geometry and locator features, weld nut and finish mass, bend relief, 3D nutrunner path and toolmaker review |
| M5 ranking | Working-load stress, directional stiffness and single-foot modal proxy | Multi-case coarse CAE and correlated seat and fixture stiffness |
| M6 DFMEA | Requirements-based risk draft with links to actual DVP activities | Workshop ratings and concept-specific causes, process risk review and partner lessons learned |
| LC1/2 and LC7 | Rev B section 5 rigid-body reactions from A5, used in static single-foot decks | Both seat positions, correct vehicle axes, pulse and track-lock behaviour, and fracture and retention evidence |
| LC3 and A14 misuse | Seat-back R-point moment and cushion/seat-back actuator loads routed to system verification | OEM fixture and seat geometry to resolve load reactions and measure residual set |
| LC4 | 13 kN sizing estimate at an assumed 45° for the rear-inboard foot | Confirm A4, actual load vector and seat inertia, current standard amendments, fixture and bolt/weld/contact behaviour |
| LC5 and LC6 | Traced to external vehicle verification | Vehicle CAE and tests under the applicable approval and robustness protocols |
| M8 | Repeatable mesh and deck build with tagged regions | Validated material to failure, minimum tolerance gauge, modelled and correlated joints, mesh convergence, and match to the actual test fixture |

Rev B section 15 lists 19 outline activities. Its outline groups several requirements under PPAP and omits direct routes for several individual requirements. The generated plan retains the outline's intent and adds explicit routes for those gaps. LC3 is listed under linear FEA in the outline. The repository routes it to the installed seat because the R-point moment cannot be transferred to one foot without the seat model. The Amd. 2 citation in the LC4 source row supplies the draft load basis. The applicable IS 15139 amendment and test setup remain under SRB-REG-007 review before release.

### M8 · Mesh, check, and write per-case inputs

`DVP-04-WORK` verification requires a reviewed assembly built with the minimum sheet thickness, approved coupon data, and the installed bolt, weld-nut, and fixture definitions. The saved demonstrator deck uses nominal CAD and idealized couplings. Use the **Working-load verification** card in M8 or check the engineering inputs from the project root.

```powershell
.\.venv\Scripts\python.exe -m modules.m8_cae_prep.working_load runs/your-run-id
```

Record the approved input values and references in `inputs/cae_sop.yaml`. Once the thickness basis is available, add `--export-cad <folder>` to export a lower-gauge bracket for the assembly. Check its mounting datums against the fixture CAD before meshing.

Save the reviewed main deck as `m8_cae/working_load_assembly/working_load.inp` inside the saved run. Put its includes beside the deck. Use three static steps for preload seating, the 250 N downward working load, and unloading while retaining the installed clamp. Request displacement output with `*NODE PRINT` on the same single track node in `NSET_TRACK_SEATED_REF`, `NSET_TRACK_REF`, and `NSET_TRACK_UNLOAD_REF` in those steps. Apply the working force to that node and request bracket stress output in the working-load step. The Workbench calculates residual set from the seated baseline.

In **Physics → Working-load verification**, enter the engineer and review reference and register the assembly. The review records the input hashes and is invalidated by changes to the deck, includes, SOP, or DVP. Under **Run CalculiX**, choose the working-load case with the exploratory option clear. Review the numerical result and record the two analysis criteria and physical rig evidence in M7 before requesting sign-off for `SRB-PER-001`. **M7 → Working-load rig test** provides the draft data sheet.

**M4 → Concepts** shows the locating-feature status for `SRB-INT-008`. The gusseted L can export a separate provisional STEP with the specified locator and slot sizes. Use the mating drawing to confirm their positions and orientation before revising the engineering model.

```mermaid
flowchart TD
    A["Load selected STEP, interface tags, and CAE SOP"] --> B["Import the solid into Gmsh"]
    B --> C["Refine near tagged holes and slots and generate C3D10 tets"]
    C --> D["Map tagged surface nodes into CalculiX sets"]
    D --> E{"Mesh metrics and required connection sets clear?"}
    E -->|"Yes"| F["Record configured SOP pass"]
    E -->|"No"| H["Record and explain mesh or set deviations"]
    F --> J["Write common mesh and node-set includes"]
    H --> J
    J --> K["Add material, bolt couplings, and constraints"]
    L["Read M7 CAE analysis types and force vectors"] --> M["Write a static, nonlinear, or modal deck per case"]
    K --> M
    M --> N["Export decks and mesh report for M9"]
```

Minimum SICN and inverse gamma are the mesh quality measures used here. The report records the configured checks, including the required connection sets. A failed mesh check stays visible in the gate summary. All deck exports share the same mesh and node-set include files.

## Read a baseline run

1. **M4** generates five concepts for the same rear-inboard foot. The heavy hat variant flags a hole-to-bend violation.
2. **M5** ranks the concepts using DFM, mass and structural estimates.
3. **M6 → M7** produces the selected bracket’s risk draft and traces the verification plan back to requirements such as `SRB-SAF-003`.
4. **M8** produces eight solver decks. The workbench displays the mesh report and provides the two include files used by the decks.

Workbench runs are stored in `runs/run-*/`. The CLI demo writes to `runs/full_m4_m8_demo/`. Audit entries are in `ai_log.jsonl`, named workbench decisions are in `engineer_reviews.json`, and the orchestrator’s gate summary is in `gate_approvals.json` after a full run. The command-line demo records automatic demo gates.

### Record verification evidence

Use **View criteria** beside a requirement in M7 to see each check's limit, result, status, and supporting record. Solver checks and physical rig checks appear separately. A physical report can target a single criterion. Requirement closure still uses a reviewed whole-activity report.

Open **Design → M7 → Record a verification report** on a completed run. Pick the planned activity and requirement, enter the report reference, measured result, and applicable limit, and save the outcome. Add the report URL if available. A passing activity remains **Evaluated** at requirement level until a reviewer explicitly confirms the evidence covers the whole requirement. A current failure takes precedence over a pass.

Use **Physics → Run CalculiX** to queue a saved case or all saved cases. The queue shows each case’s solver status, elapsed time, log, and linked RTM status. **Cancel queue** stops the active case and leaves the remaining cases pending for **Resume unfinished cases**. Resume keeps finished cases and requires the same plan and model inputs. The run preserves evidence, input hashes, and available CalculiX output files.

In **M7 → Requirements traceability**, exploratory results from the current model stay **Evaluated**. If the deck, mesh, or node sets change, the previous solve remains in history as **Earlier model** and affected solver criteria show **Rerun needed** until there is current evidence. Records linked to an earlier version of the DVP remain visible with an **Earlier plan** label.

**Physics → CalculiX constraint preflight** lists a pass or fail for every planned deck. It checks include and node references, floor grounding, track freedom, conflicting boundary conditions, overlapping rigid or equation dependencies, and loads applied to constrained DOFs. Workbench repeats the relevant check before starting CalculiX and blocks a failed deck. The downloadable report records input hashes at check time. Stability, convergence, and fixture validity still require separate review.

The Workbench marks a saved preflight result **Recheck needed** if any deck or include it checked has changed. In M7, the single-foot modal and static crash-sizing decks are labeled **Screening only**. Use the linked installed-system or physical verification activity for requirement sign-off.

## Analysis boundary

M5 reports coarse structural screening estimates. M8 checks the configured mesh and connection-set criteria and prepares solver inputs. **M9 owns solver execution, result interpretation and pass/fail against the verification criteria.** Vehicle approval, physical validation and production release are outside this implementation. The demo uses sizing assumptions, nominal CAD gauge and idealized bolt couplings. Nonlinear decks omit plasticity until measured coupon data is supplied.

CalculiX is optional for deck generation. With a local `ccx` on `PATH` or `CCX_BIN` set, the original Streamlit interface can attempt a deck solve. Ollama is optional. Without it, supported dimension instructions and screening explanations use deterministic fallbacks.

## Where to make changes

| What to change | Where |
| --- | --- |
| Requirements, material targets, or CAE SOP | `inputs/` |
| Parametric templates and checks | `modules/m4_concepts/` |
| Screening, risk draft, test plan and solver decks | `modules/m5_screening/` through `modules/m8_cae_prep/` |
| Shared data contracts | `schemas/pipeline.py` |
| Stage ordering and workbench | `orchestrator.py` and `workbench/` |

