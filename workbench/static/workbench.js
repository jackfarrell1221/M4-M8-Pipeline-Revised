import { createViewer } from "./viewer.js";

const STAGES = {
  M4: ["Concept design", "Concepts"],
  M5: ["Concept screening", "Screening"],
  M6: ["Design risk · DFMEA", "DFMEA"],
  M7: ["Verification plan and evidence", "Verification"],
  M8: ["CAE preparation and results", "CAE"],
  audit: ["Run log & exports", "Logs & exports"],
};
const LABELS = {
  thickness_mm: "Sheet thickness", height_mm: "Riser height", base_length_mm: "Base length",
  base_width_mm: "Base width", top_flange_length_mm: "Top flange length",
  side_flange_height_mm: "Side flange height", inside_bend_radius_mm: "Inside bend radius",
  rib_depth_mm: "Rib depth", rib_width_mm: "Rib width",
};
const TEMPLATE_FIELDS = {
  hat_with_rib: ["rib_depth_mm", "rib_width_mm"],
  gusseted_L: ["side_flange_height_mm"],
};
const TITLE = {
  hat_with_rib: "Ribbed hat", flanged_L: "Flanged L", u_channel: "U-channel", gusseted_L: "Gusseted L",
};
const $ = id => document.getElementById(id);
const escapeHtml = value => String(value ?? "-").replace(/[&<>"']/g, char => ({
  "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
})[char]);
const enc = encodeURIComponent;
const fmt = (value, digits = 2) => value == null ? "-" : Number(value).toLocaleString(undefined, {
  maximumFractionDigits: digits,
});
const day = value => value ? new Date(value).toLocaleString(undefined, { dateStyle: "short", timeStyle: "short" }) : "";
const badge = (text, kind = "") => '<span class="pill ' + kind + '">' + escapeHtml(text) + "</span>";
const row = values => "<tr>" + values.map(value => "<td>" + value + "</td>").join("") + "</tr>";
const table = (headings, rows) => '<div class="table-wrap" tabindex="0" role="region" aria-label="' +
  escapeHtml(headings[0] + " table") + '"><table><thead><tr>' +
  headings.map(h => "<th scope=\"col\">" + escapeHtml(h) + "</th>").join("") +
  "</tr></thead><tbody>" + rows.join("") + "</tbody></table></div>";
const list = values => "<ul>" + values.map(value => "<li>" + escapeHtml(value) + "</li>").join("") + "</ul>";
const card = (title, html) => '<article class="card"><h2>' + escapeHtml(title) + "</h2>" + html + "</article>";
const disclosure = (id, title, html, summary = "") => '<details class="card" data-section="' + id +
  '"><summary>' + escapeHtml(title) + summary + "</summary>" + html + "</details>";
const metric = (label, value) => '<div class="metric"><small>' + escapeHtml(label) +
  "</small><strong>" + escapeHtml(value) + "</strong></div>";
const conceptId = item => item.artifact.parameters.concept_id;
const conceptLabel = item => TITLE[item.artifact.parameters.template_name] + " · " + fmt(item.artifact.parameters.thickness_mm) + " mm";

const RANGES = {
  thickness_mm:[2,3.2,.05], height_mm:[15,100,.5], base_length_mm:[55,140,.5], base_width_mm:[25,90,.5],
  top_flange_length_mm:[10,70,.5], inside_bend_radius_mm:[1,10,.1], side_flange_height_mm:[0,60,.5],
  rib_depth_mm:[0,15,.5], rib_width_mm:[0,25,.5],
};
const CORE = ["thickness_mm","height_mm","base_length_mm","base_width_mm"];
const state = {stage:"M4", display:"cad", runs:[], data:null, run:"", concept:"", camera:"iso", draft:{}, drawer:false};
let viewer, viewKey="", generation=0, busy=false, syncing=false, coreKey="", metricsKey="";
let noticeSource = "", drawerKey = "", drawerTrigger = "", nextPoll = 0, drawerPending = false;
let rtmQuery = "", rtmStatus = "", rtmShowAll = false;
let preview, timer, version=0, pending=false, previewError="", blueprint="", feature="";
const hasDraft = () => Object.keys(state.draft).length > 0;
const locked = () => state.runs.some(run => ["running","awaiting_review"].includes(run.status));
const currentConcept = () => state.data?.concepts.find(item => conceptId(item) === state.concept);
const lastReview = stage => state.data?.reviews[stage]?.at(-1);
const stageAudit = stage => state.data?.audit.find(entry => entry.module_id === stage);
const base = () => "/api/runs/" + enc(state.run);
const fileUrl = file => base() + "/files/" + file.split("/").map(enc).join("/");
function link(file, label) {
  return '<a class="button" href="' + fileUrl(file) + '">' + escapeHtml(label || file.split("/").at(-1)) + "</a>";
}
function fileLinks(predicate) {
  return '<div class="export-grid">' + state.data.files.filter(predicate).map(file => link(file)).join("") + "</div>";
}
async function api(route, body) {
  const options = body ? { method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify(body) } : {};
  const response = await fetch(route, options);
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "Request failed.");
  return data;
}
function message(text="", source="action") {
  noticeSource = text ? source : "";
  $("message").textContent = text;
  $("message").hidden = !text;
}
function pressed(key, value) {
  document.querySelectorAll("[data-"+key+"]").forEach(button =>
    button.setAttribute("aria-pressed", button.dataset[key] === value));
}
function controls() {
  const options = state.runs.map(run => {
    const label = run.id === "full_m4_m8_demo" ? "Baseline demo" :
      (run.parent ? "Revision" : run.gated ? "Gated run" : "Demo run") + " · " + day(run.created_at);
    return '<option value="' + escapeHtml(run.id) + '">' + escapeHtml(label) + "</option>";
  }).join("");
  if ($("run-select").innerHTML !== options) $("run-select").innerHTML = options;
  $("run-select").value = state.run;
  $("run-select").disabled = !state.runs.length;
  $("run-new").disabled = busy || locked() || pending || Boolean(previewError);
  $("run-new").title = hasDraft() ? "Run M4–M8 on this draft" : "Run the M4–M8 baseline";
  $("register").disabled = !currentConcept() || pending || Boolean(previewError);
}
function renderCanvas() {
  const item = currentConcept();
  $("viewport-label").textContent = item ? conceptId(item) : "";
  $("cad-canvas").hidden = state.display !== "cad";
  $("topology-view").hidden = state.display !== "topology";
  pressed("display", state.display);
  if (state.display === "topology") {
    const image = "m4_concepts/load_path.png";
    $("cad-message").textContent = "";
    $("topology-view").innerHTML = state.data?.files.includes(image) ?
      '<figure><img src="' + fileUrl(image) + '" alt="SIMP material density map"><figcaption>LC4 · 13 kN sizing load · X–Z design plane</figcaption></figure>' :
      "Run M4 to generate the topology image.";
  } else {
    loadGeometry(item);
  }
}
async function loadGeometry(item) {
  const key = item ? state.run + "/" + conceptId(item) : "";
  if (key && key === viewKey) { viewer?.resize(); return; }
  const request = ++generation;
  viewKey = key;
  $("cad-message").textContent = item ? "Loading STEP geometry…" : state.data?.status === "running" ?
    "Generating bracket concepts…" : "Solve to generate seat bracket concepts.";
  if (!item) { viewer?.clear(); return; }
  try {
    viewer ??= createViewer($("cad-canvas"));
    const model = await api(base()+"/geometry/"+enc(conceptId(item)));
    if (request !== generation || preview) return;
    viewer.load(model, item.artifact.tagged_regions);
    viewer.setView(state.camera);
    pressed("view", state.camera);
    $("cad-message").textContent = "";
  } catch (error) {
    if (request === generation) {
      $("cad-message").textContent = "3D preview unavailable. Download STEP from the results panel.";
      console.error(error);
    }
  }
}
function clearDraft() {
  clearTimeout(timer);
  ++version; ++generation;
  state.draft = {};
  preview = null;
  previewError = coreKey = viewKey = feature = blueprint = "";
  pending = false;
  viewer?.clearBlueprint();
  $("feature-caption").textContent = "";
  $("feature-caption").hidden = true;
}
function setDraft(values) {
  const item = currentConcept();
  if (!item) return;
  for (const [key,value] of Object.entries(values)) {
    if (!Number.isFinite(value)) continue;
    if (item.artifact.parameters[key] === value) delete state.draft[key];
    else state.draft[key] = value;
    if ($("range-"+key)) $("range-"+key).value = value;
    if ($("input-"+key)) $("input-"+key).value = value;
  }
  const request = ++version;
  clearTimeout(timer);
  pending = true;
  previewError = "";
  controls();
  renderMetrics();
  timer = setTimeout(() => rebuildPreview(request), 170);
}
async function rebuildPreview(request) {
  if (!currentConcept()) return;
  try {
    const result = await api("/api/preview", {run:state.run, concept:state.concept, parameters:{...state.draft}});
    if (request !== version) return;
    preview = hasDraft() ? result : null;
    viewer ??= createViewer($("cad-canvas"));
    viewer.load(result.geometry, result.artifact.tagged_regions, true);
    viewer.showBlueprint(Boolean(blueprint));
    viewer.selectRegion(feature);
    $("cad-message").textContent = "";
    message();
  } catch (error) {
    if (request !== version) return;
    previewError = error.message;
    message(previewError);
  } finally {
    if (request === version) {
      pending = false;
      renderMetrics();
      controls();
    }
  }
}
function renderCore() {
  const items = state.data?.concepts || [], item = currentConcept();
  const signature = state.run + "/" + state.concept + "/" + items.length;
  if (coreKey === signature) return;
  coreKey = signature;
  if (!item) { $("core-panel").textContent = "Solve to generate concepts."; return; }
  const parameters = item.artifact.parameters;
  function slider(key) {
    const [min,max,step] = RANGES[key], value = state.draft[key] ?? parameters[key];
    return '<div class="wb-slider"><label class="wb-label" for="input-'+key+'"><span>'+LABELS[key]+
      '</span><input type="number" id="input-'+key+'" data-dimension="'+key+'" min="'+min+'" max="'+max+'" step="any" value="'+value+
      '"><span class="wb-unit">mm</span></label><div class="wb-track"><input type="range" id="range-'+key+
      '" aria-label="'+LABELS[key]+' slider" data-dimension="'+key+'" min="'+min+'" max="'+max+'" step="'+step+
      '" value="'+value+'"></div><div class="wb-scale"><span>'+min+'</span><span>'+max+'</span></div></div>';
  }
  const extra = ["top_flange_length_mm","inside_bend_radius_mm",...(TEMPLATE_FIELDS[parameters.template_name] || [])];
  const choices = items.map(candidate => {
    const cid = conceptId(candidate);
    return '<option value="'+escapeHtml(cid)+'"'+(cid===state.concept?" selected":"")+">"+
      escapeHtml(cid.split("_")[0]+" / "+conceptLabel(candidate))+"</option>";
  }).join("");
  $("core-panel").innerHTML = '<div class="wb-core-foot"><label class="sr-only" for="concept-select">Concept</label>'+
    '<select id="concept-select">'+choices+'</select><button id="reset-draft">Reset</button></div>' +
    CORE.map(slider).join("")+'<details><summary>Additional dimensions</summary>'+extra.map(slider).join("")+'</details>';
}
function hudRow(label, value) {
  return '<div class="wb-hud-row"><span>'+escapeHtml(label)+'</span><strong>'+escapeHtml(value)+'</strong></div>';
}
function finding(text, kind) {
  return '<details class="wb-finding"><summary><span>'+escapeHtml(text.split(":")[0])+'</span>'+
    badge(kind==="bad"?"Flagged":"Warning",kind)+"</summary><p>"+escapeHtml(text)+"</p></details>";
}

