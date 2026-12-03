// Takeoff AI - guided UI: 1 Tender -> 2 Upload -> 3 Check levels -> 4 Workbook. No build step.
const $ = (s) => document.querySelector(s);
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const fmt = (n, d = 2) => (n === null || n === undefined || n === "" ? "" : Number(n).toLocaleString(undefined, { maximumFractionDigits: d }));
const S = { project: null, drawings: [], levels: null, glossary: null, step: 1, open: new Set(), poll: null, chosen: [] };
const SLAB_ROWS = [["slab_pt_fp", "PT FP"], ["slab_pt_fp_ext", "PT FP EXT"], ["slab_pt_fs", "PT FS"], ["slab_pt_bb", "PT BB"],
                   ["slab_pt_bb_ext", "PT BB EXT"], ["slab_pt_oneway", "PT FP One way"]];

// ---------------------------------------------------------------- helpers
async function api(path, opts = {}) {
  const isForm = opts.body instanceof FormData;
  const res = await fetch(`/api${path}`, {
    ...opts, headers: opts.body && !isForm ? { "Content-Type": "application/json" } : {},
    body: opts.body && !isForm ? JSON.stringify(opts.body) : opts.body,
  });
  if (!res.ok) {
    let msg = await res.text();
    try { msg = JSON.parse(msg).detail || msg; } catch {}
    toast(msg, true);
    throw new Error(msg);
  }
  return res.json();
}
function toast(msg, err = false) {
  const t = $("#toast");
  t.textContent = msg; t.className = "toast" + (err ? " err" : ""); t.hidden = false;
  clearTimeout(t._h); t._h = setTimeout(() => (t.hidden = true), err ? 6000 : 3000);
}
function reviewer() {
  const r = $("#reviewer").value.trim();
  try { localStorage.setItem("reviewer", r); } catch {}
  return r;
}
function needReviewer() {
  if (reviewer()) return true;
  toast("Type your name at the top right first - approvals are signed with it.", true);
  $("#reviewer").focus();
  return false;
}
try { $("#reviewer").value = localStorage.getItem("reviewer") || ""; } catch {}

// ---------------------------------------------------------------- home
async function goHome() {
  clearInterval(S.poll);
  $("#project").hidden = true; $("#glossary").hidden = true; $("#home").hidden = false; $("#crumb").textContent = ""; navOn("nav-tenders");
  history.replaceState(null, "", "#");
  const list = await api("/projects");
  $("#project-list").innerHTML = list.length ? list.map((p) =>
    `<div class="proj" onclick="openProject(${p.id})"><span><b>${esc(p.name)}</b> <span class="small">${esc(p.tender_ref)}</span></span>
     <span class="small">${new Date(p.created_at).toLocaleDateString()}</span></div>`).join("")
    : `<p class="hint">No tenders yet - start one on the left.</p>`;
}
$("#new-project").addEventListener("submit", async (e) => {
  e.preventDefault();
  const p = await api("/projects", { method: "POST", body: Object.fromEntries(new FormData(e.target)) });
  e.target.reset();
  openProject(p.id, 2);
});

// ---------------------------------------------------------------- project + stepper
async function openProject(id, step) {
  if (S.project?.id !== id) S.res = null;
  $("#home").hidden = true; $("#glossary").hidden = true; $("#project").hidden = false;
  S.glossary ||= await api("/glossary");
  history.replaceState(null, "", `#p${id}`);
  await refresh(id);
  if (!step) step = !S.drawings.length ? 2 : S.drawings.some(busy) ? 2 : S.levels?.summary.needs_check || S.levels?.summary.ready ? 3 : 4;
  goStep(step);
  clearInterval(S.poll);
  S.poll = setInterval(async () => { if (S.drawings.some(busy)) { await refresh(); renderStep(); } }, 2000);
}
const busy = (d) => ["uploaded", "processing", "cancelling"].includes(d.status);

async function refresh(id = S.project.id) {
  const data = await api(`/projects/${id}`);
  S.project = data.project; S.drawings = data.drawings;
  S.levels = S.drawings.length && !S.drawings.some(busy) ? await api(`/projects/${id}/levels`) : null;
  $("#crumb").innerHTML = `<a href="#" onclick="goHome();return false;">Back to tenders</a> &nbsp;/&nbsp; ${esc(S.project.name)}${S.project.tender_ref ? " · " + esc(S.project.tender_ref) : ""}`;
  navOn("nav-tenders");
  $("#s4-name").textContent = profOf(S.project.profile)?.output === "workbook" ? "Workbook" : "Estimate";
  // stepper state
  const sum = S.levels?.summary;
  const marks = { 1: true, 2: S.drawings.length && !S.drawings.some(busy), 3: sum && sum.levels && !sum.needs_check && !sum.ready };
  document.querySelectorAll("#stepper button").forEach((b) => b.classList.toggle("done", !!marks[b.dataset.step]));
  $("#s2-sub").textContent = S.drawings.some(busy) ? "reading…" : S.drawings.length ? `${S.drawings.length} file(s)` : "add the PDFs";
  $("#s3-sub").textContent = sum ? (sum.needs_check || sum.ready ? `${(sum.approved || 0)}/${sum.levels} levels approved` : "all approved") : "approve each level";
}
document.querySelectorAll("#stepper button").forEach((b) => b.addEventListener("click", () => goStep(+b.dataset.step)));
function goStep(n) {
  S.step = n;
  document.querySelectorAll("#stepper button").forEach((b) => b.classList.toggle("active", +b.dataset.step === n));
  document.querySelectorAll(".step").forEach((el) => (el.hidden = el.id !== `step-${n}`));
  renderStep();
  window.scrollTo({ top: 0, behavior: "smooth" });
}
function renderStep() {
  if (S.step === 1) renderTender();
  if (S.step === 2) renderUpload();
  if (S.step === 3) { renderLevels(); autoPlan(); }
  if (S.step === 4) renderResults();
}

// ---------------------------------------------------------------- step 1
function renderTender() {
  const f = $("#edit-project");
  ["name", "tender_ref", "client", "consultant"].forEach((k) => (f.elements[k].value = S.project[k] || ""));
  if (f.elements.profile) { f.elements.profile.value = S.project.profile || ""; profDesc(f.elements.profile); }
}
$("#edit-project").addEventListener("submit", async (e) => {
  e.preventDefault();
  const body = Object.fromEntries(new FormData(e.target));
  const changed = (body.profile || "") !== (S.project.profile || "");
  await api(`/projects/${S.project.id}`, { method: "PATCH", body });
  if (changed && S.drawings.length && confirm(`The estimating profile is now "${profOf(body.profile)?.label}".\n\nRe-read the drawings so every level is measured under it? Review edits on these drawings are discarded. (Cancel keeps the current reading - the estimate and inspector already use the new profile's names and allowances.)`)) {
    await api(`/projects/${S.project.id}/reprocess`, { method: "POST" });
    S.res = null; await refresh(); toast("Re-reading the drawings under the new profile"); goStep(2); return;
  }
  S.res = null; await refresh(); toast("Saved"); goStep(2);
});

