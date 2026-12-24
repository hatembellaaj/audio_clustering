const $ = (s) => document.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const STATUS = { queued: "En attente", transcribing: "Transcription…", verifying: "Vérification LLM…", analysing: "Analyse…", done: "Terminé", error: "Erreur" };
const SENT = { positif: "Positif", neutre: "Neutre", negatif: "Négatif" };
const fmtDur = (s) => (s == null ? "" : `${Math.floor(s / 60)}:${String(Math.round(s % 60)).padStart(2, "0")}`);

// Session expired: back to the login page
const nativeFetch = window.fetch;
window.fetch = async (...args) => {
  const r = await nativeFetch(...args);
  if (r.status === 401) location.href = "/login";
  return r;
};

let selected = [];

// ---------- upload
function setFiles(list) {
  selected = [...list].filter((f) => !f.name.startsWith("."));
  $("#pending").innerHTML = selected.map((f) => `<li>${esc(f.webkitRelativePath || f.name)} (${(f.size / 1e6).toFixed(1)} Mo)</li>`).join("");
  $("#send").disabled = !selected.length;
}
$("#files").addEventListener("change", (e) => setFiles(e.target.files));
$("#folder").addEventListener("change", (e) => setFiles(e.target.files));
const drop = $("#drop");
["dragenter", "dragover"].forEach((ev) => drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.add("over"); }));
["dragleave", "drop"].forEach((ev) => drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.remove("over"); }));
drop.addEventListener("drop", (e) => setFiles(e.dataTransfer.files));

$("#send").addEventListener("click", async () => {
  const fd = new FormData();
  selected.forEach((f) => fd.append("files", f, f.name));
  if ($("#batchName").value.trim()) fd.append("batch_name", $("#batchName").value.trim());
  $("#send").disabled = true;
  $("#uploadResult").textContent = "Envoi en cours…";
  try {
    const r = await fetch("/api/recordings", { method: "POST", body: fd });
    const j = await r.json();
    if (!r.ok) throw new Error(j.detail || r.statusText);
    let msg = `<span class="ok">${j.created.length} ajouté(s), en file d'attente.</span>`;
    if (j.duplicates.length) msg += ` <span class="warn">${j.duplicates.length} doublon(s) ignoré(s).</span>`;
    if (j.skipped.length) msg += ` <span class="warn">${j.skipped.length} fichier(s) non audio ignoré(s): ${j.skipped.map((s) => esc(s.filename)).join(", ")}</span>`;
    $("#uploadResult").innerHTML = msg;
    setFiles([]);
    $("#files").value = ""; $("#folder").value = ""; $("#batchName").value = "";
    refresh();
  } catch (e) {
    $("#uploadResult").innerHTML = `<span class="sent-negatif">Échec : ${esc(e.message)}</span>`;
    $("#send").disabled = false;
  }
});

// ---------- list
const tags = (arr) => (arr || []).map((x) => `<span class="tag" title="score ${x.score}">${esc(x.name)}</span>`).join("");
// Each category followed by its own sub-categories
const hint = (x) => esc(`score ${x.score}${x.quote ? ` : « ${x.quote} »` : ""}`);
const catTags = (r) => (r.categories || []).map((c) => `<span class="tag" title="${hint(c)}">${esc(c.name)}</span>` + (r.subcategories || []).filter((x) => x.category_id === c.id)
  .map((x) => `<span class="tag subcat" title="${hint(x)}">› ${esc(x.name)}</span>`).join("")).join("<br>");
// Marketing axes: kind of their categories -> texts and filter
const AXES = { attitude: { name: "Attitude", filter: "#fAttitude" }, behavior: { name: "Comportement", filter: "#fBehavior" } };
const sentCell = (r) => r.sentiment ? `<span class="sent-${r.sentiment}">${SENT[r.sentiment]}</span> <small>${r.appreciation}/5</small>` : "";