function locatingFeaturesModeled(item) {
  const tags = new Set(item.artifact.tagged_regions?.map(region => region.tag));
  return tags.has("locating_hole_B") && tags.has("locating_slot_C");
}
function renderMetrics() {
  const shown = preview || currentConcept();
  if (!shown) {
    metricsKey = "";
    $("concept-metrics").textContent = "Awaiting CAD.";
    $("inspector").textContent = "";
    return;
  }
  const {artifact: art, dfm} = shown;
  const status = pending ? "Rebuilding…" : previewError ? "Draft invalid" : preview ? "Draft CAD" : "Saved CAD";
  const key = JSON.stringify([state.run, state.concept, status, art, dfm]);
  if (key === metricsKey) return;
  metricsKey = key;
  $("concept-metrics").innerHTML = [
    hudRow("Geometry", status),
    hudRow("CAD mass / foot limit", fmt(art.mass_g) + " / 300 g"),
    hudRow("Envelope X × Y × Z", art.bbox_mm.map(v => fmt(v)).join(" × ") + " mm"),
    hudRow("Manufacturability", dfm.passed ? "Pass" : "Flagged"),
    hudRow("SRB-INT-008 locating features", locatingFeaturesModeled(shown) ? "Modeled · inspection pending" : "Open · missing in CAD"),
  ].join("");
  const findings = [
    ...dfm.violations.map(text => finding(text, "bad")),
    ...dfm.warnings.map(text => finding(text, "warn")),
    ...(dfm.unevaluated_checks || []).map(text => finding("Not evaluated: " + text, "warn")),
  ];
  $("inspector").innerHTML = (findings.length ?
    '<details class="inspector-part"><summary>DFM findings (' + findings.length + ')</summary>' + findings.join("") + '</details>' : "") +
    '<details class="inspector-part"><summary>Tagged interfaces</summary><div class="export-grid">' +
    art.tagged_regions.map(region => '<button data-feature="' + escapeHtml(region.tag) +
      '" aria-pressed="' + (region.tag === feature) + '">' + escapeHtml(region.tag.replaceAll("_", " ")) + '</button>').join("") +
    '</div></details><div class="inspector-part export-grid">' +
    link("m4_concepts/" + state.concept + ".step", "Download saved STEP") + "</div>";
}

function renderM5(data) {
  const scr = data.screening;
  if (data.screening_notice) return card("Screening needs refresh", "<p>" + escapeHtml(data.screening_notice) + "</p>");
  if (!scr.scores) return "";
  const measured = value => value == null ? "Not evaluated" : fmt(value);
  const tones = {ELIGIBLE:"good", FLAGGED:"bad", NOT_EVALUATED:"warn"};
  const current = scr.scores.some(score => score.gate_status);
  const gateDetails = [];
  const comparisonReports = (data.m5_mesh_comparisons || []).map(report => {
    const comparison = report.comparison;
    const changed = new Set(comparison?.changed_checks || []);
    const checks = (comparison?.checks || []).filter(item => changed.has(item.name));
    const baseline = new Map((report.baseline_checks || []).map(item => [item.name, item]));
    return '<p>' + escapeHtml(report.concept_id) + ' · ' +
      (checks.length ? badge("Outcome changed", "warn") + checks.map(item => escapeHtml(
        ' ' + item.name + ' ' + fmt(baseline.get(item.name)?.value, 3) + ' → ' + fmt(item.value, 3) +
        ' ' + item.unit + ' · limit ' + fmt(item.limit) + ' ' + item.unit
      )).join(' ') : '') + ' ' + link(report.file, "Saved mesh sensitivity comparison") + '</p>';
  });
  const rows = scr.scores.map(score => {
    const sensitivity = score.mesh_sensitivity;
    const comparison = new Map((sensitivity?.checks || []).map(check => [check.name, check]));
    const sensitivityLabel = {UNCHANGED:"Outcomes unchanged", OUTCOME_CHANGED:"Outcome changed", NOT_EVALUATED:"Comparison incomplete"};
    const comparisonNote = sensitivity ? '<p>' + escapeHtml(
      fmt(sensitivity.comparison_mesh_size_mm) + ' mm comparison mesh · ' + sensitivityLabel[sensitivity.status]
    ) + '</p>' : "";
    if (score.gate_checks?.length) gateDetails.push('<details data-section="' + escapeHtml(score.concept_id) +
      '"><summary>' + escapeHtml(score.concept_id) + '</summary>' +
      table(["Check", "Value", "Limit", "Margin", "Outcome", ...(sensitivity ? ["Finer mesh"] : [])],
      score.gate_checks.map(check => row([
        escapeHtml(check.name), escapeHtml(check.operator && check.value != null ? fmt(check.value, 5) : check.operator ? "Not evaluated" : "—"),
        escapeHtml(check.operator ? check.operator + " " + fmt(check.limit) + " " + check.unit : "—"),
        escapeHtml(check.margin == null ? "—" : fmt(check.margin, 5) + " " + check.unit),
        escapeHtml(check.status.replaceAll("_", " ")),
        ...(sensitivity ? [escapeHtml(comparison.has(check.name) ?
          (comparison.get(check.name).value == null ? "Not evaluated" :
            fmt(comparison.get(check.name).value, 5) + " " + check.unit + " · " + comparison.get(check.name).status) : "—")] : []),
      ]))) + comparisonNote + (score.gate_notes?.length ? list(score.gate_notes) : "") + "</details>");
    const cells = row([
      '<button data-concept="' + escapeHtml(score.concept_id) + '">' + escapeHtml(score.concept_id) + "</button>",
      (current ? badge(score.gate_status.replaceAll("_", " "), tones[score.gate_status]) :
        badge(score.dfm_pass ? "Pass" : "Flagged", score.dfm_pass ? "good" : "bad")) +
        (sensitivity && sensitivity.status !== "UNCHANGED" ? badge(sensitivityLabel[sensitivity.status], "warn") : ""),
      measured(score.weighted_score), fmt(score.mass_g),
      measured(score.coarse_max_von_mises_MPa), measured(score.coarse_vertical_stiffness_kN_mm), measured(score.coarse_first_mode_Hz),
    ]);
    return score.concept_id === scr.selected_concept_id ? cells.replace("<tr>", '<tr class="recommended">') : cells;
  });
  return card("Weighted decision matrix", comparisonReports.join("") +
    (current ? "" : '<p class="muted">Archived screening matrix. Run M5 again for gate status and margins.</p>') +
    table(["Concept", current ? "Screening gates" : "DFM", "Score", "CAD mass (g)", "Working stress (MPa)", "Kz (kN/mm)", "Mode (Hz)"], rows)) +
    card(scr.recommended_concept_id ? "Recommended concept · " + scr.recommended_concept_id : "No eligible concept",
      "<p>" + escapeHtml(scr.selection_rationale) + "</p>" +
      (scr.selected_concept_id && scr.selected_concept_id !== scr.recommended_concept_id ? "<p>Used downstream: <strong>" +
        escapeHtml(scr.selected_concept_id) + "</strong>.</p>" : "")) +
    (gateDetails.length ? disclosure("screening-gates", "Gate checks and margins", gateDetails.join("")) : "");
}

let selectedDfmeaMode = "";
const dfmeaDrafts = new Map();
const dfmeaDraftKey = itemId => state.run + "/" + itemId;
const dfmeaPriority = {H:"High", M:"Medium", L:"Low", PENDING_REVIEW:"Pending"};

function rememberDfmeaDraft(form) {
  dfmeaDrafts.set(dfmeaDraftKey(form.dataset.item), {revision: form.dataset.revision, fields: new FormData(form)});
}