// ---------------------------------------------------------------- step 2
const dz = $("#dropzone");
["dragenter", "dragover"].forEach((ev) => dz.addEventListener(ev, (e) => { e.preventDefault(); dz.classList.add("over"); }));
["dragleave", "drop"].forEach((ev) => dz.addEventListener(ev, (e) => { e.preventDefault(); dz.classList.remove("over"); }));
dz.addEventListener("drop", (e) => addChosen(e.dataTransfer.files));
$("#files").addEventListener("change", (e) => { addChosen(e.target.files); e.target.value = ""; });
function addChosen(files) {
  [...files].forEach((f) => { if (!S.chosen.some((c) => c.name === f.name)) S.chosen.push(f); });
  renderChosen();
}
function renderChosen() {
  $("#chosen").innerHTML = S.chosen.map((f, i) => `<li><span>${esc(f.name)} <span class="small">${(f.size / 1048576).toFixed(1)} MB</span></span>
    <button onclick="S.chosen.splice(${i},1);renderChosen()">Remove</button></li>`).join("");
  $("#upload-btn").disabled = !S.chosen.length;
  $("#upload-btn").textContent = S.chosen.length ? `Upload & read ${S.chosen.length} file(s)` : "Upload & read drawings";
}
$("#upload-btn").addEventListener("click", async () => {
  // One file per request: keeps each upload under Cloudflare's 100 MB limit when shared through a tunnel.
  const big = S.chosen.filter((f) => f.size > 95 * 1048576);
  if (big.length) return toast(`${big.map((f) => f.name).join(", ")} is over 95 MB - too big to send through the share link. Split the PDF or use the app on this computer (localhost).`, true);
  const dup = S.chosen.filter((f) => S.drawings.some((d) => d.filename === f.name));
  if (dup.length && !confirm(`${dup.map((f) => f.name).join(", ")} ${dup.length > 1 ? "are" : "is"} already uploaded to this tender.\n\nUpload again anyway? (Reading the same file twice only takes longer. To read it again, use "Re-read all drawings" instead.)`)) {
    S.chosen = S.chosen.filter((f) => !dup.includes(f)); renderChosen(); return;
  }
  const files = [...S.chosen];
  $("#upload-btn").disabled = true;
  for (let i = 0; i < files.length; i++) {
    $("#upload-btn").textContent = `Uploading ${i + 1} of ${files.length}: ${files[i].name}…`;
    const fd = new FormData();
    fd.append("files", files[i]);
    try {
      await uploadWithProgress(fd, files[i], i, files.length);
      S.chosen = S.chosen.filter((f) => f !== files[i]);
    } catch (e) { toast(e.message || "Upload failed", true); break; }
  }
  $("#upload-progress").hidden = true;
  renderChosen();
  await refresh(); renderUpload();
});
window.cancelDrawing = async (id, name) => {
  if (!confirm(`Stop reading ${name} and remove it? Anything read from it so far is removed too.`)) return;
  await api(`/drawings/${id}`, { method: "DELETE" });
  toast("Stopping - it disappears within a few seconds"); await refresh(); renderUpload();
};
window.removeDrawing = async (id, name) => {
  if (!confirm(`Remove ${name} and everything read from it?`)) return;
  await api(`/drawings/${id}`, { method: "DELETE" }); await refresh(); renderUpload();
};
function renderUpload() {
  const label = { uploaded: "waiting", processing: "reading…", extracted: "done", failed: "failed", cancelling: "stopping…" };
  $("#drawing-list").innerHTML = S.drawings.map((d) => `<li><span>${busy(d) ? '<span class="spin"></span>' : ""}${esc(d.filename)}</span>
    <span class="row"><span class="pill ${d.status === "extracted" ? "ok" : d.status === "failed" ? "bad" : ""}" title="${esc(d.error)}">${label[d.status] || d.status}</span>
    ${d.status === "cancelling" ? "" : busy(d) ? `<button onclick="cancelDrawing(${d.id}, '${esc(d.filename)}')">Cancel</button>`
      : `<button onclick="removeDrawing(${d.id}, '${esc(d.filename)}')">Remove</button>`}</span></li>`).join("")
    || `<li class="small">Nothing uploaded yet.</li>`;
  if (S.drawings.length && !S.drawings.some(busy)) $("#drawing-list").innerHTML += `<li class="small"><span>Updated the app or changed a setting?</span>
    <button onclick="rereadAll()">Re-read all drawings</button></li>`;
  const r = $("#results");
  if (!S.drawings.length) { r.hidden = true; return; }
  r.hidden = false;
  if (S.drawings.some(busy)) {
    if (!r.querySelector(".pbar")) {
      r.className = "results busy";
      r.innerHTML = `<h3><span class="spin"></span>Reading the drawings…</h3>`;
    }
    renderReadingProgress();
    return;
  }
  const s = S.levels.summary, L = S.levels.levels;
  const failed = S.drawings.filter((d) => d.status === "failed");
  r.className = "results";
  r.innerHTML = `<h3>✓ Drawings read</h3><ul>
      <li><b>${s.levels}</b> levels found${L.length ? ` (${esc(L[0].floor)} → ${esc(L[L.length - 1].floor)})` : ""}${
        L.some((l) => l.repeats.length) ? `, plus typical floors ${L.filter((l) => l.repeats.length).map((l) => esc(l.repeats.join(", "))).join("; ")}` : ""}</li>
      <li><b>${s.measured_sheets}</b> sheets measured, <b>${s.reference_sheets}</b> reference pages skipped (details, sections, notes)</li>
      <li><b>${s.ready || 0}</b> levels ready to approve, <b>${s.needs_check || 0}</b> need a decision from you (${s.issues} item(s))</li>
      ${L.length && L.every((l) => !l.totals.walls_m && !l.totals.cols) ? `<li class="bad"><b>No walls or column counts were found on any level.</b>
        The set probably has a second marked-up PDF with the wall lines and the estimator's text box (e.g. <i>Calcs.pdf</i>) - upload it too.</li>` : ""}
      ${failed.length ? `<li class="bad">${failed.length} file(s) failed - hover the red label for the reason</li>` : ""}
    </ul><button class="primary" onclick="goStep(3)">Next: check the levels &rarr;</button>`;
}

// ---------------------------------------------------------------- step 3
async function reloadLevels() { S.levels = await api(`/projects/${S.project.id}/levels`); await refresh(); renderLevels(); }
function statusPill(l) {
  if (l.status === "approved") return `<span class="pill done">Approved ✓</span>`;
  if (l.status === "ready") return `<span class="pill ok">Ready</span>`;
  return `<span class="pill warn">${l.issues.length} to check</span>`;
}
function renderLevels() {
  if (!S.levels) { $("#levels-table").innerHTML = `<tr><td>Upload drawings first (step 2).</td></tr>`; return; }
  const { levels, summary, unassigned_sheets, reference_sheets } = S.levels;
  const ready = levels.filter((l) => l.status === "ready").length;
  $("#approve-ready").textContent = ready ? `Approve all ${ready} ready level(s)` : "No ready levels to approve";
  $("#approve-ready").disabled = !ready;
  $("#chips").innerHTML = `<span class="chip"><b>${summary.levels}</b>levels</span>
    <span class="chip"><b>${summary.approved || 0}</b>approved</span><span class="chip"><b>${summary.ready || 0}</b>ready</span>
    <span class="chip"><b>${summary.needs_check || 0}</b>to check</span>`;
  $("#unassigned").innerHTML = unassigned_sheets.map((u) => `<div class="issue"><b>A sheet with measurements has no level: "${esc(u.title)}"</b>
    <p>Its title did not name a level. Type the level it belongs to (e.g. L2, G, BASEMENT 1), or ignore it if it is a section/detail.</p>
    <div class="row"><select onchange="pickLevel(this, 'lvl-${u.id}')">${levelOptions()}</select>
    <input id="lvl-${u.id}" placeholder="e.g. L2" hidden />
    <button onclick="setSheetLevel(${u.id})">Save level</button><button onclick="ignoreSheet(${u.id})">Ignore this sheet</button>
    <button onclick="openSheet(${u.id})">View sheet</button></div></div>`).join("");
  const rows = levels.map((l) => {
    const isOpen = S.open.has(l.floor);
    const main = `<tr class="lv ${isOpen ? "open" : ""}" onclick="toggleLevel('${esc(l.floor)}')">
      <td><b>${esc(l.floor)}</b>${l.repeats.length ? `<div class="small">also used for ${esc(l.repeats.join(", "))}</div>` : ""}</td>
      <td>${esc(l.main_slab)}</td><td class="n">${fmt(l.totals.slab_m2)}</td><td class="n">${fmt(l.totals.walls_m)}</td>
      <td class="n">${fmt(l.totals.twalls_m)}</td><td class="n">${fmt(l.totals.cols, 0)}</td><td class="n">${fmt(l.totals.edge_m)}</td>
      <td>${statusPill(l)}</td>
      <td onclick="event.stopPropagation()">${l.status === "ready" ? `<button class="primary" onclick="approveLevel('${esc(l.floor)}')">Approve</button>`
        : l.status === "approved" ? `<button onclick="reopenLevel('${esc(l.floor)}')">Reopen</button>`
        : `<button onclick="toggleLevel('${esc(l.floor)}')">${isOpen ? "Hide" : "Review"}</button>`}
        ${l.sheets.some((s) => s.extractor === "drawing") ? `<button onclick="openPlan('${esc(l.floor)}')">Drawing</button>` : ""}</td></tr>`;
    return main + (isOpen ? `<tr><td colspan="9" class="issues-cell">${renderIssues(l)}</td></tr>` : "");
  }).join("");
  $("#levels-table").innerHTML = `<tr><th>Level</th><th>Main slab</th><th class="n">Slab m²</th><th class="n">Walls m</th><th class="n">TWalls m</th>
    <th class="n">Cols</th><th class="n">Edge m</th><th>Status</th><th></th></tr>` + rows;
  $("#ref-summary").textContent = `${reference_sheets.length} reference pages - not measured (details, sections, notes, loading diagrams)`;
  $("#ref-list").innerHTML = reference_sheets.map((r) => `<li><span>${esc(r.title)}</span><button onclick="openSheet(${r.id})">View</button></li>`).join("");
  loadUnknown();
}
function levelOptions(exclude) {
  const known = (S.levels?.levels || []).map((l) => l.floor).filter((f) => f !== exclude && !/^\d+$/.test(f));
  return `<option value="">choose level…</option>` + known.map((f) => `<option>${esc(f)}</option>`).join("") +
    `<option value="__other">other (type it)…</option>`;
}
window.pickLevel = (sel, inputId) => {
  const inp = document.getElementById(inputId);
  inp.hidden = sel.value !== "__other";
  if (sel.value !== "__other") inp.value = sel.value; else { inp.value = ""; inp.focus(); }
};
window.toggleLevel = (f) => { S.open.has(f) ? S.open.delete(f) : S.open.add(f); renderLevels(); };

function renderIssues(l) {
  const zones = l.issues.filter((i) => i.kind === "SLAB_ZONE" || i.kind === "ZONE_OUT").length;
  const cards = l.issues.map((i, n) => {
    const key = `${l.floor}-${n}`;
    const acts = i.actions.map((a) => {
      if (a.input === "number") return `<input type="number" step="any" id="in-${key}" placeholder="${{ set_columns: "e.g. 18", set_walls: "metres", set_quantity: "metres" }[a.action] || "e.g. 250"}" />
        <button class="primary" onclick="resolveIssue('${esc(l.floor)}', ${i.id}, '${a.action}', '${key}')">${esc(a.label)}</button>`;
      if (a.input === "level") return `<select onchange="pickLevel(this, 'lv-${key}')">${levelOptions(l.floor)}</select>
        <input id="lv-${key}" placeholder="e.g. L2" hidden />
        <button class="primary" onclick="resolveIssue('${esc(l.floor)}', null, '${a.action}', '${key}')">${esc(a.label)}</button>`;
      if (a.input === "slab") return `<select id="cat-${key}">${SLAB_ROWS.map(([k, t]) => `<option value="${k}" ${k === i.current.category ? "selected" : ""}>${t}</option>`).join("")}</select>
        <input id="th-${key}" value="${esc(i.current.size)}" placeholder="thickness mm" />
        <button onclick="resolveIssue('${esc(l.floor)}', ${i.id}, 'set_slab', '${key}')">Save</button>`;
      if (a.input === "text") return `<input id="tx-${key}" placeholder="reason / source (optional)" style="min-width:220px" />
        <button class="primary" onclick="resolveIssue('${esc(l.floor)}', ${i.id}, '${a.action}', '${key}')">${esc(a.label)}</button>`;
      const preset = a.value !== undefined ? `, ${JSON.stringify(a.value)}` : "";
      return `<button ${a.action === "accept" ? "" : 'class="primary"'} onclick="resolveIssue('${esc(l.floor)}', ${i.id}, '${a.action}', '${key}'${preset})">${esc(a.label)}</button>`;
    }).join(" ");
    const needsWhy = i.id && i.kind !== "COLUMN_EXCEPTION" && (i.actions || []).some((a) => DECISIONS.has(a.action));
    return `<div class="issue"><b>${esc(i.title)}</b><p>${esc(i.detail)}</p>${needsWhy ? `<input class="reason" id="rs-${key}" placeholder="Reason or drawing reference (required for a decision)" />` : ""}<div class="row">${acts}
      ${["SLAB_ZONE", "ZONE_OUT", "RUN_CHECK", "COLUMN_EXCEPTION"].includes(i.kind) && l.sheets.some((s) => s.extractor === "drawing") ? `<button onclick="openPlan('${esc(l.floor)}')">See on drawing</button>`
        : i.sheet_id ? `<button onclick="openSheet(${i.sheet_id}, ${i.id})">View on drawing</button>` : ""}</div></div>`;
  }).join("");
  const bulk = (zones > 1 ? `<button onclick="resolveIssue('${esc(l.floor)}', null, 'accept_zones')">Accept all ${zones} zone suggestions</button>` : "")
    + (l.sheets.some((s) => s.extractor === "drawing") ? `<button onclick="openPlan('${esc(l.floor)}')">Open level drawing</button>` : "");
  const sheets = l.sheets.map((s, n) => `<button title="${esc(s.title)}" onclick="openSheet(${s.id})">Drawing ${n + 1}</button>`).join(" ");
  return `${cards || `<p class="hint">Nothing to decide - approve the level.</p>`}
    <div class="row">${bulk}<button class="primary" ${l.issues.length ? "disabled title='Decide the items above first'" : ""} onclick="approveLevel('${esc(l.floor)}')">Approve ${esc(l.floor)}</button>
    <span class="small">View:</span> ${sheets}</div>`;
}
window.resolveIssue = async (floor, itemId, action, key, preset) => {
  if (!needReviewer()) return;
  let value = preset !== undefined ? preset : null;
  if (preset === undefined && ["set_columns", "set_slab_thickness", "set_walls", "set_quantity"].includes(action)) {
    value = document.getElementById(`in-${key}`).value;
    if (value === "") return toast("Enter a number first.", true);
  }
  if (action === "move_level") {
    value = document.getElementById(`lv-${key}`).value.trim();
    if (!value) return toast("Choose the level first.", true);
  }
  if (action === "set_slab") value = { category: document.getElementById(`cat-${key}`).value, size: document.getElementById(`th-${key}`).value };
  if (document.getElementById(`tx-${key}`) && action.startsWith("exception_")) value = document.getElementById(`tx-${key}`).value;
  const reason = (document.getElementById(`rs-${key}`)?.value || "").trim();
  if (itemId && DECISIONS.has(action) && !reason) { document.getElementById(`rs-${key}`)?.focus(); return toast("Give a reason or drawing reference first.", true); }
  try { await api(`/projects/${S.project.id}/issues/resolve`, { method: "POST", body: { floor, item_id: itemId, action, value, reviewer: reviewer(), reason } }); } catch { return; }
  await reloadLevels();
  const l = S.levels.levels.find((x) => x.floor === floor);
  toast(l && !l.issues.length ? `${floor}: all decided - you can approve it now.` : "Saved");
};
window.approveLevel = async (floor) => {
  if (!needReviewer()) return;
  await api(`/projects/${S.project.id}/levels/${encodeURIComponent(floor)}/approve`, { method: "POST", body: { reviewer: reviewer() } });
  S.open.delete(floor); await reloadLevels(); toast(`${floor} approved`);
};
window.reopenLevel = async (floor) => {
  await api(`/projects/${S.project.id}/levels/${encodeURIComponent(floor)}/reopen`, { method: "POST", body: { reviewer: reviewer() } });
  await reloadLevels();
};
$("#approve-ready").addEventListener("click", async () => {
  if (!needReviewer()) return;
  const r = await api(`/projects/${S.project.id}/levels/approve-ready`, { method: "POST", body: { reviewer: reviewer() } });
  await reloadLevels(); toast(`Approved: ${r.approved.join(", ")}`);
});
window.setSheetLevel = async (sid) => {
  const level = document.getElementById(`lvl-${sid}`).value.trim();
  if (!level) return toast("Type a level first.", true);
  await api(`/projects/${S.project.id}/issues/resolve`, { method: "POST", body: { floor: level, action: "set_level", value: { sheet_id: sid, level }, reviewer: reviewer() } });
  await reloadLevels();
};
window.ignoreSheet = async (sid) => {
  await api(`/projects/${S.project.id}/issues/resolve`, { method: "POST", body: { floor: "Unassigned", action: "ignore_sheet", value: sid, reviewer: reviewer() } });
  await reloadLevels();
};

async function loadUnknown() {
  const list = await api(`/projects/${S.project.id}/unknown-markups`);
  $("#unknown-card").hidden = !list.length;
  const opts = `<option value="">what is it?</option>` + Object.entries(S.glossary.categories)
    .filter(([k]) => !k.startsWith("slab") && k !== "misc").map(([k, c]) => `<option value="${k}">${esc(c.label)}</option>`).join("")
    + `<option value="ignore">Ignore this colour</option>`;
  $("#unknown-list").innerHTML = list.map((u, i) => {
    const rgb = `rgb(${u.color.map((c) => Math.round(c * 255)).join(",")})`;
    return `<li><span><span style="display:inline-block;width:14px;height:14px;background:${rgb};border-radius:3px;vertical-align:-2px"></span>
      ${u.count} line(s), ${u.total_m} m <span class="small">on ${esc(u.levels.join(", "))}</span></span>
      <span class="row"><select id="uk-${i}">${opts}</select><button onclick='assignColour(${JSON.stringify(u.color)}, ${i})'>Save</button></span></li>`;
  }).join("");
}
window.assignColour = async (color, i) => {
  const category = document.getElementById(`uk-${i}`).value;
  if (!category) return toast("Choose what the colour means.", true);
  if (!confirm("Save this colour and re-read this tender's drawings? Decisions already made on those drawings are cleared.")) return;
  await api("/legend", { method: "POST", body: { subject: "Perimeter", color, category, reprocess_project: S.project.id } });
  toast("Saved - re-reading the drawings…"); await refresh(); goStep(2);
};

// ---- sheet viewer (detail)
async function openSheet(id, itemId) {
  const all = (await api(`/projects/${S.project.id}`)).sheets;
  const sh = all.find((s) => s.id === id);
  S.sheetId = id;
  $("#sheet-view").hidden = false;
  $("#sheet-title").textContent = `${sh?.title || "Sheet"} · ${sh?.floor || ""}`;
  $("#preview").src = `/api/sheets/${id}/image?t=${Date.now()}`;
  $("#cat-select").innerHTML = Object.entries(S.glossary.categories).filter(([k]) => k !== "misc")
    .map(([k, c]) => `<option value="${k}">${esc(c.label)}</option>`).join("");
  const items = await api(`/projects/${S.project.id}/items?sheet_id=${id}`);
  const shown = items.filter((i) => !i.evidence?.warning && i.category !== "misc");
  $("#item-table").innerHTML = `<tr><th>What</th><th>Size</th><th class="n">Count</th><th class="n">Length m</th><th class="n">Area m²</th><th>Status</th></tr>` +
    shown.map((it) => `<tr onmouseenter="hl(${it.id})" ${it.id === itemId ? 'style="background:#fff1d6"' : ""}>
      <td>${esc(S.glossary.categories[it.category]?.label || it.category)}</td><td>${esc(it.size)}</td>
      <td class="n">${fmt(it.count, 0)}</td><td class="n">${fmt(it.length_m)}</td><td class="n">${fmt(it.area_m2)}</td>
      <td><span class="pill ${it.status === "approved" || it.status === "edited" ? "ok" : it.status === "rejected" ? "bad" : ""}">${it.status === "pending" ? "to check" : it.status}</span></td></tr>`).join("");
  $("#boxes").innerHTML = shown.filter((it) => Array.isArray(it.evidence?.bbox) && it.evidence.bbox.length === 4).map((it) => {
    const [x0, y0, x1, y1] = it.evidence.bbox;
    return `<div data-id="${it.id}" class="${it.id === itemId ? "hl" : ""}" style="left:${x0 * 100}%;top:${y0 * 100}%;width:${(x1 - x0) * 100}%;height:${(y1 - y0) * 100}%"></div>`;
  }).join("");
  $("#sheet-view").scrollIntoView({ behavior: "smooth" });
}
window.openSheet = openSheet;
window.closeSheet = () => ($("#sheet-view").hidden = true);
window.hl = (id) => document.querySelectorAll("#boxes div").forEach((d) => d.classList.toggle("hl", +d.dataset.id === id));
$("#add-item").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = Object.fromEntries(new FormData(e.target));
  ["count", "length_m", "area_m2"].forEach((k) => (f[k] = Number(f[k] || 0)));
  const all = (await api(`/projects/${S.project.id}`)).sheets;
  const sh = all.find((s) => s.id === S.sheetId);
  await api(`/projects/${S.project.id}/items`, { method: "POST", body: { ...f, floor: sh?.floor || "Unassigned", reviewer: reviewer() } });
  e.target.reset(); toast("Line added"); openSheet(S.sheetId); reloadLevels();
});

// ---------------------------------------------------------------- step 4
let WB = null;
async function renderWorkbook() {
  const pid = S.project.id;
  renderLevelReport();
  $("#dl-ces").href = `/api/projects/${pid}/export/ces`;
  $("#dl-review").href = `/api/projects/${pid}/export/xlsx`;
  $("#dl-pdf").href = `/api/projects/${pid}/export/pdf`;
  if (!S.drawings.length) { $("#wb-loading").textContent = "Upload drawings first (step 2)."; return; }
  $("#wb-loading").hidden = false; $("#wb-loading").textContent = "Building and calculating the workbook…";
  $("#wb-table").innerHTML = ""; $("#wb-cards").innerHTML = ""; $("#wb-status").textContent = "";
  const ticket = (S.wbTicket = (S.wbTicket || 0) + 1);
  const data = await api(`/projects/${pid}/workbook`);
  if (ticket !== S.wbTicket) return;          // a newer request is on its way - ignore this one
  WB = data;
  $("#wb-loading").hidden = true;
  $("#dl-ces").textContent = `Download ${WB.filename}`;
  const s = WB.status, open = (s.needs_check || 0) + (s.ready || 0);
  const held = WB.notes.filter((n) => n[1] === "HELD");
  const heldTxt = held.length ? ` <span class="pill warn">${held.length} item(s) held</span> Open checks are kept out of the totals until decided (see notes).` : "";
  $("#wb-status").innerHTML = heldTxt + " " + (open
    ? `<span class="pill warn">Draft</span> ${open} of ${s.levels} level(s) not approved yet - you can still download it; open items are listed on its notes sheet.`
    : `<span class="pill done">Final</span> All ${s.levels} levels approved.`);
  const t = WB.totals["Total"] || {}, pours = WB.totals["Total No. of Pours"] || {};
  $("#wb-cards").innerHTML = `<span class="chip"><b>${fmt(t.K, 1)}</b>m² slab</span><span class="chip"><b>${fmt(t.T, 2)}</b>t PT</span>
    <span class="chip"><b>${fmt(t.U, 2)}</b>t reo</span><span class="chip"><b>${fmt(pours.G, 0)}</b>pours</span>`;
  drawWorkbook();
  $("#wb-notes-sum").textContent = `Notes in the workbook (${WB.notes.length}) - items still open`;
  $("#wb-notes").innerHTML = `<tr><th>Level</th><th>Type</th><th>Detail</th></tr>` +
    WB.notes.map((n) => `<tr><td>${esc(n[0])}</td><td>${esc(n[1])}</td><td>${esc(n[2])}</td></tr>`).join("");
}
function drawWorkbook() {
  if (!WB) return;
  const hide = $("#hide-empty").checked;
  const C = ["F", "G", "I", "K", "N", "O", "Q", "T", "U"];
  const head = `<tr><th>Level / Pour</th><th>Description</th><th class="n">Width/Ht</th><th class="n">Qty</th><th class="n">Area</th>
    <th class="n">Area (×mult)</th><th class="n">PT kg/m²</th><th class="n">Reo kg/m²</th><th class="n">Pours</th><th class="n">PT t</th><th class="n">Reo t</th><th>Where it came from</th></tr>`;
  const body = WB.rows.filter((r) => !(hide && r.kind === "item" && /^(xxx|Depth x Width)/i.test(r.label || "") && !r.cells.I && !r.cells.G))
    .map((r) => {
      const cells = C.map((c) => {
        const v = r.cells[c];
        const f = r.formula[c];
        const isIn = r.kind === "item" && (c === "G" || c === "I") && v && (!f || /^=[\d.+\- ]+$/.test(f));
        const cm = r.comments[c];
        const title = [r.formula[c] ? `Formula: ${r.formula[c]}` : "", cm || ""].filter(Boolean).join("\n");
        const shown = v === 0 && r.kind !== "level" && r.kind !== "total" ? "" : fmt(v, c === "Q" ? 0 : 2);
        return `<td class="n ${isIn ? "in" : ""} ${cm ? "flag" : ""}" ${title ? `title="${esc(title)}"` : ""}>${cm ? "⚠ " : ""}${shown}</td>`;
      }).join("");
      const src = r.formula.I || r.formula.G || "";
      const trace = /^=[\d.+\- ]+$/.test(src) ? src.slice(1).replace(/\+/g, " + ").replace(/-/g, " − ")
        : /^=[\d.]+(-I\d+)+$/.test(src) ? `outline ${src.match(/^=([\d.]+)/)[1]} minus the other slab rows` : "";
      const why = Object.values(r.comments)[0];
      return `<tr class="${r.kind} ${r.excluded ? "excluded" : ""}"><td>${esc(r.level || "")}</td><td class="lab">${esc(r.label || "")}</td>${cells}
        <td class="src">${esc(trace)}${why ? `<div class="why">⚠ ${esc(why.replace(/^Takeoff AI - check:\n/, "").replace(/\[[A-Z_]+\]\s*/g, "").split("\n")[0])}</div>` : ""}</td></tr>`;
    }).join("");
  $("#wb-table").innerHTML = head + body;
}
$("#hide-empty").addEventListener("change", drawWorkbook);
$("#solver-btn").addEventListener("click", async () => {
  const r = await api(`/projects/${S.project.id}/push-to-solver`, { method: "POST" });
  toast(r.pushed ? "Sent to Solver." : `Not sent: ${r.reason}`);
});
$("#tpl-btn").addEventListener("click", async () => {
  const f = $("#tpl-file").files[0];
  if (!f) return toast("Choose a completed quantities workbook (.xlsx).", true);
  const fd = new FormData(); fd.append("file", f);
  const r = await api("/template", { method: "POST", body: fd });
  $("#tpl-status").textContent = `Format learnt from ${r.source} (${r.prototypes.length} row types).`;
  renderWorkbook();
});

// ---------------------------------------------------------------- start
const m = location.hash.match(/^#p(\d+)/);
loadMeta().catch(() => {}).finally(() => (m ? openProject(+m[1]) : goHome()));

// ---------------------------------------------------------------- level drawing (measured from the drawing)
const PV = { data: null, tab: "All", sel: null, zoom: 1, base: 1 };
const ROW_COLOURS = ["#e0683f", "#8a56c8", "#1f9aa8", "#c9a227", "#d04a8a", "#5a7bd6"];
function rowColour(row) {
  if (!PV.data) return "#3aa35a";
  if (row === "Left out") return "#9aa0a6";
  if (row === PV.data.main_row) return "#3aa35a";
  const others = PV.data.rows.map((r) => r.row).filter((r) => r !== PV.data.main_row && r !== "Left out");
  return ROW_COLOURS[Math.max(0, others.indexOf(row)) % ROW_COLOURS.length];
}
const LEVEL_NAMES = { LG: "Lower Ground", UG: "Upper Ground", G: "Ground Floor", ROOF: "Roof", MEZZ: "Mezzanine", PODIUM: "Podium", TRANSFER: "Transfer" };
function levelName(f) {
  if (LEVEL_NAMES[f]) return LEVEL_NAMES[f];
  let m = /^L(\d+)$/.exec(f); if (m) return `Level ${m[1]}`;
  m = /^BASEMENT (\d+)$/i.exec(f); if (m) return `Basement ${m[1]}`;
  return f;
}
function tabLabel(t) {
  if (t === "All") return "Whole level";
  if (t === "Columns") return "Column inset";
  const m = /^(\d+|xxx) (PT FP|PT FS|PT BB|RC)( EXT)?$/.exec(t);
  if (m) return `${m[1]} mm${m[2] !== "PT FP" ? " " + m[2] : ""}${m[3] || ""}`;
  return t;
}
function renderLevelPills() {
  const lv = (S.levels?.levels || []).filter((l) => l.sheets.some((s) => s.extractor === "drawing"));
  $("#pv-levels").innerHTML = lv.map((l) => {
    const n = l.pours?.count || 1;
    return Array.from({ length: n }, (_, i) => {
      const on = PV.floor === l.floor && (n === 1 || (PV.pour || 1) === i + 1);
      const st = l.status === "approved" ? " ✓" : "";
      return `<button class="${on ? "on" : ""}" onclick="pvLevel('${esc(l.floor)}', ${n > 1 ? i + 1 : "null"})">${esc(levelName(l.floor))} · Pour ${i + 1}${st}</button>`;
    }).join("");
  }).join("");
}
window.pvLevel = async (floor, pour) => { PV.pour = pour; await openPlan(floor, true); };
window.openPlan = async (floor, quiet) => {
  try {
    if (PV.floor !== floor) PV.snap = null;
    PV.snaps = await api(`/projects/${S.project.id}/levels/${encodeURIComponent(floor)}/snapshots`);
    if (PV.snap) {
      const sn = await api(`/projects/${S.project.id}/snapshots/${PV.snap}`);
      PV.data = { ...sn.drawing, _snap: sn };
    } else {
      if (PV.floor !== floor) PV.sheet = null;
      PV.data = await api(`/projects/${S.project.id}/levels/${encodeURIComponent(floor)}/drawing${PV.sheet ? `?sheet=${PV.sheet}` : ""}`);
    }
    PV.symbols = PV.snap ? (PV.data._snap.symbols || []) : await api(`/projects/${S.project.id}/symbols?floor=${encodeURIComponent(floor)}`);
  } catch { return; }
  PV.level = S.levels?.levels.find((x) => x.floor === floor);
  const firstTab = PV.data.main_row && PV.data.rows.some((r) => r.row === PV.data.main_row) ? PV.data.main_row : "All";
  PV.tab = PV.tab && (["All", "Columns", "Miscellaneous", "Reinforcement", "Symbol review", "Held zones", "References"].includes(PV.tab) || PV.data.rows.some((r) => r.row === PV.tab)) ? PV.tab : firstTab;
  if (PV.floor !== floor) { PV.tab = firstTab; PV.sel = null; PV.selSym = null; PV.selCol = null; }
  PV.floor = floor;
  $("#plan-view").hidden = false;
  $("#pv-crumb").textContent = `${S.project.name} · ${levelName(floor)}${PV.pour ? " · Pour " + PV.pour : ""} · ${PV.data.title || ""}`;
  renderLevelPills();
  const img = $("#pv-img");
  if (img.dataset.src !== PV.data.image) {
    img.dataset.src = PV.data.image;
    img.onload = () => { drawPlan(); pvFit(); };
    img.src = PV.data.image;
  } else drawPlan();
  renderPlanChrome();
  if (!quiet) $("#plan-view").scrollIntoView({ behavior: "smooth", block: "start" });
};
window.closePlan = () => { $("#plan-view").hidden = true; };
function renderPlanMeta() {
  const d = PV.data, rv = d.revision || {}, n = (d.pours || {}).count || 1;
  const conf = rv.confirmed_current ? `<span class="pill done">revision confirmed by ${esc(rv.confirmed.by)}</span>`
    : rv.drawing_number ? `<button onclick="confirmRevision('${esc(PV.floor)}')">Confirm issued revision</button>` : "";
  const pours = ["all", ...Array.from({ length: n }, (_, i) => i + 1)];
  const u = d.uno || {}, us = u.slab;
  const unoChip = us ? `<span class="pill done" title="${esc(us.text)}">UNO: ${esc(us.thickness)} mm ${us.kind === "PT" ? "post-tensioned" : esc(us.kind)} slab${us.minimum ? " (min.)" : ""}</span>`
    : (d.zones || []).some((z) => /^[A-Z]{1,3}\d?-\d{3}/.test(z.tag || "")) ? `<span class="pill done" title="Slabs named by marks defined in the sheet's own legend">Slab marks from the sheet legend</span>`
    : `<span class="pill warn">No UNO slab note found - set the main slab</span>`;
  const unoMore = [u.fold_default ? `fold ${esc(u.fold_default)} UNO` : "", ...(u.other || []).filter((o) => !/FOLD/i.test(o)).slice(0, 3).map(esc)].filter(Boolean).join(" · ");
  const snaps = PV.snaps || [], sn = d._snap;
  const snapSel = snaps.length ? `<select onchange="pvSnap(this.value)" title="Show the live review or a frozen snapshot">
      <option value="">Live review</option>${snaps.map((x) => `<option value="${x.id}" ${PV.snap === x.id ? "selected" : ""}>${x.signed_by ? "Signed" : "Snapshot"} ${esc((x.signed_at || x.created_at || "").slice(0, 16).replace("T", " "))}${x.signed_by ? " · " + esc(x.signed_by) : ""}</option>`).join("")}</select>` : "";
  const shs = d.sheets || [];
  const sheetPick = shs.length > 1 ? `<span class="sheetpick" title="This level is drawn over ${shs.length} sheets - each is measured; totals here are for the sheet shown">${shs.map((x) => `<button class="${x.id === d.sheet_id ? "on" : ""}" onclick="pvSheet(${x.id})">${esc(x.part)}</button>`).join("")}</span>` : "";
  const am = (d.amendments || []).slice(-1)[0];
  const amBtn = am ? `<button class="${PV.showAmend ? "on" : ""}" onclick="pvAmend()">${am.kind === "reread" ? `Re-read changes (assessment ${am.assessment || 2})` : `Rev ${esc(am.old_revision)} → ${esc(am.new_revision)} changes`}</button>` : "";
  $("#pv-meta").innerHTML = `${sheetPick}${sn ? `<span class="pill ${sn.intact ? "done" : "bad"}">${sn.signed_by ? "Signed snapshot" : "Snapshot"} · read-only${sn.intact ? "" : " · HASH MISMATCH"}</span>` : ""}${amBtn}${snapSel}${unoChip}${unoMore ? `<span class="hint" title="Other 'unless noted otherwise' notes on this sheet">${unoMore}</span>` : ""}
    <span><b>${esc(rv.drawing_number || "drawing number not found")}</b> · Rev <b>${esc(rv.revision || "?")}</b>${rv.issue_status ? ` · ${esc(rv.issue_status)}` : ""}</span> ${sn ? "" : conf}
    <span style="margin-left:auto"></span>${n > 1 ? `<button class="${!PV.pour ? "primary" : ""}" onclick="pvPour('all')">All pours</button>` : ""}
    ${sn ? "" : `<button onclick="addPour()">+ Add pour</button>`}`;
  renderLevelPills();
}
window.pvSheet = async (id) => { PV.sheet = id; PV.sel = null; await openPlan(PV.floor, true); };
window.pvPour = (p) => { PV.pour = p === "all" ? null : +p; renderPlanChrome(); drawPlan(); };
window.addPour = async () => {
  if (!needReviewer()) return;
  await api(`/projects/${S.project.id}/issues/resolve`, { method: "POST", body: { floor: PV.floor, item_id: null, action: "add_pour", reviewer: reviewer() } });
  await reloadLevels(); await openPlan(PV.floor); toast("Pour added - assign zones to it from the item panel");
};
window.confirmRevision = async (floor) => {
  if (!needReviewer()) return;
  const note = prompt("Confirm this is the issued revision for the take-off. Optional note / transmittal reference:", "");
  if (note === null) return;
  await api(`/projects/${S.project.id}/issues/resolve`, { method: "POST", body: { floor, item_id: null, action: "confirm_revision", value: note, reviewer: reviewer() } });
  await reloadLevels();
  if (!$("#plan-view").hidden && PV.floor === floor) await openPlan(floor);
  if (!$("#step-4").hidden) renderRules();
  toast("Revision confirmed");
};
const inPour = (x) => !PV.pour || (x.pour || 1) === PV.pour;
function renderPlanChrome() {
  const d = PV.data;
  renderPlanMeta();
  const slabRows = d.rows.map((r) => r.row).filter((r) => r !== "Left out")
    .sort((a, b) => (parseInt(a) || 0) - (parseInt(b) || 0) || a.localeCompare(b));
  const tabs = [...slabRows, ...(d.rows.some((r) => r.row === "Left out") ? ["Left out"] : []), "All", "Miscellaneous", "Reinforcement",
    ...((d.held || []).length ? ["Held zones"] : []), ...((d.observations || []).length ? ["References"] : []), "Columns", "Symbol review"];
  const openIn = (t) => t === "Miscellaneous" ? new Set((d.runs || []).filter((r) => !r.decided).map((r) => r.item_id)).size
    : t === "Held zones" ? (d.held || []).filter((h) => h.open).length
    : t === "All" || t === "Columns" || t === "Symbol review" ? 0 : d.zones.filter((z) => z.row === t && !z.decided).length;
  $("#pv-tabs").innerHTML = tabs.map((t) => { const n = openIn(t); return `<button class="${t === PV.tab ? "on" : ""}" onclick="pvTab('${esc(t)}')">${esc(tabLabel(t))}${n ? ` <span class="badge" title="${n} open check${n > 1 ? "s" : ""}">${n}</span>` : ""}</button>`; }).join("");
  let measured, client, unit = "m²", label = PV.tab;
  if (PV.tab === "Columns") {
    measured = d.cols.measured; client = d.cols.client; unit = "nos";
    label = `Columns (${fmt(d.cols.transfer, 0)} transfer)`;
  } else if (PV.tab === "All") {
    measured = d.zones.filter((z) => z.include && inPour(z)).reduce((a, z) => a + z.area_m2, 0);
    client = d.rows.some((r) => r.client != null) ? d.rows.filter((r) => r.row !== "Left out").reduce((a, r) => a + (r.client || 0), 0) : null;
    label = "Slab in the workbook";
  } else {
    const r = d.rows.find((x) => x.row === PV.tab) || {};
    measured = d.zones.filter((z) => z.row === PV.tab && inPour(z)).reduce((a, z) => a + z.area_m2, 0); client = r.client ?? null;
  }
  if (PV.tab === "Miscellaneous") { renderMiscStats(); renderMarks(); renderPlanDetail(); return; }
  if (PV.tab === "Reinforcement") { renderReoStats(); renderMarks(); renderPlanDetail(); return; }
  if (PV.tab === "Columns") { renderColumnStats(); renderMarks(); renderPlanDetail(); return; }
  if (PV.tab === "Symbol review") { renderSymbolStats(); renderMarks(); renderPlanDetail(); return; }
  if (PV.tab === "Held zones") { renderHeldStats(); renderMarks(); renderPlanDetail(); return; }
  if (PV.tab === "References") { renderRefStats(); renderMarks(); renderPlanDetail(); return; }
  const diff = client != null ? measured - client : null;
  const pct = client ? ` (${diff >= 0 ? "+" : ""}${fmt((diff / client) * 100, 1)}%)` : "";
  $("#pv-stats").innerHTML = `<div><b>${fmt(measured, unit === "nos" ? 0 : 2)} ${unit}</b><span>Traced area (from the drawing)</span></div>
    <div><b>${client != null ? `${fmt(client, unit === "nos" ? 0 : 2)} ${unit}` : "–"}</b><span>${d.has_client ? "Manual schedule (client)" : "No manual schedule uploaded"}</span></div>
    <div><b>${diff != null ? `${diff >= 0 ? "+" : "−"}${fmt(Math.abs(diff), unit === "nos" ? 0 : 2)} ${unit}` : "–"}</b><span>Traced − manual${pct}</span></div>`;
  $("#pv-tabname").textContent = tabLabel(label);
  renderMarks();
  renderPlanDetail();
}
function renderMarks() {
  const d = PV.data;
  renderChecks();
  const zs = [...d.zones].sort((a, b) => a.mark.localeCompare(b.mark, undefined, { numeric: true }));
  $("#pv-marks").innerHTML = zs.map((z) => `<button class="${!z.include ? "out" : ""} ${!z.decided ? "open" : ""}" title="${esc(z.row)} ${fmt(z.area_m2)} m²${z.decided ? "" : " - needs a decision"}" onclick="pvSelect('${z.mark}')">${z.mark}</button>`).join("")
    + (d.runs || []).map((r) => `<button class="${!r.include ? "out" : ""} ${!r.decided ? "open" : ""}" title="${esc(runName(r))}" onclick="pvSelectRun('${r.mark}')">${r.mark}</button>`).join("")
    + d.columns.filter((c) => c.kind !== "under").map((c) => `<button onclick="pvSelectCol('${esc(c.label)}')">${esc(c.label)}</button>`).join("")
    + (PV.symbols || []).map((m) => `<button style="border-color:${SYM[m.status]?.[1]}" onclick="pvSelectSym(${m.id})">${m.kind === "column_candidate" ? "?" : "◆"}${m.id}</button>`).join("");
}
const runName = (r) => r.kind === "fold" ? `Fold F${r.size}` : r.kind === "cj" ? "Construction joint" : `Beam ${r.size}`;
function renderMiscStats() {
  const d = PV.data, cm = d.client_misc || {};
  const seen = new Set();
  const sum = (k, size) => (d.runs || []).filter((r) => r.kind === k && r.include && inPour(r) && (size == null || r.size === size))
    .reduce((a, r) => { if (seen.has(r.item_id)) return a; seen.add(r.item_id); return a + (r.item_total || 0); }, 0);
  const cli = (k, size) => Object.entries(cm).filter(([key]) => key.split(":")[0] === k && (size == null || key.split(":")[1] === size)).reduce((a, [, v]) => a + v, 0);
  const lines = [];
  const folds = [...new Set([...(d.runs || []).filter((r) => r.kind === "fold").map((r) => r.size), ...Object.keys(cm).filter((k) => k.startsWith("fold:")).map((k) => k.split(":")[1])])]
    .sort((a, b) => +a - +b);
  for (const f of folds) lines.push([`Fold F${f}`, sum("fold", f), cli("fold", f)]);
  lines.push(["Construction joints", sum("cj"), cli("cj")]);
  const beams = [...new Set([...(d.runs || []).filter((r) => r.kind === "beam").map((r) => r.size), ...Object.keys(cm).filter((k) => k.startsWith("beam:")).map((k) => k.split(":")[1])])];
  for (const b of beams) lines.push([`Beam ${b}`, sum("beam", b), cli("beam", b)]);
  const wsum = (c) => (d.walls || []).filter((w) => w.category === c).reduce((a, w) => a + w.length_m, 0);
  lines.push(["Walls (chosen)", wsum("wall"), cli("wall")], ["TWalls (chosen)", wsum("t_wall"), cli("t_wall")]);
  const cand = Object.entries(d.wall_candidates || {}).map(([k, v]) => `${esc(k)} ${fmt(v)} m`).join(" · ");
  $("#pv-stats").innerHTML = `<div style="grid-column:1/-1"><table class="tbl small"><thead><tr><th>Item</th><th class="num">Measured (m)</th><th class="num">Client (m)</th><th class="num">Difference</th></tr></thead><tbody>
    ${lines.map(([n, a, c]) => `<tr><td>${n}</td><td class="num">${a ? fmt(a) : "–"}</td><td class="num">${c ? fmt(c) : "–"}</td><td class="num">${a && c ? `${a - c >= 0 ? "+" : ""}${fmt(a - c)}` : "–"}</td></tr>`).join("")}
    </tbody></table>${cand ? `<p class="hint">Wall lengths found on the plan: ${cand}. Choose Walls / TWalls in the level's issue list.</p>` : ""}</div>`;
  $("#pv-tabname").textContent = "Miscellaneous: folds, joints, beams";
}
const isRowTab = (t) => !!PV.data && PV.data.rows.some((r) => r.row === t);
window.pvTab = (t) => {
  if (t === "Column inset") t = "Columns";
  if (!PV.data) return;
  PV.tab = t; PV.selCol = null; PV.selSym = null; PV.iso = false; PV.selDed = null; PV.selHeld = null; PV.isoHeld = false;
  if (t !== "References") PV.ref.sel = null;
  if (isRowTab(t)) {
    const zs = PV.data.zones.filter((z) => z.row === t && inPour(z)).sort((a, b) => b.area_m2 - a.area_m2);
    PV.sel = zs[0]?.mark || null;
    renderPlanChrome(); drawPlan(); pvFitZones(zs);
    return;
  }
  renderPlanChrome(); drawPlan();
};
window.pvHover = (mark) => { if (isRowTab(PV.tab) && PV.hoverOk !== false && !PV.iso && !($("#pv-reason")?.value || "").trim()) { PV.sel = mark; renderPlanDetail(); drawPlanSel(); } };
function drawPlanSel() {
  document.querySelectorAll("#pv-svg path.z.sel").forEach((p) => p.classList.remove("sel"));
  const z = PV.data.zones.find((x) => x.mark === PV.sel);
  if (!z) return;
  document.querySelectorAll("#pv-svg path.z").forEach((p) => { if (p.dataset.mark === z.mark) p.classList.add("sel"); });
}
function pvFitZones(zs) {
  const pts = zs.flatMap((z) => z.polys.flat());
  const img = $("#pv-img"), can = $("#pv-canvas");
  if (!pts.length || !img.naturalWidth) return;
  const xs = pts.map((p) => p[0]), ys = pts.map((p) => p[1]);
  // zoom to the plan, then centre on the row's zones
  pvFit();
  const s2 = img.clientWidth / PV.data.width;
  const cx = (Math.min(...xs) + Math.max(...xs)) / 2, cy = (Math.min(...ys) + Math.max(...ys)) / 2;
  can.scrollTo({ left: cx * s2 - can.clientWidth / 2, top: cy * s2 - can.clientHeight / 2, behavior: "smooth" });
}
function inTab(z) { return (PV.tab === "All" || PV.tab === z.row) && inPour(z); }
window.drawPlan = () => {
  if (window.tipHide) tipHide();
  const d = PV.data;
  if (!d) return;
  const svg = $("#pv-svg");
  svg.setAttribute("viewBox", `0 0 ${d.width} ${d.height}`);
  const showCols = $("#pv-cols").checked || PV.tab === "Columns" || (PV.tab === "Reinforcement" && ["ps", "sir"].includes(PV.reo.sel));
  let h = `<defs><pattern id="hatch" width="10" height="10" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">
    <rect width="10" height="10" fill="#9aa0a6" fill-opacity=".25"/><line x1="0" y1="0" x2="0" y2="10" stroke="#6b7280" stroke-width="2"/></pattern></defs>`;
  const iso = PV.iso && PV.sel;             // a selected check: only it is highlighted, the rest is neutral context
  const rowFocus = isRowTab(PV.tab) || iso;
  for (const z of d.zones) {
    const col = rowColour(z.row);
    const dim = iso ? z.mark !== PV.sel : PV.tab === "Columns" || PV.tab === "Miscellaneous" || PV.tab === "Reinforcement" || PV.tab === "Held zones" || (PV.tab === "References" && !(PV.ref.group && z.row === PV.ref.group)) || !inTab(z);
    const path = z.polys.map((p) => "M" + p.map((q) => q.join(",")).join("L") + "Z").join("");
    if (rowFocus && dim) {        // other rows: just a faint outline so the selected row stands out
      h += `<path class="z faint" d="${path}" fill-rule="evenodd" onclick="pvSelect('${z.mark}')" data-mark="${z.mark}" onmouseenter="tipShow(evt,'zone','${z.mark}')" onmousemove="tipMove(evt)" onmouseleave="tipHide()"></path>`;
      continue;
    }
    h += `<path class="z ${dim ? "dim" : ""} ${rowFocus ? "focus" : ""} ${PV.sel === z.mark ? "sel" : ""}" d="${path}" fill-rule="evenodd"
      fill="${z.include ? col : "url(#hatch)"}" stroke="${rowFocus ? "#19d3b0" : col}" onclick="pvSelect('${z.mark}')"
      data-mark="${z.mark}" onmouseenter="pvHover('${z.mark}');tipShow(evt,'zone','${z.mark}')" onmousemove="tipMove(evt)" onmouseleave="tipHide()"></path>`;
  }
  for (const z of d.zones) {
    if (iso ? z.mark !== PV.sel : PV.tab === "Columns" || PV.tab === "Miscellaneous" || !inTab(z)) continue;
    const t = rowFocus ? `${z.mark}` : `${z.mark}  ${fmt(z.area_m2, 1)} m²`, w = t.length * 7.4 + 12, col = rowFocus ? "#0e6e8c" : rowColour(z.row);
    h += `<g class="tag" onclick="pvSelect('${z.mark}')" style="cursor:pointer"><rect x="${z.label[0] - w / 2}" y="${z.label[1] - 11}" width="${w}" height="22" fill="${z.include ? col : "#6b7280"}" stroke="#fff"/>
      <text x="${z.label[0]}" y="${z.label[1] + 5}" text-anchor="middle">${esc(t)}</text></g>`;
  }
  // deductions of the selected zone, each with its own trace ID
  const zsel = d.zones.find((z) => z.mark === PV.sel);
  if (zsel && PV.tab !== "Miscellaneous" && PV.tab !== "Columns") for (const dd of zsel.deductions || []) {
    const on = PV.selDed === dd.id;
    h += `<path class="ded ${on ? "on" : ""}" d="M${dd.ring.map((q) => q.join(",")).join("L")}Z" onclick="pvSelDed('${dd.id}')"><title>${dd.id} deduction ${fmt(dd.area_m2)} m²</title></path>`;
    const t = `${dd.id} −${fmt(dd.area_m2)} m²`, w = t.length * 7 + 10;
    h += `<g class="tag dedtag" onclick="pvSelDed('${dd.id}')" style="cursor:pointer"><rect x="${dd.centre[0] - w / 2}" y="${dd.centre[1] - 10}" width="${w}" height="20" fill="${on ? "#b91c1c" : "#dc2626"}" stroke="#fff"/><text x="${dd.centre[0]}" y="${dd.centre[1] + 5}" text-anchor="middle">${esc(t)}</text></g>`;
  }
  const misc = (PV.tab === "Miscellaneous" || (PV.tab === "References" && PV.ref.pointers && refShowsRuns())) && !iso;
  for (const r of d.runs || []) {
    if ((!misc && PV.sel !== r.mark) || !inPour(r)) continue;
    if (PV.tab === "References" && PV.ref.cat && PV.ref.cat !== RUN_CAT[r.kind]) continue;
    const col = r.kind === "fold" ? "#e0683f" : r.kind === "cj" ? "#1f9aa8" : "#8a56c8";
    for (const ln of (r.lines && r.lines.length ? r.lines : r.line ? [r.line] : []))
      h += `<line x1="${ln[0][0]}" y1="${ln[0][1]}" x2="${ln[1][0]}" y2="${ln[1][1]}" stroke="${col}" stroke-width="${PV.sel === r.mark ? 9 : 6}" stroke-opacity="${r.include ? 0.85 : 0.3}" stroke-linecap="round" style="cursor:pointer" onclick="pvRunClick('${r.mark}')" onmouseenter="tipShow(evt,'run','${r.mark}')" onmousemove="tipMove(evt)" onmouseleave="tipHide()"></line>`;
    const t = `${r.mark} ${r.kind === "fold" ? "F" + r.size : r.kind === "cj" ? "CJ" : r.size} ${fmt(r.length_m)} m`, w = t.length * 7.2 + 12;
    const lx = r.label[0] + 14, ly = r.label[1] - 16;
    h += `<g class="tag" onclick="pvRunClick('${r.mark}')" style="cursor:pointer" onmouseenter="tipShow(evt,'run','${r.mark}')" onmousemove="tipMove(evt)" onmouseleave="tipHide()"><rect x="${lx}" y="${ly - 11}" width="${w}" height="22" fill="${r.include ? col : "#6b7280"}" stroke="#fff"/><text x="${lx + w / 2}" y="${ly + 5}" text-anchor="middle">${esc(t)}</text></g>`;
  }
  const refCols = PV.tab === "References" && PV.ref.pointers && (!PV.ref.cat || PV.ref.cat === "CAT-COLUMN" || PV.ref.cat === "CAT-STEEL");
  if ((showCols || refCols) && !iso) for (const c of d.columns) {
    const col = c.kind === "transfer" ? "#8a2be2" : c.kind === "under" ? "#9aa0a6" : "#1f5fbf";
    h += `<circle class="col" cx="${c.x}" cy="${c.y}" r="${PV.selCol === c.label ? 16 : 12}" stroke="${col}" ${c.kind === "under" ? 'stroke-dasharray="4 3"' : ""} style="cursor:pointer" onmouseenter="tipShow(evt,'col','${c.label}')" onmousemove="tipMove(evt)" onmouseleave="tipHide()"></circle>`;
  }
  if (PV.tab === "References" && PV.ref.pointers) for (const o of refFiltered()) {
    if (o.run) { if (PV.ref.sel === o.id) h += `<rect x="${o.r[0] - 8}" y="${o.r[1] - 8}" width="${o.r[2] - o.r[0] + 16}" height="${o.r[3] - o.r[1] + 16}" rx="3" fill="none" stroke="#e07b06" stroke-width="4"/>`; continue; }
    const [x0, y0, x1, y1] = o.r, cx = (x0 + x1) / 2, cy = (y0 + y1) / 2, on = PV.ref.sel === o.id;
    const cand = o.parent === "UNCLASSIFIED" || o.status !== "Observed" || (o.review || "").startsWith("Needs review");
    if (on) h += `<rect x="${x0 - 4}" y="${y0 - 4}" width="${x1 - x0 + 8}" height="${y1 - y0 + 8}" rx="3" fill="none" stroke="#e07b06" stroke-width="4"/>`;
    h += `<circle class="refpt ${cand ? "cand" : ""} ${on ? "on" : ""}" cx="${cx}" cy="${cy}" r="${on ? 9 : 6}" onclick="pvRef('${o.id}')" onmouseenter="tipShow(evt,'ref','${o.id}')" onmousemove="tipMove(evt)" onmouseleave="tipHide()"></circle>`;
  }
  const heldTab = PV.tab === "Held zones";
  for (const hz of d.held || []) {
    const on = PV.selHeld === hz.id;
    if (!(heldTab || on) || (PV.selHeld && !on && PV.isoHeld)) continue;
    const [x0, y0, x1, y1] = hz.rect || [hz.point[0] - 12, hz.point[1] - 12, hz.point[0] + 12, hz.point[1] + 12];
    const col = !hz.open ? "#6b7280" : hz.kind === "stair" ? "#7c3aed" : "#e07b06";
    h += `<g class="held ${on ? "on" : ""}" style="cursor:pointer" onclick="pvSelectHeld('${hz.id}')" onmouseenter="tipShow(evt,'held','${hz.id}')" onmousemove="tipMove(evt)" onmouseleave="tipHide()">
      <rect x="${Math.min(x0, x1) - 3}" y="${Math.min(y0, y1) - 3}" width="${Math.abs(x1 - x0) + 6}" height="${Math.abs(y1 - y0) + 6}" rx="4"
        fill="${col}" fill-opacity="${on ? .22 : .1}" stroke="${col}" stroke-width="${on ? 4 : 2.5}" stroke-dasharray="7 4"/>
      <text x="${Math.min(x0, x1)}" y="${Math.min(y0, y1) - 7}" font-size="12" font-weight="700" fill="${col}">${esc(hz.kind === "stair" ? hz.label || "Stair" : "Profile " + hz.label)}${hz.open ? " · held" : ""}</text>
</g>`;
  }
  for (const m of PV.symbols || []) {
    const col = SYM[m.status]?.[1] || "#d97706", sel = PV.selSym === m.id, r = sel ? 15 : 11;
    const linked = m.target && (m.target === `zone:${PV.sel}` || m.target.startsWith(`deduction:${PV.sel}-`) || m.target === `run:${PV.sel}`);
    const show = iso ? sel || linked : PV.tab === "Symbol review" || PV.tab === "Columns" || PV.tab === "All" || sel || linked;
    if (!show) continue;
    if (m.kind === "deduction_change" || m.kind === "missing_deduction") {
      h += `<g style="cursor:pointer" onclick="pvSelectSym(${m.id})"><rect x="${m.x - r}" y="${m.y - r}" width="${2 * r}" height="${2 * r}" fill="#fff" fill-opacity=".7" stroke="#dc2626" stroke-width="3" stroke-dasharray="5 3"/><text x="${m.x}" y="${m.y + 5}" text-anchor="middle" font-weight="700" font-size="12" fill="#dc2626">D?</text><title>Suggested deduction ${m.kind === "missing_deduction" ? "(missing)" : "change"} - pending review, no quantity change</title></g>`;
      continue;
    }
    h += m.kind === "column_candidate"
      ? `<g style="cursor:pointer" onclick="pvSelectSym(${m.id})"><circle cx="${m.x}" cy="${m.y}" r="${r}" fill="#fff" fill-opacity=".6" stroke="#dc2626" stroke-width="3" stroke-dasharray="5 3"/><text x="${m.x}" y="${m.y + 5}" text-anchor="middle" font-weight="700" font-size="14" fill="#dc2626">?</text><title>Column candidate (does not change the count)</title></g>`
      : `<g style="cursor:pointer" onclick="pvSelectSym(${m.id})"><path d="M${m.x} ${m.y - r}L${m.x + r} ${m.y}L${m.x} ${m.y + r}L${m.x - r} ${m.y}Z" fill="${col}" fill-opacity=".75" stroke="#fff" stroke-width="2"/><title>${esc(SYM[m.status]?.[0] || m.status)} ${esc(m.note)}</title></g>`;
  }
  if (PV.tab === "Reinforcement") h += reoOverlay();
  h += `<g id="pv-peek"></g>`;
  svg.innerHTML = h;
  if (PV.tab === "References" && PV.ref.peek) pvRefPeek(PV.ref.peek);
};
window.pvSelect = (mark, iso) => {
  PV.sel = mark; PV.selCol = null; PV.selSym = null; PV.selDed = null;
  const z = PV.data.zones.find((x) => x.mark === mark);
  PV.iso = iso ?? !!(z && !z.decided);
  if (z && PV.tab !== "All" && PV.tab !== z.row) PV.tab = isRowTab(z.row) ? z.row : "All";
  renderPlanChrome(); drawPlan(); pvCentre(z?.label);
};
window.pvSelectRun = (mark, iso) => {
  PV.sel = mark; PV.selCol = null; PV.selSym = null; PV.selDed = null; PV.tab = "Miscellaneous";
  const r = (PV.data.runs || []).find((x) => x.mark === mark);
  PV.iso = iso ?? !!(r && !r.decided);
  renderPlanChrome(); drawPlan(); pvCentre(r && (r.line ? [(r.line[0][0] + r.line[1][0]) / 2, (r.line[0][1] + r.line[1][1]) / 2] : r.label));
};
window.pvSelectCol = (label) => {
  PV.selCol = label; PV.sel = null; PV.selSym = null; PV.iso = false; PV.tab = "Columns";
  const c = PV.data.columns.find((x) => x.label === label);
  renderPlanChrome(); drawPlan(); pvCentre(c && [c.x, c.y]);
};
function renderPlanDetail() {
  const d = PV.data, box = $("#pv-detail");
  if (PV.showAmend && (d.amendments || []).length) { box.innerHTML = amendPanel(d.amendments.slice(-1)[0]); return; }
  if (PV.tab === "Held zones" || PV.selHeld) { box.innerHTML = heldPanel(); return; }
  if (PV.tab === "References") { box.innerHTML = refPanel(); return; }
  if (PV.tab === "Reinforcement") { box.innerHTML = reoPanel(); return; }
  if (PV.selCol) {
    const c = d.columns.find((x) => x.label === PV.selCol);
    box.innerHTML = `<h3>Column ${esc(c.label)}</h3><dl class="kv"><dt>Type</dt><dd>${{ column: "Concrete column (counted in Cols)", transfer: "Transfer column (TCols)", under: "Under only - belongs to the level below, not counted", steel: "Steel column" }[c.kind] || c.kind}</dd>
      <dt>Found by</dt><dd>its tag on the plan ('C' + number in a circle${c.kind === "under" ? ", dashed" : ""})</dd></dl>
      <p class="hint">Level total: ${fmt(d.cols.measured, 0)} Cols${d.cols.transfer ? ` + ${fmt(d.cols.transfer, 0)} TCols` : ""}${d.cols.client != null ? ` · client wrote ${fmt(d.cols.client, 0)}` : ""}.</p>`;
    return;
  }
  const sym = (PV.symbols || []).find((x) => x.id === PV.selSym);
  if (sym) { box.innerHTML = symDetail(sym); return; }
  const run = (d.runs || []).find((x) => x.mark === PV.sel);
  if (run) { box.innerHTML = runInspector(run); pvLoadHistory(run.item_id); return; }
  if (false) {
    const how = run.kind === "fold" ? (run.method === "outline" ? `Setdown −${esc(run.size)}: measured along its whole dashed outline (CES rule for setdowns ≤ 200 mm)`
      : `Setdown label −${esc(run.size)} on the plan; the run is the step edge its level marker sits on`)
      : run.kind === "cj" ? "Coloured line next to a 'C.J' label" : `Deep tag (${esc(run.size.split("x")[1] || "")}) read as a beam; length = zone area ÷ width`;
    box.innerHTML = `<h3>${run.mark} · ${esc(runName(run))}</h3>
      <dl class="kv"><dt>This run</dt><dd><b>${fmt(run.length_m)} m</b></dd>
      <dt>${run.kind === "cj" ? "All joints" : "Whole class"}</dt><dd>${fmt(run.item_total)} m (${(d.runs || []).filter((x) => x.item_id === run.item_id).map((x) => x.mark).join(", ")})</dd><dt>How measured</dt><dd>${how} (1:${d.scale})</dd>
      <dt>Status</dt><dd>${run.decided ? (run.include ? "decided" : "left out") : '<span class="pill warn">check on the drawing</span>'}</dd></dl>
      <div class="row">${run.include && !run.decided ? `<button class="primary" onclick="pvAct(${run.item_id}, 'accept')">Right</button>` : ""}
      <input id="pv-len" type="number" step="0.01" placeholder="class total m" style="width:110px" /><button onclick="pvAct(${run.item_id}, 'set_quantity')">Save total</button>
      ${run.include ? `<button onclick="pvAct(${run.item_id}, 'zone_exclude')">Leave it out</button>` : ""}</div>
      <div class="row small" style="margin-top:8px">Pour <select onchange="pvSetPour(${run.item_id}, this.value)">${Array.from({ length: (d.pours || {}).count || 1 }, (_, i) => `<option ${(run.pour || 1) === i + 1 ? "selected" : ""} value="${i + 1}">Pour ${i + 1}</option>`).join("")}</select>
      <span class="hint">applies to the whole ${run.kind === "cj" ? "joint" : "class"}</span></div>`;
    return;
  }
  const z = d.zones.find((x) => x.mark === PV.sel);
  if (isRowTab(PV.tab) && (!z || z.row === PV.tab)) { box.innerHTML = rowPanel(PV.tab, z); const zz = z || d.zones.find((x) => x.row === PV.tab); if (zz) pvLoadHistory(zz.item_id); return; }
  if (z) { box.innerHTML = zoneInspector(z); pvLoadHistory(z.item_id); return; }
  if (!z) {
    box.innerHTML = `<h3>Select a mark</h3><p class="hint">Click a zone on the drawing or a mark below. Orange marks still need a decision.</p>`;
    return;
  }
  const kindText = { default: "Main slab (title: " + esc(d.main_row) + ")", tagged: `Zone with its own thickness tag (${esc(z.tag)})`,
    callout: `Main slab with a local tag (${esc(z.tag)})`, min: `Minimum-thickness tag (${esc(z.tag)})`, rc: `RC zone (${esc(z.tag)})`, excluded: "Left out by rule" }[z.kind] || z.kind;
  const fl = esc(PV.floor);
  let acts = "";
  if (z.include) {
    acts = `${z.decided ? "" : `<button class="primary" onclick="pvAct(${z.item_id}, 'accept')">Right</button>`}
      <button onclick="pvAct(${z.item_id}, 'zone_exclude')">Leave it out</button>`;
  } else {
    acts = `<button class="primary" onclick="pvAct(${z.item_id}, 'zone_exclude')">Keep it out</button>
      <button onclick="pvAct(${z.item_id}, 'zone_include')">Include as ${esc(z.thickness || z.size || "xxx")} PT FP</button>`;
  }
  box.innerHTML = `<h3>${z.mark} · ${fmt(z.area_m2)} m²</h3>
    <dl class="kv"><dt>Workbook row</dt><dd><b>${esc(z.row)}</b></dd><dt>What it is</dt><dd>${kindText}</dd>
    ${z.reason ? `<dt>Why</dt><dd>${esc(z.reason)}</dd>` : ""}
    <dt>How measured</dt><dd>Concrete fill on the drawing at 1:${d.scale}, voids and openings deducted</dd>
    <dt>Status</dt><dd>${z.decided ? (z.status === "rejected" ? "left out (decided)" : z.status === "pending" ? "ok - no decision needed" : "decided") : '<span class="pill warn">needs a decision</span>'}</dd></dl>
    <div class="row">${acts}</div>
    <div class="row small" style="margin-top:8px">Pour <select onchange="pvSetPour(${z.item_id}, this.value)">${Array.from({ length: (d.pours || {}).count || 1 }, (_, i) => `<option ${(z.pour || 1) === i + 1 ? "selected" : ""} value="${i + 1}">Pour ${i + 1}</option>`).join("")}</select></div>
    <details style="margin-top:8px"><summary class="small">Move to another row</summary><div class="row" style="margin-top:6px">
      <select id="pv-cat">${SLAB_ROWS.map(([k, t]) => `<option value="${k}" ${k === z.category ? "selected" : ""}>${t}</option>`).join("")}</select>
      <input id="pv-th" value="${esc(z.size || z.thickness || "")}" placeholder="thickness mm" style="width:110px" />
      <button onclick="pvAct(${z.item_id}, 'set_slab')">Save</button></div></details>`;
}
const DECISIONS = new Set(["accept", "reopen", "zone_exclude", "zone_include", "set_quantity", "set_slab"]);
window.pvAct = async (itemId, action) => {
  if (!needReviewer()) return;
  let value = null;
  if (action === "set_slab") value = { category: $("#pv-cat").value, size: $("#pv-th").value };
  if (action === "set_quantity") { value = parseFloat($("#pv-len").value); if (!(value >= 0)) return toast("Type the length in metres"); }
  const reason = ($("#pv-reason")?.value || "").trim();
  if (DECISIONS.has(action) && !reason) { $("#pv-reason")?.focus(); return toast("Give a reason or drawing reference first (e.g. 'S-101 note 4', 'matches section 3')", true); }
  try {
    await api(`/projects/${S.project.id}/issues/resolve`, { method: "POST", body: { floor: PV.floor, item_id: itemId, action, value, reviewer: reviewer(), reason } });
  } catch { return; }
  await reloadLevels();
  await openPlan(PV.floor, true);          // same zoom and position - no jump
  toast("Saved with your reason");
};
// zoom / pan
window.pvFit = (whole) => {
  const img = $("#pv-img"), can = $("#pv-canvas");
  if (!img.naturalWidth || !PV.data) return;
  PV.base = can.clientWidth / img.naturalWidth;
  PV.zoom = 1;
  // fit the measured plan (not the whole sheet with its title block and legend)
  const pts = PV.data.zones.flatMap((z) => z.polys.flat());
  if (!whole && pts.length) {
    const xs = pts.map((p) => p[0]), ys = pts.map((p) => p[1]);
    const x0 = Math.min(...xs), x1 = Math.max(...xs), y0 = Math.min(...ys), y1 = Math.max(...ys);
    const pad = 0.05 * Math.max(x1 - x0, y1 - y0);
    const k = img.naturalWidth / PV.data.width;          // sheet points -> image px
    const z = Math.min(can.clientWidth / ((x1 - x0 + 2 * pad) * k * PV.base), can.clientHeight / ((y1 - y0 + 2 * pad) * k * PV.base));
    PV.zoom = Math.max(1, Math.min(8, z));
    pvApply();
    const s2 = $("#pv-img").clientWidth / PV.data.width;
    can.scrollTo({ left: (x0 - pad) * s2 - Math.max(0, (can.clientWidth - (x1 - x0 + 2 * pad) * s2) / 2),
      top: (y0 - pad) * s2 - Math.max(0, (can.clientHeight - (y1 - y0 + 2 * pad) * s2) / 2) });
    return;
  }
  pvApply();
};
window.pvZoom = (dir) => { PV.zoom = Math.min(8, Math.max(0.5, PV.zoom * (dir > 0 ? 1.4 : 1 / 1.4))); pvApply(); };
function pvApply() {
  const img = $("#pv-img"), s = PV.base * PV.zoom;
  img.style.width = `${img.naturalWidth * s}px`;
  $("#pv-inner").style.width = `${img.naturalWidth * s}px`;
  $("#pv-zoom").textContent = `${Math.round(PV.zoom * 100)}%`;
}
function pvCentre(pt) {
  // keep the reviewer's zoom; only pan when the item is outside the visible part of the drawing
  if (!pt || !PV.data) return;
  const can = $("#pv-canvas"), k = $("#pv-img").clientWidth / PV.data.width;
  const x = pt[0] * k, y = pt[1] * k, m = 40;
  if (x > can.scrollLeft + m && x < can.scrollLeft + can.clientWidth - m && y > can.scrollTop + m && y < can.scrollTop + can.clientHeight - m) return;
  can.scrollTo({ left: x - can.clientWidth / 2, top: y - can.clientHeight / 2, behavior: "smooth" });
}
(() => {
  const can = document.getElementById("pv-canvas");
  if (!can) return;
  let drag = null;
  can.addEventListener("mousedown", (e) => { if (e.target.closest(".z,.tag")) return; drag = { x: e.clientX, y: e.clientY, l: can.scrollLeft, t: can.scrollTop }; can.classList.add("drag"); });
  window.addEventListener("mousemove", (e) => { if (!drag) return; can.scrollLeft = drag.l - (e.clientX - drag.x); can.scrollTop = drag.t - (e.clientY - drag.y); });
  window.addEventListener("mouseup", () => { drag = null; can.classList.remove("drag"); });
  can.addEventListener("wheel", (e) => { if (!e.ctrlKey) return; e.preventDefault(); pvZoom(e.deltaY < 0 ? 1 : -1); }, { passive: false });
  window.addEventListener("resize", () => { if (!$("#plan-view").hidden) { const z = PV.zoom; pvFit(); PV.zoom = z; pvApply(); } });
})();