async function loadRows() {
  const p = new URLSearchParams();
  if ($("#q").value) p.set("q", $("#q").value);
  if ($("#fStatus").value) p.set("status", $("#fStatus").value);
  if ($("#fSentiment").value) p.set("sentiment", $("#fSentiment").value);
  if ($("#fIntent").value) p.set("intent", $("#fIntent").value);
  if ($("#fCategory").value) p.set("category", $("#fCategory").value);
  if ($("#fSubcategory").value) p.set("subcategory", $("#fSubcategory").value);
  for (const { filter } of Object.values(AXES)) { // value: "attitude=<id>" or "attitude_sub=<id>"
    if ($(filter).value) p.set(...$(filter).value.split("="));
  }
  const j = await (await fetch(`/api/recordings?${p}`)).json();
  $("#rows").innerHTML = j.items.map((r) => `
    <tr data-id="${r.id}">
      <td>${r.id}</td>
      <td>${esc(r.filename)}${r.batch_name ? `<br><small class="sub">${esc(r.batch_name)}</small>` : ""}</td>
      <td><span class="st ${r.status}">${STATUS[r.status] || r.status}</span></td>
      <td>${fmtDur(r.duration_s)}</td>
      <td>${sentCell(r)}</td>
      <td>${tags(r.intents)}</td>
      <td>${catTags(r)}</td>
      ${Object.keys(AXES).map((a) => `<td>${catTags(r.axes[a])}</td>`).join("")}
      <td class="excerpt">${esc(r.excerpt)}${r.n_corrections ? ` <span class="tag" title="corrections du dictionnaire">${r.n_corrections} dico</span>` : ""}${r.n_llm_changes ? ` <span class="tag" title="corrections du LLM">${r.n_llm_changes} LLM</span>` : ""}${r.llm_status === "skipped" ? ` <span class="tag" title="LLM indisponible">non vérifié</span>` : ""}</td>
    </tr>`).join("") || `<tr><td colspan="10" class="sub">Aucun enregistrement.</td></tr>`;
}
$("#rows").addEventListener("click", (e) => { const tr = e.target.closest("tr[data-id]"); if (tr) openDetail(tr.dataset.id); });

async function loadStats() {
  const s = await (await fetch("/api/stats")).json();
  const bars = (title, obj) => {
    const max = Math.max(1, ...Object.values(obj));
    return `<div class="bars"><h2>${title}</h2>${Object.entries(obj).slice(0, 8).map(([k, v]) =>
      `<div class="bar"><span style="min-width:170px">${esc(k)}</span><i style="width:${(v / max) * 120}px"></i>${v}</div>`).join("") || '<span class="sub">—</span>'}</div>`;
  };
  const pending = (s.by_status.queued || 0) + (s.by_status.transcribing || 0) + (s.by_status.analysing || 0);
  $("#stats").innerHTML = `
    <div class="kpi"><b>${s.total}</b><span>enregistrements</span></div>
    <div class="kpi"><b>${pending}</b><span>en cours</span></div>
    <div class="kpi"><b>${s.avg_appreciation ?? "—"}</b><span>appréciation moyenne /5</span></div>
    <div class="kpi"><b><span class="sent-positif">${s.by_sentiment.positif || 0}</span> · <span class="sent-neutre">${s.by_sentiment.neutre || 0}</span> · <span class="sent-negatif">${s.by_sentiment.negatif || 0}</span></b><span>positif · neutre · négatif</span></div>
    ${bars("Intentions", s.intents)}${bars("Catégories", s.categories)}${bars("Sous-catégories", s.subcategories)}
    ${Object.entries(AXES).map(([a, { name }]) => bars(name, s.axes[a].categories) + bars(`${name} : sous-catégories`, s.axes[a].subcategories)).join("")}
    <div class="kpi"><b id="llmState">…</b><span>LLM de vérification</span></div>`;
  fetch("/api/llm").then((x) => x.json()).then((l) => {
    $("#llmState").innerHTML = !l.enabled ? "désactivé" : !l.reachable ? '<span class="sent-negatif">injoignable</span>'
      : !l.model_present ? `<span class="warn">${esc(l.model)} à télécharger</span>` : `<span class="ok">${esc(l.model)}</span>`;
  }).catch(() => {});
  return pending;
}

