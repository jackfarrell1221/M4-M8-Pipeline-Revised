# M9–M13 contributor handoff

Use the [C5 reproduction guide](../examples/c5/README.md) to create a run locally. The C5 example targets the rear-inboard foot and uses the supplied Rev B demonstrator requirements. C5's nominal 2.8 mm CAD provides a common test input. M4–M8 generate preparation and screening outputs. Installed-seat verification and engineering releases are open.

## Read from one run directory

| File | What downstream modules can rely on |
| --- | --- |
| `run_manifest.json` | Run identity, selected concept, source input and artifact SHA-256 hashes, automated checks, and engineer gate records. `COMPLETED` means the pipeline finished. |
| `m4_concepts/m4_summary.json`, `<concept>_metadata.json`, `<concept>.step` | Named parameters, mass in g, envelope in mm, DFM results, tagged regions, and solid geometry. Region selectors describe the saved CAD and should be resolved against the matching STEP. |
| `m5_screening/screening_result.json` | Weighted ranking, gate values and margins, model method, mesh sensitivity, selected concept and rationale. C5's single-foot comparison crossed the screening frequency limit. |
| `m6_dfmea/<concept>_dfmea.json` and optional `<concept>_reviews.json` | Failure mode IDs, linked requirements, prevention and detection controls, and proposed special characteristics. Use the latest review revision when present. Demo ratings and Action Priority suggestions are provisional. |
| `m7_dvp/dvp_package.json` and `rtm_v1.sdoc` | The JSON is the machine-readable contract. Look up `dvp_id`, `load_case_id`, `req_ids`, `acceptance_checks`, and `rtm_links`. The RTM links requirements to activities. Linked screening cases carry supporting evidence. |
| `m8_cae/mesh_report.json`, `preflight_report.json`, and `<concept>_<load_case_id>.inp` | C3D10 mesh quality, constraint checks, and solver decks. Keep `<concept>_mesh.inp` and `<concept>_sets.inp` beside the decks. Preflight applies to the recorded file hashes. |
| `verification_evidence/<evidence_id>.json` and optional raw outputs | Activity and requirement IDs, model and plan hashes, solver completion, available checks, and engineering validity. Use the optional solve command to generate a local example. |

Keep each downstream output tied to its source run, selected concept and source artifact hashes. Use run-relative paths for outputs and preserve requirement identifiers. Keep units explicit in result fields. C5's deck uses mm, N and MPa. Raw solver outputs and regenerated run folders belong outside regular Git. The tracked [synthetic DAT excerpt](../examples/c5/working-load-synthetic.dat) is for parser tests.

## M9 · Solve and assess

Use the M7 activity definitions and M8 decks to produce a case report with solver status, measured values, units, limits and criterion outcomes. Start with the existing `ccx_runner` and M7 evidence interfaces. Keep solver completion, numerical checks, and engineering verification distinct. Missing output remains unevaluated. For working load, an elastic-only unload reading is visible but cannot establish permanent set. A single-foot modal or crash-sizing result is screening evidence.

## M10 · Parameter studies and optimisation

Use the C5 parameter set, M5 screening gates, M8 rebuild path and M9 case reports. Start with a small, repeatable sweep through supported geometry parameters. Give each variant a separate run and retain the parameter vector, mesh and outcome hashes. Report failed geometry, failed checks and missing evidence for each trial. Use approved requirements as optimisation constraints and identify exploratory metrics in the comparison.

## M11 · Sheet-metal manufacturability

Use the selected STEP, M4 DFM findings and the supplied rules as the first input set. Start by mapping each geometry check to a rule or requirement and recording the measurement and limit. Real-tooling feasibility, strip layout, springback, and a production flat pattern need the shop capability and process data. Track checks requiring those inputs as open.

## M12 · Assembly and joining

Use C5's tagged floor and track interfaces, M6 joint-related failure modes, and the M7 verification plan. Start with an interface and fastener register that maps tags to the requirement and source. Actual floor and track mating geometry, fastener stack, weld-nut attachment, friction and preload need reviewed inputs. Preserve open assembly and tool-access findings until the supporting evidence is available.

## M13 · Tolerancing and drawing preparation

Use the selected geometry, the datum and tolerance requirements, and the downstream M11/M12 findings. Start with a draft datum, dimension and special-characteristic register. The provisional locator and slot positions for C5 require the mating drawing. A controlled drawing and tolerance stack need verified interfaces and engineer approval.