window.rereadAll = async () => {
  if (!confirm("Read every drawing of this tender again? Decisions made in step 3 are cleared.")) return;
  await api(`/projects/${S.project.id}/reprocess`, { method: "POST" });
  await refresh(); renderUpload(); toast("Reading the drawings again - this takes a few minutes for a full set.");
};

// ---- column exception (visible / reported / reviewed)
const SYM = { needs_review: ["Needs review", "#d97706"], suggest_takeoff: ["Suggested for take-off", "#16a34a"],
  reference_only: ["Reference only", "#6b7280"], suggest_exclusion: ["Suggested exclusion", "#dc2626"],
  applied: ["Applied", "#0e7490"], rejected: ["Rejected", "#6b7280"] };
function renderColumnStats() {
  const c = PV.level?.columns || { visible: PV.data.cols.measured, reported: PV.data.cols.client, reviewed: PV.data.cols.measured };
  const dec = c.decision ? ({ include: "included", omit: "omitted", pending: "pending" }[c.decision] || c.decision) : (c.reported != null && c.reported !== c.visible ? "pending" : "no exception");
  $("#pv-stats").innerHTML = `<div><b>${fmt(c.visible, 0)}</b><span>Visible on the drawing${PV.data.cols.transfer ? ` (+${fmt(PV.data.cols.transfer, 0)} transfer)` : ""}</span></div>
    <div><b>${c.reported != null ? fmt(c.reported, 0) : "–"}</b><span>Reported by the client</span></div>
    <div><b>${fmt(c.reviewed, 0)}</b><span>Reviewed · exception ${esc(dec)}${c.reason ? ` – ${esc(c.reason)}` : ""}</span></div>`;
  $("#pv-tabname").textContent = "Columns";
  const box = document.createElement("div");
  box.className = "row"; box.style.gridColumn = "1/-1";
  const open = c.reported != null && c.reported !== c.visible;
  if (open) {
    const ex = PV.level.issues.find((i) => i.kind === "COLUMN_EXCEPTION");
    box.innerHTML = `${ex ? `<input id="pv-exr" placeholder="reason / source" style="min-width:240px" />
      <button class="primary" onclick="pvExc('exception_include')">Include (${c.reported})</button>
      <button onclick="pvExc('exception_omit')">Omit (${c.visible})</button>` : `<button onclick="pvExc('exception_reopen')">Reopen exception</button>`}
      <button onclick="pvPlace('column_candidate')">Place candidate pin</button>
      <span class="hint">Pins on the drawing: ${c.pins}. A pin alone never changes the count.</span>`;
    $("#pv-stats").appendChild(box);
  }
}
window.pvExc = async (action) => {
  if (!needReviewer()) return;
  const issue = PV.level.issues.find((i) => i.kind === "COLUMN_EXCEPTION");
  const excId = issue?.id ?? PV.level.columns.exception_id ?? null;
  const value = $("#pv-exr")?.value || "";
  try {
    await api(`/projects/${S.project.id}/issues/resolve`, { method: "POST", body: { floor: PV.floor, item_id: excId, action, value, reviewer: reviewer(), version: PV.level.columns.version ?? null } });
  } catch (e) { return; }
  await reloadLevels(); await openPlan(PV.floor); toast("Saved");
};
// ---- symbol review
function renderSymbolStats() {
  const counts = Object.fromEntries(Object.keys(SYM).map((k) => [k, PV.symbols.filter((m) => m.status === k && m.kind === "symbol").length]));
  $("#pv-stats").innerHTML = `<div style="grid-column:1/-1"><div class="row">
    <button class="primary" onclick="pvPlace('symbol')">Mark symbol</button>
    ${Object.entries(SYM).map(([k, [t, col]]) => `<span class="pill" style="border-color:${col};color:${col}">${t}: ${counts[k]}</span>`).join("")}
    </div><p class="hint">Marks record what a reviewer saw on the drawing (a missing symbol, something to take off or exclude). They never change a quantity and never create a task; a linked mark stays a suggestion until the item itself is reviewed.</p></div>`;
  $("#pv-tabname").textContent = PV.placing ? "Click on the drawing to place the mark…" : "Symbol review";
}
window.pvPlace = (kind) => { PV.placing = kind; toast("Click on the drawing to place the mark"); $("#pv-tabname").textContent = "Click on the drawing to place the mark…"; $("#pv-canvas").style.cursor = "crosshair"; };
(() => {
  const svg = document.getElementById("pv-svg");
  if (!svg) return;
  svg.addEventListener("click", async (e) => {
    if (!PV.placing) return;
    e.stopPropagation();
    if (!needReviewer()) return;
    const r = svg.getBoundingClientRect();
    const x = ((e.clientX - r.left) / r.width) * PV.data.width, y = ((e.clientY - r.top) / r.height) * PV.data.height;
    const kind = PV.placing; PV.placing = null; $("#pv-canvas").style.cursor = "";
    const target = kind === "column_candidate" ? "columns" : PV.placeTarget || "";
    const note = PV.placeNote || ""; PV.placeTarget = PV.placeNote = null;
    const m = await api(`/projects/${S.project.id}/symbols`, { method: "POST", body: { floor: PV.floor, x, y, kind, status: "needs_review",
      target, note, reviewer: reviewer(), sheet_id: PV.data.sheet_id } });
    PV.symbols.push(m); PV.selSym = m.id; PV.sel = null; PV.selCol = null;
    if (kind === "symbol") PV.tab = "Symbol review";
    await reloadLevels(); PV.level = S.levels.levels.find((x2) => x2.floor === PV.floor);
    renderPlanChrome(); drawPlan();
  }, true);
})();
window.pvSelectSym = (id) => { PV.selSym = id; PV.sel = null; PV.selCol = null; const m = PV.symbols.find((x) => x.id === id); if (m && m.kind === "symbol") PV.tab = "Symbol review"; renderPlanChrome(); drawPlan(); pvCentre(m && [m.x, m.y]); };
function dedSuggestion(m) {
  const [k, ref] = (m.target || "").split(":");
  const z = PV.data.zones.find((x) => x.mark === (ref || "").split("-D")[0]);
  const ded = k === "deduction" && z ? (z.deductions || []).find((d) => d.id === ref) : null;
  const done = m.status === "applied" || m.status === "rejected";
  const missing = m.kind === "missing_deduction";
  return `<div class="eyebrow">Suggestion #${m.id} · ${missing ? "missing deduction" : "deduction change"}</div>
    <h3>${z ? `Zone ${z.mark} · ${fmt(z.area_m2, 2)} m² net` : "Not linked to a zone"}</h3>
    <table class="tbl small calc-t"><tbody>
      ${ded ? `<tr><td>Current ${ded.id}</td><td class="num">${fmt(ded.area_m2, 2)}</td><td class="small">m²</td></tr>` : ""}
      <tr><td>Suggested by</td><td colspan="2">${esc(m.reviewer || "–")} · ${esc((m.created_at || "").slice(0, 16).replace("T", " "))}</td></tr>
      <tr><td>Note</td><td colspan="2">${esc(m.note || "–")}</td></tr></tbody></table>
    <p class="hint">The suggestion has not changed any quantity. Applying it records a versioned correction on ${z ? z.mark : "the zone"} with your reason.</p>
    ${done ? `<p><span class="pill ${m.status === "applied" ? "done" : "bad"}">${SYM[m.status][0]}</span></p>` : `<div class="exc open">
      <label class="small">${missing ? "Area to deduct (m²)" : `Corrected area of ${ded ? ded.id : "the deduction"} (m², 0 = remove it)`}</label>
      <input id="sg-area" type="number" step="0.01" min="0" style="width:140px" />
      <textarea id="pv-reason" rows="2" placeholder="Reason or drawing reference (required)"></textarea>
      <div class="row"><button class="primary" onclick="pvApplySug(${m.id}, 'apply')">Apply correction</button>
      <button onclick="pvApplySug(${m.id}, 'reject')">Reject suggestion</button></div></div>`}
    <div class="row small" style="margin-top:6px">${z ? `<button onclick="pvSelect('${z.mark}', false)">Open zone ${z.mark}</button>` : ""}
      <button onclick="pvSymMove(${m.id})">Move</button>${done ? "" : `<button onclick="pvSymDel(${m.id})">Remove</button>`}</div>`;
}
window.pvApplySug = async (id, decision) => {
  if (!needReviewer()) return;
  const m = PV.symbols.find((x) => x.id === id), reason = ($("#pv-reason")?.value || "").trim();
  if (!reason) return toast("Give a reason or drawing reference first.", true);
  const area = parseFloat($("#sg-area")?.value);
  if (decision === "apply" && !(area >= 0)) return toast("Enter the area in m²", true);
  try {
    const r = await api(`/projects/${S.project.id}/symbols/${id}/apply`, { method: "POST", body: { version: m.version, reviewer: reviewer(), reason, decision, area_m2: decision === "apply" ? area : null } });
    toast(decision === "apply" ? `Correction applied (${r.quantity_impact >= 0 ? "+" : ""}${fmt(r.quantity_impact, 2)} m²)` : "Suggestion rejected");
  } catch { return; }
  await reloadLevels(); await openPlan(PV.floor, true);
};
function symDetail(m) {
  if (m.kind === "deduction_change" || m.kind === "missing_deduction") return dedSuggestion(m);
  const targets = [["", "— not linked —"], ["columns", "Columns"], ...PV.data.zones.map((z) => [`zone:${z.mark}`, `Zone ${z.mark} (${z.row})`]),
    ...(PV.data.runs || []).map((r) => [`run:${r.mark}`, `${r.mark} ${runName(r)}`])];
  return `<h3>${m.kind === "column_candidate" ? "Column candidate pin" : "Symbol mark"} #${m.id}</h3>
    <dl class="kv"><dt>By</dt><dd>${esc(m.reviewer || "–")}</dd><dt>Changed</dt><dd>${esc((m.updated_at || "").slice(0, 16).replace("T", " "))} · v${m.version}</dd></dl>
    <label class="small">Status</label><select id="sym-st">${Object.entries(SYM).map(([k, [t]]) => `<option value="${k}" ${k === m.status ? "selected" : ""}>${t}</option>`).join("")}</select>
    <label class="small">Linked item (stays a suggestion)</label><select id="sym-tg">${targets.map(([k, t]) => `<option value="${esc(k)}" ${k === m.target ? "selected" : ""}>${esc(t)}</option>`).join("")}</select>
    <label class="small">Note / source</label><input id="sym-nt" value="${esc(m.note)}" style="width:100%" />
    <div class="row" style="margin-top:8px"><button class="primary" onclick="pvSymSave(${m.id})">Save</button>
    <button onclick="pvSymMove(${m.id})">Move</button><button onclick="pvSymDel(${m.id})">Remove</button></div>
    ${m.kind === "symbol" && PV.data.sheet_id ? `<details class="exc" style="margin-top:10px"><summary><b>Suggest a glossary meaning</b></summary>
      <img class="crop" src="/api/sheets/${PV.data.sheet_id}/crop?x=${m.x.toFixed(1)}&y=${m.y.toFixed(1)}" alt="symbol on the drawing" />
      <label class="small">Symbol / abbreviation exactly as written</label><input id="sg-term" style="width:100%" />
      <label class="small">Full form (if any)</label><input id="sg-exp" style="width:100%" />
      <label class="small">Proposed meaning</label><textarea id="sg-mean" rows="2"></textarea>
      <label class="small">Publish for</label><select id="sg-scope"><option value="project">This tender only</option><option value="workspace">All tenders (workspace)</option></select>
      <div class="row" style="margin-top:6px"><button class="primary" onclick="pvSymGlossary(${m.id})">Send to glossary review</button></div>
      <p class="hint">Keeps the crop, drawing, revision, location and nearby text. A glossary reviewer approves, revises or rejects it; approval sends the linked item back for a recheck.</p></details>` : ""}`;
}
window.pvSymGlossary = async (id) => {
  if (!needReviewer()) return;
  const term = $("#sg-term").value.trim();
  if (!term) return toast("Type the symbol or abbreviation as written", true);
  try {
    await api(`/projects/${S.project.id}/symbols/${id}/glossary`, { method: "POST", body: { reviewer: reviewer(), term,
      expansion: $("#sg-exp").value.trim(), meaning: $("#sg-mean").value.trim(), scope: $("#sg-scope").value } });
  } catch { return; }
  PV.symbols = await api(`/projects/${S.project.id}/symbols?floor=${encodeURIComponent(PV.floor)}`);
  toast("Sent to glossary review"); renderPlanChrome(); drawPlan();
};
window.pvSymSave = async (id, extra = {}) => {
  if (!needReviewer()) return;
  const m = PV.symbols.find((x) => x.id === id);
  const body = { version: m.version, reviewer: reviewer(), ...(Object.keys(extra).length ? extra : { status: $("#sym-st").value, target: $("#sym-tg").value, note: $("#sym-nt").value }) };
  try {
    const n = await api(`/projects/${S.project.id}/symbols/${id}`, { method: "PATCH", body });
    Object.assign(m, n); toast("Saved");
  } catch (e) {
    PV.symbols = await api(`/projects/${S.project.id}/symbols?floor=${encodeURIComponent(PV.floor)}`);
  }
  renderPlanChrome(); drawPlan();
};
window.pvSymMove = (id) => { PV.moving = id; toast("Click the new position on the drawing"); $("#pv-canvas").style.cursor = "crosshair"; };
window.pvSymDel = async (id) => {
  if (!needReviewer()) return;
  await api(`/projects/${S.project.id}/symbols/${id}?reviewer=${encodeURIComponent(reviewer())}`, { method: "DELETE" });
  PV.symbols = PV.symbols.filter((x) => x.id !== id); PV.selSym = null;
  await reloadLevels(); PV.level = S.levels.levels.find((x) => x.floor === PV.floor);
  renderPlanChrome(); drawPlan();
};
(() => {
  const svg = document.getElementById("pv-svg");
  if (!svg) return;
  svg.addEventListener("click", async (e) => {
    if (!PV.moving) return;
    e.stopPropagation();
    const r = svg.getBoundingClientRect();
    const id = PV.moving; PV.moving = null; $("#pv-canvas").style.cursor = "";
    await pvSymSave(id, { x: ((e.clientX - r.left) / r.width) * PV.data.width, y: ((e.clientY - r.top) / r.height) * PV.data.height });
  }, true);
})();