function dfmeaReviewForm(data, item) {
  const history = data.dfmea_reviews?.[item.item_id] || [];
  const current = history.at(-1);
  const suggestion = data.dfmea_suggestions?.[item.item_id];
  const options = new Map((data.dfmea_evidence_options?.[item.item_id] || [])
    .map(option => [option.id, option.requirements]));
  const records = data.evidence?.records || {};
  const value = key => current ? current[key] : suggestion?.[key] ?? item[key];
  const rating = (key, label) => '<label>' + label + '<input name="' + key +
    '" type="number" min="1" max="10" step="1" value="' + escapeHtml(value(key) ?? "") + '"></label>';
  const linked = (current?.evidence_ids || []).map(id => {
    const record = records[id];
    return record && !options.has(id) ? '<li>' + escapeHtml(record.activity_id) +
      ' · Earlier evidence · ' + link(record.file, "Record") + '</li>' :
      !record ? '<li>Previously linked record is unavailable</li>' : "";
  }).join("");
  const evidenceOptions = [...options].map(([id, requirements]) => {
    const record = records[id];
    if (!record) return "";
    const label = [record.activity_id, record.activity_id === item.linked_dvp_id ? "Detection activity" : "Related requirement",
      requirements.join(", "), record.solver_result?.acceptance_status || record.outcome,
      day(record.recorded_at)].join(" · ").replaceAll("_", " ");
    return '<div class="dfmea-evidence-option"><label><input type="checkbox" name="evidence_ids" value="' +
      escapeHtml(id) + '"' + (current?.evidence_ids.includes(id) ? ' checked' : '') + '> ' + escapeHtml(label) +
      '</label> ' + link(record.file, "Record") + '</div>';
  }).join("");
  const requirements = (item.function_and_req_ids || []).filter(id => data.dvp?.requirements?.[id]);
  return '<article class="card" id="dfmea-review-detail" aria-labelledby="dfmea-review-title">' +
    '<h2 id="dfmea-review-title" tabindex="-1">' + escapeHtml(item.item_id) + ' · Review</h2><p>' +
    escapeHtml(item.failure_mode) + '</p>' +
    (suggestion ? '<details class="inspector-part" data-section="dfmea-rating-basis"><summary>Provisional S/O/D ' +
      [suggestion.severity, suggestion.occurrence, suggestion.detection].join(" / ") + ' · ' +
      escapeHtml(dfmeaPriority[suggestion.action_priority]) + ' demo priority</summary>' +
      list([
        "Severity " + suggestion.severity + " · " + suggestion.severity_reason,
        "Occurrence " + suggestion.occurrence + " · " + suggestion.occurrence_reason,
        "Detection " + suggestion.detection + " · " + suggestion.detection_reason,
      ]) + '<p class="muted">Use these starting estimates for discussion. Use your team’s approved tables and evidence for engineer review.</p></details>' : '') +
    '<form class="inspector-form" id="dfmea-review-form" data-item="' + escapeHtml(item.item_id) +
    '" data-revision="' + (current?.revision || 0) + '">' +
    '<div class="dfmea-ratings">' + rating("severity", "Severity (S)") + rating("occurrence", "Occurrence (O)") +
    rating("detection", "Detection (D)") + '</div>' +
    (suggestion ? '<div><button type="button" data-use-dfmea-suggestion>Use suggested ratings for a draft</button></div>' : '') +
    (current && current.suggested_action_priority !== "PENDING_REVIEW" ?
      '<p class="muted">Demo priority suggestion from saved ratings: ' +
      escapeHtml(dfmeaPriority[current.suggested_action_priority]) + '.</p>' : '') +
    '<div class="dfmea-fields"><label>Engineer Action Priority<select name="action_priority">' +
    '<option value="">Pending</option>' +
    ["H", "M", "L"].map(priority => '<option value="' + priority + '"' +
      (current?.action_priority === priority ? " selected" : "") + '>' + dfmeaPriority[priority] + '</option>').join("") +
    '</select></label><label>Approved lookup reference<input name="priority_reference" maxlength="120" value="' +
    escapeHtml(current?.priority_reference || "") + '"></label></div>' +
    '<label>Action<textarea name="action" maxlength="1000" rows="2">' + escapeHtml(current?.action || "") + '</textarea></label>' +
    '<div class="dfmea-fields"><label>Action owner<input name="owner" maxlength="120" value="' +
    escapeHtml(current?.owner || "") + '"></label><label>Due date<input name="due_date" type="date" value="' +
    escapeHtml(current?.due_date || "") + '"></label></div>' +
    '<fieldset class="dfmea-evidence"><legend>M7 verification and evidence</legend><p>Planned detection activity · ' +
    escapeHtml(item.linked_dvp_id || "None") + '</p>' +
    (requirements.length ? '<div class="export-grid">' + requirements.map(id => '<button type="button" data-dfmea-req="' +
      escapeHtml(id) + '">Open ' + escapeHtml(id) + ' in M7</button>').join("") + '</div>' : '') +
    (evidenceOptions || '<p class="muted">No current saved evidence for these requirements.</p>') +
    (linked ? '<ul>' + linked + '</ul>' : '') + '</fieldset>' +
    '<div class="dfmea-fields"><label>Recorded by<input name="reviewer" required maxlength="120" value="' +
    escapeHtml(current?.reviewer || "") + '"></label><label>Review status<select name="review_status">' +
    '<option value="DRAFT">Draft</option><option value="ENGINEER_REVIEWED"' +
    (current?.review_status === "ENGINEER_REVIEWED" ? " selected" : "") + '>Engineer reviewed</option></select></label></div>' +
    '<label>Review notes<textarea name="notes" maxlength="1600" rows="2">' + escapeHtml(current?.notes || "") + '</textarea></label>' +
    '<button type="submit">Save failure-mode review</button></form>' +
    (history.length ? '<details><summary>Review history (' + history.length + ')</summary>' +
      list(history.slice().reverse().map(revision => [day(revision.recorded_at), revision.reviewer,
        revision.review_status === "DRAFT" ? "Draft" : "Engineer reviewed",
        [revision.severity, revision.occurrence, revision.detection].map(rating => rating ?? "—").join("/"),
        revision.notes].filter(Boolean).join(" · "))) + '</details>' : '') + '</article>';
}

function renderM6(data) {
  if (!data.dfmea.length) return "";
  const selected = data.dfmea.find(item => item.item_id === selectedDfmeaMode);
  const editable = ["complete", "stopped"].includes(data.status) || ["M6", "M7", "M8"].includes(data.gate);
  const reviewedCount = data.dfmea.filter(item => {
    const review = data.dfmea_reviews?.[item.item_id]?.at(-1);
    return review?.review_status === "ENGINEER_REVIEWED" && review.action_priority;
  }).length;
  return card("DFMEA workshop", '<p>' + reviewedCount + " of " + data.dfmea.length +
    ' modes have engineer ratings and Action Priority.</p><p>Review the suggested ratings and linked controls, then record the approved lookup reference and assign actions for open risks.</p>') +
    (selected && editable ? dfmeaReviewForm(data, selected) : "") +
    card("Failure modes", table(["ID", "Failure mode", "S / O / D", "Action priority", "Special characteristic"], data.dfmea.map(item => {
    const current = data.dfmea_reviews?.[item.item_id]?.at(-1);
    const suggestion = data.dfmea_suggestions?.[item.item_id];
    const ratings = current || item;
    const priority = current?.action_priority || "PENDING_REVIEW";
    const ratingsNote = suggestion && [ratings.severity, ratings.occurrence, ratings.detection].some(value => value == null) ?
      '<small class="muted">Suggested ' + [suggestion.severity, suggestion.occurrence, suggestion.detection].join(" / ") + '</small>' : '';
    return row([
    escapeHtml(item.item_id), "<strong>" + escapeHtml(item.failure_mode) + "</strong>" +
      '<details><summary>Effect, cause and controls</summary>' +
      list([item.failure_effect, item.failure_cause, item.prevention_control, item.detection_control]) +
      '<p class="small">' + escapeHtml([...item.function_and_req_ids, item.linked_dvp_id].filter(Boolean).join(" · ")) + "</p></details>" +
      (editable ? '<button type="button" data-dfmea-mode="' + escapeHtml(item.item_id) + '" aria-label="Review ' +
        escapeHtml(item.item_id) + '">' + (current ? "Edit review" : "Review") + '</button>' : "") +
      (current ? '<p class="muted">' + escapeHtml([current.review_status === "DRAFT" ? "Draft review" : "Engineer reviewed",
        current.owner, current.due_date].filter(Boolean).join(" · ")) + '</p>' : ""),
    [ratings.severity, ratings.occurrence, ratings.detection].map(escapeHtml).join(" / ") + ratingsNote,
    badge(dfmeaPriority[priority], priority === "H" ? "bad" : "warn") +
      (priority === "PENDING_REVIEW" && suggestion ? '<small class="muted">Demo ' +
        escapeHtml(dfmeaPriority[suggestion.action_priority]) + '</small>' : ''),
    escapeHtml(item.special_characteristic),
    ]);
  })));
}

function evidenceRecord(record, modal, expanded = false) {
  const solver = record.solver_result;
  const checks = (solver?.acceptance_results || []).map(check =>
    check.metric + ": " + (check.value ?? "unavailable") + " " + check.unit + " · limit " +
    check.operator + " " + check.limit + " · " +
    (check.status === "NOT_EVALUATED" ? "Not evaluated — " + check.reason : check.status));
  const measurements = solver ? [
    solver.max_von_mises_MPa == null ? null : "Max von Mises: " + solver.max_von_mises_MPa + " MPa",
    solver.max_displacement_mm == null ? null : "Track displacement: " + solver.max_displacement_mm + " mm",
    solver.residual_displacement_mm == null ? null : "Residual displacement after unloading: " + solver.residual_displacement_mm + " mm",
    modal && solver.eigenvalues_hz?.length ? "Frequencies: " + solver.eigenvalues_hz.join(", ") + " Hz" : null,
  ].filter(Boolean) : [];
  const files = [link(record.file, "Evidence record"),
    ...(record.output_files || []).map(file => link(file, file.split(".").pop().toUpperCase() + " output"))];
  const reviewSource = state.data?.evidence?.records[record.source_solver_id];
  if (reviewSource) files.push(link(reviewSource.file, "Linked solver result"));
  if (record.report_url && /^https?:\/\//i.test(record.report_url)) {
    files.push('<a href="' + escapeHtml(record.report_url) + '" target="_blank" rel="noopener noreferrer">Open report</a>');
  }
  const title = escapeHtml(record.activity_id + " · " +
    (record.closes_requirement ? "sign-off requested" : record.outcome.toLowerCase().replaceAll("_", " ")) +
    (record.stale ? " · " + (record.stale_reason || "Earlier plan") : "") + " · " + day(record.recorded_at));
  const observation = escapeHtml(record.observed_result);
  const body =
    '<p>' + escapeHtml([record.recorded_by, record.report_reference].filter(Boolean).join(" · ")) + '</p>' +
    (solver?.completed ? '' : '<p>' + observation + '</p>') +
    '<p>Criterion: ' + escapeHtml(record.criterion) + '</p>' +
    (solver ? '<p>' + escapeHtml([solver.engineering_validity, solver.acceptance_status].join(" · ")) + '</p>' : '') +
    (record.working_load_assembly ? '<p>' + escapeHtml("Assembly review: " +
      record.working_load_assembly.reviewed_by + " · " + record.working_load_assembly.review_reference) + '</p>' : '') +
    (measurements.length ? list(measurements) : '') + (checks.length ? list(checks) : '') +
    '<div class="export-grid">' + files.join("") + '</div>' +
    (solver?.completed && observation ? '<details><summary>CalculiX log</summary><pre>' + observation + '</pre></details>' : '');
  return expanded ? '<h3>' + title + '</h3>' + body : '<details><summary>' + title + '</summary>' + body + '</details>';
}