let categories = [];
const opts = (arr) => arr.map((x) => `<option value="${esc(x.id)}">${esc(x.name)}</option>`).join("");
// Replaces the choices of a filter (the first one means "all") and keeps the selection if it still exists
function fillFilter(sel, html) {
  const el = $(sel), before = el.value;
  el.innerHTML = el.options[0].outerHTML + html;
  el.value = before;
  if (el.selectedIndex < 0) el.value = "";
}
function fillSubcategories() {
  const chosen = $("#fCategory").value;
  fillFilter("#fSubcategory", categories.filter((c) => c.subcategories.length && (!chosen || c.id === chosen))
    .map((c) => `<optgroup label="${esc(c.name)}">${opts(c.subcategories)}</optgroup>`).join(""));
}
async function loadLabels() {
  const l = await (await fetch("/api/labels")).json();
  categories = l.feedback_categories.labels;
  fillFilter("#fIntent", opts(l.intents.labels));
  fillFilter("#fCategory", opts(categories));
  fillSubcategories();
  for (const [a, { filter }] of Object.entries(AXES)) {
    fillFilter(filter, l[a].labels.map((c) => `<optgroup label="${esc(c.name)}"><option value="${a}=${esc(c.id)}">${esc(c.name)} (tout)</option>${
      c.subcategories.map((x) => `<option value="${a}_sub=${esc(x.id)}">${esc(x.name)}</option>`).join("")}</optgroup>`).join(""));
  }
}

// Detail view: what was found on a marketing axis, with the passage that led to it
function axisBlock(r, a) {
  const { categories, subcategories } = r.axes[a];
  const found = categories.flatMap((c) => {
    const subs = subcategories.filter((x) => x.category_id === c.id);
    return subs.length ? subs.map((x) => [`${c.name} › ${x.name}`, x]) : [[c.name, c]];
  });
  return `<h2>${AXES[a].name}</h2>${found.map(([name, x]) =>
    `<p class="verbatim"><b>${esc(name)}</b> <small class="sub">score ${x.score}</small><br>« ${esc(x.quote)} »</p>`).join("") || '<p class="sub">Rien de détecté dans cet appel.</p>'}`;
}

const LLM_STATUS = { ok: "vérifiée", partial: "partiellement vérifiée", skipped: "non vérifiée (LLM indisponible)", disabled: "vérification désactivée", error: "erreur" };
function llmBlock(r) {
  if (!r.llm_status) return "";
  const ch = r.llm_changes || [], rj = r.llm_rejected || [];
  return `<p class="corr"><b>Vérification LLM</b> (${esc(r.llm_model || "")}) : ${LLM_STATUS[r.llm_status] || esc(r.llm_status)}. ${esc(r.llm_message || "")}
    ${ch.length ? "<br>" + ch.map((c) => `« ${esc(c.from) || "∅"} » → <b>${esc(c.to) || "∅"}</b>`).join(", ") : ""}</p>
    ${rj.length ? `<details><summary>${rj.length} proposition(s) du LLM refusée(s) par les garde-fous</summary>${rj.map((x) => `<p class="sub">[${fmtDur(x.start)}] ${esc(x.reason)}<br>original : ${esc(x.from)}<br>proposé : ${esc(x.to)}</p>`).join("")}</details>` : ""}`;
}

function highlight(seg, corrections, llmChanges) {
  let html = esc(seg.text);
  const done = new Set();
  (llmChanges || []).filter((c) => c.start === seg.start && c.to).forEach((c) => {
    if (done.has(c.to)) return;
    done.add(c.to);
    html = html.split(esc(c.to)).join(`<mark class="fix llm" title="LLM, transcrit : ${esc(c.from)}">${esc(c.to)}</mark>`);
  });
  (corrections || []).filter((c) => c.start === seg.start).forEach((c) => {
    if (done.has(c.to)) return;
    done.add(c.to);
    const re = new RegExp(esc(c.to).replace(/[.*+?^${}()|[\]\\]/g, "\\$&"), "g");
    html = html.replace(re, `<mark class="fix ${c.type}" title="transcrit : ${esc(c.from)}">${esc(c.to)}</mark>`);
  });
  return html;
}