// ---------------------------------------------------------------- level report: estimating rules + PDF + snapshot
function renderLevelReport() {
  const sel = $("#lr-level");
  if (!sel || !S.levels) return;
  const floors = S.levels.levels.map((l) => l.floor);
  const cur = sel.value && floors.includes(sel.value) ? sel.value : floors[0];
  sel.innerHTML = floors.map((f) => `<option ${f === cur ? "selected" : ""}>${esc(f)}</option>`).join("");
  renderRules();
}
const RULE_ST = { resolved: ["done", "Resolved"], scenario: ["ok", "Scenario only"], unresolved: ["warn", "Unresolved"] };
window.renderRules = async () => {
  const floor = $("#lr-level").value;
  if (!floor) return;
  $("#lr-pdf").href = `/api/projects/${S.project.id}/levels/${encodeURIComponent(floor)}/report.pdf`;
  $("#lr-pdf").title = "Whole level; add ?pour=1 for one pour";
  const [R, snaps] = await Promise.all([api(`/projects/${S.project.id}/rules`), api(`/projects/${S.project.id}/levels/${encodeURIComponent(floor)}/snapshots`)]);
  const lv = R.levels.find((l) => l.floor === floor);
  const last = snaps[0];
  renderRevisionAndReported(floor);
  $("#lr-snap").innerHTML = last ? `Latest snapshot: ${esc(last.created_at.slice(0, 16).replace("T", " "))}${last.signed_by ? ` · <b>signed by ${esc(last.signed_by)}</b>` : " · not signed"} · sha256 ${esc(last.sha256.slice(0, 12))}…` : "No snapshot saved yet - the PDF will save one.";
  if (!lv) { $("#lr-rules").innerHTML = ""; return; }
  $("#lr-rules").innerHTML = `<thead><tr><th>Rule (${esc(R.version)})</th><th>Inputs</th><th>Scenarios</th><th>Approved</th><th>Status</th><th>Set</th></tr></thead><tbody>
    ${lv.rules.map((r) => {
      const inputs = Object.entries(r.inputs || {}).map(([k, v]) => `${esc(k)}: <b>${fmt(v, 2)}</b>`).join("<br>");
      const sc = r.scenarios.map((x) => `${esc(x.label)} → ${fmt(x.value, 2)} ${esc(r.unit)}`).join("<br>") || "–";
      const st = RULE_ST[r.status] || ["", r.status];
      let set = "";
      if (["ab", "misc", "ps", "sir"].includes(r.rule)) set = `<input type="number" step="any" id="rr-${r.rule}" placeholder="${esc(r.rate_unit)}" style="width:90px" value="${r.choice?.rate ?? ""}"/> <button onclick="setRule('${r.rule}')">Save</button>`;
      if (r.rule === "safety_mesh") set = `<input type="number" step="any" id="rc-${r.rule}" placeholder="coverage m²" style="width:110px" value="${r.choice?.coverage ?? ""}"/> <button onclick="setRule('${r.rule}')">Save</button>`;
      if (r.rule === "external_mesh") set = `<input type="number" step="any" id="rc-${r.rule}" placeholder="coverage m²" style="width:110px" value="${r.choice?.coverage ?? ""}"/>
        <input type="number" step="any" id="ro-${r.rule}" placeholder="overlap m²" style="width:100px" value="${r.choice?.overlap ?? ""}"/> <button onclick="setRule('${r.rule}')">Save</button>`;
      return `<tr><td><b>${esc(r.label)}</b><div class="hint">${esc(r.basis)}</div></td><td>${inputs}</td><td>${sc}</td>
        <td>${r.approved != null ? `<b>${fmt(r.approved, 2)} ${esc(r.unit)}</b>` : "–"}</td>
        <td><span class="pill ${st[0]}">${st[1]}</span><div class="hint">${esc(r.reason)}</div></td><td>${set}</td></tr>`;
    }).join("")}</tbody>`;
};
window.setRule = async (rule) => {
  if (!needReviewer()) return;
  const floor = $("#lr-level").value;
  const num = (id) => { const v = $(id)?.value; return v === undefined || v === "" ? null : parseFloat(v); };
  const body = { reviewer: reviewer(), rate: num(`#rr-${rule}`), coverage: num(`#rc-${rule}`), overlap: num(`#ro-${rule}`) };
  await api(`/projects/${S.project.id}/rules/${encodeURIComponent(floor)}/${rule}`, { method: "POST", body });
  toast("Saved"); renderRules();
};
window.saveSnapshot = async (sign) => {
  if (sign && !needReviewer()) return;
  const floor = $("#lr-level").value;
  if (sign && !confirm(`Sign off ${floor} as ${reviewer()}? The signed snapshot is kept even if the review changes later.`)) return;
  await api(`/projects/${S.project.id}/levels/${encodeURIComponent(floor)}/snapshots`, { method: "POST", body: { reviewer: reviewer(), sign } });
  toast(sign ? "Signed off" : "Snapshot saved"); renderRules();
};

window.pvSetPour = async (itemId, n) => {
  if (!needReviewer()) return;
  await api(`/projects/${S.project.id}/issues/resolve`, { method: "POST", body: { floor: PV.floor, item_id: itemId, action: "set_pour", value: +n, reviewer: reviewer() } });
  await reloadLevels(); await openPlan(PV.floor); toast(`Moved to pour ${n}`);
};
// ---- step 4: revision + reported reference values
async function renderCesRules() {
  if (!S.ces) S.ces = await api("/ces-rules");
  const st = { applied: ["done", "Applied"], proposed: ["ok", "Supervisor decides"], needs_examples: ["warn", "Needs more examples"] };
  $("#lr-cesmeta").innerHTML = `How the app measures the CES way - learned from: ${esc((S.ces.sources || []).join("; "))} · ${esc(S.ces.version || "")}`;
  $("#lr-ces").innerHTML = `<thead><tr><th>Rule</th><th>Status</th><th>Evidence</th></tr></thead><tbody>${(S.ces.rules || []).map((r) =>
    `<tr><td>${esc(r.rule)}</td><td><span class="pill ${(st[r.status] || ["", r.status])[0]}">${(st[r.status] || ["", r.status])[1]}</span></td><td class="hint">${esc(r.evidence)}</td></tr>`).join("")}</tbody>`;
}
async function renderRevisionAndReported(floor) {
  renderCesRules();
  const lv = S.levels?.levels.find((l) => l.floor === floor);
  const rv = lv?.revision || {};
  $("#lr-rev").innerHTML = rv.drawing_number ? `Drawing <b>${esc(rv.drawing_number)}</b> · Rev <b>${esc(rv.revision || "?")}</b>${rv.issue_status ? ` · ${esc(rv.issue_status)}` : ""} ·
    ${rv.confirmed_current ? `<span class="pill done">confirmed by ${esc(rv.confirmed.by)} ${esc((rv.confirmed.at || "").slice(0, 10))}</span>` : `<span class="pill warn">not confirmed</span> <button onclick="confirmRevision('${esc(floor)}')">Confirm issued revision</button>`}
    · pours: ${lv?.pours?.count || 1}` : "No drawing number / revision found on this level's sheet.";
  if (!S.fixtures) S.fixtures = await api("/reported/fixtures");
  $("#lr-fix").innerHTML = S.fixtures.map((f) => `<option value="${esc(f.id)}">${esc(f.name)}</option>`).join("");
  const R = await api(`/projects/${S.project.id}/reported/${encodeURIComponent(floor)}`);
  if (!R.loaded) { $("#lr-repmeta").textContent = "Nothing loaded for this level."; $("#lr-reported").innerHTML = ""; return; }
  $("#lr-repmeta").innerHTML = `<b>${esc(R.source)}</b> · pour ${R.pour} · loaded by ${esc(R.loaded_by || "–")} ${esc((R.loaded_at || "").slice(0, 16).replace("T", " "))}<br>${esc(R.provenance || "")}`;
  const f = (v) => (v === null || v === undefined || v === "" ? "–" : typeof v === "number" ? fmt(v, 2) : esc(v));
  $("#lr-reported").innerHTML = `<thead><tr><th>Item</th><th class="num">Reported (as written)</th><th>Unit</th><th class="num">Legacy trace</th><th class="num">Published trace − reported</th><th class="num">App (from drawing)</th><th class="num">App − reported</th><th>Note</th></tr></thead><tbody>
    ${R.rows.map((r) => `<tr><td>${esc(r.label)}<div class="hint">${esc(r.cell || "")}</div></td><td class="num"><b>${esc(r.raw === "" ? "(blank)" : r.raw)}</b></td><td>${esc(r.unit || "not stated")}</td>
      <td class="num">${esc(r.legacy_trace || "–")}</td>
      <td class="num">${r.published_diff ? esc(r.published_diff) : "–"}${r.legacy_recalculated_diff != null && r.published_diff ? `<div class="hint">recalculated from rounded: ${fmt(r.legacy_recalculated_diff, 2)}</div>` : ""}</td>
      <td class="num">${typeof r.app === "number" ? `${fmt(r.app, 2)} ${esc(r.app_unit || "")}` : `<span class="hint">${esc(r.app_unit || "–")}</span>`}</td>
      <td class="num">${r.app_minus_reported != null ? `${r.app_minus_reported >= 0 ? "+" : ""}${fmt(r.app_minus_reported, 2)}` : "–"}</td>
      <td class="hint">${esc(r.note || "")}</td></tr>`).join("")}</tbody>`;
}
window.loadFixture = async () => {
  if (!needReviewer()) return;
  const floor = $("#lr-level").value;
  await api(`/projects/${S.project.id}/reported/fixture`, { method: "POST", body: { fixture: $("#lr-fix").value, floor, reviewer: reviewer() } });
  toast("Published values loaded"); renderRules();
};
window.importReported = async () => {
  if (!needReviewer()) return;
  const file = $("#lr-file").files[0];
  if (!file) return toast("Choose the workbook first", true);
  const fd = new FormData();
  fd.append("file", file); fd.append("floor", $("#lr-level").value); fd.append("pour", $("#lr-pour").value || "1");
  fd.append("reviewer", reviewer()); fd.append("sheet", $("#lr-sheet").value); fd.append("column", $("#lr-col").value); fd.append("rows", $("#lr-rows").value);
  const r = await fetch(`/api/projects/${S.project.id}/reported/import`, { method: "POST", body: fd });
  if (!r.ok) return toast((await r.json()).detail || "Import failed", true);
  toast("Imported"); renderRules();
};

// step 3 opens on the level drawing workspace
async function autoPlan() {
  await new Promise((r) => setTimeout(r, 50));
  if (!S.levels) return;
  const lv = S.levels.levels.filter((l) => l.sheets.some((x) => x.extractor === "drawing"));
  if (!lv.length) { $("#plan-view").hidden = true; return; }
  const want = S.wantFloor; S.wantFloor = null;
  const f = want && lv.some((l) => l.floor === want) ? want
    : PV.floor && lv.some((l) => l.floor === PV.floor) && PV.project === S.project.id ? PV.floor : lv[0].floor;
  if (PV.project !== S.project.id) { PV.pour = null; PV.data = null; PV.floor = null; }
  PV.project = S.project.id;
  await openPlan(f, true);
}

// ---------------------------------------------------------------- progress bars (upload + reading)
const MB = (b) => (b / 1048576).toFixed(1);
function bar(pct, label, sub) {
  return `<div class="pbar"><div class="pbar-top"><span>${label}</span><b>${Math.round(pct)}%</b></div>
    <div class="pbar-track"><div class="pbar-fill" style="width:${Math.max(2, Math.min(100, pct))}%"></div></div>
    ${sub ? `<div class="pbar-sub">${sub}</div>` : ""}</div>`;
}
function uploadWithProgress(fd, file, i, n) {
  return new Promise((resolve, reject) => {
    const box = $("#upload-progress");
    box.hidden = false;
    const t0 = Date.now();
    const xhr = new XMLHttpRequest();
    xhr.open("POST", `/api/projects/${S.project.id}/drawings`);
    xhr.upload.onprogress = (e) => {
      if (!e.lengthComputable) return;
      const pct = (e.loaded / e.total) * 100, secs = (Date.now() - t0) / 1000;
      const rate = e.loaded / Math.max(secs, 0.1), left = (e.total - e.loaded) / rate;
      box.innerHTML = bar(pct, `Uploading ${esc(file.name)} (${i + 1} of ${n})`,
        `${MB(e.loaded)} of ${MB(e.total)} MB · ${pct < 100 ? `about ${fmtSecs(left)} left` : "saving on the server…"}`);
    };
    xhr.onload = () => (xhr.status < 300 ? resolve(JSON.parse(xhr.responseText || "[]"))
      : reject(new Error((() => { try { return JSON.parse(xhr.responseText).detail; } catch { return xhr.statusText; } })())));
    xhr.onerror = () => reject(new Error("Upload failed - check the connection and try again"));
    box.innerHTML = bar(0, `Uploading ${esc(file.name)} (${i + 1} of ${n})`, `${MB(file.size)} MB`);
    xhr.send(fd);
  });
}
function fmtSecs(s) {
  if (!isFinite(s) || s < 0) return "–";
  if (s < 60) return `${Math.max(1, Math.round(s))} s`;
  return `${Math.round(s / 60)} min`;
}
async function renderReadingProgress() {
  const r = $("#results");
  let P = {};
  try {   // quiet: an older server without progress tracking just shows "Starting…"
    const res = await fetch(`/api/projects/${S.project.id}/progress`);
    if (res.ok) P = await res.json();
  } catch { /* keep the spinner */ }
  if (!S.drawings.some(busy)) return;
  const rows = S.drawings.filter(busy).map((d) => {
    const p = P[d.id];
    if (d.status === "cancelling") return bar(p?.percent || 0, esc(d.filename), "Stopping and removing…");
    if (!p) return bar(0, esc(d.filename), "Starting… (if this stays, restart the server so it picks up the latest update)");
    if (p.phase === "queued") return bar(0, esc(d.filename), "Waiting for the previous file to finish - files are read one at a time.");
    const step = p.phase === "prepare" ? `Preparing pages${p.total ? ` ${p.done} of ${p.total}` : "…"}`
      : p.phase === "read" ? `Page ${p.page || p.done + 1} of ${p.total}${p.current ? ` · ${esc(p.current)}` : ""}`
      : "Finishing…";
    const sub = `${step}<br><span class="hint">${esc(p.action || "")}${p.eta_s != null ? ` · about ${fmtSecs(p.eta_s)} left` : ""} · ${fmtSecs(p.elapsed_s)} so far</span>`;
    return bar(p.percent || 0, esc(d.filename), sub);
  });
  r.className = "results busy";
  r.innerHTML = `<h3>Reading the drawings…</h3>${rows.join("")}<p class="small">Each level is measured from the drawing; a full tender set takes a few minutes. This page updates by itself - you can leave it open.</p>`;
}

// ---- row panel: the calculation behind every zone of the selected thickness
function zoneCalc(z, d) {
  const kindText = { default: `No tag in this zone - thickness from the sheet's UNO note (${esc(d.uno?.slab?.text || d.main_row)})`,
    tagged: `Thickness tag '${esc(z.tag)}' inside the zone`, callout: `Local tag '${esc(z.tag)}' inside the main slab - kept at the UNO thickness`,
    min: `Minimum-thickness tag '${esc(z.tag)}'`, rc: `RC tag '${esc(z.tag)}' - kept outside the PT totals`, excluded: esc(z.reason || "Left out by rule") }[z.kind] || "";
  const env = z.envelope_m ? `${fmt(z.envelope_m[0], 2)} × ${fmt(z.envelope_m[1], 2)} m` : "–";
  const supervisor = { default: "Main slab at the UNO thickness. Confirm the pour boundary and that no other thickness applies.",
    tagged: `The ${esc(z.thickness)} tag sets this zone's thickness. Confirm the zone boundary and PT classification against the issued drawings.`,
    callout: "A local tag sits inside the main slab. Confirm whether it applies to the whole zone or only to a detail.",
    min: "Minimum-thickness zones are often landings or infills. Confirm whether this is PT slab.",
    rc: "RC zone: confirm it is outside the PT scope.", excluded: "Left out by rule - include it only if it is in the PT scope." }[z.kind] || "";
  return `<div class="calc">${fmt(z.gross_m2 ?? z.area_m2, 2)} m² gross − ${fmt(z.deductions_m2 || 0, 2)} m² deductions → <b>${fmt(z.area_m2, 2)} m² net</b></div>
    <div class="sub">What was done</div>
    <p class="hint">Concrete fill traced from the drawing at 1:${d.scale} (SCALE note). Envelope ${env}.
      ${z.openings ? `${z.openings} opening${z.openings > 1 ? "s" : ""} inside deducted (${fmt(z.deductions_m2, 2)} m²).` : "No openings inside."} ${kindText}.</p>
    <div class="hint">Review context · ${esc(tabLabel(z.row))} · ${z.mark}${z.pour ? ` · Pour ${z.pour}` : ""}</div>
    <div class="sub">Supervisor check</div><p class="warnline">${supervisor}</p>`;
}
function rowPanel(row, sel) {
  const d = PV.data;
  const zs = d.zones.filter((z) => z.row === row && inPour(z)).sort((a, b) => b.area_m2 - a.area_m2);
  const tot = zs.reduce((a, z) => a + z.area_m2, 0);
  const r = d.rows.find((x) => x.row === row) || {};
  const head = `<div class="eyebrow">Scope check · ${esc(tabLabel(row))}</div>
    <div class="rowsum"><b>${fmt(tot, 2)} m²</b> traced in ${zs.length} zone${zs.length !== 1 ? "s" : ""}${r.client != null ? ` · manual ${fmt(r.client, 2)} m²` : ""}</div>
    <div class="calc small">${zs.map((z) => `${z.mark} ${fmt(z.area_m2, 2)}`).join(" + ")} = <b>${fmt(tot, 2)} m²</b></div>
    ${groupWorksheet(row, zs, d, r)}`;
  const z = sel && sel.row === row ? sel : zs[0];
  if (!z) return head + `<p class="hint">No zone on the drawing is in this row.</p>`;
  const others = zs.filter((x) => x.mark !== z.mark);
  return head + zoneInspector(z, true) + `
    ${others.length ? `<div class="sub" style="margin-top:12px">Other zones in this row</div>${others.map((o) =>
      `<button class="zonechip" onclick="pvSelect('${o.mark}')"><b>${o.mark}</b> ${esc(o.location || "")} · ${fmt(o.area_m2, 2)} m²</button>`).join("")}` : ""}`;
}