let selectedEvidenceRequirement = "";

function requirementEvidence(data, reqId) {
  const register = data.evidence;
  const entry = register?.requirements[reqId];
  const records = (entry?.record_ids || []).map(id => register.records[id]).filter(Boolean);
  const criteria = (entry?.criteria || []).map(item => row([
    escapeHtml(item.activity_id) + (item.required === false ? '<br><small class="muted">Screening only</small>' : ""),
    escapeHtml(item.text.replaceAll("_", " ")),
    escapeHtml(item.operator ? item.operator + " " + item.limit + " " + item.unit : "—"),
    escapeHtml(item.result?.value != null ? fmt(item.result.value, 6) + " " + item.result.unit :
      (register.records[item.record_id]?.source === "REPORT" ? register.records[item.record_id].observed_result : "—")),
    escapeHtml(item.status === "RERUN_NEEDED" ? "Rerun needed" :
      item.status === "NOT_EVALUATED" ? "Not evaluated — " + item.result.reason :
      item.status.replaceAll("_", " ") + (item.result ?
        (item.required === false ? " · screening check " : " · numeric check ") + item.result.status : "")),
    item.record_id ? link(register.records[item.record_id].file, "Evidence record") : "—",
  ]));
  const modalActivities = new Set(data.dvp.cae_load_cases.filter(item => item.analysis_type === "modal").map(item => item.dvp_id));
  const source = data.dvp.requirements[reqId];
  const latest = records.find(record => !record.stale && record.outcome !== "CANCELLED");
  const history = records.filter(record => record !== latest);
  return '<h3 id="rtm-evidence-title" tabindex="-1">' + escapeHtml(reqId) + ' · Acceptance criteria</h3>' +
    (source ? '<p class="muted">Source section ' + escapeHtml(source.section) + ' · Priority ' + escapeHtml(source.priority) + '</p>' : "") +
    (criteria.length ? table(["Activity", "Criterion", "Limit", "Result", "Status", "Evidence"], criteria) : "") +
    (latest ? '<h3>Latest activity evidence</h3>' + evidenceRecord(latest, modalActivities.has(latest.activity_id), true) : "") +
    (history.length ? '<details><summary>Earlier attempts (' + history.length + ')</summary>' +
      history.map(record => evidenceRecord(record, modalActivities.has(record.activity_id))).join("") + '</details>' : "");
}

function verificationActivities(dvp) {
  return [...(dvp.physical_tests || []), ...(dvp.planned_verification || []), ...(dvp.cae_load_cases || [])];
}

function screeningActivity(activity) {
  return activity?.verification_type === "CAE" && ["PARTIAL", "INCOMPLETE"].includes(activity.acceptance_status);
}

function verificationCriterion(activity) {
  if (activity.dvp_id === "DVP-06-MODAL") {
    const limit = activity.acceptance_checks?.find(check => check.metric === "first_frequency_Hz")?.limit;
    return "Single-foot first-mode screen" + (limit == null ? "" : " · " + limit + " Hz target") +
      ". See DVP-06-SEAT for installed lateral and fore-aft modes.";
  }
  return (screeningActivity(activity) ? "Screening only. Verification target: " : "") + activity.acceptance_criterion;
}

function verificationForm(data) {
  if (data.status !== "complete") return "";
  const options = verificationActivities(data.dvp).map(activity => '<option value="' + escapeHtml(activity.dvp_id) + '">' +
    escapeHtml(activity.dvp_id + " · " + activity.name) + '</option>').join("");
  if (!options) return "";
  return disclosure("report", "Record a verification report", '<form class="inspector-form" id="evidence-form">' +
    '<label>Activity<select name="activity_id" required><option value="">Choose an activity</option>' + options + '</select></label>' +
    '<label>Requirement<select name="requirement_id" required><option value="">Choose an activity first</option></select></label>' +
    '<label>Acceptance criterion<select name="criterion_id"><option value="">Whole activity report</option></select></label>' +
    '<p id="evidence-criterion" class="muted"></p>' +
    '<label>Outcome<select name="outcome"><option value="EVALUATED">Evaluated</option><option value="PASSED">Passed</option>' +
    '<option value="FAILED">Failed</option><option value="BLOCKED">Blocked</option>' +
    '<option value="NOT_APPLICABLE" disabled>Not applicable</option></select></label>' +
    '<label>Recorded by<input name="recorded_by" required maxlength="300"></label>' +
    '<label>Report ID or file reference<input name="report_reference" required maxlength="300"></label>' +
    '<label>Report URL (optional)<input name="report_url" type="url" maxlength="2000"></label>' +
    '<label>Measured result and limit, or reason the criterion does not apply<textarea name="observed_result" required maxlength="4000"></textarea></label>' +
    '<label><input name="closes_requirement" type="checkbox" disabled> I reviewed the linked criterion evidence and sign off this requirement.</label>' +
    '<p id="evidence-sign-off-status" class="muted" aria-live="polite"></p>' +
    '<button type="submit">Save evidence</button></form>');
}

function renderM7(data) {
  const dvp = data.dvp;
  if (!dvp.cae_load_cases) return "";
  function loadCases(title, cases) {
    return disclosure(title, title + " (" + cases.length + ")", table(["Case", "Test", "Acceptance criterion", "Requirements"], cases.map(item => row([
      escapeHtml(item.load_case_id), escapeHtml(item.name) +
        '<details><summary>Setup</summary>' +
        list([item.analysis_type, "Fixture: " + item.fixture_tags.join(", "), "Load target: " + item.load_target_tag,
          ...(item.force_vector_N.some(Boolean) ? ["Force (N): " + item.force_vector_N.join(", ")] : []),
          ...(item.unload_after_load ? ["Unload step: remove the applied force and measure residual displacement at the track reference."] : []),
          ...(item.moment_vector_Nm.some(Boolean) ? ["Moment (N·m): " + item.moment_vector_Nm.join(", ")] : []),
          "Samples: " + (item.sample_size || "To be confirmed"), "Instrumentation: " + (item.instrumentation.join(", ") || "-"),
          ...(item.modeling_limitations || [])]) +
        "</details>", escapeHtml(verificationCriterion(item)), escapeHtml(item.req_ids.join(", ")),
    ]))));
  }
  const planned = dvp.planned_verification || [];
  const requirements = Object.entries(dvp.requirements || {});
  const register = data.evidence || {requirements: {}, records: {}};
  const statusTone = {PASSED:"good", FAILED:"bad", BLOCKED:"warn", EVALUATED:"warn", RERUN_NEEDED:"warn"};
  const hasEvidence = id => Boolean(register.requirements[id]?.record_ids.length);
  const orderedRequirements = requirements.slice().sort(([left], [right]) => Number(hasEvidence(right)) - Number(hasEvidence(left)));
  const initialRequirement = hasEvidence(selectedEvidenceRequirement) ? selectedEvidenceRequirement :
    (requirements.some(([id]) => id === selectedEvidenceRequirement) ? selectedEvidenceRequirement :
      (orderedRequirements.find(([id]) => hasEvidence(id)) || orderedRequirements[0])?.[0]);
  const rtmRows = orderedRequirements.map(([id]) => {
    const evidence = register.requirements[id] || {status: "PLANNED", record_ids: []};
    return row([escapeHtml(id),
      escapeHtml((dvp.rtm_links[id] || []).join(", ")),
      badge(evidence.status.toLowerCase().replaceAll("_", " ").replace(/^./, letter => letter.toUpperCase()), statusTone[evidence.status] || ""),
      '<button type="button" data-rtm-evidence="' + escapeHtml(id) +
        '" aria-controls="rtm-evidence" aria-pressed="' + (id === initialRequirement) +
        '" aria-label="View criteria for ' + escapeHtml(id) + '">View criteria (' + (evidence.criteria?.length || 0) + ')</button>',
    ]).replace("<tr>", '<tr data-req="' + escapeHtml(id) + '" data-status="' + escapeHtml(evidence.status) + '">');
  });
  const legacyNote = requirements.length ? "" :
    card("Saved verification plan", "<p>This run predates the requirements audit. Start a new run to generate the current plan.</p>");
  const testSheet = dvp.physical_tests?.some(item => item.dvp_id === "DVP-11-UTM-RIG") && requirements.length ?
    card("Working-load rig test", '<a class="button" href="' + base() +
      '/working-load-test-sheet">Download draft test sheet</a>') : "";
  return legacyNote + testSheet + (requirements.length ? verificationForm(data) + card("Requirements traceability",
      '<div class="rtm-filters"><label>Search requirements or activities<input id="rtm-search" type="search" value="' +
      escapeHtml(rtmQuery) + '"></label><label>Status<select id="rtm-status"><option value="">All statuses</option>' +
      ["PLANNED", "EVALUATED", "PASSED", "FAILED", "BLOCKED", "RERUN_NEEDED"].map(status =>
        '<option value="' + status + '"' + (rtmStatus === status ? ' selected' : '') + '>' +
        status.charAt(0) + status.slice(1).toLowerCase().replaceAll("_", " ") + '</option>').join("") +
      '</select></label><output id="rtm-count" aria-live="polite"></output></div>' +
      table(["Requirement", "Planned activities", "Status", "Evidence"], rtmRows) +
      '<div class="rtm-actions"><button id="rtm-more" type="button">Show all matching requirements</button></div>' +
      '<section class="rtm-evidence" id="rtm-evidence" aria-labelledby="rtm-evidence-title"' + (initialRequirement ? "" : " hidden") + '>' +
      (initialRequirement ? requirementEvidence(data, initialRequirement) : "") + "</section>") : "") +
    loadCases("Single-foot CAE cases", dvp.cae_load_cases) + loadCases("Physical test plans", dvp.physical_tests) +
    (planned.length ? disclosure("planned", "Additional verification (" + planned.length + ")", table(["Activity", "Scope", "Acceptance criterion", "Requirements"],
      planned.map(item => row([escapeHtml(item.dvp_id + " · " + item.name), escapeHtml(item.scope.replaceAll("_", " ")),
        escapeHtml(item.acceptance_criterion), escapeHtml(item.req_ids.join(", "))])))) : "");
}

