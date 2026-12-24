// "Administration" tab: intents, categories and sub-categories.
(() => {
  let labels = [];
  const URL = "/api/admin/labels";
  const byKind = (kind) => labels.filter((x) => x.kind === kind);
  const find = (id) => labels.find((x) => x.id === +id);

  const say = (text, error) => {
    $("#admMsg").innerHTML = text ? `<span class="${error ? "sent-negatif" : "ok"}">${esc(text)}</span>` : "";
  };

  // Returns the saved label, or null after showing why it was refused
  async function send(method, url, body) {
    try {
      const r = await fetch(url, body ? json(method, body) : { method });
      const j = await r.json();
      if (r.ok) return j;
      say(typeof j.detail === "string" ? j.detail : "Valeur refusée : texte trop long ou invalide.", true);
    } catch {
      say("Le serveur ne répond pas. La modification n'est pas enregistrée.", true);
    }
    return null;
  }

  const categoryOptions = (selected) => byKind("category")
    .map((c) => `<option value="${c.id}" ${c.id === selected ? "selected" : ""}>${esc(c.name)}</option>`).join("");

  const row = (x) => `
    <tr data-id="${x.id}" class="lab ${x.kind} ${x.active ? "" : "off"}">
      <td><input type="text" data-f="name" value="${esc(x.name)}" maxlength="255" aria-label="Nom"></td>
      <td><input type="text" data-f="hypothesis" value="${esc(x.hypothesis)}" maxlength="500" aria-label="Description pour l'analyse de ${esc(x.name)}"></td>
      ${x.kind === "intent" ? "" : `<td>${x.kind === "subcategory" ? `<select data-f="parent_id" aria-label="Catégorie de ${esc(x.name)}">${categoryOptions(x.parent_id)}</select>` : ""}</td>`}
      <td class="num">${x.recordings}</td>
      <td><input type="checkbox" data-f="active" ${x.active ? "checked" : ""} aria-label="Activer ${esc(x.name)}"></td>
      <td class="acts">${x.kind === "category" ? `<button class="secondary" data-add>+ Sous-catégorie</button> ` : ""}<button class="secondary" data-del aria-label="Supprimer ${esc(x.name)}">✕</button></td>
    </tr>`;

  function render() {
    $("#admIntents").innerHTML = byKind("intent").map(row).join("") || `<tr><td colspan="5" class="sub">Aucune intention.</td></tr>`;
    $("#admCats").innerHTML = byKind("category").map((c) =>
      row(c) + byKind("subcategory").filter((x) => x.parent_id === c.id).map(row).join("")).join("")
      || `<tr><td colspan="6" class="sub">Aucune catégorie.</td></tr>`;
    $("#admIntentCount").textContent = `(${byKind("intent").length})`;
    $("#admCatCount").textContent = `(${byKind("category").length} catégories, ${byKind("subcategory").length} sous-catégories)`;
  }

  async function load() {
    labels = await (await fetch(URL)).json();
    render();
  }

  // After a change: refresh the filters and stats of the other tab, and offer to re-analyse
  function changed(text) {
    say(text);
    $("#admApply").hidden = false;
    loadLabels();
    refresh();
  }

  async function onChange(e) {
    const tr = e.target.closest("tr[data-id]"), f = e.target.dataset.f;
    if (!tr || !f) return;
    const x = find(tr.dataset.id);
    const value = f === "active" ? e.target.checked : f === "parent_id" ? +e.target.value : e.target.value;
    const saved = await send("PUT", `${URL}/${x.id}`, { ...x, [f]: value });
    if (!saved) { // back to the stored value
      if (f === "active") e.target.checked = x.active; else e.target.value = x[f];
      return;
    }
    Object.assign(x, saved);
    if (f === "parent_id") render();
    else { // update in place, to keep the keyboard focus while going from field to field
      tr.classList.toggle("off", !x.active);
      if (f !== "active") e.target.value = x[f];
      if (f === "name" && x.kind === "category") document.querySelectorAll(`#admCats option[value="${x.id}"]`).forEach((o) => (o.textContent = x.name));
    }
    changed(`« ${x.name} » enregistré.`);
  }

  async function onClick(e) {
    const tr = e.target.closest("tr[data-id]");
    if (!tr) return;
    const x = find(tr.dataset.id), b = e.target;
    if (b.matches("[data-add]")) {
      const f = $("#admNewCat");
      f.parent_id.value = x.id;
      f.scrollIntoView({ block: "center" });
      f.name.focus();
    }
    if (b.matches("[data-del]")) {
      if (!b.dataset.confirm) {
        const n = labels.filter((s) => s.parent_id === x.id).length;
        b.dataset.confirm = "1";
        b.textContent = n ? `Supprimer avec ${n} sous-catégorie${n > 1 ? "s" : ""} ?` : "Sûr ?";
        return;
      }
      if (!await send("DELETE", `${URL}/${x.id}`)) return;
      await load();
      fillParents();
      changed(`« ${x.name} » supprimé.`);
    }
  }

  function fillParents() {
    const s = $("#admNewCat").parent_id, before = s.value;
    s.innerHTML = `<option value="">Nouvelle catégorie</option>` +
      byKind("category").map((c) => `<option value="${c.id}">Sous-catégorie de : ${esc(c.name)}</option>`).join("");
    s.value = find(before) ? before : "";
  }

  async function onAdd(e) {
    e.preventDefault();
    const f = new FormData(e.target), parent = +f.get("parent_id") || null;
    const kind = e.target.id === "admNewIntent" ? "intent" : parent ? "subcategory" : "category";
    const saved = await send("POST", URL, { kind, parent_id: parent, name: f.get("name"), hypothesis: f.get("hypothesis") });
    if (!saved) return;
    e.target.reset();
    await load();
    fillParents();
    if (parent) e.target.parent_id.value = parent; // several sub-categories in a row
    e.target.name.focus();
    changed(`« ${saved.name} » ajouté.`);
  }

  ["#admIntents", "#admCats"].forEach((s) => {
    $(s).addEventListener("change", onChange);
    $(s).addEventListener("click", onClick);
  });
  ["#admNewIntent", "#admNewCat"].forEach((s) => $(s).addEventListener("submit", onAdd));
  $("#admReanalyse").onclick = async () => {
    const r = await send("POST", "/api/reanalyse");
    if (!r) return;
    $("#admApply").hidden = true;
    say(`${r.queued} enregistrement(s) en cours de ré-analyse.`);
    refresh();
  };

  window.loadAdmin = async () => { say(""); await load(); fillParents(); };
})();