// ---------------------------------------------------------------- living glossary
const GL = { data: null, filter: "all", back: null };
async function openGlossary() {
  clearInterval(S.poll);
  GL.back = S.project && !$("#project").hidden ? S.project.id : null;
  $("#home").hidden = true; $("#project").hidden = true; $("#glossary").hidden = false;
  $("#crumb").innerHTML = GL.back ? `<a href="#" onclick="openProject(${GL.back});return false;">← back to ${esc(S.project.name)}</a>` : "";
  navOn("nav-glossary");
  history.replaceState(null, "", "#glossary");
  await loadGlossary();
}
async function loadGlossary() {
  const pid = S.project?.id;
  GL.data = await api(`/glossary/terms${pid ? `?project_id=${pid}` : ""}`);
  GL.reg = await api(`/registry`).catch(() => null);
  $("#gl-tender").textContent = pid ? `This tender: ${S.project.name}` : "Open a tender to see what its drawings say";
  renderGlossary();
}
document.addEventListener("click", (e) => {
  const b = e.target.closest("#gl-filter button"); if (!b) return;
  GL.filter = b.dataset.f;
  document.querySelectorAll("#gl-filter button").forEach((x) => x.classList.toggle("on", x === b));
  renderGlossary();
});
function glMatch(...xs) {
  const q = ($("#gl-q").value || "").trim().toLowerCase();
  return !q || xs.some((x) => String(x || "").toLowerCase().includes(q));
}
function renderGlossary() {
  const d = GL.data; if (!d) return;
  const f = GL.filter, out = [];
  if (f === "all" || f === "pending") {
    const pend = (d.pending || []).filter((t) => glMatch(t.term, t.expansion, t.meaning, t.evidence?.nearby));
    out.push(`<h3>Pending review <span class="pill ${pend.length ? "warn" : ""}">${pend.length}</span></h3>
      ${!pend.length ? `<p class="hint">No new symbols or abbreviations waiting. Mark one on a drawing (Symbol review → Suggest a glossary meaning).</p>`
        : pend.map(glCandidate).join("")}`);
  }
  if (f === "all" || f === "terms") {
    const rows = d.terms.filter((t) => glMatch(t.term, t.expansion, t.meaning, t.how_used, t.source, t.aliases));
    out.push(`<h3>Terms <span class="small">${rows.length}</span></h3>
      <table class="tbl gl"><thead><tr><th>Term</th><th>Expansion</th><th>Meaning</th><th>How the app uses it</th><th>Source</th><th>Last change</th><th></th></tr></thead><tbody>
      ${rows.map((t) => `<tr><td><b>${esc(t.term)}</b>${t.project_id ? ' <span class="pill">this tender</span>' : ""}</td>
        <td>${esc(t.expansion || "–")}</td><td>${esc(t.meaning)}</td><td>${esc(t.how_used)}</td><td class="small">${esc(t.source)}</td>
        <td class="small">${esc(t.updated_by || "")}<br>${esc((t.updated_at || "").slice(0, 10))} · v${t.version}</td>
        <td class="nowrap"><button class="btn sm" onclick="glEdit(${t.id})">Edit</button>
          ${(t.history || []).length > 1 ? `<button class="btn sm ghost" onclick="glHistory(${t.id})">History</button>` : ""}</td></tr>`).join("")}
      </tbody></table>`);
  }
  if (f === "all" || f === "rules") {
    const R = d.ces_rules || {}, rules = (R.rules || []).filter((r) => glMatch(r.id, r.title, r.rule, r.evidence, r.status));
    out.push(`<h3>CES ground rules <span class="small">${esc(R.version || "")}</span></h3>
      <p class="hint">Learned from CES's own Calcs against the drawing. "Applied" rules run in the take-off; others wait for more examples.</p>
      <table class="tbl gl"><thead><tr><th>Rule</th><th>What CES does</th><th>Evidence</th><th>Status</th></tr></thead><tbody>
      ${rules.map((r) => `<tr><td><b>${esc(r.title || r.id)}</b></td><td>${esc(r.rule || "")}</td><td class="small">${esc(typeof r.evidence === "string" ? r.evidence : JSON.stringify(r.evidence || ""))}</td>
        <td><span class="pill ${r.status === "applied" ? "ok" : "warn"}">${esc((r.status || "").replace("_", " "))}</span></td></tr>`).join("")}
      </tbody></table>`);
  }
  if (f === "all" || f === "found") {
    const rows = (d.found || []).filter((x) => glMatch(x.term, x.kind, x.where));
    out.push(`<h3>Found on this tender's drawings</h3>
      ${!S.project ? `<p class="hint">Open a tender, then the Glossary, to see the UNO notes, tags and wall types its drawings use.</p>`
        : !rows.length ? `<p class="hint">Nothing read yet - upload and read the drawings first.</p>`
        : `<table class="tbl gl"><thead><tr><th>As written on the drawing</th><th>Type</th><th>Where</th><th>How it was used</th></tr></thead><tbody>
        ${rows.map((x) => `<tr><td><b>${esc(x.term)}</b></td><td>${esc(x.kind)}</td><td class="small">${esc(x.where)}</td><td>${esc(x.how_used)}</td></tr>`).join("")}</tbody></table>`}`);
  }
  if (f === "registry") out.push(registryHtml());
  if ((f === "all" || f === "pending") && (d.rejected || []).length) {
    out.push(`<details><summary class="small">Rejected interpretations (${d.rejected.length}) - kept for audit, never used</summary>
      <table class="tbl gl"><tbody>${d.rejected.map((t) => `<tr><td><b>${esc(t.term)}</b></td><td>${esc(t.meaning)}</td><td class="small">${esc(t.updated_by)} · ${esc(t.rationale)}</td></tr>`).join("")}</tbody></table></details>`);
  }
  $("#gl-body").innerHTML = out.join("");
}
function glCandidate(t) {
  const e = t.evidence || {};
  return `<div class="gl-cand">
    ${e.crop ? `<img class="crop" src="${esc(e.crop)}" alt="symbol crop" />` : `<div class="crop none">no crop</div>`}
    <div class="gl-cand-body">
      <div><b class="big2">${esc(t.term)}</b> <span class="pill ${t.status === "needs_evidence" ? "bad" : "warn"}">${t.status === "needs_evidence" ? "needs evidence" : "candidate"}</span>
        <span class="small">suggested by ${esc((t.history || [])[0]?.by || t.updated_by)} · asks for ${esc(e.requested_scope || "project")} scope</span></div>
      <div class="small">${esc(e.drawing || "")} Rev ${esc(e.revision || "?")} · ${esc(e.floor || "")}${e.nearby ? ` · nearby text: “${esc(e.nearby)}”` : ""}${(t.linked || []).length ? ` · linked to ${(t.linked || []).length} take-off item(s)` : ""}</div>
      ${t.rationale ? `<div class="small">Last review: ${esc(t.rationale)}</div>` : ""}
      <div class="grid3">
        <label>Full form<input id="gc-exp-${t.id}" value="${esc(t.expansion)}"></label>
        <label>Meaning<input id="gc-mean-${t.id}" value="${esc(t.meaning)}"></label>
        <label>Publish for<select id="gc-scope-${t.id}"><option value="project">This tender</option><option value="workspace" ${e.requested_scope === "workspace" ? "selected" : ""}>All tenders</option></select></label>
        <label>Category (internal)<input id="gc-cat-${t.id}" value="${esc(t.tax_category || "")}" placeholder="e.g. Slab systems"></label>
        <label>Item (internal)<input id="gc-item-${t.id}" value="${esc(t.tax_item || "")}" placeholder="e.g. PT Flat Plate"></label>
        <label>Variant (internal)<input id="gc-var-${t.id}" value="${esc(t.variant || "")}" placeholder="e.g. 250 mm external"></label>
      </div>
      <label class="small">Rationale / evidence (required)</label><input id="gc-why-${t.id}" style="width:100%" placeholder="e.g. legend on S-001 defines it; same as CES workbook term" />
      <div class="row" style="margin-top:6px"><button class="primary" onclick="glReview(${t.id}, ${t.version}, 'approve')">Approve &amp; publish</button>
        <button onclick="glReview(${t.id}, ${t.version}, 'needs_evidence')">Needs evidence</button>
        <button onclick="glReview(${t.id}, ${t.version}, 'reject')">Reject</button></div>
    </div></div>`;
}
async function glReview(id, version, decision) {
  if (!needReviewer()) return;
  const v = (k) => $(`#gc-${k}-${id}`)?.value.trim();
  if (!v("why")) return toast("Give a rationale or the evidence first", true);
  try {
    const r = await api(`/glossary/terms/${id}/review`, { method: "POST", body: { reviewer: reviewer(), version, decision, rationale: v("why"),
      scope: v("scope"), expansion: v("exp"), meaning: v("mean"), tax_category: v("cat"), tax_item: v("item"), variant: v("var") } });
    toast(decision === "approve" ? `Published${r.rechecked?.length ? ` - ${r.rechecked.length} take-off item(s) sent back for a recheck` : ""}` : decision === "reject" ? "Rejected - kept for audit" : "Marked as needing evidence");
  } catch { await loadGlossary(); return; }
  await loadGlossary();
}
function glEdit(id) {
  const t = id ? GL.data.terms.find((x) => x.id === id) : { term: "", expansion: "", meaning: "", how_used: "", category: "", source: "", aliases: "" };
  const fld = (k, lbl, area) => `<label>${lbl}${area ? `<textarea id="gle-${k}" rows="2">${esc(t[k] || "")}</textarea>` : `<input id="gle-${k}" value="${esc(t[k] || "")}">`}</label>`;
  $("#gl-edit").innerHTML = `<div class="gl-form card">
    <h3>${id ? `Edit "${esc(t.term)}"` : "Add a term"}</h3>
    <div class="grid2">${fld("term", "Term")}${fld("expansion", "Expansion")}</div>
    ${fld("meaning", "Meaning", 1)}${fld("how_used", "How the app uses it / how CES arrives at the figure", 1)}
    <div class="grid2">${fld("source", "Source (e.g. CES SOP, drawing note, Calcs Q251209)")}${fld("aliases", "Aliases (same meaning, comma separated)")}</div>
    <details><summary class="small">Internal classification (Category → Item → Variant)</summary>
      <div class="grid3">${fld("tax_category", "Category")}${fld("tax_item", "Item")}${fld("variant", "Variant")}</div></details>
    ${!id && S.project ? `<label class="chk"><input type="checkbox" id="gle-proj"> Only for this tender (${esc(S.project.name)})</label>` : ""}
    <div class="row"><button class="primary" onclick="glSave(${id || "null"}, ${t.version || "null"})">Save</button>
      <button class="btn ghost" onclick="$('#gl-edit').innerHTML=''">Cancel</button>
      <span class="small">Saved as ${esc(reviewer() || "(enter your name at the top)")}</span></div></div>`;
  $("#gle-term").focus();
}
async function glSave(id, version) {
  if (!needReviewer()) return;
  const body = { reviewer: reviewer() };
  ["term", "expansion", "meaning", "how_used", "source", "aliases", "tax_category", "tax_item", "variant"].forEach((k) => body[k] = ($(`#gle-${k}`)?.value || "").trim());
  if (!body.term) return toast("A term is needed");
  try {
    if (id) await api(`/glossary/terms/${id}`, { method: "PATCH", body: { ...body, version } });
    else await api(`/glossary/terms`, { method: "POST", body: { ...body, project_id: $("#gle-proj")?.checked ? S.project.id : null } });
  } catch (e) { toast(e.message); await loadGlossary(); return; }
  $("#gl-edit").innerHTML = ""; toast("Saved to the glossary"); await loadGlossary();
}
function glHistory(id) {
  const t = GL.data.terms.find((x) => x.id === id);
  $("#gl-edit").innerHTML = `<div class="gl-form card"><h3>History of "${esc(t.term)}"</h3>
    ${(t.history || []).slice().reverse().map((h) => `<div class="gl-h"><b>${esc(h.by)}</b> <span class="small">${esc((h.at || "").replace("T", " ").slice(0, 16))}</span> - ${esc(h.change)}
      ${Object.entries(h.fields || {}).map(([k, c]) => `<div class="small"><i>${esc(k)}</i>: <s>${esc(c.from)}</s> → ${esc(c.to)}</div>`).join("")}</div>`).join("")}
    <button class="btn ghost" onclick="$('#gl-edit').innerHTML=''">Close</button></div>`;
}
if (location.hash === "#glossary") setTimeout(openGlossary, 0);


// ---------------------------------------------------------------- calculation-first inspector + exceptions
window.pvSelDed = (id) => { PV.selDed = PV.selDed === id ? null : id; drawPlan(); renderPlanDetail(); };
window.pvCloseCheck = () => { PV.iso = false; PV.selDed = null; renderPlanChrome(); drawPlan(); };
const evState = (x) => x.kind === "beam" ? ["Partially verified", "warn", "length = zone area ÷ tagged width - confirm the beam ends"]
  : PV.data?.scale ? ["Measured", "ok", `traced on the vector drawing at 1:${PV.data.scale}`] : ["Unable to verify", "bad", "no drawing scale found"];
const decState = (x) => x.status === "rejected" ? ["Left out (decided)", "bad"] : x.decided ? (x.status === "approved" || x.status === "edited" ? ["Accepted", "done"] : ["No check needed", "ok"]) : ["Open check", "warn"];

function zoneCheck(z) {
  const d = PV.data, uno = esc(d.uno?.slab?.text || d.main_row || "the UNO note");
  return {
    default: ["Main slab at the UNO thickness.", `UNO note '${uno}' applies; confirm the pour boundary and that no local callout changes it.`],
    tagged: [`A thickness tag '${esc(z.tag)}' gives this zone its own row.`, "Confirm the tag's leader/boundary covers this whole zone and the PT system from the section."],
    callout: [`A local tag '${esc(z.tag)}' sits inside the main slab.`, "Confirm whether it applies only to a detail (keep UNO) or to a bounded zone."],
    min: [`'${esc(z.tag)}' is a minimum criterion, not an exact thickness.`, "Confirm the extent and whether it is PT slab (landing, infill, band)."],
    rc: [`RC tag '${esc(z.tag)}' - kept outside the PT totals.`, "Confirm it is outside the PT scope, or include it."],
    excluded: [esc(z.reason || "Left out by rule."), "Include it only if it is in the PT scope for this pour."],
  }[z.kind] || ["Check this zone.", "Confirm against the issued drawing."];
}
function decisionBlock(item, kindWord, extra = "") {
  const [ds, dc] = decState(item);
  if (PV.data?._snap) return `<div class="exc"><div class="sub">Decision at snapshot <span class="pill ${dc}">${ds}</span></div><p class="hint">Frozen snapshot - switch to "Live review" to change anything.</p></div>`;
  const open = !item.decided;
  const why = item._why || [];
  const acts = open
    ? (item.include
      ? `<button class="primary" onclick="pvAct(${item.item_id}, 'accept')">Accept</button><button onclick="pvAct(${item.item_id}, 'zone_exclude')">Reject - leave out</button>`
      : `<button class="primary" onclick="pvAct(${item.item_id}, 'zone_exclude')">Accept - keep out</button><button onclick="pvAct(${item.item_id}, 'zone_include')">Reject - include</button>`)
    : `<button onclick="pvAct(${item.item_id}, 'reopen')">Reopen</button>`;
  return `<div class="exc ${open ? "open" : ""}">
    <div class="sub">${open ? "Exception - needs a decision" : "Decision"} <span class="pill ${dc}">${ds}</span></div>
    ${open && why.length ? `<p><b>Why:</b> ${why[0]}</p><p><b>Evidence needed:</b> ${why[1]}</p>` : ""}
    <textarea id="pv-reason" rows="2" placeholder="Reason or drawing reference (required), e.g. 'S-101 note 4' or 'matches section 3/S-301'"></textarea>
    <div class="row">${acts}${extra}</div>
    ${PV.iso ? `<button class="linkbtn" onclick="pvCloseCheck()">← Close check, back to ${esc(tabLabel(PV.tab))}</button>` : ""}
  </div>`;
}
function zoneInspector(z, inRow) {
  const d = PV.data, [es, ec, en] = evState(z), deds = z.deductions || [];
  const gross = z.gross_m2 ?? z.area_m2;
  z._why = zoneCheck(z);
  const dedRows = deds.length ? deds.map((dd) => `<tr class="${PV.selDed === dd.id ? "on" : ""}" onclick="pvSelDed('${dd.id}')" style="cursor:pointer"><td>− ${dd.id}</td><td class="num">${fmt(dd.area_m2, 2)}</td><td class="small">CAT-OPEN · edge ${fmt(dd.perimeter_m, 2)} m</td></tr>`).join("")
    : (z.deductions_m2 ? `<tr><td>− openings (${z.openings})</td><td class="num">${fmt(z.deductions_m2, 2)}</td><td class="small">re-read the drawing for IDs</td></tr>` : `<tr><td class="small" colspan="3">No deductions inside this zone</td></tr>`);
  const [tc, ts] = taxon(z);
  return `${inRow ? "" : `<div class="eyebrow">${esc(tabLabel(z.row))}${z.pour ? ` · Pour ${z.pour}` : ""}</div>`}
    <div class="taxon">${esc(tc)} › ${esc(ts)}</div>
    <h3>${z.mark} · ${esc(z.location || "zone")}</h3><div class="big">${fmt(z.area_m2, 2)} m² <span class="small">net</span></div>
    <div class="row small"><span class="pill ${ec}" title="${esc(en)}">${es}</span><span class="hint">${esc(en)}</span></div>
    ${zoneWorksheet(z, d)}
    <details class="ws"><summary>Boundary evidence and supervisor check</summary>${zoneCalc(z, d)}</details>
    ${decisionBlock(z, "zone")}
    ${d._snap ? "" : `<div class="row small" style="margin-top:6px">
      <button onclick="pvSuggest('deduction_change', '${PV.selDed ? "deduction:" + PV.selDed : "zone:" + z.mark}')" ${deds.length ? "" : "disabled"}>Suggest deduction change</button>
      <button onclick="pvSuggest('missing_deduction', 'zone:${z.mark}')">Suggest missing deduction</button></div>
    <div class="row small" style="margin-top:6px">Pour <select onchange="pvSetPour(${z.item_id}, this.value)">${Array.from({ length: (d.pours || {}).count || 1 }, (_, i) => `<option ${(z.pour || 1) === i + 1 ? "selected" : ""} value="${i + 1}">Pour ${i + 1}</option>`).join("")}</select></div>
    <details><summary class="small">Move to another row</summary><div class="row" style="margin-top:6px">
      <select id="pv-cat">${SLAB_ROWS.map(([k, t]) => `<option value="${k}" ${k === z.category ? "selected" : ""}>${t}</option>`).join("")}</select>
      <input id="pv-th" value="${esc(z.size || z.thickness || "")}" placeholder="thickness mm" style="width:110px" />
      <button onclick="pvAct(${z.item_id}, 'set_slab')">Save</button></div><p class="hint">Uses the reason above.</p></details>`}
    <details id="pv-hist-box"><summary class="small">Decision history</summary><div id="pv-hist" class="small">Loading…</div></details>`;
}
function runInspector(run) {
  const d = PV.data, [es, ec, en] = evState(run);
  const parts = (d.runs || []).filter((x) => x.item_id === run.item_id);
  const how = run.kind === "fold" ? (run.method === "outline" ? `Setdown −${esc(run.size)}: measured along its whole dashed outline (CES rule for setdowns ≤ 200 mm)`
    : `Setdown label −${esc(run.size)}; the run is the step edge its level marker sits on`)
    : run.kind === "cj" ? "Coloured line next to a 'C.J' label" : `Deep tag (${esc(run.size.split("x")[1] || "")}) read as a beam; length = zone area ÷ width`;
  run._why = run.kind === "fold" ? [`Fold class F${esc(run.size)} from the setdown label.`, "Confirm the profile in the section and the run ends (face / centreline)."]
    : run.kind === "cj" ? ["Construction joint line found next to a 'C.J' label.", "Confirm it is a pour joint in this scope and not reference only."]
    : ["A deep tag was read as a beam/band.", "Confirm W × D order, the beam ends and that it is not already in the band-beam slab."];
  const [rc_, rs_] = taxon(run);
  return `<div class="eyebrow">Miscellaneous${run.pour ? ` · Pour ${run.pour}` : ""}</div><div class="taxon">${esc(rc_)} › ${esc(rs_)}</div>
    <h3>${run.mark} · ${esc(runName(run))}</h3><div class="big">${fmt(run.length_m, 2)} m</div>
    <table class="tbl small calc-t"><tbody>${parts.map((x) => `<tr class="${x.mark === run.mark ? "on" : ""}" onclick="pvSelectRun('${x.mark}', false)" style="cursor:pointer"><td>${x.mark}</td><td class="num">${fmt(x.length_m, 2)}</td><td class="small">m</td></tr>`).join("")}
      <tr class="tot"><td>${run.kind === "cj" ? "All joints" : "Class total"}</td><td class="num"><b>${fmt(run.item_total, 2)}</b></td><td class="small">m</td></tr></tbody></table>
    <div class="row small"><span class="pill ${ec}">${es}</span><span class="hint">${esc(en)}</span></div>
    ${runWorksheet(run, d, how)}
    ${decisionBlock(run, "run", d._snap ? "" : `<input id="pv-len" type="number" step="0.01" placeholder="class total m" style="width:110px" /><button onclick="pvAct(${run.item_id}, 'set_quantity')">Save total</button>`)}
    ${d._snap ? "" : `<div class="row small" style="margin-top:8px">Pour <select onchange="pvSetPour(${run.item_id}, this.value)">${Array.from({ length: (d.pours || {}).count || 1 }, (_, i) => `<option ${(run.pour || 1) === i + 1 ? "selected" : ""} value="${i + 1}">Pour ${i + 1}</option>`).join("")}</select></div>`}
    <details id="pv-hist-box"><summary class="small">Decision history</summary><div id="pv-hist" class="small">Loading…</div></details>`;
}
const ACTION_WORDS = { accept: "accepted", reopen: "reopened", zone_exclude: "left out", zone_include: "included", set_quantity: "set the quantity", set_slab: "moved row" };
async function pvLoadHistory(itemId) {
  if (!itemId) return;
  let h = [];
  try { h = await api(`/projects/${S.project.id}/items/${itemId}/history`); } catch { return; }
  const el = $("#pv-hist"); if (!el) return;
  const dec = h.filter((e) => e.action === "decision");
  el.innerHTML = dec.length ? dec.map((e) => {
    const a = e.after || {}, qi = a.quantity_impact;
    return `<div class="gl-h"><b>${esc(e.reviewer || "–")}</b> ${esc(ACTION_WORDS[a.decision] || a.decision)} · ${esc((e.created_at || "").replace("T", " ").slice(0, 16))}
      ${a.drawing ? ` · ${esc(a.drawing)} Rev ${esc(a.revision || "?")}` : ""}<div>“${esc(e.comment)}”</div>
      <div class="hint">${esc(e.before?.status || "")} → ${esc(a.status || "")}${qi != null ? ` · quantity impact ${qi >= 0 ? "+" : ""}${fmt(qi, 2)} ${esc(a.unit || "")}` : ""}</div></div>`;
  }).join("") : `<p class="hint">No decisions yet${h.length ? ` (${h.length} earlier system event${h.length > 1 ? "s" : ""})` : ""}.</p>`;
  if (dec.length) $("#pv-hist-box")?.setAttribute("open", "");
}
window.pvSuggest = (kind, target) => {
  if (!needReviewer()) return;
  const why = ($("#pv-reason")?.value || "").trim();
  PV.placeTarget = target; PV.placeNote = why || (kind === "missing_deduction" ? "Missing deduction" : `Deduction change for ${target.split(":")[1]}`);
  pvPlace(kind);
  toast("Click where the deduction is on the drawing - it stays a pending suggestion until applied");
};
// compact list of open checks for the current section
function renderChecks() {
  const d = PV.data, el = $("#pv-checks"); if (!el || !d) return;
  let list = [];
  if (PV.tab === "Miscellaneous") list = (d.runs || []).filter((r) => !r.decided && inPour(r)).map((r) => [r.mark, runName(r), `pvSelectRun('${r.mark}', true)`]);
  else if (PV.tab !== "Columns" && PV.tab !== "Symbol review") list = d.zones.filter((z) => !z.decided && inTab(z)).map((z) => [z.mark, `${esc(z.row)} · ${fmt(z.area_m2, 2)} m²`, `pvSelect('${z.mark}', true)`]);
  const sug = (PV.symbols || []).filter((m) => (m.kind === "deduction_change" || m.kind === "missing_deduction") && m.status === "needs_review");
  if (!list.length && !sug.length) { el.innerHTML = ""; return; }
  el.innerHTML = `<details class="checks" ${list.length ? "open" : ""}><summary><b>Open checks</b> <span class="pill warn">${list.length}</span>${sug.length ? ` <span class="pill">${sug.length} deduction suggestion${sug.length > 1 ? "s" : ""}</span>` : ""}</summary>
    ${list.map(([m, t, fn]) => `<button class="zonechip ${PV.sel === m ? "on" : ""}" onclick="${fn}"><b>${m}</b> ${t}</button>`).join("")}
    ${sug.map((m) => `<button class="zonechip" onclick="pvSelectSym(${m.id})"><b>D?</b> ${esc(m.note || m.target)}</button>`).join("")}</details>`;
}

window.pvSnap = async (v) => { PV.snap = v ? +v : null; PV.showAmend = false; await openPlan(PV.floor, true); };
window.pvAmend = () => { PV.showAmend = !PV.showAmend; renderPlanChrome(); };
function amendPanel(a) {
  const sg = (v) => `${v > 0 ? "+" : v < 0 ? "−" : ""}${fmt(Math.abs(v), 2)}`;
  const zl = (a.zones || []).filter((z) => z.change !== "unchanged");
  const rr = a.kind === "reread";
  return `<div class="eyebrow">${rr ? "Same issue read again · new assessment revision" : "Issued amendment"} · ${esc(a.drawing)}</div>
    <h3>${rr ? `Rev ${esc(a.new_revision)} · assessment ${a.assessment || 2}` : `Rev ${esc(a.old_revision)} → Rev ${esc(a.new_revision)}`}</h3>
    <div class="calc">Slab ${fmt(a.total.old, 2)} → ${fmt(a.total.new, 2)} m² · <b>${sg(a.total.delta)} m²</b></div>
    <p class="hint">${a.carried} decision(s) carried forward with their evidence · <b>${a.reopened}</b> check(s) reopened.
      ${a.baseline_snapshot_id ? `Baseline kept: <a href="#" onclick="pvSnap(${a.baseline_snapshot_id});return false;">view Rev ${esc(a.old_revision)} snapshot</a> · <a href="/api/projects/${S.project.id}/levels/${encodeURIComponent(PV.floor)}/report.pdf?snapshot=${a.baseline_snapshot_id}" target="_blank">PDF</a>` : ""}</p>
    ${(a.notes || []).length ? `<div class="sub">Notes, legend and calibration</div><table class="tbl small calc-t"><tbody>${a.notes.map((n) => `<tr><td>${esc(n.what)}</td><td><s>${esc(n.old || "–")}</s><br>${esc(n.new || "–")}</td></tr>`).join("")}</tbody></table>` : `<p class="hint">UNO notes, scale and issue status unchanged.</p>`}
    <div class="sub">Slab rows (m²)</div>
    <table class="tbl small calc-t"><thead><tr><th>Row</th><th class="num">Rev ${esc(a.old_revision)}</th><th class="num">Rev ${esc(a.new_revision)}</th><th class="num">Δ</th></tr></thead><tbody>
      ${a.rows.map((r) => `<tr><td class="nowrap">${esc(r.row)}</td><td class="num">${fmt(r.old, 2)}</td><td class="num">${fmt(r.new, 2)}</td><td class="num"><b>${r.delta ? sg(r.delta) : "–"}</b></td></tr>
        ${r.delta || r.transfer ? `<tr class="subrow"><td colspan="4">${r.transfer ? `transfer ${sg(r.transfer)} · ` : ""}physical ${sg(r.physical)}</td></tr>` : ""}`).join("")}</tbody></table>
    <p class="hint">Transfer = area that moved between rows (same concrete, new classification). Physical = concrete added or removed.</p>
    ${(() => { const ch = (a.misc || []).filter((m) => m.change !== "unchanged"), un = (a.misc || []).filter((m) => m.change === "unchanged");
      const tr = (m) => `<tr><td>${esc(m.item)}</td><td class="num">${fmt(m.old, 2)}</td><td class="num">${fmt(m.new, 2)}</td><td class="num">${m.delta ? `<b>${sg(m.delta)}</b>` : "–"}</td></tr>`;
      return `<div class="sub">Miscellaneous and counts</div>${ch.length ? `<table class="tbl small calc-t"><tbody>${ch.map(tr).join("")}</tbody></table>` : `<p class="hint">No folds, joints, beams, walls or columns changed.</p>`}
        ${un.length ? `<details><summary class="small">${un.length} unchanged item(s)</summary><table class="tbl small calc-t"><tbody>${un.map(tr).join("")}</tbody></table></details>` : ""}`; })()}
    <div class="sub">What changed on the plan</div>
    ${zl.length ? zl.map((z) => `<button class="zonechip" ${z.mark ? `onclick="PV.showAmend=false;pvSelect('${z.mark}', true)"` : "disabled"}><b>${esc(z.mark || z.old_mark)}</b> ${esc(z.change)}${z.why ? " · " + esc(z.why) : ""} · ${fmt(z.old, 2)} → ${fmt(z.new, 2)} m²</button>`).join("") : `<p class="hint">No zone changed - every slab decision was carried forward.</p>`}
    <p class="hint" style="margin-top:10px">Next: decide the reopened checks, confirm the issued revision, then sign off a new snapshot. The Rev ${esc(a.old_revision)} snapshot stays for audit.</p>`;
}