function filterRtm() {
  const rows = [...$("stage-content").querySelectorAll("[data-req]")];
  if (!rows.length) return;
  const query = rtmQuery.trim().toLowerCase();
  let matches = 0, visible = 0;
  for (const row of rows) {
    const matched = (!rtmStatus || row.dataset.status === rtmStatus) && row.textContent.toLowerCase().includes(query);
    if (matched) matches += 1;
    row.hidden = !matched || (!rtmShowAll && matches > 10);
    if (!row.hidden) visible += 1;
  }
  $("rtm-count").textContent = matches ? visible + " of " + matches + " matching" : "No matching requirements";
  $("rtm-more").hidden = matches <= 10;
  $("rtm-more").textContent = rtmShowAll ? "Show first 10 results" : "Show all " + matches + " results";
}

function solveActive(data) {
  return ["RUNNING", "CANCELLING"].includes(data?.solve_queue?.status);
}

function updateSolveElapsed() {
  document.querySelectorAll("[data-solve-started]").forEach(el => {
    el.textContent = fmt(Math.max(0, (Date.now() - Date.parse(el.dataset.solveStarted)) / 1000), 0) + " s";
  });
}

function renderSolveBatch(data) {
  const managed = Boolean(data.solve_queue?.id);
  const batch = managed ? data.solve_queue : data.solve_batch;
  if (!batch?.decks?.length) return "";
  const done = batch.decks.filter(item => !["RUNNING", "QUEUED"].includes(item.status));
  const converged = done.filter(item => item.status === "CONVERGED").length;
  const cases = new Map(data.dvp.cae_load_cases.map(item => [item.dvp_id, item]));
  const records = data.evidence?.records || {};
  const requirements = data.evidence?.requirements || {};
  const rows = batch.decks.map(item => {
    const record = records[item.record_id];
    const result = record?.solver_result;
    const activity = cases.get(item.activity_id);
    const metrics = [];
    if (record?.stale) metrics.push(record.stale_reason || "Earlier model");
    if (result?.completed) {
      if (result.max_von_mises_MPa != null) metrics.push("Peak stress " + fmt(result.max_von_mises_MPa) + " MPa");
      if (result.displacement_vector_mm) {
        const axes = (activity?.force_vector_N || []).flatMap((force, axis) => force ? [axis] : []);
        for (const axis of axes.length ? axes : [2]) {
          metrics.push("Track " + "XYZ"[axis] + " " + fmt(result.displacement_vector_mm[axis], 6) + " mm");
        }
      }
      if (result.residual_displacement_mm != null) {
        const residualCheck = result.acceptance_results?.find(check => check.metric === "residual_displacement_mm");
        const status = residualCheck?.status === "NOT_EVALUATED" ? " · Not evaluated (elastic model)" : "";
        metrics.push("Residual " + fmt(result.residual_displacement_mm, 6) + " mm" + status);
      }
      if (activity?.analysis_type === "modal" && result.eigenvalues_hz?.length) {
        metrics.push("First mode " + fmt(result.eigenvalues_hz[0], 3) + " Hz");
      }
      for (const check of result.acceptance_results || []) {
        if (check.metric.includes("stiffness") && check.value != null) {
          metrics.push((check.metric.startsWith("vertical") ? "Vertical stiffness " : "Fore-aft stiffness ") +
            fmt(check.value) + " " + check.unit);
        }
      }
    } else if (item.detail) {
      metrics.push(item.detail.trim().split(/\r?\n/).filter(Boolean).slice(-4).join(" "));
    }
    const rtm = (cases.get(item.activity_id)?.req_ids || []).map(id =>
      '<button type="button" data-batch-req="' + escapeHtml(id) + '">' +
      escapeHtml(id + " · " + (requirements[id]?.status || "PLANNED").toLowerCase().replaceAll("_", " ")) + "</button>").join("");
    const elapsed = item.status === "RUNNING" && item.started_at ?
      '<br><span data-solve-started="' + escapeHtml(item.started_at) + '"></span>' :
      item.elapsed_s != null ? "<br>" + fmt(item.elapsed_s, 0) + " s" : "";
    const links = [record ? link(record.file, "Evidence") : "",
      item.log_file ? link(item.log_file, "Solver log") : ""].filter(Boolean);
    (item.attempts || []).forEach((attempt, index) => {
      if (attempt.log_file && attempt.log_file !== item.log_file) {
        links.push(link(attempt.log_file, "Attempt " + (index + 1) + " log"));
      }
    });
    return row([
      escapeHtml(item.activity_id) + "<br>" + escapeHtml(item.solver || ""),
      badge(item.status.replaceAll("_", " "), item.status === "CONVERGED" ? "good" :
        ["RUNNING", "QUEUED", "CANCELLED", "INTERRUPTED"].includes(item.status) ? "warn" : "bad") + elapsed,
      metrics.length ? list(metrics) : "—",
      '<div class="export-grid">' + rtm + "</div>",
      links.length ? links.join("<br>") : "—",
    ]);
  });
  const cancelled = done.filter(item => item.status === "CANCELLED").length;
  const status = badge(batch.status === "CANCELLED" ? "Cancelled" :
    converged + " converged · " + (done.length - converged - cancelled) + " incomplete",
    converged === batch.decks.length ? "good" : "warn");
  if (managed) {
    const cancel = batch.status === "RUNNING" ? '<button type="button" data-solve-action="cancel">Cancel queue</button>' : "";
    const resume = ["CANCELLED", "INTERRUPTED"].includes(batch.status) && batch.decks.some(
      item => ["QUEUED", "CANCELLED", "INTERRUPTED"].includes(item.status)) ?
      '<button type="button" data-solve-action="resume">Resume unfinished cases</button>' : "";
    return card("CalculiX queue", '<div class="rtm-actions" role="status">' +
      badge(batch.status.replaceAll("_", " "), solveActive(data) ? "warn" : "neutral") +
      '<span>' + converged + ' of ' + batch.decks.length + ' converged</span></div>' +
      '<div class="rtm-actions">' + cancel + resume + '</div>' +
      table(["Activity", "Solver status", "Results", "Current RTM status", "Evidence and logs"], rows) +
      link("m8_cae/solve_queue.json", "Download queue summary"));
  }
  return disclosure("batch", "CalculiX batch results",
    table(["Activity", "Solve", "Results", "Current RTM status", "Evidence"], rows) +
    link("m8_cae/solve_batch.json", "Download batch summary") +
    '<p class="muted">The batch used exploratory material and fixture assumptions.</p>', status);
}

function renderM8(data) {
  const mesh = data.mesh;
  if (!mesh.element_type) return "";
  const readiness = data.working_load_readiness;
  const assembly = data.working_load_assembly;
  const assemblyRegistration = !assembly && readiness?.status === "ASSEMBLY_REQUIRED" &&
    data.status === "complete" && !solveActive(data) ?
    '<p>Save the deck and its flat includes under <code>m8_cae/working_load_assembly</code> in this run. Name the main deck <code>working_load.inp</code>.</p>' +
    '<form class="inspector-form" id="working-load-assembly-form">' +
    '<label>Reviewing engineer<input name="reviewer" required maxlength="100"></label>' +
    '<label>Assembly review reference<input name="reference" required maxlength="300"></label>' +
    '<label><input type="checkbox" name="confirmed" required> I reviewed the lower-gauge geometry, coupon material, bolt and weld-nut joints, fixture, retained clamp and seated measurement reference.</label>' +
    '<button type="submit">Register reviewed assembly</button></form>' : "";
  const inputGroups = {thickness: "Minimum sheet thickness", material: "Material coupon curve",
    floor_joint: "Floor bolt", track_joint: "Track bolt and weld nut", fixture: "Fixture and measurement"};
  const readinessCard = readiness ? disclosure("readiness", "Working-load verification",
    '<p>' + (readiness.selected_nominal_mm == null ? "" : "Nominal sheet " + fmt(readiness.selected_nominal_mm) + " mm") +
    (readiness.minimum_mm == null ? "" : " · Minimum sheet " + fmt(readiness.minimum_mm) + " mm") + '</p>' +
    Object.entries(readiness.missing).map(([group, issues]) =>
      '<h3>' + escapeHtml(inputGroups[group]) + '</h3>' + list(issues)).join("") +
    (assembly ? '<p>Reviewed by ' + escapeHtml(assembly.reviewed_by) + ' · ' + escapeHtml(assembly.review_reference) +
      '</p>' + link("m8_cae/working_load_assembly/review.json", "Assembly review") :
      '<p>' + escapeHtml(readiness.assembly_required) + '</p>' + assemblyRegistration),
    badge(assembly ? "Reviewed assembly ready" :
      readiness.status === "INPUTS_MISSING" ? "Engineering inputs missing" : "Assembly review pending", assembly ? "good" : "warn")) : "";
  const decks = data.files.filter(f => /^m8_cae\/[^/]+\.inp$/.test(f) && !/_(mesh|sets)\.inp$/.test(f));
  const preflight = data.preflight || {};
  const checks = preflight.decks || [];
  const preflightLabels = {PASS: "Pass", FAIL: "Fail", STALE: "Recheck needed", NOT_CHECKED: "Not checked"};
  const preflightCounts = [preflight.passed + " passed", preflight.failed + " failed"];
  if (preflight.stale) preflightCounts.push(preflight.stale + " need recheck");
  if (preflight.unchecked) preflightCounts.push(preflight.unchecked + " not checked");
  const preflightCard = card("CalculiX constraint preflight", '<div class="rtm-actions">' +
    (checks.length ? badge(preflightCounts.join(" · "), preflight.failed ? "bad" :
      preflight.stale || preflight.unchecked ? "warn" : "good") :
      '<span class="muted">No saved preflight report</span>') +
    (["running", "awaiting_review"].includes(data.status) ? "" : '<button type="button" data-m8-preflight>Run preflight</button>') +
    '</div>' + (checks.length ? '<details data-section="preflight"><summary>Deck checks</summary><p class="muted">Checked ' +
      escapeHtml(day(preflight.checked_at)) + '</p>' + table(["Activity", "Deck", "Status", "Findings"], checks.map(item => row([
        escapeHtml(item.activity_id), escapeHtml(item.deck),
        badge(preflightLabels[item.status], item.status === "PASS" ? "good" : item.status === "FAIL" ? "bad" : "warn"),
        item.issues.length ? list(item.issues) : "—",
      ]))) + link("m8_cae/preflight_report.json", "Download preflight report") + '</details>' : ""));
  const solvable = (data.dvp.cae_load_cases || []).filter(item =>
    (assembly && item.load_case_id === "PER_WORK") ||
    decks.includes("m8_cae/" + mesh.concept_id + "_" + item.load_case_id + ".inp"));
  const solveForm = data.status === "complete" && !solveActive(data) && data.solve_batch?.status !== "RUNNING" && data.dvp.requirements && solvable.length ?
    disclosure("solve-case", "Run CalculiX", '<form class="inspector-form" id="evidence-solve-form">' +
      '<label>Load case<select name="activity_id">' + solvable.map(item =>
        '<option value="' + escapeHtml(item.dvp_id) + '">' + escapeHtml(item.name) + '</option>').join("") +
      '<option value="">All saved cases</option></select></label>' +
      '<label><input name="allow_exploratory" type="checkbox"> Use the nominal deck for an exploratory solve</label>' +
      '<button type="submit">Start queue</button></form>') : "";
  return '<div id="solve-queue-display">' + renderSolveBatch(data) + '</div>' +
    preflightCard + solveForm + readinessCard +
    disclosure("mesh-quality", "Mesh quality · " + mesh.concept_id, '<div class="metrics">' + [
      metric("Nodes", fmt(mesh.node_count)), metric(mesh.element_type + " elements", fmt(mesh.element_count)),
      metric("Minimum SICN", fmt(mesh.min_jacobian, 4)), metric("Maximum aspect proxy", fmt(mesh.max_aspect_ratio)),
    ].join("") + "</div>" + (mesh.sop_deviations.length ? list(mesh.sop_deviations) : ""),
    badge(mesh.sop_compliant ? "SOP checks passed" : "SOP deviations", mesh.sop_compliant ? "good" : "bad")) +
    disclosure("deck-exports", "CalculiX downloads (" + decks.length + " decks)",
      '<p class="muted">Keep the mesh and node-set includes beside each deck.</p><div class="export-grid">' +
      decks.map(file => link(file, file.split("/").pop().replace(mesh.concept_id + "_", ""))).join("") + "</div>" +
      fileLinks(file => /^m8_cae\/[^/]+(?:_mesh\.inp|_sets\.inp|mesh_report\.json)$/.test(file)));
}

