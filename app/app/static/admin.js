// "Administration" tab: intents, categories and marketing axes, with their sub-categories.
(() => {
  let labels = [];
  const URL = "/api/admin/labels";
  const SENTENCE = "Décrivez chaque sous-catégorie par une phrase complète et précise, par exemple « Le client a trouvé moins cher ailleurs. » La description d'une catégorie ne sert que si elle n'a pas de sous-catégorie.";
  // Lists with two levels. kind / child: kinds of their categories and sub-categories
  const TREES = [
    { kind: "category", child: "subcategory", title: "Catégories", note: "Ce dont parle le client." },
    { kind: "attitude", child: "attitude_sub", title: "Attitude", note: "Ce que le client pense de la marque et des produits, seuls ou face à la concurrence. " + SENTENCE },
    { kind: "behavior", child: "behavior_sub", title: "Comportement", note: "Ce que le client achète, n'achète plus ou compte acheter, et pourquoi. " + SENTENCE },
  ];
  const treeOf = (kind) => TREES.find((t) => t.kind === kind || t.child === kind);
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

  $("#admTrees").innerHTML = TREES.map((t) => `
    <h3 id="adm-${t.kind}">${t.title} <small class="sub" data-count="${t.kind}"></small></h3>
    <p class="sub adm-note">${t.note}</p>
    <form id="admNew-${t.kind}" data-kind="${t.kind}" class="row adm-new">
      <select name="parent_id" aria-label="Type d'élément à ajouter"></select>
      <input name="name" placeholder="Nom" aria-label="Nom" maxlength="255" required>
      <input name="hypothesis" placeholder="Description pour l'analyse (facultatif)" aria-label="Description pour l'analyse" maxlength="500">
      <button>Ajouter</button>
    </form>
    <table class="adm">
      <thead><tr><th>Nom</th><th>Description pour l'analyse</th><th>Rattachée à</th><th>Appels</th><th>Active</th><th></th></tr></thead>
      <tbody id="admRows-${t.kind}"></tbody>
    </table>`).join("");
  $("#admNav").innerHTML = [...TREES, { kind: "intent", title: "Intentions" }].map((t) =>
    `<button type="button" class="secondary" data-go="adm-${t.kind}">${t.title}</button>`).join("");
  $("#admNav").onclick = (e) => { if (e.target.dataset.go) $(`#${e.target.dataset.go}`).scrollIntoView({ block: "start" }); };

  const categoryOptions = (kind, selected) => byKind(kind)
    .map((c) => `<option value="${c.id}" ${c.id === selected ? "selected" : ""}>${esc(c.name)}</option>`).join("");

  const row = (x) => `
    <tr data-id="${x.id}" class="${x.parent_id ? "child" : "parent"} ${x.active ? "" : "off"}">
      <td><input type="text" data-f="name" value="${esc(x.name)}" maxlength="255" aria-label="Nom"></td>
      <td><input type="text" data-f="hypothesis" value="${esc(x.hypothesis)}" maxlength="500" aria-label="Description pour l'analyse de ${esc(x.name)}"></td>
      ${x.kind === "intent" ? "" : `<td>${x.parent_id ? `<select data-f="parent_id" aria-label="Catégorie de ${esc(x.name)}">${categoryOptions(treeOf(x.kind).kind, x.parent_id)}</select>` : ""}</td>`}
      <td class="num">${x.recordings}</td>
      <td><input type="checkbox" data-f="active" ${x.active ? "checked" : ""} aria-label="Activer ${esc(x.name)}"></td>
      <td class="acts">${treeOf(x.kind)?.kind === x.kind ? `<button class="secondary" data-add>+ Sous-catégorie</button> ` : ""}<button class="secondary" data-del aria-label="Supprimer ${esc(x.name)}">✕</button></td>
    </tr>`;

  function render() {
    $("#admIntents").innerHTML = byKind("intent").map(row).join("") || `<tr><td colspan="5" class="sub">Aucune intention.</td></tr>`;
    for (const { kind, child } of TREES) {
      $(`#admRows-${kind}`).innerHTML = byKind(kind).map((c) =>
        row(c) + byKind(child).filter((x) => x.parent_id === c.id).map(row).join("")).join("")
        || `<tr><td colspan="6" class="sub">Aucune catégorie.</td></tr>`;
      $(`[data-count="${kind}"]`).textContent = `(${byKind(kind).length} catégories, ${byKind(child).length} sous-catégories)`;
    }
    $("#admIntentCount").textContent = `(${byKind("intent").length})`;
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
      if (f === "name" && !x.parent_id) document.querySelectorAll(`#admTrees option[value="${x.id}"]`).forEach((o) => (o.textContent = x.name));
    }
    changed(`« ${x.name} » enregistré.`);
  }

  async function onClick(e) {
    const tr = e.target.closest("tr[data-id]");
    if (!tr) return;
    const x = find(tr.dataset.id), b = e.target;
    if (b.matches("[data-add]")) {
      const f = $(`#admNew-${x.kind}`);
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
    for (const { kind } of TREES) {
      const s = $(`#admNew-${kind}`).parent_id, before = s.value;
      s.innerHTML = `<option value="">Nouvelle catégorie</option>` +
        byKind(kind).map((c) => `<option value="${c.id}">Sous-catégorie de : ${esc(c.name)}</option>`).join("");
      s.value = find(before) ? before : "";
    }
  }

  async function onAdd(e) {
    e.preventDefault();
    const f = new FormData(e.target), parent = +f.get("parent_id") || null;
    const kind = !e.target.dataset.kind ? "intent" : parent ? treeOf(e.target.dataset.kind).child : e.target.dataset.kind;
    const saved = await send("POST", URL, { kind, parent_id: parent, name: f.get("name"), hypothesis: f.get("hypothesis") });
    if (!saved) return;
    e.target.reset();
    await load();
    fillParents();
    if (parent) e.target.parent_id.value = parent; // several sub-categories in a row
    e.target.name.focus();
    changed(`« ${saved.name} » ajouté.`);
  }

  ["#admIntents", "#admTrees"].forEach((s) => {
    $(s).addEventListener("change", onChange);
    $(s).addEventListener("click", onClick);
  });
  document.querySelectorAll(".adm-new").forEach((f) => f.addEventListener("submit", onAdd));
  $("#admReanalyse").onclick = async () => {
    const r = await send("POST", "/api/reanalyse");
    if (!r) return;
    $("#admApply").hidden = true;
    say(`${r.queued} enregistrement(s) en cours de ré-analyse.`);
    refresh();
  };

  window.loadAdmin = async () => { say(""); await load(); fillParents(); };
})();