function navOn(id) { document.querySelectorAll(".sidenav a").forEach((a) => a.classList.toggle("on", a.id === id)); }


// ---------------------------------------------------------------- held zones (registry L-037 rev 2, L-025, L-039, L-040)
const HELD_CLASS = { profile: ["Fold", "Step", "Band / band beam", "Beam", "Downturn", "Thickened slab", "Other profile"],
  stair: ["Stair - flight and landing verified", "Stair - opening only", "Ramp, not a stair"] };
window.pvSelectHeld = (id) => {
  PV.selHeld = id; PV.isoHeld = true; PV.sel = null; PV.selCol = null; PV.selSym = null; PV.iso = false;
  PV.tab = "Held zones";
  const hz = (PV.data.held || []).find((x) => x.id === id);
  renderPlanChrome(); drawPlan(); pvCentre(hz && hz.point);
};
function renderHeldStats() {
  const hs = PV.data.held || [], open = hs.filter((h) => h.open);
  $("#pv-stats").innerHTML = `<div><b>${hs.length}</b><span>Held zones (stairs, profile tags)</span></div>
    <div><b>${open.length}</b><span>Still to review</span></div>
    <div><b>0 m²</b><span>Added or deducted by held zones</span></div>`;
  $("#pv-tabname").textContent = "Held zones";
}
function heldPanel() {
  const hs = PV.data.held || [];
  const hz = hs.find((x) => x.id === PV.selHeld);
  const list = `<div class="sub">Held zones <span class="pill ${hs.some((h) => h.open) ? "warn" : "done"}">${hs.filter((h) => h.open).length} open</span></div>
    ${hs.map((h) => `<button class="zonechip ${PV.selHeld === h.id ? "on" : ""}" onclick="pvSelectHeld('${h.id}')"><b>${esc(h.kind === "stair" ? h.label || "Stair" : "Profile " + h.label)}</b> · ${esc(h.subtype)}${h.open ? "" : ` · <i>${esc(h.decision === "confirmed" ? h.classification || "confirmed" : "not a feature")}</i>`}</button>`).join("")}`;
  if (!hz) return `<div class="eyebrow">Held zones</div><p class="hint">Features that need a section, boundary or level check before they can affect a quantity: profile hexagons (leader-linked or step-depth) and stairs. They add or deduct nothing; each needs a decision with a reason before the level can be approved.</p>${list}`;
  const opts = (HELD_CLASS[hz.kind] || []).map((c) => `<option ${hz.classification === c ? "selected" : ""}>${esc(c)}</option>`).join("");
  return `<div class="eyebrow">${esc(hz.category)} › ${esc(hz.subtype)}</div>
    <h3>${esc(hz.kind === "stair" ? hz.label || "Stair" : "Profile tag " + hz.label)}</h3>
    <div class="calc">Quantity effect: <b>none</b> - held until checked (L-040)</div>
    <p><b>What was observed:</b> ${esc(hz.why)}</p>
    <p><b>Check still needed:</b> ${esc(hz.check)}</p>
    ${hz.kind === "stair" && hz.cue === "text_only" ? `<p class="warnline">Text-only fallback: no stair graphic was recognised at this label.</p>` : ""}
    <div class="exc ${hz.open ? "open" : ""}">
      <div class="sub">${hz.open ? "Decision needed" : "Decision"} ${hz.open ? `<span class="pill warn">held</span>` : `<span class="pill done">${esc(hz.decision === "confirmed" ? "confirmed" : "not a feature")}</span>`}</div>
      ${hz.open ? "" : `<p class="small">${esc(hz.classification || "")} - “${esc(hz.reason)}” · ${esc(hz.by)} ${esc((hz.at || "").slice(0, 16).replace("T", " "))}</p>`}
      <label class="small">Classification</label><select id="hz-class">${opts}</select>
      <textarea id="pv-reason" rows="2" placeholder="Reason or drawing reference (required), e.g. 'section 3/S-301 shows a 1480 step'"></textarea>
      <div class="row">${hz.open
        ? `<button class="primary" onclick="pvHeld('${hz.id}','confirmed')">Confirm classification</button><button onclick="pvHeld('${hz.id}','not_a_feature')">Not a feature</button>`
        : `<button onclick="pvHeld('${hz.id}','reopened')">Reopen</button>`}</div>
      <p class="hint">Confirming records what it is; it still adds no quantity here. Measure it as a fold, beam or deduction from its own tab once the section is checked.</p>
    </div>
    ${aiBlock(hz)}
    <button class="linkbtn" onclick="PV.selHeld=null;PV.isoHeld=false;renderPlanChrome();drawPlan();">← All held zones</button>
    ${list}`;
}
window.pvHeld = async (id, decision) => {
  if (!needReviewer()) return;
  const reason = ($("#pv-reason")?.value || "").trim();
  if (!reason) { $("#pv-reason")?.focus(); return toast("Give a reason or drawing reference first.", true); }
  try {
    await api(`/projects/${S.project.id}/issues/resolve`, { method: "POST", body: { floor: PV.floor, item_id: null, action: "held_decide",
      value: { id, decision, classification: decision === "confirmed" ? $("#hz-class").value : "" }, reviewer: reviewer(), reason } });
  } catch { return; }
  await reloadLevels(); await openPlan(PV.floor, true);
  toast(decision === "reopened" ? "Reopened" : "Saved - no quantity changed");
};