function renderAudit(data) {
  const audit = data.audit.length ? table(["Stage", "Operation", "Output"], data.audit.map(entry => row([
    escapeHtml(entry.module_id), escapeHtml(entry.step_name.replaceAll("_", " ")),
    escapeHtml(entry.output_path),
  ]))) : '<p class="muted">Stages appear here as they finish.</p>';
  const log = data.log ? disclosure("console", "Pipeline console", "<pre tabindex=\"0\">" + escapeHtml(data.log) + "</pre>") : "";
  return card("Stage history", audit + '<p><a class="button" href="/api/project" target="_blank" rel="noopener">Requirements data</a></p>') +
    log + disclosure("exports", "Run downloads (" + data.files.length + ")", fileLinks(() => true));
}

function reviewPanel(stage) {
  const history = state.data?.reviews[stage] || [];
  const atGate = state.data?.gate === stage;
  if (!stageAudit(stage) || (["running", "awaiting_review"].includes(state.data?.status) && !atGate)) return "";
  const historyHtml = history.length ? '<details><summary>Review history (' + history.length + ')</summary><ul>' +
    history.slice().reverse().map(review => "<li>" + escapeHtml(
      review.engineer + " · " + review.decision.replace("_", " ") + " · " + day(review.timestamp)
    ) + (review.notes ? "<br>" + escapeHtml(review.notes) : "") + "</li>").join("") + "</ul></details>" : "";
  const conceptSelect = atGate && stage === "M5" ? '<label>Concept for M6 and M8<select name="selected_concept">' +
    state.data.screening.scores.map(score => '<option value="' + escapeHtml(score.concept_id) + '">' +
      escapeHtml(score.concept_id) + '</option>').join("") + '</select></label>' : "";
  const reviewContext = stage === "M5" ? '<p>Use the notes to disposition any mesh-sensitivity finding for the selected concept.</p>' :
    stage === "M6" ? '<p>Complete the workshop ratings and engineer Action Priority for each failure mode before recording approval.</p>' : "";
  const form = historyHtml + reviewContext + '<form class="inspector-form" id="review-form">' +
    '<label>Engineer name<input required maxlength="100" name="engineer"></label>' +
    '<label>Decision<select name="decision"><option value="reviewed">' + (atGate ? "Proceed" : "Reviewed") +
    '</option><option value="needs_changes">Needs changes</option></select></label>' + conceptSelect +
    '<label>Notes<textarea name="notes" maxlength="1000"></textarea></label><button type="submit">' +
    (atGate ? "Submit gate decision" : "Record review") + '</button>' +
    (atGate ? '<button type="button" data-stop-run>End run at this gate</button>' : "") + '</form>';
  return atGate ? card("Engineer decision required", form) : disclosure("review", "Engineer review", form);
}