// ---------- detail
async function openDetail(id) {
  const r = await (await fetch(`/api/recordings/${id}`)).json();
  const scoreList = (arr) => (arr || []).map((x) => `<div class="bar"><span style="min-width:220px">${esc(x.name)}</span><i style="width:${x.score * 160}px"></i>${x.score}</div>`).join("");
  $("#detail").innerHTML = `<div class="dlg">
    <header><h2>#${r.id} · ${esc(r.filename)}</h2><button class="secondary" id="close">Fermer</button></header>
    <audio id="player" controls src="/api/recordings/${r.id}/audio" style="width:100%"></audio>
    <p><span class="st ${r.status}">${STATUS[r.status]}</span> ${fmtDur(r.duration_s)} · ${esc(r.transcription_model || "")} ${sentCell(r) ? "· Appréciation : " + sentCell(r) : ""}</p>
    ${r.error ? `<pre class="err">${esc(r.error)}</pre>` : ""}
    <h2>Transcription</h2>
    <div class="transcript">${(r.segments || []).map((s) => `<div class="seg"><time data-t="${s.start}">${fmtDur(s.start)}</time><span>${highlight(s, r.corrections, r.llm_changes)}</span></div>`).join("") || '<span class="sub">Pas encore disponible.</span>'}</div>
    <p class="corr">${r.corrections?.length ? `${r.corrections.length} correction(s) du dictionnaire : ` + r.corrections.map((c) => `« ${esc(c.from)} » → <b>${esc(c.to)}</b>${c.type === "approchant" ? " (approchant)" : ""}`).join(", ") : "Aucune correction du dictionnaire."}</p>
    <details><summary>Un mot est mal transcrit ? L'ajouter au dictionnaire</summary>
      <div class="row"><input id="qaFrom" placeholder="Texte mal transcrit (ex. terre mort)" style="flex:1">
        <input id="qaTo" list="termList" placeholder="Terme correct (ex. Thermor)" style="flex:1">
        <button class="secondary" id="qaBtn">Ajouter et corriger</button></div>
      <datalist id="termList"></datalist><p id="qaMsg" class="sub"></p>
    </details>
    ${llmBlock(r)}
    ${r.status === "done" ? Object.keys(AXES).map((a) => axisBlock(r, a)).join("") : ""}
    ${r.transcript_raw && r.transcript_raw !== r.transcript ? `<details><summary>Transcription brute (avant dictionnaire)</summary><p class="sub">${esc(r.transcript_raw)}</p></details>` : ""}
    <div style="display:flex;gap:30px;flex-wrap:wrap;margin-top:14px">
      <div><h2>Intentions (scores)</h2>${scoreList(r.analysis?.intents)}</div>
      <div><h2>Catégories (scores)</h2>${scoreList(r.analysis?.categories)}</div>
      ${r.analysis?.subcategories?.length ? `<div><h2>Sous-catégories (scores)</h2>${scoreList(r.analysis.subcategories.map((x) => ({ ...x, name: `${x.category_name} › ${x.name}` })))}</div>` : ""}
      ${Object.entries(AXES).map(([a, { name }]) => `<div><h2>${name} (scores)</h2>${scoreList(r.analysis?.axes?.[a].categories)}</div>`).join("")}
    </div>
    <div class="row">
      <button class="secondary" data-act="correction">Ré-appliquer dictionnaire + LLM</button>
      <button class="secondary" data-act="analysis">Relancer l'analyse</button>
      <button class="secondary" data-act="all">Re-transcrire</button>
      <button class="secondary" data-act="delete" style="margin-left:auto">Supprimer</button>
    </div></div>`;
  const dlg = $("#detail");
  dlg.showModal();
  fetch("/api/vocabulary").then((x) => x.json()).then((terms) => {
    $("#termList").innerHTML = terms.map((t) => `<option value="${esc(t.term)}">`).join("");
    $("#qaBtn").onclick = async () => {
      const from = $("#qaFrom").value.trim(), to = $("#qaTo").value.trim();
      if (!from || !to) return;
      let t = terms.find((x) => x.term.toLowerCase() === to.toLowerCase());
      if (!t) t = await (await fetch("/api/vocabulary", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ term: to, variants: [] }) })).json();
      await fetch(`/api/vocabulary/${t.id}/variants`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ variant: from }) });
      await fetch(`/api/recordings/${id}/reprocess?step=correction`, { method: "POST" });
      $("#qaMsg").textContent = `« ${from} » sera désormais remplacé par « ${t.term} ». Correction en cours sur cet enregistrement ; utilisez « Ré-appliquer à toutes les transcriptions » dans l'onglet Dictionnaire pour les autres.`;
      refresh();
    };
  });
  $("#close").onclick = () => dlg.close();
  dlg.querySelectorAll("time[data-t]").forEach((t) => (t.onclick = () => { const p = $("#player"); p.currentTime = +t.dataset.t; p.play(); }));
  dlg.querySelectorAll("button[data-act]").forEach((b) => (b.onclick = async () => {
    const act = b.dataset.act;
    if (act === "delete") {
      if (b.textContent !== "Confirmer la suppression") { b.textContent = "Confirmer la suppression"; return; }
      await fetch(`/api/recordings/${id}`, { method: "DELETE" });
    } else {
      await fetch(`/api/recordings/${id}/reprocess?step=${act}`, { method: "POST" });
    }
    dlg.close(); refresh();
  }));
}

