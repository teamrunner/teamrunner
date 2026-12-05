// SPDX-License-Identifier: GPL-3.0-or-later
// Copyright 2026 Kumar Muthuraman
"use strict";

let runSetup = null, rerunSource = null, liveJob = null, eventSource = null;
let liveConversation = null, liveTotals = {known:0, unknown:false, turns:0};
let liveData = {events:[], members:[], artifacts:[], raw_files:[]}, seenEvents = new Set(), liveRender = null;
let waitingTimer = null;

function quoteArg(value) {
  const text = String(value);
  return runSetup?.windows ? "'" + text.replace(/'/g, "''") + "'" : "'" + text.replace(/'/g, "'\"'\"'") + "'";
}
// What one real run would cost, as an experiment's plan says it (review 2026-11-16, U9).
function estimateLine(estimate) {
  if (!estimate) return "";
  if (estimate.too_long) return `No estimate: ${estimate.note}`;
  if (estimate.unpriced?.length) return `No estimate: ${estimate.note}`;
  if (estimate.typical_usd === 0 && estimate.most_usd === 0) return "This team’s models cost nothing to call (the demo, or a local model).";
  if (typeof estimate.typical_usd !== "number") return "";
  const most = typeof estimate.most_usd === "number" ? `; at most ≈ ${cost(estimate.most_usd)} if every reply ran to its limit, which real runs rarely approach` : "";
  // A long flow is walked fewer times than usual, within a time limit (review 2026-11-21, NU5).
  const few = estimate.walks < estimate.of ? ` The flow is long: this is from ${estimate.walks} of the usual ${estimate.of} walks through it.` : "";
  return `Estimated ≈ ${cost(estimate.typical_usd)} a run with its default inputs, at list prices${most}. Tools are extra.${few}`;
}
// The estimate is asked for only once a real run is in view, and apart from the dialog's own
// request: it walks every turn of the flow, which a rehearsal never needs and a long flow
// makes slow (review 2026-11-21, NU5).
function wantEstimate() {
  const setup = runSetup;
  if (!setup || setup.estimate !== undefined || setup.estimating) return;
  setup.estimating = true;
  api("/api/run-estimate" + pathQuery(setup.team)).then(result => { setup.estimate = result.estimate; }, () => { setup.estimate = null; })
    .finally(() => { setup.estimating = false; if (runSetup === setup && byId("run-dialog").open) updateRunForm(); });
}
function updateRunForm() {
  const mode = byId("input-mode").value, rehearsal = byId("run-rehearse").checked;
  for (const id of ["run-message", "run-message-label"]) byId(id).hidden = Boolean(rerunSource) || mode !== "message";
  for (const id of ["run-file", "run-file-label"]) byId(id).hidden = Boolean(rerunSource) || !["file", "task"].includes(mode);
  byId("input-mode").disabled = Boolean(rerunSource);
  byId("input-mode").hidden = Boolean(rerunSource);
  byId("input-mode-label").hidden = Boolean(rerunSource);
  byId("rerun-inputs").hidden = !rerunSource;
  byId("start-run").textContent = rehearsal ? "Rehearse team" : "Run with models";
  if (!rehearsal) wantEstimate();
  byId("run-cost-note").textContent = rehearsal ? "Free: placeholder words and random answers to test the flow. No model or tool is called." : `${runSetup?.estimating ? "Working out what a run would cost…" : estimateLine(runSetup?.estimate)} Live runs send inputs to configured model/tool providers, or through our gateway for the sponsored demo. Do not send sensitive data to the demo. All costs are estimates; actual charges may exceed estimates and budgets. Monitor provider billing. See About & notices.`;
  let shown = runSetup?.command_base || "teamrunner run";
  if (rerunSource) {
    const inputs = Object.values(runData.record.inputs || {});
    if (inputs.some(item => !item.file)) shown += " --task-file recorded-inputs.yaml";
    for (const item of inputs.filter(item => item.file)) shown += " --file " + quoteArg(item.file.original.replace(/\\/g, "/").split("/").pop());
  }
  else if (mode === "message") shown += " --message " + quoteArg(byId("run-message").value);
  else if (["file", "task"].includes(mode)) shown += (mode === "file" ? " --file " : " --task-file ") + quoteArg(byId("run-file").files[0]?.name || "your-input-file");
  if (rehearsal) shown += " --rehearse";
  byId("run-form-command").textContent = shown;
}
async function showRunForm(rerun = false) {
  if (dirty) { fileView(); notice("Save your changes before starting a run."); return; }
  // The team to run: the one in Files, or the team a saved run in view belongs to.
  const teamOf = run => { const parts = run.split("/"), at = parts.lastIndexOf("runs"); return at >= 0 ? parts.slice(0, at).join("/") : runSource; };
  let path = !byId("files-workspace").hidden ? teamContext() : runData && !byId("run-workspace").hidden && byId("live-run").hidden ? teamOf(runData.summary.path) : runSource || teamContext();
  rerunSource = rerun && runData ? runData.summary.path : null;
  if (rerunSource) {
    const parts = rerunSource.split("/"), at = parts.lastIndexOf("runs");
    if (at >= 0 && typeof runData.record.entry === "string") path = [...parts.slice(0, at), ...runData.record.entry.split("/").slice(1)].join("/");
  }
  try {
    runSetup = await api("/api/run-setup" + pathQuery(path));
    byId("run-form-title").textContent = `${rerunSource ? "Re-run" : "Run"} ${runSetup.name}`;
    byId("run-form-help").textContent = rerunSource ? "Use the recorded inputs with the current saved team files. This does not restore historical member versions. For the equivalent CLI command, put these inputs in recorded-inputs.yaml." : "The team is validated before starting. Only one run can be in progress.";
    byId("input-mode").value = "defaults"; byId("run-message").value = ""; byId("run-file").value = "";
    byId("run-form-error").textContent = "";
    byId("run-rehearse").checked = rerunSource ? Boolean(runData.record.rehearsal) : runSetup.default_rehearse;
    byId("rerun-inputs").textContent = rerunSource ? JSON.stringify({inputs:Object.fromEntries(Object.entries(runData.record.inputs || {}).filter(([,item]) => !item.file).map(([name,item]) => [name,item.value]))}, null, 2) : "";
    updateRunForm(); byId("run-dialog").showModal();
  } catch (error) { (!byId("files-workspace").hidden ? notice : !byId("run-workspace").hidden ? runNotice : runsNotice)(error.message); }
}
function upload(file) {
  if (!file) return Promise.reject(new Error("Choose an input file."));
  if (file.size > 8 * 1024 * 1024) return Promise.reject(new Error("Choose a file no larger than 8 MB."));
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve({name:file.name, base64:String(reader.result).split(",")[1]});
    reader.onerror = () => reject(new Error("The file could not be read."));
    reader.readAsDataURL(file);
  });
}
byId("run-form").addEventListener("submit", async event => {
  event.preventDefault(); byId("start-run").disabled = true; byId("run-form-error").textContent = "";
  try {
    const report = await validate(false, runSetup.team);
    if (!report) throw new Error("The team could not be validated.");
    if (!report.ok) {
      byId("run-dialog").close(); fileView(); notice("Fix the validation errors below before running.");
      byId("validation").scrollIntoView({block:"nearest"}); return;
    }
    const data = {path:runSetup.team, rehearse:byId("run-rehearse").checked, mode:byId("input-mode").value};
    if (rerunSource) data.rerun = rerunSource;
    else if (data.mode === "message") data.message = byId("run-message").value;
    else if (["file", "task"].includes(data.mode)) data.upload = await upload(byId("run-file").files[0]);
    const job = await api("/api/start", data);
    byId("run-dialog").close(); runSource = runSetup.team; connectJob(job); runView();
  } catch (error) { byId("run-form-error").textContent = error.message; }
  finally { byId("start-run").disabled = false; }
});
function updateLiveStatus(state) {
  liveJob = state;
  if (state.crash) showCrash(state.crash, `run ${state.id}`);
  if (!state.done) { byId("run-dot").textContent = " ●"; byId("run-dot").title = "A run is in progress"; }
  byId("live-title").textContent = `${state.rehearse ? "Rehearsal" : "Run"} · ${state.name || runSetup?.name || state.team || "."}`;
  byId("run-dot").hidden = Boolean(state.done);
  if (!byId("live-run").hidden) byId("run-bar-title").textContent = `${byId("live-title").textContent} · ${state.done ? state.state : "in progress"}`;
  byId("show-live").hidden = state.done || !byId("live-run").hidden;
  const who = state.speaking ? ` · current turn: ${state.speaking.member}${state.speaking.stage ? " · " + state.speaking.stage : ""}` : "";
  byId("live-status").textContent = `${state.state}${who}${state.reason ? " · " + state.reason : ""}`;
  byId("stop-run").disabled = state.done || state.state === "stopping";
  byId("stop-run").textContent = state.state === "stopping" ? "Stopping…" : "Stop run";
  byId("browse-finished").hidden = !state.done || !state.folder;
  byId("live-command").textContent = state.command;
  showApproval(state);
  const problems = state.check?.problems || [];
  byId("live-check").hidden = !problems.length;
  byId("live-check").textContent = problems.map(p => `${p.what} · ${p.who.join(", ")}: ${p.wrong}\n${p.fix}`).join("\n\n");
}
// A connection's server asks the person to approve one call (D181). Only a click answers it:
// Escape does not close the dialog, and the run waits until the person chooses.
let shownApproval = null; const answeredApprovals = new Set();
function showApproval(state) {
  const dialog = byId("approval-dialog"), asked = !state.done && state.approval;
  if (!asked) { shownApproval = null; if (dialog.open) dialog.close(); return; }
  if (answeredApprovals.has(asked.id) || (shownApproval === asked.id && dialog.open)) return;
  shownApproval = asked.id;
  byId("approval-title").textContent = `${asked.connection} asks you to approve ${asked.tool}`;
  byId("approval-message").textContent = asked.message || "";
  byId("approval-arguments").textContent = asked.arguments || "{}";
  byId("approval-error").textContent = "";
  const box = byId("approval-choices"); box.replaceChildren();
  for (const choice of asked.choices) {
    const button = document.createElement("button"); button.type = "button"; button.textContent = choice;
    button.addEventListener("click", () => answerApproval(asked.id, choice)); box.append(button);
  }
  openApproval();
}
// The keyboard goes to the question, not to a choice, and for half a second no choice is taken:
// a Return or space typed in the editor as the question arrives answered it (review 2026-12-04, TS3).
// Every opening goes through here, the one after Escape too (review of the fixes, PS4).
function openApproval() {
  const dialog = byId("approval-dialog");
  if (!dialog.open) dialog.showModal();
  approvalShownAt = performance.now();
  byId("approval-message").focus();
}
let approvalShownAt = 0;
async function answerApproval(id, choice) {
  if (performance.now() - approvalShownAt < 500) return;
  try { const state = await api("/api/approve", {id:liveJob.id, approval:id, choice}); answeredApprovals.add(id); byId("approval-dialog").close(); updateLiveStatus(state); }
  catch (error) { byId("approval-error").textContent = error.message; }
}
byId("approval-none").addEventListener("click", () => { if (shownApproval) answerApproval(shownApproval, null); });
byId("approval-dialog").addEventListener("cancel", event => event.preventDefault());
// Browsers let Escape close a dialog the person has not clicked in yet: an unanswered question comes back.
byId("approval-dialog").addEventListener("close", () => {
  const asked = liveJob && !liveJob.done && liveJob.approval;
  if (serverGone) return;  // closed because TeamRunner stopped: the page's text must stay reachable (TB15)
  if (asked && asked.id === shownApproval && !answeredApprovals.has(asked.id)) openApproval();
});
function renderLive() {
  if (liveRender !== null) cancelAnimationFrame(liveRender);
  liveRender = null;
  const target = byId("live-events"), nearEnd = target.scrollHeight - target.scrollTop - target.clientHeight < 100;
  const previousCount = liveConversation?.count || 0;
  liveConversation = renderConversation(liveData, target, !liveJob?.done, liveConversation);
  if (nearEnd) target.scrollTop = target.scrollHeight;
  for (const event of liveData.events.slice(previousCount)) {
    if (["agent_message", "retry", "tool_call"].includes(event.event)) {
      if (typeof event.cost_usd === "number") liveTotals.known += event.cost_usd;
      else if (event.event !== "tool_call") liveTotals.unknown = true;
    }
    if (event.event === "agent_message") liveTotals.turns++;
  }
  const {known, unknown, turns} = liveTotals;
  byId("live-cost").textContent = `${turns} recorded turns · ${unknown ? "known cost" : "recorded cost"} ≈ ${cost(known)}${unknown ? " · some costs not reported" : ""}`;
}
// A model call failed and will be tried again: say so while the run waits, then let the
// next event wipe it. The retry stays in events.jsonl but not in the conversation.
function showWaiting(event) {
  clearWaiting();
  const who = String(event.instance_path || "a member").split("/").pop();
  const reason = String(event.reason || "the model did not answer").replace(/\s+/g, " ");
  const until = Date.now() + (Number(event.wait_ms) || 0), next = (Number(event.attempt) || 1) + 1;
  const box = byId("live-waiting");
  const tick = () => {
    const left = Math.ceil((until - Date.now()) / 1000);
    box.textContent = left > 0
      ? `↻ ${who}: ${reason} · trying again in ${left}s (try ${next}). The run is still working.`
      : `↻ ${who}: trying again (try ${next}); waiting for the model's reply…`;
  };
  tick(); box.hidden = false; waitingTimer = setInterval(tick, 1000);
}
function clearWaiting() {
  if (waitingTimer !== null) clearInterval(waitingTimer);
  waitingTimer = null; byId("live-waiting").hidden = true; byId("live-waiting").textContent = "";
}
function connectJob(job) {
  if (eventSource) eventSource.close();
  if (liveRender !== null) cancelAnimationFrame(liveRender);
  liveConversation = null; liveTotals = {known:0, unknown:false, turns:0};
  liveJob = job; liveData = {events:[], members:[], artifacts:[], raw_files:[], digest:[], summary:{team:job.name || job.team || "run", path:`live:${job.id}`}};
  seenEvents = new Set(); clearWaiting(); byId("live-picture").hidden = true;
  showRunPane("live"); byId("live-connection").textContent = "Connecting to the run log…";
  updateLiveStatus(job); renderLive();
  eventSource = new EventSource("/api/live-events?" + new URLSearchParams({id:job.id, token}));
  eventSource.addEventListener("status", event => { updateLiveStatus(JSON.parse(event.data)); byId("live-connection").textContent = "Live log connected."; });
  eventSource.addEventListener("log", event => {
    const value = JSON.parse(event.data); if (seenEvents.has(value.seq)) return;
    seenEvents.add(value.seq); liveData.events.push(value);
    if (value.event === "retry" && value.kind === "provider") showWaiting(value); else clearWaiting();
    if (value.event === "run_started") liveData.members = Array.isArray(value.members) ? value.members : [];
    if (!liveRender) liveRender = requestAnimationFrame(renderLive);
  });
  // The run timeline as it grows: the server sends its rows after each new event.
  eventSource.addEventListener("digest", event => {
    liveData.digest = JSON.parse(event.data);
    showRunTimeline(byId("live-picture"), liveData, sequence => showMessage(sequence, byId("live-events")));
  });
  eventSource.addEventListener("log-warning", event => { byId("live-connection").textContent = JSON.parse(event.data).message; });
  eventSource.addEventListener("done", event => {
    updateLiveStatus(JSON.parse(event.data)); renderLive(); eventSource.close(); clearWaiting();
    byId("live-connection").textContent = "The run finished. Its files stay in the run folder.";
    loadRuns(); refreshTree();
    // Once it is saved, the run in view becomes the saved run: the same tabs, plus its output.
    // Only when the Run tab is in view: elsewhere the tab says it finished, and shows it when
    // chosen (review 2026-11-16, U3).
    if (liveJob.folder && !byId("live-run").hidden && !byId("run-workspace").hidden) openRun(liveJob.folder);
    else if (liveJob.folder && byId("run-workspace").hidden) finishedUnseen(liveJob.folder);
  });
  // An interrupted log is retried. If TeamRunner itself has stopped, the run stopped with it (U2).
  eventSource.onerror = () => {
    if (liveJob.done) return;
    byId("live-connection").textContent = "Connection interrupted; reconnecting…";
    api("/api/job").then(() => { if (!liveJob.done) byId("live-connection").textContent = "Connection interrupted; reconnecting. The run continues on your computer."; })
      .catch(() => { if (!serverGone) return; eventSource.close(); byId("live-connection").textContent = "TeamRunner has stopped running on your computer, so this run stopped with it. What it recorded so far is kept in its run folder."; });
  };
}
byId("stop-run").addEventListener("click", async () => {
  if (!liveJob) return;
  try { updateLiveStatus(await api("/api/stop", {id:liveJob.id})); }
  catch (error) { byId("live-connection").textContent = error.message; }
});
byId("browse-finished").addEventListener("click", () => openRun(liveJob.folder));
// In an experiment, the button opens it in the Experiments tab; running it from the page comes later.
byId("run-team").addEventListener("click", () => experimentContext ? openExperiment(experimentContext) : showRunForm());
byId("run-from-history").addEventListener("click", () => showRunForm());
byId("run-from-run").addEventListener("click", () => showRunForm());
byId("rerun").addEventListener("click", () => showRunForm(true));
byId("cancel-run-form").addEventListener("click", () => byId("run-dialog").close());
for (const id of ["input-mode", "run-rehearse", "run-file"]) byId(id).addEventListener("change", updateRunForm);
byId("run-message").addEventListener("input", updateRunForm);
workspaceReady.then(() => api("/api/job")).then(job => { if (job.active !== null) { runSource = job.team; connectJob(job); runView(); } }).catch(() => {});