function renderNav() {
  $("stage-nav").innerHTML = Object.entries(STAGES).map(([id,[title,label]])=>{
    const review = lastReview(id), audit = stageAudit(id), gate = state.data?.gate===id;
    const flag = review?.decision==="needs_changes"||audit?.deterministic_checks_passed===false?"bad":gate?"warn":audit?"good":"";
    const prefix = id === "audit" ? "" : id + " ";
    const status = {bad:"Checks flagged", warn:"Awaiting review", good:"Output available"}[flag];
    return '<button class="stage-link" data-stage="'+id+'" aria-current="'+(state.stage===id?"page":"false")+
      '" aria-label="' + escapeHtml(prefix + title + (status ? " · " + status : "")) + '">' +
      escapeHtml(prefix + label) + (flag ? '<i aria-hidden="true" class="dot ' + flag + '"></i>' : '') + '</button>';
  }).join("");
}
function renderDrawer(background = false) {
  const {stage,data} = state;
  const key = state.run + "/" + stage;
  if (background && drawerKey === key && document.activeElement.closest?.(".wb-drawer-body")) {
    const queueDisplay = $("solve-queue-display");
    if (stage === "M8" && data?.solve_queue?.id && queueDisplay) {
      const focusedAction = document.activeElement.dataset.solveAction;
      if (!queueDisplay.contains(document.activeElement) || focusedAction) {
        queueDisplay.innerHTML = renderSolveBatch(data);
        if (focusedAction) {
          const control = queueDisplay.querySelector('[data-solve-action="' + focusedAction + '"]');
          (control || $("stage-title"))?.focus();
        }
      }
      updateSolveElapsed();
    }
    drawerPending = true;
    return;
  }
  drawerPending = false;
  $("design-pane").hidden = !state.drawer;
  $("design-toggle").setAttribute("aria-expanded", state.drawer&&stage!=="M8");
  $("physics-toggle").setAttribute("aria-expanded", state.drawer&&stage==="M8");
  $("workspace").inert = state.drawer || !$("chat").hidden;
  if (!state.drawer) return;
  const navFocus = document.activeElement.closest?.("#stage-nav") ? document.activeElement.dataset.stage : null;
  const body = $("design-pane").querySelector(".wb-drawer-body");
  const opened = drawerKey === key ? [...body.querySelectorAll("details[data-section][open]")] : [];
  const openIds = new Set(opened.map(item => item.dataset.section));
  $("stage-title").textContent = (stage === "audit" ? "" : stage + " · ") + STAGES[stage][0];
  renderNav();
  const showStage = {M5:renderM5,M6:renderM6,M7:renderM7,M8:renderM8,audit:renderAudit}[stage];
  const content = $("stage-content");
  if (stage==="M4") {
    content.innerHTML = card("Concepts",data?.concepts.length?
      table(["Concept","Template","Mass (g)","DFM","Locating features · SRB-INT-008"],data.concepts.map(item=>row([
        '<button data-concept="'+escapeHtml(conceptId(item))+'">'+escapeHtml(conceptId(item))+"</button>",
        escapeHtml(conceptLabel(item)),fmt(item.artifact.mass_g),badge(item.dfm.passed?"Pass":"Flagged",item.dfm.passed?"good":"bad"),
        locatingFeaturesModeled(item) ? badge("Modeled · inspection pending", "warn") :
          badge("Open · missing in saved CAD", "warn") + (
            item.artifact.parameters.template_name === "gusseted_L" && data.status === "complete" ?
              '<p>Ø8 mm locator and 8 × 10 mm slot. Confirm layout against the mating drawing.</p>' +
              (data.files.includes("m4_concepts/" + conceptId(item) + "_locator_draft.step") ?
                link("m4_concepts/" + conceptId(item) + "_locator_draft.step", "Download provisional STEP") :
                '<button type="button" data-locator-draft="' + escapeHtml(conceptId(item)) + '">Generate provisional STEP</button>') : ""),
      ]))):'<p class="muted">Run M4–M8 to generate concepts.</p>');
  } else {
    content.innerHTML = (data&&showStage(data)) ||
      card("Awaiting output",'<p class="muted">Complete this stage to inspect its output.</p>');
  }
  const review = $("stage-review");
  review.innerHTML = reviewPanel(stage);
  if (data?.gate === stage) body.prepend(review);
  else body.append(review);
  body.querySelectorAll("details[data-section]").forEach(item => { item.open = openIds.has(item.dataset.section); });
  if (drawerKey !== key) body.scrollTop = 0;
  drawerKey = key;
  if (stage === "M7") filterRtm();
  if (stage === "M8") updateSolveElapsed();
  if (stage === "M6" && $("dfmea-review-form")) {
    const form = $("dfmea-review-form");
    const draft = dfmeaDrafts.get(dfmeaDraftKey(form.dataset.item));
    if (draft && draft.revision === form.dataset.revision) {
      for (const input of form.elements) {
        if (input.type === "checkbox") input.checked = draft.fields.getAll(input.name).includes(input.value);
        else if (input.name && draft.fields.has(input.name)) input.value = draft.fields.get(input.name);
      }
    }
  }
  if (background && navFocus) $("stage-nav").querySelector('[data-stage="' + navFocus + '"]')?.focus();
}
function render(background = false) {
  controls();
  const status=state.data?.status||"ready", node=$("run-status");
  const label = {complete:"Run complete",running:"Running",failed:"Run failed",interrupted:"Run interrupted",
    stopped:"Stopped",awaiting_review:"Awaiting review"}[status]||"Ready";
  const statusText = state.data?.gate ? state.data.gate + " · " + label : label;
  if (node.textContent !== statusText) node.textContent = statusText;
  node.className=status==="complete"?"good":["running","awaiting_review"].includes(status)?"warn":
    ["failed","interrupted"].includes(status)?"bad":"";
  renderCanvas();
  renderCore();
  renderMetrics();
  renderDrawer(background);
}
async function selectRun(id, explicit=true) {
  if (!id) { render(); return; }
  if (explicit) {
    clearDraft();
    selectedEvidenceRequirement = "";
    selectedDfmeaMode = "";
    rtmQuery = rtmStatus = "";
    rtmShowAll = false;
    state.run=id;
    state.data=null;
    state.concept="";
    message();
  }
  const data=await api("/api/runs/"+enc(id));
  if (state.run!==id) return;
  if (JSON.stringify(state.data)===JSON.stringify(data)) {
    if (solveActive(data)) updateSolveElapsed();
    if (drawerPending && !document.activeElement.closest?.(".wb-drawer-body")) renderDrawer(true);
    return;
  }
  const previous=state.data;
  state.data=data;
  if (!currentConcept()) {
    state.concept=data.concept||data.screening.selected_concept_id||(data.concepts[0]&&conceptId(data.concepts[0]))||"";
  }
  if (data.gate&&data.gate!==previous?.gate) {
    state.stage=data.gate;
    state.drawer=true;
    setChat(false, false);
  }
  if (data.status==="failed"&&previous?.status!=="failed") message("Run failed. Open Design → Run log & exports for details.");
  if (data.status === "stopped" && noticeSource === "stop") message("Run stopped at the review gate.");
  render(!explicit && data.gate === previous?.gate);
  if (solveActive(data)) updateSolveElapsed();
  if (data.gate && data.gate !== previous?.gate) $("stage-title").focus();
}
async function sync() {
  if (syncing||busy||Date.now()<nextPoll) return;
  syncing=true;
  try {
    state.runs=await api("/api/runs");
    const choice=state.runs.find(r=>["running","awaiting_review"].includes(r.status))||
      state.runs.find(r=>r.status==="complete")||state.runs[0];
    if (!state.run&&choice) await selectRun(choice.id);
    else if (state.run) await selectRun(state.run,false);
    else render();
    controls();
    if (noticeSource === "connection") message();
    nextPoll = Date.now() + (locked() || solveActive(state.data) ? 1500 : 5000);
  } catch (error) {
    if (noticeSource !== "connection") message("Can’t reach the Workbench. Retrying…", "connection");
    nextPoll = Date.now() + 2500;
  } finally { syncing=false; }
}
async function solve() {
  if (busy||pending||previewError||locked()) return;
  busy=true;
  controls();
  try {
    const body={gated:$("run-mode").value==="gated"};
    if (hasDraft()) Object.assign(body,{parent:state.run,concept:state.concept,parameters:state.draft});
    const job=await api("/api/runs",body);
    state.runs.unshift(job);
    state.drawer=false;
    state.stage="M4";
    state.display="cad";
    await selectRun(job.id);
  } catch (error) { message(error.message); }
  finally { busy=false; controls(); }
}
function setChat(open, restore = true) {
  if (open && state.drawer) closeDrawer(false);
  $("chat").hidden=!open;
  $("chat-toggle").setAttribute("aria-expanded",open);
  $("workspace").inert = open || state.drawer;
  if (open) $("chat-input").focus();
  else if (restore) $("chat-toggle").focus();
}
function setDrawer(stage, trigger) {
  if (!$("chat").hidden) setChat(false, false);
  if (trigger) drawerTrigger = trigger;
  state.stage=stage;
  state.drawer=true;
  renderDrawer();
  $("stage-title").focus();
}
function closeDrawer(restore = true) {
  state.drawer=false;
  renderDrawer();
  if (restore) $(drawerTrigger || (state.stage === "M8" ? "physics-toggle" : "design-toggle")).focus();
}
function showFeature(tag, focus=false) {
  feature=tag;
  $("feature-caption").textContent=tag.replaceAll("_"," ");
  $("feature-caption").hidden = false;
  if (focus && state.display !== "cad") { state.display = "cad"; renderCanvas(); }
  if (focus) viewer?.selectRegion(tag,true);
  pressed("feature",tag);
}
function addChat(role,content) {
  const line=document.createElement("div");
  line.className="wb-msg wb-msg-"+(role==="user"?"user":"bot");
  line.textContent=content;
  $("chat-log").append(line);
  $("chat-log").scrollTop=$("chat-log").scrollHeight;
  return line;
}
let chatting=false;
const history=[];
async function sendChat() {
  const input=$("chat-input"), prompt=input.value.trim();
  if (!prompt||chatting) return;
  chatting=true;
  const submit=$("chat-form").querySelector("button");
  submit.disabled=true;
  const source={run:state.run,concept:state.concept,parameters:{...state.draft}};
  const before=version;
  addChat("user",prompt);
  history.push({role:"user",content:prompt});
  input.value="";
  const line=addChat("assistant","Thinking…");
  $("chat-trace").hidden = false;
  $("chat-trace").textContent=source.concept?"Reading "+source.concept+" and run evidence":"Reading project requirements";
  try {
    const result=await api("/api/chat",{...source,messages:history.slice(-7)});
    line.textContent=result.reply;
    $("chat-provider").textContent=result.mode==="llm"?result.model:"Rules fallback";
    history.push({role:"assistant",content:result.reply.slice(0,2000)});
    let trace=result.mode==="llm"?"Model answered · "+result.provider:"Model unavailable · local rule response";
    const updates=Object.entries(result.updates);
    if (updates.length) {
      if (state.run===source.run&&state.concept===source.concept&&version===before) {
        setDraft(result.updates);
        trace="Draft · "+updates.map(([key,value])=>LABELS[key]+" "+value+" mm").join(" / ");
      } else {
        trace="Draft discarded · active run, concept, or dimensions changed";
      }
    }
    $("chat-trace").textContent=trace;
  } catch (error) { line.textContent=error.message; $("chat-trace").textContent="Chat request failed"; }
  finally { chatting=false; submit.disabled=false; $("chat-log").scrollTop=$("chat-log").scrollHeight; }
}
function chooseConcept(cid) {
  const wasOpen = state.drawer;
  if (cid!==state.concept) { clearDraft(); state.concept=cid; }
  state.drawer=false;
  state.display="cad";
  render();
  if (wasOpen) $("concept-select")?.focus();
}
document.addEventListener("click",event=>{
  const button=event.target.closest("button");
  if (!button) return;
  if (button.dataset.locatorDraft) {
    saveWorkingLoadArtifact("/locator-draft", {concept: button.dataset.locatorDraft}, button,
      "Provisional locator STEP generated. The saved C5 geometry is unchanged.");
    return;
  }
  if (button.hasAttribute("data-use-dfmea-suggestion")) {
    const form = button.closest("form");
    const suggestion = state.data.dfmea_suggestions?.[form.dataset.item];
    if (!suggestion) return;
    for (const rating of ["severity", "occurrence", "detection"]) form.elements[rating].value = suggestion[rating];
    form.elements.review_status.value = "DRAFT";
    form.elements.action_priority.value = "";
    form.elements.priority_reference.value = "";
    rememberDfmeaDraft(form);
    message("Suggested ratings copied to the draft. Review the values before saving.");
    form.elements.severity.focus();
    return;
  }
  if (button.dataset.dfmeaMode) {
    selectedDfmeaMode = button.dataset.dfmeaMode;
    renderDrawer();
    $("dfmea-review-title")?.focus();
    return;
  }
  const linkedRequirement = button.dataset.dfmeaReq || button.dataset.batchReq;
  if (linkedRequirement) {
    selectedEvidenceRequirement = rtmQuery = linkedRequirement;
    rtmStatus = "";
    rtmShowAll = false;
    setDrawer("M7");
    $("rtm-evidence-title")?.focus();
    return;
  }
  if (button.id === "rtm-more") { rtmShowAll = !rtmShowAll; filterRtm(); return; }
  if (button.dataset.solveAction) {
    changeSolveQueue({action: button.dataset.solveAction}, button);
    return;
  }
  if (button.hasAttribute("data-m8-preflight")) {
    button.disabled = true;
    const run = state.run;
    const runBase = base();
    api(runBase + "/preflight", {}).then(report => {
      if (state.run === run) {
        state.data.preflight = report;
        renderDrawer();
        if (state.drawer && state.stage === "M8") $("stage-content").querySelector("[data-m8-preflight]")?.focus();
        message("Preflight complete · " + report.passed + " passed · " + report.failed + " failed");
      }
    }).catch(error => message(error.message)).finally(() => {button.disabled = false;});
    return;
  }
  if (button.dataset.rtmEvidence) {
    selectedEvidenceRequirement = button.dataset.rtmEvidence;
    const result = $("rtm-evidence");
    result.innerHTML = requirementEvidence(state.data, selectedEvidenceRequirement);
    result.hidden = false;
    $("stage-content").querySelectorAll("[data-rtm-evidence]").forEach(control =>
      control.setAttribute("aria-pressed", control === button));
    $("rtm-evidence-title").focus();
    return;
  }
  const {stage,concept,display,view,run,feature:tag}=button.dataset;
  if (stage) setDrawer(stage);
  if (concept) chooseConcept(concept);
  if (display) { state.display=display; renderCanvas(); }
  if (view) {
    state.display="cad";
    state.camera=view;
    renderCanvas();
    viewer?.setView(view);
    pressed("view",view);
    $("camera-menu").open = false;
    $("camera-menu").querySelector("summary").focus();
  }
  if (tag) showFeature(tag,true);
  if (run) selectRun(run).catch(error=>message(error.message));
  if (button.hasAttribute("data-stop-run")) {
    button.disabled=true;
    api(base()+"/stop",{}).then(() => {
      if (state.data?.status === "stopped") message("Run stopped at the review gate.");
      else message("Stopping this run at the current review gate.", "stop");
    })
      .catch(error=>{button.disabled=false;message(error.message);});
  }
});
$("core-panel").addEventListener("input",event=>{
  const key=event.target.dataset.dimension;
  if (key&&event.target.type==="range") setDraft({[key]:event.target.valueAsNumber});
});
$("core-panel").addEventListener("change",event=>{
  if (event.target.id==="concept-select") chooseConcept(event.target.value);
  const key=event.target.dataset.dimension;
  if (key&&event.target.type==="number") {
    if (event.target.validity.valid && Number.isFinite(event.target.valueAsNumber)) {
      setDraft({[key]:event.target.valueAsNumber});
    } else {
      event.target.value=state.draft[key]??currentConcept()?.artifact.parameters[key];
      message(LABELS[key] + " must be between " + RANGES[key][0] + " and " + RANGES[key][1] + " mm.");
    }
  }
});
$("core-panel").addEventListener("click",event=>{
  if (event.target.id==="reset-draft"&&hasDraft()) {
    const saved=currentConcept()?.artifact.parameters;
    setDraft(Object.fromEntries(Object.keys(state.draft).map(key=>[key,saved[key]])));
  }
});
$("cad-canvas").addEventListener("orbit",()=>{state.camera="iso";pressed("view","");});
$("cad-canvas").addEventListener("interface",event=>showFeature(event.detail));
$("wireframe").addEventListener("click",event=>{
  const on=event.currentTarget.getAttribute("aria-pressed")!=="true";
  event.currentTarget.setAttribute("aria-pressed",on);
  viewer?.wireframe(on);
});
$("fit").addEventListener("click",()=>{
  state.display="cad";
  renderCanvas();
  viewer?.setView(state.camera);
  pressed("view",state.camera);
  $("camera-menu").open=false;
  $("camera-menu").querySelector("summary").focus();
});
$("register").addEventListener("click",()=>{
  if (viewer?.register()) { blueprint=String(Date.now());message("Outline registered for this concept."); }
});
$("chat-toggle").addEventListener("click",()=>setChat($("chat").hidden));
$("chat-close").addEventListener("click",()=>setChat(false));
$("design-toggle").addEventListener("click",()=>{
  if (state.drawer&&state.stage!=="M8") closeDrawer();
  else setDrawer("M4", "design-toggle");
});
$("physics-toggle").addEventListener("click",()=>{
  if (state.drawer&&state.stage==="M8") closeDrawer();
  else setDrawer("M8", "physics-toggle");
});
$("design-close").addEventListener("click",()=>closeDrawer());
$("run-select").addEventListener("change",event=>selectRun(event.currentTarget.value).catch(error=>message(error.message)));
$("run-new").addEventListener("click",solve);
$("chat-form").addEventListener("submit",event=>{event.preventDefault();sendChat();});
$("chat-input").addEventListener("keydown",event=>{
  if (event.key==="Enter"&&!event.shiftKey&&!event.isComposing) {event.preventDefault();sendChat();}
});
document.addEventListener("keydown",event=>{
  if (event.key!=="Escape") return;
  if (!$("chat").hidden) setChat(false);
  else if (state.drawer) closeDrawer();
  else if ($("camera-menu").open) {
    $("camera-menu").open=false;
    $("camera-menu").querySelector("summary").focus();
  }
});
document.addEventListener("input", event => {
  const form = event.target.closest("#dfmea-review-form");
  if (form) {
    rememberDfmeaDraft(form);
    return;
  }
  if (event.target.id !== "rtm-search") return;
  rtmQuery = event.target.value;
  rtmShowAll = false;
  filterRtm();
});
async function changeSolveQueue(body, button) {
  if (busy) return;
  const run = state.run;
  busy = button.disabled = true;
  try {
    await api(base() + "/solve-queue", body);
    if (state.run === run) {
      await selectRun(run, false);
      renderDrawer();
      if (state.stage === "M8") {
        const display = $("solve-queue-display");
        display?.querySelector("[data-solve-action]")?.focus();
        if (!display?.contains(document.activeElement)) $("stage-title")?.focus();
      }
      nextPoll = 0;
      message(body.action === "cancel" ? "Cancellation requested." :
        body.action === "resume" ? "Resumed the unfinished cases." : "CalculiX queue started.");
    }
  } catch (error) {
    message(error.message);
  } finally {
    busy = button.disabled = false;
    controls();
  }
}