$("#reanalyse").addEventListener("click", async (e) => {
  const b = e.target;
  if (b.textContent !== "Confirmer ?") { b.textContent = "Confirmer ?"; setTimeout(() => (b.textContent = "Ré-analyser tout"), 4000); return; }
  b.textContent = "Ré-analyser tout";
  await fetch("/api/reanalyse", { method: "POST" });
  refresh();
});

let t;
["#q"].forEach((s) => $(s).addEventListener("input", () => { clearTimeout(t); t = setTimeout(loadRows, 300); }));
$("#fCategory").addEventListener("change", fillSubcategories); // before loadRows
["#fStatus", "#fSentiment", "#fIntent", "#fCategory", "#fSubcategory", ...Object.values(AXES).map((a) => a.filter)].forEach((s) => $(s).addEventListener("change", loadRows));

async function refresh() {
  const pending = await loadStats();
  await loadRows();
  return pending;
}
async function poll() {
  const pending = await refresh().catch(() => 1);
  setTimeout(poll, pending ? 3000 : 15000);
}
// ---------- tabs
document.querySelectorAll(".tab").forEach((b) => (b.onclick = () => {
  document.querySelectorAll(".tab").forEach((x) => x.classList.toggle("active", x === b));
  ["recs", "dict", "admin"].forEach((id) => ($(`#${id}`).hidden = b.dataset.tab !== id));
  if (b.dataset.tab === "dict") loadDict();
  if (b.dataset.tab === "admin") loadAdmin();
}));