function aiBlock(hz) {
  const ai = PV.data.ai || {};
  if (!ai.configured) return "";
  if (!ai.allowed) return `<div class="exc"><div class="sub">AI interpretation (optional)</div>
    <p class="hint">Sends a crop of this drawing and its nearby text to ${esc(ai.provider)} to suggest what the mark is. It never decides or changes a quantity. Client material is not used to train any model, but check the client agrees before allowing it.</p>
    <button onclick="pvAiConsent(true)">Allow AI interpretation for this tender</button></div>`;
  const r = hz.ai;
  return `<div class="exc ai"><div class="sub">AI suggestion <span class="pill">${esc(ai.model || ai.provider)}</span></div>
    ${r ? `<p><b>${esc(r.classification || "unresolved")}</b> · confidence ${esc(r.confidence || "?")}</p>
      <p>${esc(r.interpretation || "")}</p>
      ${(r.evidence || []).length ? `<p class="small"><b>Evidence:</b> ${(r.evidence || []).map(esc).join("; ")}</p>` : ""}
      ${(r.competing || []).length ? `<p class="small"><b>Could also be:</b> ${(r.competing || []).map(esc).join("; ")}</p>` : ""}
      ${r.next_check ? `<p class="small"><b>Next check:</b> ${esc(r.next_check)}</p>` : ""}
      <p class="hint">A suggestion only - your decision above is what counts.</p>` : `<p class="hint">Ask the AI what this mark is. It answers from the crop and nearby text, and says "unresolved" when the evidence isn't there.</p>`}
    <button onclick="pvExplain('${hz.id}')">${r ? "Ask again" : "Explain with AI"}</button>
    <button class="linkbtn" onclick="pvAiConsent(false)">Turn AI off for this tender</button></div>`;
}
window.pvAiConsent = async (allowed) => {
  if (!needReviewer()) return;
  try { await api(`/projects/${S.project.id}/ai-consent`, { method: "POST", body: { reviewer: reviewer(), allowed, note: allowed ? "allowed in the viewer" : "withdrawn in the viewer" } }); } catch { return; }
  await openPlan(PV.floor, true); toast(allowed ? "AI interpretation allowed for this tender" : "AI interpretation turned off");
};
window.pvExplain = async (id) => {
  toast("Asking the AI…");
  try { await api(`/projects/${S.project.id}/levels/${encodeURIComponent(PV.floor)}/held/${encodeURIComponent(id)}/explain`, { method: "POST", body: {} }); }
  catch { return; }
  await openPlan(PV.floor, true);
};

// ---------------------------------------------------------------- taxonomy (registry R-007 / L-019)
function taxon(x) {
  if (x.kind === "fold") return ["CAT-FOLD", `Fold F${x.size}`];
  if (x.kind === "cj") return ["CAT-JOINT", "Construction joint"];
  if (x.kind === "beam") return ["CAT-BEAM", `Beam ${x.size}`];
  if (x.row !== undefined) {
    if (x.kind === "excluded") return ["CAT-SCOPE", x.reason || "Outside the PT scope"];
    if (x.kind === "rc") return ["CAT-SLAB", `RC slab ${x.thickness || ""} (outside PT)`];
    return ["CAT-SLAB", `${x.row}${x.kind === "min" ? " (MIN tag)" : x.kind === "default" || x.kind === "callout" ? " (UNO)" : " (hexagon)"}`];
  }
  return ["", ""];
}

const REG_STATUS = { approved: ["Approved", "done"], user_directed: ["User-directed", "done"], proposed: ["Proposed", "warn"],
  needs_revision: ["Needs revision", "bad"], rejected: ["Rejected", "bad"] };
const REG_APP = { implemented: ["In the app", "done"], implemented_optional: ["In the app (opt-in)", "done"], partial: ["Partly", "warn"], not_yet: ["Not yet", ""] };
function registryHtml() {
  const R = GL.reg; if (!R) return `<p class="hint">Registry not available.</p>`;
  const rows = R.entries.filter((e) => glMatch(e.id, e.title, e.rule, e.category, e.how));
  const testsFor = (id) => R.tests.filter((t) => (t.rules || []).includes(id));
  return `<h3>Learning registry <span class="small">${esc(R.version || "")}</span></h3>
    <p class="hint">Rules for reading CES drawings, each with its status, revision and decision history, and whether the app does it today. Only a named approval with a reason changes a status; approval is not release, and nothing here trains a model.</p>
    <p class="small"><b>Data handling:</b> ${esc(R.data_handling || "")}</p>
    <details><summary class="small">15 parent categories</summary><table class="tbl gl"><tbody>${R.categories.map((c) => `<tr><td><b>${esc(c.id)}</b></td><td>${esc(c.name)}</td><td class="small">${esc(c.note)}</td></tr>`).join("")}</tbody></table></details>
    <table class="tbl gl reg"><thead><tr><th>ID</th><th>Rule</th><th>Status</th><th>In the app</th><th>Tests</th><th></th></tr></thead><tbody>
    ${rows.map((e) => { const [st, sc] = REG_STATUS[e.status] || [e.status, ""]; const [ap, ac] = REG_APP[e.app] || [e.app || "-", ""];
      const ts = testsFor(e.id);
      return `<tr><td><b>${esc(e.id)}</b><div class="small">rev ${e.revision}${e.decision_ref ? " · " + esc(e.decision_ref) : ""}</div></td>
        <td><b>${esc(e.title)}</b> <span class="small">${esc(e.category || "")}${e.layer ? " · " + esc(e.layer) : ""}</span><div>${esc(e.rule)}</div><div class="small">${esc(e.how)}</div></td>
        <td><span class="pill ${sc}">${esc(st)}</span></td><td><span class="pill ${ac}">${esc(ap)}</span></td>
        <td class="small">${ts.map((t) => `<span title="${esc(t.scenario)} ${esc(t.test || "")}">${esc(t.id)} ${t.state === "automated" ? "✓" : t.state === "covered_by" ? "≈" : "–"}</span>`).join("<br>")}</td>
        <td class="nowrap"><button class="btn sm" onclick="regDecide('${e.id}')">Decide</button></td></tr>`; }).join("")}
    </tbody></table>
    <p class="small">Tests: ✓ automated on synthetic drawings (run with every build) · ≈ covered by another test · – not run yet.</p>`;
}
window.regDecide = (id) => {
  const e = GL.reg.entries.find((x) => x.id === id);
  $("#gl-edit").innerHTML = `<div class="gl-form card"><h3>${esc(e.id)} · ${esc(e.title)} <span class="pill">${esc((REG_STATUS[e.status] || [e.status])[0])}</span></h3>
    <label>Wording (rev ${e.revision}; changing it makes a new revision)<textarea id="rg-word" rows="3">${esc(e.rule)}</textarea></label>
    <label>Reason / evidence (required)<input id="rg-why" placeholder="e.g. agreed in review 30 Nov; matches CES practice on Q251209" /></label>
    <div class="row"><button class="primary" onclick="regSave('${id}','approve')">Approve</button><button onclick="regSave('${id}','needs_revision')">Needs revision</button>
      <button onclick="regSave('${id}','reject')">Reject</button><button onclick="regSave('${id}','reopen')">Back to proposed</button>
      <button class="ghost" onclick="$('#gl-edit').innerHTML=''">Cancel</button></div>
    <details><summary class="small">History (${(e.history || []).length})</summary>${(e.history || []).slice().reverse().map((h) => `<div class="gl-h"><b>${esc(h.by)}</b> <span class="small">${esc((h.at || "").replace("T", " ").slice(0, 16))}</span> - ${esc(h.change)}${h.reason ? ` - “${esc(h.reason)}”` : ""}</div>`).join("")}</details></div>`;
  $("#gl-edit").scrollIntoView({ behavior: "smooth" });
};
window.regSave = async (id, decision) => {
  if (!needReviewer()) return;
  const e = GL.reg.entries.find((x) => x.id === id), why = $("#rg-why").value.trim();
  if (!why) return toast("Give a reason or the evidence first", true);
  try { await api(`/registry/${id}/decide`, { method: "POST", body: { reviewer: reviewer(), decision, reason: why, version: e.version, wording: $("#rg-word").value } }); }
  catch { await loadGlossary(); return; }
  $("#gl-edit").innerHTML = ""; toast("Recorded in the registry"); await loadGlossary();
};


// ---------------------------------------------------------------- drawing references (inventory of every mark, all floors)
const CAT_NAMES = { "CAT-SCOPE": "Scope", "CAT-SLAB": "Slab", "CAT-THICK": "Thickness", "CAT-WALL": "Wall", "CAT-EDGE": "Edge", "CAT-JOINT": "Joint",
  "CAT-STEP": "Step", "CAT-FOLD": "Fold", "CAT-COLUMN": "Column", "CAT-BEAM": "Beam", "CAT-STEEL": "Steelwork", "CAT-OPEN": "Opening",
  "CAT-STAIR": "Stair", "CAT-GRID": "Grid", "CAT-DETAIL": "Detail", SUPPORTING: "Supporting evidence", UNCLASSIFIED: "Unclassified" };
PV.ref = { cat: "", q: "", sub: "", area: "", group: "", pointers: true, sel: null, peek: "" };
const RUN_CAT = { fold: "CAT-FOLD", cj: "CAT-JOINT", beam: "CAT-BEAM" };
const refShowsRuns = () => !PV.ref.cat || Object.values(RUN_CAT).includes(PV.ref.cat);
function runBox(r) {
  const pts = (r.lines && r.lines.length ? r.lines : r.line ? [r.line] : []).flat();
  if (!pts.length) return [r.label[0] - 8, r.label[1] - 8, r.label[0] + 8, r.label[1] + 8];
  const xs = pts.map((p) => p[0]), ys = pts.map((p) => p[1]);
  return [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)];
}
// The drawing inventory plus the measured runs (folds, joints, beams) from Miscellaneous, so every
// kind of mark can be found and inspected in one place.
function refAll() {
  const d = PV.data;
  const runs = (d.runs || []).map((r) => ({ id: "RUN-" + r.mark, run: r.mark, label: `${runName(r)} · ${r.mark}`, parent: RUN_CAT[r.kind] || "CAT-FOLD",
    subtype: r.kind === "fold" ? "Measured fold run" : r.kind === "cj" ? "Measured construction joint" : "Measured beam run",
    meaning: `${runName(r)} measured along the drawing: ${fmt(r.length_m)} m${r.pour ? `, pour ${r.pour}` : ""}. ${r.include ? "Counted" : "Not counted"} in the take-off.`,
    basis: `Measured from the linework (${r.method || "edge"}).`, role: "Quantity", status: r.found ? "Observed" : "Candidate",
    reference: r.size ? `Size ${r.size}` : "", correlation: "Measured run in Miscellaneous", review: r.decided ? "Decided" : "Needs review; not approved",
    r: runBox(r), view: "Plan" }));
  return [...(d.observations || []), ...runs];
}
function inPoly(x, y, poly) {
  let c = false;
  for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
    const [xi, yi] = poly[i], [xj, yj] = poly[j];
    if ((yi > y) !== (yj > y) && x < (xj - xi) * (y - yi) / (yj - yi) + xi) c = !c;
  }
  return c;
}
// even-odd over all rings of a zone (holes are openings)
const inZone = (z, x, y) => (z.polys || []).reduce((c, p) => (inPoly(x, y, p) ? !c : c), false);
function inGroup(o, g) {
  const x = (o.r[0] + o.r[2]) / 2, y = (o.r[1] + o.r[3]) / 2;
  return (PV.data.zones || []).some((z) => z.row === g && inZone(z, x, y));
}
function refFiltered() {
  const R = PV.ref, q = R.q.trim().toLowerCase();
  return refAll().filter((o) => (!R.group || inGroup(o, R.group)) && (!R.cat || o.parent === R.cat) && (!R.sub || o.subtype === R.sub) && (!R.area || o.view === R.area)
    && (!q || [o.id, o.label, o.cat, o.subtype, o.meaning, o.reference, CAT_NAMES[o.parent]].join(" ").toLowerCase().includes(q)));
}
function renderRefStats() {
  const all = refAll(), R = PV.ref;
  const cnt = {}; all.forEach((o) => { cnt[o.parent] = (cnt[o.parent] || 0) + 1; });
  const subs = [...new Set(all.filter((o) => !R.cat || o.parent === R.cat).map((o) => o.subtype))].sort();
  const areas = [...new Set(all.map((o) => o.view))];
  const groups = [...new Set((PV.data.zones || []).map((z) => z.row))].filter(Boolean);
  if (!REG_CACHE) loadRegistry().then(() => { if (PV.tab === "References") renderRefStats(); });
  $("#pv-stats").innerHTML = `<div class="refbar">
    <div class="refchips"><button class="${!R.cat ? "on" : ""}" onclick="pvRefCat('')">All <b>${all.length}</b></button>${Object.keys(CAT_NAMES).map((k) => `<button class="${R.cat === k ? "on" : ""}" ${cnt[k] ? "" : "disabled"} onclick="pvRefCat('${k}')" onmouseenter="pvRefPeek('${k}')" onmouseleave="pvRefPeek('')">${esc(CAT_NAMES[k])} <b>${cnt[k] || 0}</b></button>`).join("")}</div>
    <div class="row">
      <input id="ref-q" placeholder="Search C22, GR.3, STAIR, -1480…" value="${esc(R.q)}" oninput="PV.ref.q=this.value;pvRefRefresh()" />
      <select onchange="PV.ref.sub=this.value;pvRefRefresh()"><option value="">All subcategories</option>${subs.map((x) => `<option ${R.sub === x ? "selected" : ""}>${esc(x)}</option>`).join("")}</select>
      <select onchange="PV.ref.group=this.value;pvRefRefresh()"><option value="">All slab groups</option>${groups.map((g) => `<option ${R.group === g ? "selected" : ""} value="${esc(g)}">${esc(g)} · ${(PV.data.zones || []).filter((z) => z.row === g).length} zones</option>`).join("")}</select>
      <select onchange="PV.ref.area=this.value;pvRefRefresh()"><option value="">All review areas</option>${areas.map((x) => `<option ${R.area === x ? "selected" : ""}>${esc(x)}</option>`).join("")}</select>
      <button class="${R.pointers ? "on" : ""}" onclick="PV.ref.pointers=!PV.ref.pointers;pvRefRefresh()">Pointers ${R.pointers ? "on" : "off"}</button>
      <button onclick="pvRefFind('Contractor summary')">Special note</button><button onclick="pvRefFind('Default structural slab instruction')">UNO summary</button>${all.some((o) => o.section) ? "" : `<button onclick="pvAiSections()" title="The drawing reading found no section callouts on this plan. The AI lists them; each is kept only if its mark and drawing number are printed at that spot.">Find sections with AI</button>`}<button onclick="pvMethodology()">Approved methodology${REG_CACHE ? ` (${regApproved().length})` : ""}</button>
      <span class="small">${refFiltered().length} / ${all.length} observations</span></div></div>`;
  $("#pv-tabname").textContent = "Drawing references";
}
window.pvRefCat = (k) => { PV.ref.cat = !k || PV.ref.cat === k ? "" : k; PV.ref.peek = ""; PV.ref.sub = ""; pvRefRefresh(); };
window.pvRefRefresh = () => { const f = document.activeElement?.id; renderRefStats(); drawPlan(); renderPlanDetail(); if (f === "ref-q") { const i = $("#ref-q"); i.focus(); i.setSelectionRange(i.value.length, i.value.length); } };
window.pvRef = (id) => { PV.ref.sel = id; const o = refAll().find((x) => x.id === id); drawPlan(); renderPlanDetail(); if (o) pvCentre([(o.r[0] + o.r[2]) / 2, (o.r[1] + o.r[3]) / 2]); };
window.pvRefFind = (subtype) => {
  const o = refAll().find((x) => x.subtype === subtype);
  if (!o) return toast(`Not found on this sheet`, true);
  PV.ref.cat = ""; PV.ref.sub = ""; PV.ref.q = ""; PV.tab = "References"; PV.ref.sel = o.id; renderPlanChrome(); drawPlan();
  pvCentre([(o.r[0] + o.r[2]) / 2, (o.r[1] + o.r[3]) / 2]);
};
function refPanel() {
  const list = refFiltered(), o = refAll().find((x) => x.id === PV.ref.sel);
  const rows = list.slice(0, 400).map((x) => `<button class="refrow ${PV.ref.sel === x.id ? "on" : ""}" onclick="pvRef('${x.id}')"><b>${esc(x.id)}</b> ${esc(x.label)}<span>${esc(CAT_NAMES[x.parent] || x.parent)} · ${esc(x.subtype)}</span></button>`).join("");
  const insp = o ? `<div class="eyebrow">${esc(CAT_NAMES[o.parent] || o.parent)} › ${esc(o.subtype)}</div><h3>${esc(o.label)}</h3>
    ${o.section ? "" : `<img class="refcrop" src="${cropUrl(o, 1.0)}" alt="" onerror="this.remove()">`}
    <p class="small muted">Source locator: x ${Math.round(o.r[0])}–${Math.round(o.r[2])}, y ${Math.round(o.r[1])}–${Math.round(o.r[3])} (drawing coordinates; not measured geometry).</p>
    <p>${esc(o.meaning)}</p>
    ${(o.summary || []).length ? `<ul class="small">${o.summary.map((t) => `<li>${esc(t)}</li>`).join("")}</ul>` : ""}
    ${regFor(o.parent).length ? `<p class="small">Method: ${regFor(o.parent).map((e) => `<span class="pill ok" title="${esc(e.rule)}">${esc(e.id)} ${esc(e.title)}</span>`).join(" ")}</p>` : ""}
    <details class="refcls"><summary>Classification and references</summary><table class="tbl small calc-t"><tbody>
      <tr><td>Basis</td><td>${esc(o.basis)}</td></tr><tr><td>Role</td><td>${esc(o.role)}</td></tr>
      <tr><td>Status</td><td><span class="pill ${o.status === "Observed" ? "ok" : "warn"}">${esc(o.status)}</span></td></tr>
      <tr><td>Reference</td><td>${esc(o.reference)}</td></tr><tr><td>Link</td><td>${esc(o.correlation)}</td></tr>
      <tr><td>Review</td><td>${esc(o.review)}</td></tr><tr><td>Area</td><td>${esc(o.view)}</td></tr><tr><td>ID</td><td>${esc(o.id)}</td></tr></tbody></table></details>
    ${o.section && o.section.sheet_id && o.section.located && o.section.located !== "clear" ? `<p class="small muted">This view is not clearly separated on its sheet; when AI is allowed for the tender, the AI places it and the result is used only if it contains the view's printed title.</p>` : ""}
    ${o.section && o.section.sheet_id ? `<img class="secprev" src="${secUrl(o)}" alt="Section ${esc(o.section.mark)}" onclick="pvOpenSection(${o.section.sheet_id}, '${esc(o.label)}')" onerror="this.remove()">` : ""}
    ${o.run ? `<button class="primary" onclick="pvSelectRun('${o.run}')">Open in Miscellaneous</button>` : ""}
    ${o.section ? (o.section.sheet_id ? `<button class="primary" onclick="pvOpenSection(${o.section.sheet_id}, '${esc(o.label)}')">Open section sheet ${esc(o.section.sheet)}</button>`
      : `<p class="hint">Sheet ${esc(o.section.sheet)} isn't in this upload - add it to see the section.</p>`) : ""}
    ${o.zone ? `<button onclick="PV.tab='All';pvSelect('${esc(o.zone)}', false)">Open slab zone ${esc(o.zone)}</button>` : ""}
    <p class="hint">An observation is evidence, not a quantity. It feeds a take-off item only through its own measured zone or run.</p>
    <button class="linkbtn" onclick="PV.ref.sel=null;drawPlan();renderPlanDetail();">← All references</button>`
    : `<div class="eyebrow">Drawing inspector</div><p class="hint">Every mark the engine read on this sheet, by parent category. Select one to see what it means and where it is. Blue = observed; amber = candidate or needs review.</p>`;
  return insp + `<div class="sub">Searchable drawing references <span class="small">${list.length}</span></div><div class="reflist">${rows}</div>`;
}
window.pvOpenSection = (sid, label) => {
  let dlg = $("#secdlg");
  if (!dlg) { dlg = document.createElement("dialog"); dlg.id = "secdlg"; dlg.className = "secdlg"; document.body.append(dlg); }
  dlg.innerHTML = `<div class="row"><b>${esc(label)} · section sheet</b><span class="small">original sheet from this upload</span>
    <button onclick="secZoom(1/1.4)">−</button><button onclick="secZoom(1.4)">+</button><button onclick="secZoom(0)">Fit</button><button onclick="this.closest('dialog').close()">Close</button></div>
    <div class="secscroll"><img id="secimg" src="/api/sheets/${sid}/image" alt="section sheet"></div>`;
  window.SECZ = 1; dlg.showModal();
};
window.secZoom = (k) => { window.SECZ = k ? Math.max(1, Math.min(6, window.SECZ * k)) : 1; $("#secimg").style.width = window.SECZ * 100 + "%"; };

function polyMethod(z, d) {
  const polys = z.polys || [], mpp = 0.0254 / 72 * (d.scale || 100);
  if (!polys.length) return "";
  const outer = polys.reduce((a, b) => (b.length > a.length ? b : a), polys[0]);
  const xs = polys.flat().map((p) => p[0]), ys = polys.flat().map((p) => p[1]);
  const w = (Math.max(...xs) - Math.min(...xs)) * mpp, h = (Math.max(...ys) - Math.min(...ys)) * mpp;
  const rect = outer.length === 4 && outer.every((p, i) => { const q = outer[(i + 1) % 4]; return Math.abs(p[0] - q[0]) < 1.5 || Math.abs(p[1] - q[1]) < 1.5; });
  const nv = polys.reduce((a, p) => a + p.length, 0);
  return `<div class="calc small">${rect
    ? `<b>Rectangle:</b> ${fmt(w, 2)} m × ${fmt(h, 2)} m = ${fmt(w * h, 2)} m² gross outline`
    : `<b>Polygon:</b> ${polys.length} ring${polys.length > 1 ? "s" : ""}, ${nv} traced vertices; area by the shoelace formula on the traced outline (bounding box ${fmt(w, 2)} × ${fmt(h, 2)} m)`}
    · scale 1:${d.scale}. Gross ${fmt(z.gross_m2 ?? z.area_m2, 2)} m² − deductions ${fmt((z.gross_m2 ?? z.area_m2) - z.area_m2, 2)} m² = net ${fmt(z.area_m2, 2)} m².</div>`;
}

// ---- hover cards: what a mark is, without clicking (and the section view itself for callouts)
const secUrl = (o) => `/api/sheets/${o.section.sheet_id}/section?mark=${encodeURIComponent(o.section.mark)}`;
window.pvRunClick = (mark) => PV.tab === "References" ? pvRef("RUN-" + mark) : pvSelectRun(mark);
function tipEl() {
  let t = $("#pvtip");
  if (!t) { t = document.createElement("div"); t.id = "pvtip"; t.className = "pvtip"; document.body.append(t); }
  return t;
}
function tipHtml(kind, key) {
  const d = PV.data, row = (a, b) => b !== undefined && b !== "" && b !== null ? `<tr><td>${a}</td><td>${b}</td></tr>` : "";
  if (kind === "ref") {
    const o = refAll().find((x) => x.id === key); if (!o) return "";
    return `<div class="eyebrow">${esc(CAT_NAMES[o.parent] || o.parent)} › ${esc(o.subtype)}</div><b>${esc(o.id)} · ${esc(o.label)}</b>
      ${o.section || o.run ? "" : `<div class="tipsec"><img src="${cropUrl(o, 0.7)}" alt="" onload="tipMove()" onerror="this.parentNode.remove()"></div>`}
      <p>${esc(o.meaning || "")}</p><table>${row("Status", esc(o.status))}${row("Reference", esc(o.reference))}${row("Area", esc(o.view))}</table>
      ${o.section ? (o.section.sheet_id ? `<div class="tipsec"><img src="${secUrl(o)}" alt="" onload="tipMove()" onerror="this.parentNode.innerHTML='Section view not located on sheet ${esc(o.section.sheet)}'"></div><div class="small">Section ${esc(o.section.mark)} · sheet ${esc(o.section.sheet)} - click to open</div>`
        : `<div class="small">Sheet ${esc(o.section.sheet)} isn't in this upload.</div>`) : ""}`;
  }
  if (kind === "run") {
    const r = (d.runs || []).find((x) => x.mark === key); if (!r) return "";
    return `<div class="eyebrow">Miscellaneous › ${esc(r.kind === "fold" ? "Fold" : r.kind === "cj" ? "Construction joint" : "Beam")}</div><b>${esc(r.mark)} · ${esc(runName(r))}</b>
      <table>${row("Length", fmt(r.length_m) + " m")}${row("Pour", r.pour)}${row("Method", esc(r.method))}${row("In take-off", r.include ? "Yes" : "No")}${row("Review", r.decided ? "Decided" : esc(r.status))}</table>`;
  }
  if (kind === "col") {
    const c = (d.columns || []).find((x) => x.label === key); if (!c) return "";
    const kn = { column: "Concrete column", transfer: "Transfer column (over only)", under: "Column under only", steel: "Steel column" }[c.kind] || c.kind;
    return `<div class="eyebrow">Column › ${esc(kn)}</div><b>${esc(c.label)}</b><p>${c.kind === "under" ? "Shown dashed: the column is below this level and is not counted here." : "Counted in this level's column schedule."}</p>`;
  }
  if (kind === "zone") {
    const z = (d.zones || []).find((x) => x.mark === key); if (!z) return "";
    return `<div class="eyebrow">Slab › ${esc(z.row)}</div><b>Zone ${esc(z.mark)} · ${esc(z.thickness || "")} mm</b>
      <table>${row("Net area", fmt(z.area_m2) + " m²")}${row("Gross", fmt(z.gross_m2) + " m²")}${row("Deductions", z.openings ? `${z.openings} · ${fmt(z.deductions_m2)} m²` : "")}${row("Location", esc(z.location))}${row("In take-off", z.include ? "Yes" : "No - " + esc(z.reason))}</table>`;
  }
  if (kind === "edge") {
    const e = edgeParts(d).find((x) => x.mark === key); if (!e) return "";
    return `<div class="eyebrow">Edge Reo › ${e.kind === "outline" ? "slab perimeter" : esc(penKind(e, d))}</div><b>${esc(e.mark)} · ${Number(e.length_m).toFixed(2)} m</b>
      <table>${row("Extent", `${e.size_m[0].toFixed(2)} × ${e.size_m[1].toFixed(2)} m`)}</table>`;
  }
  if (kind === "held") {
    const hz = (d.held || []).find((x) => x.id === key); if (!hz) return "";
    return `<div class="eyebrow">Held zone › ${esc(hz.subtype)}</div><b>${esc(hz.label || hz.id)}</b><p>${esc(hz.why || "")}</p>
      <div class="small">${hz.open ? "Held for review - changes no quantity" : esc(hz.decision || "")}</div>`;
  }
  return "";
}
window.tipShow = (ev, kind, key) => {
  const h = tipHtml(kind, key), t = tipEl();
  if (!h) return tipHide();
  t.innerHTML = h; t.style.display = "block"; tipMove(ev);
};
window.tipMove = (ev) => {
  const t = $("#pvtip"); if (!t || t.style.display !== "block") return;
  if (ev) { window._tipX = ev.clientX; window._tipY = ev.clientY; }
  const x = window._tipX || 0, y = window._tipY || 0, w = t.offsetWidth, hh = t.offsetHeight;
  t.style.left = Math.max(8, x + 18 + w > innerWidth ? x - w - 18 : x + 18) + "px";
  t.style.top = Math.max(8, Math.min(innerHeight - hh - 8, y + 14)) + "px";
};
window.tipHide = () => { const t = $("#pvtip"); if (t) t.style.display = "none"; };

// ---- crops, chip-hover highlight, approved methodology
function cropUrl(o, k) {
  const [x0, y0, x1, y1] = o.r, r = Math.max(35, Math.max(x1 - x0, y1 - y0) * 1.4) * k;
  return `/api/sheets/${PV.data.sheet_id}/crop?x=${((x0 + x1) / 2).toFixed(1)}&y=${((y0 + y1) / 2).toFixed(1)}&r=${r.toFixed(0)}`;
}
// Hovering a category chip lights up every mark of that kind on the floor (columns, folds, ...).
window.pvRefPeek = (k) => {
  PV.ref.peek = k;
  const g = $("#pv-peek"); if (!g) return;
  if (!k) { g.innerHTML = ""; $("#pv-svg").classList.remove("peeking"); return; }
  let h = "";
  for (const o of refAll()) {
    if (o.parent !== k || (PV.ref.group && !inGroup(o, PV.ref.group))) continue;
    if (o.run) {
      const r = PV.data.runs.find((x) => x.mark === o.run);
      for (const ln of (r.lines && r.lines.length ? r.lines : r.line ? [r.line] : []))
        h += `<line class="peekln" x1="${ln[0][0]}" y1="${ln[0][1]}" x2="${ln[1][0]}" y2="${ln[1][1]}"/>`;
      continue;
    }
    const [x0, y0, x1, y1] = o.r, rr = Math.max(14, Math.max(x1 - x0, y1 - y0) / 2 + 8);
    h += `<circle class="peek" cx="${(x0 + x1) / 2}" cy="${(y0 + y1) / 2}" r="${rr}"/>`;
  }
  g.innerHTML = h;
  $("#pv-svg").classList.add("peeking");
};
let REG_CACHE = null;
async function loadRegistry() { try { REG_CACHE = await api("/registry"); } catch (e) { REG_CACHE = { entries: [] }; } return REG_CACHE; }
const regApproved = () => ((REG_CACHE && REG_CACHE.entries) || []).filter((e) => e.status === "approved" || e.status === "user_directed");
const regFor = (cat) => regApproved().filter((e) => e.category === cat);
window.pvMethodology = async () => {
  if (!REG_CACHE) await loadRegistry();
  const cat = PV.ref.cat, list = regApproved().filter((e) => !cat || e.category === cat || e.kind === "requirement" || e.category === "All");
  let dlg = $("#methdlg");
  if (!dlg) { dlg = document.createElement("dialog"); dlg.id = "methdlg"; dlg.className = "secdlg methdlg"; document.body.append(dlg); }
  dlg.innerHTML = `<div class="row"><b>Approved methodology${cat ? ` · ${esc(CAT_NAMES[cat] || cat)}` : ""}</b><span class="small">${list.length} steps approved or directed by CES - the rules this view follows</span>
    <button onclick="this.closest('dialog').close()">Close</button></div>
    <div class="methlist">${list.map((e) => `<div class="methrow"><div><b>${esc(e.id)}</b> <span class="pill ${e.status === "approved" ? "ok" : ""}">${esc(e.status.replace("_", " "))}</span> <span class="small">${esc(CAT_NAMES[e.category] || e.category || e.kind)}${e.revision ? ` · rev ${e.revision}` : ""}</span></div>
      <div><b>${esc(e.title)}</b></div><div>${esc(e.rule)}</div>${e.how ? `<div class="small muted">In the app: ${esc(e.how)}</div>` : ""}</div>`).join("") || `<p class="hint">Nothing approved yet for this category - approve rules in Glossary › Registry.</p>`}</div>`;
  dlg.showModal();
};

// ---- calculation worksheet: every number shown with the arithmetic behind it ---------------------------
const M2 = (n) => `${Number(n || 0).toFixed(2)} m²`;
const mPerPt = (d) => 0.0254 / 72 * (d.scale || 100);
const facts = (rows) => `<dl class="wsfacts">${rows.filter(Boolean).map(([a, b, c]) => `<div class="${c || ""}"><dt>${a}</dt><dd>${b}</dd></div>`).join("")}</dl>`;
function shoelace(ring, mpp) {
  const [ox, oy] = ring[0];
  const v = ring.map(([x, y]) => [(x - ox) * mpp, (y - oy) * mpp]);
  const terms = v.map(([x, y], i) => { const [a, b] = v[(i + 1) % v.length]; return x * b - a * y; });
  const sum = terms.reduce((a, b) => a + b, 0);
  return { v, terms, sum, area: Math.abs(sum) / 2 };
}
function isRect(ring) {
  return ring.length === 4 && ring.every((p, i) => { const q = ring[(i + 1) % 4]; return (Math.abs(p[0] - q[0]) < 0.6) !== (Math.abs(p[1] - q[1]) < 0.6); });
}
function polygonWork(ring, mpp, label) {
  const sl = shoelace(ring, mpp);
  if (isRect(ring)) {
    const xs = ring.map((p) => p[0]), ys = ring.map((p) => p[1]);
    const w = (Math.max(...xs) - Math.min(...xs)) * mpp, h = (Math.max(...ys) - Math.min(...ys)) * mpp;
    return { area: w * h, html: `<p class="wsline">${label ? `<b>${label}</b> · ` : ""}Rectangle ${w.toFixed(4)} m × ${h.toFixed(4)} m = <b>${M2(w * h)}</b> (rounded after multiplying).</p>` };
  }
  return { area: sl.area, html: `<p class="wsline">${label ? `<b>${label}</b> · ` : ""}Closed polygon (shoelace), ${ring.length} vertices: ½ × |${sl.sum.toFixed(4)} m²| = <b>${M2(sl.area)}</b>.</p>
    <details class="ws sub2"><summary>Vertex coordinates and area terms</summary>
      <p class="small muted">Coordinates in metres from vertex 1, east and down positive. The last edge returns to vertex 1. Area term = xᵢ·yᵢ₊₁ − xᵢ₊₁·yᵢ.</p>
      <div class="wstable"><table class="tbl small"><thead><tr><th>Edge</th><th>X (m)</th><th>Y (m)</th><th>Area term (m²)</th></tr></thead><tbody>
      ${sl.v.map(([x, y], i) => `<tr><td>${i + 1} → ${(i + 1) % sl.v.length + 1}</td><td class="num">${x.toFixed(3)}</td><td class="num">${y.toFixed(3)}</td><td class="num">${sl.terms[i].toFixed(3)}</td></tr>`).join("")}
      <tr class="tot"><td>Σ</td><td></td><td></td><td class="num">${sl.sum.toFixed(3)}</td></tr></tbody></table></div></details>` };
}
// Is a deduction a stair void? (it sits on a stair the drawing inventory found)
function dedKind(dd, d) {
  const [x, y] = dd.centre || [0, 0];
  const st = [...(d.observations || []).filter((o) => o.parent === "CAT-STAIR").map((o) => o.r),
    ...(d.held || []).filter((h) => h.kind === "stair" && h.rect).map((h) => h.rect)];
  return st.some(([x0, y0, x1, y1]) => x >= Math.min(x0, x1) - 25 && x <= Math.max(x0, x1) + 25 && y >= Math.min(y0, y1) - 25 && y <= Math.max(y0, y1) + 25) ? "stair" : "opening";
}
function zoneWorksheet(z, d) {
  const mpp = mPerPt(d), gross = z.gross_m2 ?? z.area_m2, deds = z.deductions || [], corr = z.corrections || [];
  const dsum = deds.reduce((a, x) => a + x.area_m2, 0);
  const approved = z.decided && z.include;
  const byKind = (k) => deds.filter((x) => dedKind(x, d) === k);
  const dedList = (title, list) => list.length ? `<div class="wsh4">${title}</div>${facts(list.map((x) => [`${x.id} · ${title === "Stairs" ? "stair void" : "opening"} · edge ${fmt(x.perimeter_m, 2)} m`, `−${M2(x.area_m2)}`]))}` : "";
  const rings = z.polys || [];
  const outer = rings.reduce((a, b) => (b.length && shoelace(b, mpp).area > shoelace(a, mpp).area ? b : a), rings[0] || []);
  const ow = outer.length ? polygonWork(outer, mpp) : null;
  const allow = ow ? gross - ow.area : 0;
  const corrSum = corr.reduce((a, c) => a + c.delta_m2, 0);
  return `<div class="ws">
    <div class="wsh">Area calculation</div>
    ${facts([[approved ? "Gross area" : "Draft gross area", M2(gross)],
      deds.length ? ["Deduction subtotal", `−${M2(dsum)}`] : null,
      ...corr.map((c) => [`${esc(c.id)} · reviewer correction (${esc(c.by)})`, `${c.delta_m2 >= 0 ? "−" : "+"}${M2(Math.abs(c.delta_m2))}`]),
      [approved ? "Approved net area" : "Draft net area", `<b>${M2(z.area_m2)}</b>`, "tot"]])}
    ${deds.length ? `<div class="wsh">Stair and opening deductions</div>${dedList("Stairs", byKind("stair"))}${dedList("Openings", byKind("opening"))}`
      : `<p class="small muted">No openings or stair voids inside this zone.</p>`}
    ${approved ? "" : `<p class="small muted">Draft measurement at the sheet scale 1:${d.scale}. Verify the boundary and scale before issuing the take-off.</p>`}
    <div class="wsh">Measurement method</div>
    <p class="small muted">Drawing scale 1:${d.scale} (SCALE note on the sheet) → 1 PDF point = ${mpp.toFixed(6)} m on the ground.</p>
    ${ow ? ow.html : ""}
    ${ow ? `<p class="wsline">The outline is traced through the centres of the edge cells; the measured area counts whole cells, which adds half a cell along the boundary: ${M2(ow.area)} ${allow >= 0 ? "+" : "−"} ${Math.abs(allow).toFixed(2)} m² = <b>${M2(gross)}</b> gross.</p>` : ""}
    ${deds.length ? `<details class="ws sub2"><summary>Deduction calculations (${deds.length})</summary>
      ${deds.map((x) => { const pw = polygonWork(x.ring, mpp, `${x.id} · ${dedKind(x, d) === "stair" ? "stair void" : "opening"}`); return pw.html + `<p class="small muted">Deducted by cell count: ${M2(x.area_m2)} (the traced outline runs through the edge-cell centres; whole cells add ${(x.area_m2 - pw.area).toFixed(2)} m² along its edge).</p>`; }).join("")}</details>` : ""}
    <p class="wsline"><b>${M2(gross)}</b>${deds.length ? ` − ${deds.map((x) => x.area_m2.toFixed(2)).join(" − ")}` : ""}${corr.length ? ` ${corrSum >= 0 ? "−" : "+"} ${Math.abs(corrSum).toFixed(2)}` : ""} = <b>${M2(z.area_m2)}</b> net → ${esc(z.row)} (rounded after calculating).</p>
    ${heldIn([z], d)}${boundaryRefs(z, d)}
  </div>`;
}
function groupWorksheet(row, zs, d, r) {
  const gross = zs.reduce((a, z) => a + (z.gross_m2 ?? z.area_m2), 0), net = zs.reduce((a, z) => a + z.area_m2, 0);
  const deds = zs.flatMap((z) => (z.deductions || []).map((x) => ({ ...x, zone: z.mark })));
  const st = deds.filter((x) => dedKind(x, d) === "stair"), op = deds.filter((x) => dedKind(x, d) !== "stair");
  const appr = zs.filter((z) => z.decided && z.include).length;
  let uno = "";
  if (row === d.main_row) {
    const all = d.zones.filter((z) => inPour(z));
    const foot = all.reduce((a, z) => a + (z.gross_m2 ?? z.area_m2), 0);
    const other = all.filter((z) => z.row !== row).reduce((a, z) => a + (z.gross_m2 ?? z.area_m2), 0);
    const def = zs.filter((z) => z.kind === "default"), tag = zs.filter((z) => z.kind !== "default");
    const dn = def.reduce((a, z) => a + z.area_m2, 0), tn = tag.reduce((a, z) => a + z.area_m2, 0);
    uno = `<details class="ws" open><summary>UNO · ${esc(d.uno?.slab?.thickness || "")} mm reconciliation</summary>
      ${facts([["Draft footprint considered (all traced zones, gross)", M2(foot)],
        ["Locally assigned to other thicknesses or left out", `−${M2(other)}`],
        ["Footprint at the UNO thickness, gross", M2(foot - other)],
        ["Openings and stair voids inside it", `−${M2(gross - net)}`],
        [`Default UNO area (${def.length} untagged zone${def.length !== 1 ? "s" : ""})`, M2(dn)],
        [`Explicitly tagged ${esc(d.uno?.slab?.thickness || "")} mm (${tag.length} zone${tag.length !== 1 ? "s" : ""})`, `+${M2(tn)}`],
        ["Combined draft area", `<b>${M2(dn + tn)}</b>`, "tot"]])}
      <p class="wsline">${M2(foot)} − ${(other).toFixed(2)} − ${(gross - net).toFixed(2)} = <b>${M2(dn + tn)}</b> (rounded after calculating).</p>
      <p class="small muted">UNO note: “${esc(d.uno?.slab?.text || "")}”. Default applies only to untagged slab; local tags and other thicknesses are subtracted once.</p>
      <details class="ws sub2"><summary>Area calculation and tagged sections</summary>
        ${facts([...def.map((z) => [`${z.mark} · ${esc(z.location || "")} · untagged (UNO)`, z.include ? `${M2(z.area_m2)} included` : "Left out"]),
                 ...tag.map((z) => [`${z.mark} · ${esc(z.location || "")} · tag ${esc(z.tag || "")}`, z.include ? `${M2(z.area_m2)} included` : "Held / left out"])])}
        <p class="wsline">${M2(dn)} + ${tn.toFixed(2)} = <b>${M2(dn + tn)}</b> (rounded after calculation).</p></details>
      ${heldIn(zs, d, "Marked areas and boundary references")}</details>`;
  }
  return `<div class="ws"><div class="wsh">${esc(tabLabel(row))} summary</div>
    ${facts([["Group gross", M2(gross)],
      st.length ? [`Stair voids (${st.length})`, `−${M2(st.reduce((a, x) => a + x.area_m2, 0))}`] : null,
      op.length ? [`Openings (${op.length})`, `−${M2(op.reduce((a, x) => a + x.area_m2, 0))}`] : null,
      [appr === zs.length && zs.length ? "Group approved net" : "Group draft net", `<b>${M2(net)}</b>`, "tot"],
      r.client != null ? ["Estimator manual take-off", M2(r.client)] : null,
      r.client != null ? ["Difference (traced − manual)", `${net - r.client >= 0 ? "+" : "−"}${M2(Math.abs(net - r.client))} (${r.client ? ((net - r.client) / r.client * 100).toFixed(1) : "–"}%)`] : null])}
    ${deds.length ? `<details class="ws sub2"><summary>Stair and opening deductions by zone</summary>${facts(deds.map((x) => [`${x.zone} · ${x.id} · ${dedKind(x, d) === "stair" ? "stair void" : "opening"}`, `−${M2(x.area_m2)}`]))}</details>` : ""}
    ${uno}</div>`;
}
function runWorksheet(run, d, how) {
  const mpp = mPerPt(d), segs = (run.lines && run.lines.length ? run.lines : run.line ? [run.line] : []);
  const L = segs.map(([[x0, y0], [x1, y1]]) => Math.hypot(x1 - x0, y1 - y0) * mpp), sum = L.reduce((a, b) => a + b, 0);
  const steps = run.kind === "fold"
    ? "Follow the setdown label or leader to locate the fold. Confirm the physical start, end and changes of direction in plan and section. Add the lengths of the physical segments in metres."
    : run.kind === "cj" ? "Follow the joint line from end to end; add the segment lengths in metres." : "Beam length = zone area ÷ beam width, read from the deep tag.";
  return `<div class="ws"><div class="wsh">Length calculation</div>
    ${segs.length ? `<div class="wstable"><table class="tbl small"><thead><tr><th>Segment</th><th>Start (x, y)</th><th>End (x, y)</th><th>Length (m)</th></tr></thead><tbody>
      ${segs.map(([[x0, y0], [x1, y1]], i) => `<tr><td>${i + 1}</td><td>${x0.toFixed(0)}, ${y0.toFixed(0)}</td><td>${x1.toFixed(0)}, ${y1.toFixed(0)}</td><td class="num">${L[i].toFixed(3)}</td></tr>`).join("")}
      <tr class="tot"><td colspan="3">Σ segments</td><td class="num">${sum.toFixed(3)}</td></tr></tbody></table></div>
      <p class="wsline">${L.map((x) => x.toFixed(3)).join(" + ")} = <b>${sum.toFixed(3)} m</b>${Math.abs(sum - run.length_m) >= 0.005 ? ` → recorded run <b>${Number(run.length_m).toFixed(2)} m</b> (${Math.abs(sum - run.length_m) > 0.05 ? "measured along the traced edge" : "shown coordinates are rounded to 0.1 pt"})` : ""}.</p>`
      : `<p class="wsline">Measured run <b>${fmt(run.length_m, 2)} m</b>.</p>`}
    <div class="wsh">Measurement method</div>
    <p class="small muted">Plan coordinates in PDF points × ${mpp.toFixed(6)} m (1:${d.scale}). ${how}.</p><p class="small">${steps}</p>
    ${run.item_total != null ? `<p class="wsline">Class total ${esc(runName(run))}: <b>${fmt(run.item_total, 2)} m</b> across ${(d.runs || []).filter((x) => x.item_id === run.item_id).length} run(s).</p>` : ""}</div>`;
}

// held zones that sit inside these zones: listed with the calculation, never added or deducted until decided
function heldIn(zs, d, title) {
  const hs = (d.held || []).filter((h) => h.rect && zs.some((z) => inZone(z, (h.rect[0] + h.rect[2]) / 2, (h.rect[1] + h.rect[3]) / 2)));
  if (!hs.length) return "";
  return `<details class="ws sub2" ${title ? "" : "open"}><summary>${title || "Held zones in this area"} (${hs.length})</summary>
    <p class="small muted">Held for review - none of these changes the area above until a reviewer decides it.</p>
    ${hs.map((h) => `<button class="refbtn" onclick="pvTab('Held zones');pvSelectHeld('${h.id}')"><b>${esc(h.subtype)}${h.label ? " " + esc(h.label) : ""}</b> · ${h.open ? "open" : esc(h.decision || "decided")}${h.ai ? ` · AI: ${esc(h.ai.classification || "")}` : ""}</button>`).join("")}</details>`;
}
// the drawing marks that define or explain this zone's boundary and thickness
function boundaryRefs(z, d) {
  const keep = ["CAT-THICK", "CAT-STEP", "CAT-EDGE", "CAT-FOLD", "CAT-DETAIL", "CAT-SCOPE", "CAT-OPEN", "CAT-STAIR", "CAT-WALL"];
  const rs = refAll().filter((o) => !o.run && keep.includes(o.parent) && inZone(z, (o.r[0] + o.r[2]) / 2, (o.r[1] + o.r[3]) / 2));
  if (!rs.length) return "";
  return `<details class="ws sub2"><summary>Boundary references (${rs.length})</summary>
    <p class="small muted">Drawing marks inside this zone. Evidence only - they explain the boundary and thickness, they are not quantities.</p>
    ${rs.slice(0, 30).map((o) => `<button class="refbtn" onclick="pvTab('References');pvRef('${o.id}')"><b>${esc(o.id)}</b> · ${esc(o.label)} <span class="small muted">${esc(CAT_NAMES[o.parent] || o.parent)} › ${esc(o.subtype)}</span></button>`).join("")}</details>`;
}

// ---- Reinforcement allowances (CES estimating rules) with their arithmetic ------------------------------
PV.reo = { sel: "edge_reo" };
const REO_ORDER = ["edge_reo", "ab", "misc", "ps", "sir", "safety_mesh", "external_mesh"];
const REO_ST = { resolved: ["done", "Approved"], scenario: ["ok", "Scenario - choose to approve"], unresolved: ["warn", "Needs input"] };
function penKind(e, d) {
  const [x0, y0, x1, y1] = e.rect, inside = (o) => { const cx = (o.r[0] + o.r[2]) / 2, cy = (o.r[1] + o.r[3]) / 2; return cx >= x0 - 15 && cx <= x1 + 15 && cy >= y0 - 15 && cy <= y1 + 15; };
  const obs = d.observations || [];
  if (obs.some((o) => /LIFT|\bLW\d/i.test(o.label || "") && inside(o))) return "lift core";
  if (obs.some((o) => o.parent === "CAT-STAIR" && inside(o)) || (d.held || []).some((h) => h.kind === "stair" && h.rect && inside({ r: h.rect }))) return "stair";
  return "opening / penetration";
}
function edgeParts(d) {
  const parts = (d.edge_parts || []).map((e, i) => ({ ...e }));
  let o = 0, p = 0;
  for (const e of parts) e.mark = e.kind === "outline" ? `E${++o}` : `P${++p}`;
  return parts;
}
function reoOverlay() {
  const d = PV.data, sel = PV.reo.sel;
  let h = "";
  if (sel === "edge_reo") for (const e of edgeParts(d)) {
    if (!e.pts || e.pts.length < 3) continue;
    const pts = e.pts.map((q) => q.join(",")).join(" ");
    h += `<polygon class="reo-edge ${e.kind}" points="${pts}" onmouseenter="tipShow(evt,'edge','${e.mark}')" onmousemove="tipMove(evt)" onmouseleave="tipHide()"/>`;
    const [x0, y0] = e.kind === "outline" ? e.pts[0] : [e.rect[2], e.rect[1]];
    h += `<text class="reo-lbl" x="${x0 + 4}" y="${y0 - 4}">${e.mark} ${Number(e.length_m).toFixed(2)} m</text>`;
  }
  if (["ab", "misc", "external_mesh"].includes(sel)) for (const z of d.zones) {
    const ext = /EXT/i.test(z.row);
    if (!z.include || (sel === "external_mesh" && !ext)) continue;
    for (const p of z.polys || []) h += `<polygon class="reo-area" points="${p.map((q) => q.join(",")).join(" ")}"/>`;
  }
  if (sel === "safety_mesh") for (const r of d.runs || []) {
    if (r.kind !== "beam") continue;
    const ok = (parseInt((String(r.size).match(/(\d+)\s*D/) || [])[1]) || 0) >= 350;
    for (const ln of (r.lines && r.lines.length ? r.lines : r.line ? [r.line] : []))
      h += `<line class="reo-beam ${ok ? "ok" : ""}" x1="${ln[0][0]}" y1="${ln[0][1]}" x2="${ln[1][0]}" y2="${ln[1][1]}"/>`;
  }
  return h;
}
function renderReoStats() {
  const d = PV.data, R = d.rules || [], get = (k) => R.find((r) => r.rule === k) || {};
  const val = (r) => r.approved != null ? `${fmt(r.approved, 2)} ${r.unit}` : r.scenarios?.length ? `${r.scenarios.map((x) => fmt(x.value, 2)).join("–")} ${r.unit}` : "–";
  $("#pv-tabname").textContent = "Reinforcement allowances";
  $("#pv-stats").innerHTML = `<div class="reochips">${REO_ORDER.map((k) => { const r = get(k), st = REO_ST[r.status] || ["", ""];
    return `<button class="${PV.reo.sel === k ? "on" : ""}" onclick="pvReo('${k}')"><span>${esc(r.label || k)}</span><b>${val(r)}</b><i class="pill ${st[0]}">${st[1]}</i></button>`; }).join("")}</div>
    <p class="hint">CES estimating rules ${esc(R[0]?.version || "")}: every figure shows its inputs and arithmetic. Rates you enter are saved per level with your name.</p>`;
}
window.pvReo = (k) => { PV.reo.sel = k; renderReoStats(); drawPlan(); renderPlanDetail(); };
window.pvSetRule = async (rule) => {
  if (!needReviewer()) return;
  const num = (id) => { const v = $(id)?.value; return v === undefined || v === "" ? null : parseFloat(v); };
  const body = { reviewer: reviewer(), rate: num(`#pr-${rule}`), coverage: num(`#pc-${rule}`), overlap: num(`#po-${rule}`) };
  await api(`/projects/${S.project.id}/rules/${encodeURIComponent(PV.floor)}/${rule}`, { method: "POST", body });
  toast("Saved"); await openPlan(PV.floor, true);
};
function reoPanel() {
  const d = PV.data, R = d.rules || [], k = PV.reo.sel, r = R.find((x) => x.rule === k);
  if (!r) return `<p class="hint">The estimating rules are not available for this level yet.</p>`;
  const st = REO_ST[r.status] || ["", r.status];
  const area = (r.inputs || {})["slab area (m2)"];
  const cols = (r.inputs || {})["reviewed columns (nos)"];
  const rateBox = (unit) => `<div class="row"><input id="pr-${k}" type="number" step="any" placeholder="${esc(unit)}" style="width:110px" value="${r.choice?.rate ?? ""}"/>
    <button class="primary" onclick="pvSetRule('${k}')">Save rate</button>${r.choice ? `<span class="small muted">by ${esc(r.choice.by || "")}</span>` : ""}</div>`;
  let body = "";
  if (k === "edge_reo") {
    const parts = edgeParts(d), outl = parts.filter((e) => e.kind === "outline"), pens = parts.filter((e) => e.kind !== "outline");
    const so = outl.reduce((a, e) => a + e.length_m, 0), sp = pens.reduce((a, e) => a + e.length_m, 0);
    body = parts.length ? `<div class="ws">
      <div class="wsh">Slab perimeter</div>${facts(outl.map((e) => [`${e.mark} · slab outline${outl.length > 1 ? " (separate slab)" : ""}`, `${e.length_m.toFixed(2)} m`]))}
      <div class="wsh">Penetration perimeters (stairs, lift cores, openings)</div>
      ${pens.length ? facts(pens.map((e) => [`${e.mark} · ${penKind(e, d)} · ${e.size_m[0].toFixed(2)} × ${e.size_m[1].toFixed(2)} m`, `${e.length_m.toFixed(2)} m`])) : `<p class="small muted">No penetrations inside the slab.</p>`}
      ${facts([["Slab perimeter", `${so.toFixed(2)} m`], ["Penetration perimeters", `+${sp.toFixed(2)} m`], ["Edge Reo length", `<b>${(so + sp).toFixed(2)} m</b>`, "tot"]])}
      <p class="wsline">${outl.map((e) => e.length_m.toFixed(2)).join(" + ")}${pens.length ? " + " + pens.map((e) => e.length_m.toFixed(2)).join(" + ") : ""} = <b>${(so + sp).toFixed(2)} m</b> (each physical edge counted once).</p>
      ${outl.some((e) => e.continuation_m) ? `<p class="small muted">Not counted: ${outl.filter((e) => e.continuation_m).map((e) => `${e.continuation_m.toFixed(2)} m along the match line (the slab continues on the next sheet)`).join("; ")}.</p>` : ""}
      ${r.weight ? `<p class="wsline">${(so + sp).toFixed(2)} m × ${r.weight.rate} kg/m (${esc(r.weight.source)}) = <b>${fmt((so + sp) * r.weight.rate, 2)} kg</b></p>` : ""}
      <p class="small muted">Measured around the included concrete at 1:${d.scale}. Left-out zones (by others, existing, RC) are outside the slab, so their boundary counts as slab edge.</p>
      ${d.edge_item && Math.abs(d.edge_item.length_m - (so + sp)) > 0.05 ? `<p class="small muted">Recorded Edge Reo item: ${fmt(d.edge_item.length_m, 2)} m (from the last read).</p>` : ""}
      ${d.edge_item ? `<div class="row"><span class="pill ${d.edge_item.status === "pending" ? "warn" : "done"}">${d.edge_item.status === "pending" ? "Estimate - accept in the level review" : "Accepted"}</span></div>` : ""}</div>`
      : `<p class="hint">The edge breakdown appears after the drawing is re-read. Recorded Edge Reo: ${d.edge_item ? fmt(d.edge_item.length_m, 2) + " m" : "none"}.</p>`;
  } else if (k === "ab" || k === "misc") {
    const rate = r.choice?.rate;
    body = `<div class="ws">${facts([["Total slab / pour area", `${fmt(area, 2)} m²`], ["Typical rate", "0.5 kg/m²"], ["Heavily loaded / high crack control / dense PT anchors", "up to 1.0 kg/m²"]])}
      <p class="wsline">${fmt(area, 2)} m² × 0.5 kg/m² = <b>${fmt(area * 0.5, 2)} kg</b><br>${fmt(area, 2)} m² × 1.0 kg/m² = <b>${fmt(area * 1.0, 2)} kg</b></p>
      ${rate != null ? `<p class="wsline">Chosen: ${fmt(area, 2)} m² × ${rate} kg/m² = <b>${fmt(r.approved, 2)} kg</b></p>` : ""}
      <p class="small muted">${k === "ab" ? "Anti-burst: 0.5 kg/m² unless the slab is heavily loaded, has high crack control or many PT anchors per m², then towards 1.0 kg/m²." : "Misc is a contingency allowance on the slab area, 0.5–1.0 kg/m² (like AB)."}</p>
      ${rateBox("kg/m²")}</div>`;
  } else if (k === "ps" || k === "sir") {
    const rate = r.choice?.rate;
    body = `<div class="ws">${facts([["Columns on this level (reviewed)", `${fmt(cols, 0)} nos`], ["Rate", rate != null ? `${rate} kg/column` : "from design runs - not entered"]])}
      ${rate != null ? `<p class="wsline">${fmt(cols, 0)} columns × ${rate} kg/column = <b>${fmt(r.approved, 2)} kg</b></p>`
        : r.scenarios?.length ? `<p class="wsline">${fmt(cols, 0)} columns × ${r.scenarios[0].rate} kg/column (CES typical) = <b>${fmt(r.scenarios[0].value, 2)} kg</b> - replace with this job's design-run rate</p>`
        : `<p class="wsline">${fmt(cols, 0)} columns × rate (kg/column from the ${k.toUpperCase()} design runs) = –</p>`}
      <p class="small muted">Ordinary columns only - transfer columns are not counted (CES workbook convention).</p>
      <p class="small muted">${k === "ps" ? "PS" : "SIR"} is counted per column; the rate per column comes from the design runs for this job. Columns are highlighted on the plan.</p>
      ${rateBox("kg/column")}</div>`;
  } else if (k === "safety_mesh") {
    const bs = r.beams || [];
    body = `<div class="ws"><p class="small muted">Mesh placed over beams 350 mm or greater (beam width - e.g. a 300 × 900 edge beam is not included). Beams are drawn on the plan: green = eligible.</p>
      ${bs.length ? `<div class="wstable"><table class="tbl small"><thead><tr><th>Beam</th><th>W × D</th><th>Eligible</th><th>Length m</th><th>Strip m</th><th>Mesh m²</th></tr></thead><tbody>
        ${bs.map((b) => `<tr><td>${esc(b.size)}</td><td class="num">${b.width_mm ?? "?"} × ${b.depth_mm ?? "?"}</td><td>${b.eligible ? "✓" : b.width_mm == null ? "?" : "✗"}</td><td class="num">${b.length_m != null ? b.length_m.toFixed(2) : "–"}</td><td class="num">${b.strip_m ?? "–"}</td><td class="num">${b.mesh_m2 != null ? b.mesh_m2.toFixed(2) : "–"}</td></tr>`).join("")}
        </tbody></table></div>` : `<p class="hint">No beams on this level.</p>`}
      ${r.scenarios?.length ? `<p class="wsline">${bs.filter((b) => b.mesh_m2 != null).map((b) => `${b.length_m.toFixed(2)} × ${b.strip_m}`).join(" + ")} = <b>${fmt(r.scenarios[0].value, 2)} m²</b> - strip width per beam is the estimator's call (0.6–1.8 m in CES workbooks).</p>` : ""}
      ${r.missing_lengths?.length ? `<p class="small muted">No measured length yet for: ${esc(r.missing_lengths.join(", "))}.</p>` : ""}
      <div class="row"><input id="pc-${k}" type="number" step="any" placeholder="coverage m²" style="width:120px" value="${r.choice?.coverage ?? ""}"/><button class="primary" onclick="pvSetRule('${k}')">Save coverage</button></div></div>`;
  } else if (k === "external_mesh") {
    const c = r.choice || {};
    body = `<div class="ws"><p class="small muted">Area of the external slab as per the architect's drawings, not doubled up with Safety Mesh.</p>
      ${facts([["External slab measured on this structural plan", `${fmt((r.inputs || {})["external slab zones on the drawing (m2)"], 2)} m²`],
        ["External coverage (architect's drawings)", c.coverage != null ? `${fmt(c.coverage, 2)} m²` : "–"], ["Already under Safety Mesh", c.overlap != null ? `−${fmt(c.overlap, 2)} m²` : "–"],
        ["External Mesh", r.approved != null ? `<b>${fmt(r.approved, 2)} m²</b>` : "–", "tot"]])}
      ${c.coverage != null && c.overlap != null ? `<p class="wsline">${fmt(c.coverage, 2)} − ${fmt(c.overlap, 2)} = <b>${fmt(Math.max(0, c.coverage - c.overlap), 2)} m²</b></p>` : ""}
      <div class="row"><input id="pc-${k}" type="number" step="any" placeholder="coverage m²" style="width:120px" value="${c.coverage ?? ""}"/>
      <input id="po-${k}" type="number" step="any" placeholder="overlap m²" style="width:110px" value="${c.overlap ?? ""}"/><button class="primary" onclick="pvSetRule('${k}')">Save</button></div></div>`;
  }
  return `<div class="eyebrow">Reinforcement › ${esc(r.label)}</div><h3>${esc(r.label)}</h3>
    <div class="row small"><span class="pill ${st[0]}">${st[1]}</span><span class="hint">${esc(r.reason)}</span></div>
    <p class="small"><b>Rule:</b> ${esc(r.basis)}</p>${body}`;
}

window.pvAiSections = async () => {
  try {
    const r = await api(`/projects/${S.project.id}/levels/${encodeURIComponent(PV.floor)}/ai-sections${PV.sheet ? `?sheet=${PV.sheet}` : ""}`, { method: "POST" });
    toast(`AI found ${r.callouts.length} section callout(s) confirmed by the drawing text${r.rejected?.length ? `; ${r.rejected.length} not confirmed and ignored` : ""}`);
    await openPlan(PV.floor, true);
  } catch (e) { toast(String(e.message || e)); }
};


// ---------------------------------------------------------------- profiles + branding
async function loadMeta() {
  [S.profiles, S.app] = await Promise.all([api("/profiles"), api("/app-info")]);
  if (S.app) {
    $("#app-name").textContent = S.app.name; $("#app-headline").textContent = S.app.headline;
    const l = $("#app-logo"); l.src = S.app.logo; l.alt = S.app.company; $(".logo").title = S.app.company;
  }
  const dflt = S.profiles.find((p) => p.default);
  document.querySelectorAll(".prof-select").forEach((sel) => {
    sel.innerHTML = `<option value="">Default - ${esc(dflt?.label || "")}</option>` +
      S.profiles.map((p) => `<option value="${esc(p.name)}">${esc(p.label)}</option>`).join("");
    sel.onchange = () => profDesc(sel);
    profDesc(sel);
  });
}
function profOf(name) { return (S.profiles || []).find((p) => p.name === name) || (S.profiles || []).find((p) => p.default); }
function profDesc(sel) {
  const p = profOf(sel.value), box = sel.parentElement.querySelector(".prof-desc");
  if (box) box.textContent = p ? p.description + (p.allowances.length ? ` Allowances: ${p.allowances.join(", ")}.` : " Quantities only, no allowances.") : "";
}

// ---------------------------------------------------------------- step 4: results (workbook | estimate | inspector)
function renderResults() {
  const hasWb = profOf(S.project.profile)?.output === "workbook";
  $('#res-tabs [data-r="wb"]').hidden = !hasWb;
  if (!S.res || (S.res === "wb" && !hasWb)) S.res = hasWb ? "wb" : "est";
  document.querySelectorAll("#res-tabs button").forEach((b) => b.classList.toggle("on", b.dataset.r === S.res));
  $("#res-wb").hidden = S.res !== "wb"; $("#res-est").hidden = S.res !== "est"; $("#res-insp").hidden = S.res !== "insp";
  if (S.res === "wb") renderWorkbook(); else if (S.res === "est") renderEstimate(); else renderInspector();
}
document.querySelectorAll("#res-tabs button").forEach((b) => b.addEventListener("click", () => { S.res = b.dataset.r; renderResults(); }));
const stPill = (s) => `<span class="pill st-${esc(s)}">${esc(s)}</span>`;
const jsArg = (v) => esc(JSON.stringify(v ?? null));
window.estOpen = (floor) => { S.wantFloor = floor; goStep(3); };

let EST = null;
async function renderEstimate() {
  const pid = S.project.id;
  $("#dl-est").href = `/api/projects/${pid}/estimate.csv`;
  if (!S.drawings.length) { $("#est-loading").hidden = false; $("#est-loading").textContent = "Upload drawings first (step 2)."; return; }
  $("#est-loading").hidden = false; $("#est-loading").textContent = "Building the estimate…"; $("#est-table").innerHTML = "";
  const ticket = (S.estTicket = (S.estTicket || 0) + 1);
  const d = await api(`/projects/${pid}/estimate`);
  if (ticket !== S.estTicket) return;
  EST = d; $("#est-loading").hidden = true;
  const p = d.profile;
  $("#est-profile").innerHTML = `Profile: <b>${esc(p.label)}</b>${p.tender_choice ? "" : " (default)"} · ${esc(p.description)} <a href="#" onclick="goStep(1);return false;">Change</a>`;
  const sel = $("#est-level"), cur = sel.value;
  sel.innerHTML = `<option value="">All levels</option>` + d.levels.map((f) => `<option value="${esc(f)}" ${f === cur ? "selected" : ""}>${esc(f || "(no level)")}</option>`).join("");
  const bs = d.summary.by_status || {};
  $("#est-cards").innerHTML = `<span class="chip"><b>${d.summary.levels}</b>levels</span><span class="chip"><b>${d.summary.lines}</b>lines</span>` +
    ["verified", "provisional", "held"].map((k) => `<span class="chip st-${k}"><b>${bs[k] || 0}</b>${k}</span>`).join("") +
    `<span class="chip"><b>${d.summary.exceptions}</b>exceptions</span>`;
  $("#est-notes").innerHTML = d.notes.map(esc).join("<br>");
  $("#est-totals").innerHTML = `<tr><th>Group</th><th>Item</th><th class="n">Qty</th><th>Unit</th><th class="n">Levels</th><th>Status</th></tr>` +
    d.totals.map((x) => `<tr><td>${esc(x.group)}</td><td>${esc(x.item)}</td><td class="n">${x.qty === null ? "<i>not measured</i>" : fmt(x.qty, x.unit === "nos" ? 0 : 2)}</td>
      <td>${esc(x.unit)}</td><td class="n">${x.levels}</td><td>${stPill(x.status)}</td></tr>`).join("");
  drawEstimate();
}
function drawEstimate() {
  if (!EST) return;
  const lv = $("#est-level").value, out = $("#est-out").checked;
  const rows = EST.lines.filter((l) => (!lv || l.floor === lv) && (out || l.in_totals));
  let h = `<tr><th>Level</th><th>Group</th><th>Item</th><th class="n">Qty</th><th>Unit</th><th>Rate</th><th>Status</th><th>Approval</th><th>Basis / why</th><th class="n">From</th></tr>`;
  let last;
  for (const l of rows) {
    const lvCell = l.floor !== last ? esc(l.floor || "(no level)") : ""; last = l.floor;
    const rate = l.rate != null ? `${fmt(l.rate, 3)} ${esc(l.rate_unit || "")} × ${l.input_qty === null ? "?" : fmt(l.input_qty, 2)} ${esc(l.input_unit || "")}` : "";
    h += `<tr class="${l.in_totals ? "" : "excluded"}"><td>${lvCell}</td><td>${esc(l.group)}</td><td class="lab">${esc(l.item)}</td>
      <td class="n">${l.qty === null ? '<i title="Could not be measured - not counted as 0">not measured</i>' : fmt(l.qty, l.unit === "nos" ? 0 : 2)}</td><td>${esc(l.unit)}</td>
      <td class="small">${rate}${l.scenario ? ' <span class="pill">scenario</span>' : ""}</td><td>${stPill(l.status)}</td><td class="small">${esc(l.approval || "")}</td>
      <td class="src">${esc(l.basis || "")}${l.reason ? `<div class="why">${esc(l.reason)}</div>` : ""}${l.note ? `<div class="why">${esc(l.note)}</div>` : ""}</td>
      <td class="n">${l.floor ? `<a href="#" title="${esc(l.elements.slice(0, 40).join(", "))}" onclick="estOpen(${jsArg(l.floor)});return false;">${l.elements.length} el.</a>` : l.elements.length}</td></tr>`;
  }
  $("#est-table").innerHTML = rows.length ? h : `<tr><td>No lines${lv ? " on this level" : ""}.</td></tr>`;
}

let INSP = null;
const INSP_CAT = { slab: "Slab region", opening: "Opening / void", slab_edge: "Slab perimeter", penetration_edge: "Penetration perimeter",
  column: "Column", steel_column: "Steel column", column_below: "Column (level below)", beam: "Beam", fold: "Fold / step",
  construction_joint: "Construction joint", stair: "Stair", profile_mark: "Profile mark", section_callout: "Section callout" };
async function renderInspector() {
  const pid = S.project.id;
  $("#dl-insp-csv").href = `/api/projects/${pid}/inspector.csv`;
  $("#dl-insp-json").href = `/api/projects/${pid}/inspector`;
  $("#dl-insp-json").download = `${S.project.tender_ref || pid} inspector.json`;
  if (!S.drawings.length) { $("#insp-loading").hidden = false; $("#insp-loading").textContent = "Upload drawings first (step 2)."; return; }
  $("#insp-loading").hidden = false; $("#insp-loading").textContent = "Reading the inspector package…"; $("#insp-table").innerHTML = "";
  const ticket = (S.inspTicket = (S.inspTicket || 0) + 1);
  const d = await api(`/projects/${pid}/inspector`);
  if (ticket !== S.inspTicket) return;
  INSP = d; $("#insp-loading").hidden = true;
  const sm = d.summary, bs = sm.by_status || {};
  $("#insp-cards").innerHTML = `<span class="chip"><b>${sm.measured_sheets}/${sm.sheets}</b>sheets measured</span><span class="chip"><b>${sm.levels}</b>levels</span>
    <span class="chip"><b>${sm.elements}</b>elements</span>` +
    ["verified", "provisional", "held", "rejected"].map((k) => `<span class="chip st-${k}"><b>${bs[k] || 0}</b>${k}</span>`).join("") +
    `<span class="chip"><b>${sm.exceptions}</b>exceptions</span>`;
  const keep = (id, opts, all) => { const s = $(id), v = s.value; s.innerHTML = `<option value="">${all}</option>` + opts.map(([k, l]) => `<option value="${esc(k)}">${esc(l)}</option>`).join(""); s.value = opts.some(([k]) => k === v) ? v : ""; };
  keep("#insp-level", d.levels.map((l) => [l.floor, l.floor]), "All levels");
  keep("#insp-cat", [...new Set(d.elements.map((e) => e.category))].map((c) => [c, INSP_CAT[c] || c]), "All elements");
  keep("#insp-status", ["verified", "provisional", "held", "rejected"].map((x) => [x, x]), "Any status");
  $("#insp-reg-sum").textContent = `Drawing register (${d.register.length} sheets)`;
  $("#insp-reg").innerHTML = `<tr><th>Document</th><th class="n">Page</th><th>Drawing no.</th><th>Rev</th><th>Title</th><th>Level</th><th>Use</th><th>Scale</th><th>Scale check</th><th>Slab reader</th><th>Column reader</th></tr>` +
    d.register.map((r) => `<tr><td class="small">${esc(r.document)}</td><td class="n">${r.page}</td><td>${esc(r.drawing_number || "")}</td><td>${esc(r.revision || "")}</td>
      <td class="small">${esc(r.title || "")}</td><td>${esc(r.floor || "")}${r.part ? ` <span class="small">(${esc(r.part)})</span>` : ""}</td><td class="small">${esc(r.use)}</td>
      <td>${esc(r.scale || "")}</td><td class="small">${esc(r.scale_check || "")}</td><td class="small">${esc(r.slab_reader || "")}</td><td class="small">${esc(r.column_reader || "")}</td></tr>`).join("");
  drawInspector();
}
function inspQty(e) {
  if (e.net_area_m2 != null) return [e.net_area_m2, "m²"];
  if (e.gross_area_m2 != null) return [e.gross_area_m2, "m²"];
  if (e.length_m != null) return [e.length_m, "m"];
  if (e.count != null) return [e.count, "nos"];
  return [null, ""];
}
function inspEstimate(e) {
  const x = e.estimate || {};
  if (x.in_totals === false || x.counted === false) return `<span class="pill">not in totals</span>${x.reason ? `<div class="why">${esc(x.reason)}</div>` : ""}`;
  const bits = [x.workbook_row, x.thickness_mm != null && x.thickness_mm !== e.thickness_mm ? `estimated at ${x.thickness_mm} mm` : "", x.deducted ? "deducted" : ""].filter(Boolean);
  return esc(bits.join(" · ")) + (x.reason ? `<div class="why">${esc(x.reason)}</div>` : "");
}
function drawInspector() {
  if (!INSP) return;
  const lv = $("#insp-level").value, cat = $("#insp-cat").value, st = $("#insp-status").value, q = $("#insp-q").value.trim().toLowerCase();
  const rows = INSP.elements.filter((e) => (!lv || e.floor === lv) && (!cat || e.category === cat) && (!st || e.status === st) &&
    (!q || [e.element_id, e.designation, e.description, e.status_reason].join(" ").toLowerCase().includes(q)));
  const MAX = 400;
  let h = `<tr><th>Element</th><th>Level</th><th class="n">Pg</th><th>What</th><th>Designation</th><th class="n">Qty</th><th></th><th class="n">Thk</th><th>Status</th><th>Approval</th><th>Estimate (profile)</th><th>How measured</th></tr>`;
  for (const e of rows.slice(0, MAX)) {
    const [qv, qu] = inspQty(e);
    h += `<tr class="${e.status === "rejected" ? "excluded" : ""}"><td class="small"><a href="#" onclick="estOpen(${jsArg(e.floor)});return false;" title="Open this level's plan">${esc(e.element_id)}</a></td>
      <td>${esc(e.floor || "")}</td><td class="n">${e.page}</td><td>${esc(INSP_CAT[e.category] || e.category)}</td><td>${esc(e.designation || "")}</td>
      <td class="n">${qv === null ? (qu ? "" : "") : fmt(qv, qu === "nos" ? 0 : 2)}</td><td class="small">${qu}</td><td class="n">${e.thickness_mm ?? ""}</td>
      <td>${stPill(e.status)}<div class="why">${esc(e.status_reason || "")}</div></td><td class="small">${esc(e.human_approval || "")}</td>
      <td class="small">${inspEstimate(e)}</td><td class="src">${esc(e.basis || "")}${e.formula ? `<div class="why">${esc(e.formula)}</div>` : ""}</td></tr>`;
  }
  $("#insp-table").innerHTML = rows.length ? h + (rows.length > MAX ? `<tr><td colspan="12" class="hint">Showing ${MAX} of ${rows.length} - narrow the filters, or download the CSV for all.</td></tr>` : "")
    : `<tr><td>No elements match.</td></tr>`;
  const ex = INSP.exceptions.filter((x) => !lv || x.floor === lv);
  $("#insp-exc-sum").textContent = `Exceptions (${ex.length}${lv ? " on this level" : ""}) - things the reading could not settle`;
  $("#insp-exc").innerHTML = ex.length ? `<tr><th>Level</th><th class="n">Pg</th><th>Kind</th><th>Detail</th><th>What resolves it</th></tr>` +
    ex.map((x) => `<tr><td>${esc(x.floor || "")}</td><td class="n">${x.page ?? ""}</td><td class="small">${esc((x.kind || "").replace(/_/g, " "))}</td><td>${esc(x.detail || "")}</td><td class="small">${esc(x.resolution || "")}</td></tr>`).join("")
    : `<tr><td>None.</td></tr>`;
}

// ---------------------------------------------------------------- delete a tender (asks for its name)
$("#del-tender").addEventListener("click", async () => {
  const p = S.project;
  const typed = prompt(`Delete the tender "${p.name}" for good?\n\nIts drawings, everything read from them, review decisions and history are removed. This cannot be undone.\n\nType the tender name to confirm:`);
  if (typed === null) return;
  if (typed.trim() !== (p.name || "").trim()) { toast("Name did not match - nothing deleted", true); return; }
  try {
    await api(`/projects/${p.id}?confirm=${encodeURIComponent(typed.trim())}`, { method: "DELETE" });
    toast(`Deleted "${p.name}"`); S.project = null; location.hash = ""; goHome();
  } catch (e) { toast(e.message || "Could not delete", true); }
});