async function saveWorkingLoadArtifact(route, body, button, notice) {
  if (busy) return;
  const run = state.run;
  busy = button.disabled = true;
  try {
    await api(base() + route, body);
    if (state.run === run) {
      await selectRun(run, false);
      renderDrawer();
      $("stage-title")?.focus();
      message(notice);
    }
  } catch (error) {
    message(error.message);
  } finally {
    busy = button.disabled = false;
    controls();
  }
}

document.addEventListener("submit", event => {
  const form = event.target;
  if (form.id !== "working-load-assembly-form") return;
  event.preventDefault();
  const body = Object.fromEntries(new FormData(form));
  body.confirmed = Boolean(body.confirmed);
  saveWorkingLoadArtifact("/working-load-assembly", body, form.querySelector('button[type="submit"]'),
    "Assembly review saved. Select the working-load case in Run CalculiX.");
});

document.addEventListener("submit", async event => {
  const form = event.target;
  if (form.id !== "dfmea-review-form") return;
  event.preventDefault();
  if (busy) return;
  const fields = new FormData(form);
  const body = {...Object.fromEntries(fields), item_id: form.dataset.item,
    revision: Number(form.dataset.revision), evidence_ids: fields.getAll("evidence_ids")};
  for (const key of ["severity", "occurrence", "detection"]) body[key] = body[key] ? Number(body[key]) : null;
  for (const key of ["action_priority", "due_date"]) body[key] = body[key] || null;
  const run = state.run;
  const draftKey = dfmeaDraftKey(body.item_id);
  const button = form.querySelector('button[type="submit"]');
  busy = button.disabled = true;
  try {
    await api(base() + "/dfmea-review", body);
    dfmeaDrafts.delete(draftKey);
    if (state.run === run) {
      await selectRun(run, false);
      renderDrawer();
      if (state.stage === "M6") $("dfmea-review-title")?.focus();
      message("Saved " + body.item_id + " review.");
    }
  } catch (error) { message(error.message); }
  finally { busy = button.disabled = false; controls(); }
});
document.addEventListener("change", event => {
  if (event.target.id === "rtm-status") {
    rtmStatus = event.target.value;
    rtmShowAll = false;
    filterRtm();
    return;
  }
  const form = event.target.closest("#evidence-form");
  if (!form) return;
  const activity = verificationActivities(state.data.dvp).find(item => item.dvp_id === form.elements.activity_id.value);
  if (event.target.name === "activity_id") {
    form.elements.requirement_id.replaceChildren(new Option("Choose a requirement", ""),
      ...(activity?.req_ids || []).map(id => new Option(id, id)));
    $("evidence-criterion").textContent = activity ? verificationCriterion(activity) : "";
    form.elements.closes_requirement.checked = false;
  }
  const entry = state.data.evidence?.requirements[form.elements.requirement_id.value];
  if (["activity_id", "requirement_id"].includes(event.target.name)) {
    const criteria = (entry?.criteria || []).filter(item => item.activity_id === form.elements.activity_id.value);
    form.elements.criterion_id.replaceChildren(new Option("Whole activity report", ""),
      ...criteria.map(item => new Option(item.text, item.id)));
  }
  const criterionSelected = Boolean(form.elements.criterion_id.value);
  const outcome = form.elements.outcome;
  const requiresWorkingLoadEvidence = form.elements.requirement_id.value === "SRB-PER-001";
  const screeningOnly = screeningActivity(activity);
  const passed = outcome.querySelector('option[value="PASSED"]');
  const notApplicable = outcome.querySelector('option[value="NOT_APPLICABLE"]');
  passed.disabled = screeningOnly;
  notApplicable.disabled = !criterionSelected || requiresWorkingLoadEvidence || screeningOnly;
  if (outcome.selectedOptions[0]?.disabled) outcome.value = "EVALUATED";
  const closure = form.elements.closes_requirement;
  closure.disabled = !entry?.can_sign_off || outcome.value !== "PASSED" || criterionSelected;
  if (closure.disabled || ["activity_id", "requirement_id", "criterion_id"].includes(event.target.name)) closure.checked = false;
  $("evidence-sign-off-status").textContent = screeningOnly ?
    "Screening evidence is available for comparison. Use the linked verification activity to sign off." :
    !entry ? "" : entry.can_sign_off ?
    "To sign off, choose Whole activity report and Passed." :
    requiresWorkingLoadEvidence ? "Sign-off needs passing analysis from a current reviewed working-load assembly and a passing physical rig report." :
    "Sign-off requires passing evidence or a documented not-applicable disposition for every linked criterion and resolution of failed reports.";
});
document.addEventListener("submit", async event => {
  const form = event.target;
  if (!["evidence-form", "evidence-solve-form"].includes(form.id)) return;
  event.preventDefault();
  if (busy) return;
  const fields = Object.fromEntries(new FormData(form));
  const button = form.querySelector("button[type=submit]");
  if (form.id === "evidence-solve-form") {
    const body = {action: "start", allow_exploratory: Boolean(fields.allow_exploratory)};
    if (fields.activity_id) body.activity_ids = [fields.activity_id];
    await changeSolveQueue(body, button);
    return;
  }
  const body = {...fields, criterion_id: fields.criterion_id || null, closes_requirement: Boolean(fields.closes_requirement)};
  const run = state.run;
  busy = true;
  button.disabled = true;
  try {
    const record = await api(base() + "/evidence", body);
    if (state.run === run) {
      selectedEvidenceRequirement = record.requirement_ids[0];
      await selectRun(run, false);
      renderDrawer();
      if (state.stage === "M7") $("rtm-evidence-title")?.focus();
      message(record.closes_requirement ? "Requirement sign-off saved." :
        "Evidence saved · " + record.outcome.toLowerCase().replaceAll("_", " "));
    }
  } catch (error) {
    message(error.message);
  } finally {
    busy = false;
    button.disabled = false;
    controls();
  }
});
document.addEventListener("submit",async event=>{
  if (event.target.id!=="review-form") return;
  event.preventDefault();
  const data=Object.fromEntries(new FormData(event.target));
  const url=base();
  try {
    const reviews=await api(url+"/review",{...data,stage:state.stage});
    if (url===base()) {state.data.reviews=reviews;renderDrawer();message("Engineer review recorded.");}
  } catch (error) {message(error.message);}
});
api("/api/project").then(({assistant})=>{$("chat-provider").textContent=assistant.model;}).catch(error=>message(error.message));
sync();
setInterval(sync,1800);