// ---------- dictionary
const json = (method, body) => ({ method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
let dictTerms = [];
async function loadDict() {
  const p = new URLSearchParams();
  if ($("#dq").value) p.set("q", $("#dq").value);
  if ($("#dBrand").value) p.set("brand", $("#dBrand").value);
  if ($("#dKind").value) p.set("kind", $("#dKind").value);
  dictTerms = await (await fetch(`/api/vocabulary?${p}`)).json();
  $("#dictCount").textContent = `(${dictTerms.length} termes)`;
  $("#dRows").innerHTML = dictTerms.map((t) => `
    <tr data-id="${t.id}">
      <td><b>${esc(t.term)}</b></td><td>${esc(t.kind)}</td><td>${esc(t.brand || "")}</td>
      <td><input type="text" data-f="variants" value="${esc(t.variants.join(", "))}" placeholder="—"></td>
      <td><input type="checkbox" data-f="prompt" ${t.prompt ? "checked" : ""}></td>
      <td><input type="checkbox" data-f="correct" ${t.correct ? "checked" : ""}></td>
      <td class="src" title="${esc(t.source || "")}">${esc(t.source || "manuel")}</td>
      <td><button class="secondary" data-del>✕</button></td>
    </tr>`).join("");
  const h = await (await fetch("/api/vocabulary/hotwords")).json();
  $("#hotwords").textContent = h.enabled ? `Mots soufflés à Whisper : ${h.hotwords || "—"}` : "Hotwords désactivés (USE_HOTWORDS=0).";
}
async function loadBrands() {
  const all = await (await fetch("/api/vocabulary")).json();
  const brands = [...new Set(all.map((t) => t.brand).filter(Boolean))].sort();
  $("#dBrand").insertAdjacentHTML("beforeend", brands.map((b) => `<option>${esc(b)}</option>`).join(""));
  $("#brands").innerHTML = brands.map((b) => `<option value="${esc(b)}">`).join("");
}
$("#dRows").addEventListener("change", async (e) => {
  const tr = e.target.closest("tr[data-id]"); if (!tr) return;
  const t = dictTerms.find((x) => x.id == tr.dataset.id);
  const f = e.target.dataset.f;
  if (f === "variants") t.variants = e.target.value.split(",").map((v) => v.trim()).filter(Boolean);
  else t[f] = e.target.checked;
  await fetch(`/api/vocabulary/${t.id}`, json("PUT", t));
});
$("#dRows").addEventListener("click", async (e) => {
  if (!e.target.matches("[data-del]")) return;
  const b = e.target;
  if (b.textContent !== "Sûr ?") { b.textContent = "Sûr ?"; return; }
  await fetch(`/api/vocabulary/${b.closest("tr").dataset.id}`, { method: "DELETE" });
  loadDict();
});
$("#dNew").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = new FormData(e.target);
  const r = await fetch("/api/vocabulary", json("POST", {
    term: f.get("term"), kind: f.get("kind"), brand: f.get("brand") || null,
    variants: (f.get("variants") || "").split(",").map((v) => v.trim()).filter(Boolean),
    prompt: !!f.get("prompt"), correct: !!f.get("correct"), source: "manuel" }));
  if (!r.ok) { alertMsg((await r.json()).detail); return; }
  e.target.reset(); loadDict();
});
function alertMsg(m) { $("#dTestOut").innerHTML = `<span class="sent-negatif">${esc(m)}</span>`; $("details.test").open = true; }
$("#dTestBtn").onclick = async () => {
  const r = await (await fetch("/api/vocabulary/test", json("POST", { text: $("#dTestIn").value }))).json();
  $("#dTestOut").innerHTML = `<b>${esc(r.text)}</b><br><span class="sub">${r.corrections.map((c) => `« ${esc(c.from)} » → ${esc(c.to)} (${c.type})`).join(", ") || "aucune correction"}</span>`;
};
$("#recorrect").onclick = async (e) => {
  const b = e.target;
  if (b.dataset.confirm !== "1") { b.dataset.confirm = "1"; b.textContent = "Confirmer ?"; return; }
  b.dataset.confirm = ""; b.textContent = "Ré-appliquer à toutes les transcriptions";
  const r = await (await fetch("/api/recorrect", { method: "POST" })).json();
  b.insertAdjacentHTML("afterend", `<span class="ok"> ${r.queued} transcription(s) en cours de correction.</span>`);
  refresh();
};
$("#dImport").onclick = async () => {
  const r = await (await fetch("/api/vocabulary/import", { method: "POST" })).json();
  alertMsg(`${r.added} nouveau(x) terme(s) importé(s).`); loadDict();
};
let dt;
$("#dq").addEventListener("input", () => { clearTimeout(dt); dt = setTimeout(loadDict, 250); });
["#dBrand", "#dKind"].forEach((s) => $(s).addEventListener("change", loadDict));

loadLabels();
loadBrands();
poll();
