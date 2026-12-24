// Guided help: a slider popup; each step frames in blue the part of the page it describes.
(() => {
  // sel: every matching element is included in the frame. tab: tab to open first.
  const STEPS = [
    { sel: "#drop", title: "Ajouter des enregistrements",
      text: "Glissez-déposez ici vos fichiers audio ou un fichier .zip. Vous pouvez aussi choisir des fichiers ou un dossier entier avec les boutons." },
    { sel: "#batchName, #send", title: "Nommer le lot et envoyer",
      text: "Donnez un nom au lot si vous voulez le retrouver facilement, puis cliquez sur « Envoyer ». Les fichiers déjà présents sont reconnus et ignorés." },
    { sel: "#stats", title: "Suivre les résultats",
      text: "Ce bandeau résume le nombre d'enregistrements, ceux en cours de traitement, l'appréciation moyenne sur 5, ainsi que les intentions et catégories les plus fréquentes. Il se met à jour tout seul." },
    { sel: ".tabs", title: "Changer d'onglet",
      text: "« Enregistrements » affiche les appels analysés. « Dictionnaire métier » contient les noms de marques et de produits à bien transcrire. « Administration » sert à gérer les catégories, les axes Attitude et Comportement, leurs sous-catégories et les intentions." },
    { tab: "recs", sel: "#q, #fStatus, #fSentiment, #fIntent, #fCategory, #fSubcategory, #fAttitude, #fBehavior", title: "Rechercher et filtrer",
      text: "Cherchez un mot dans les transcriptions, ou filtrez par statut, appréciation, intention, catégorie, sous-catégorie, attitude ou comportement d'achat. Les filtres se combinent." },
    { tab: "recs", sel: "#recs table", title: "Lire un enregistrement",
      text: "Cliquez sur une ligne pour écouter l'audio, lire la transcription, voir les scores et les phrases qui expriment une attitude ou un comportement d'achat. Dans cette fiche, vous pouvez aussi corriger un mot mal transcrit, relancer l'analyse ou supprimer l'enregistrement." },
    { tab: "recs", sel: "#recs .toolbar .btn, #reanalyse", title: "Exporter ou ré-analyser",
      text: "« Export CSV » télécharge tous les enregistrements pour Excel, sans tenir compte des filtres. « Ré-analyser tout » relance l'analyse, sans re-transcrire, quand les listes de l'onglet Administration ont changé." },
    { tab: "dict", sel: "#dNew", title: "Ajouter un terme au dictionnaire",
      text: "Saisissez le terme correct et ses variantes erronées, par exemple « terre mort » pour Thermor. « Whisper » souffle le terme pendant la transcription ; « Correction » corrige aussi les écritures proches." },
    { tab: "dict", sel: "#dict table", title: "Modifier les termes",
      text: "Changez les variantes ou les cases directement dans le tableau : c'est enregistré aussitôt. Le bouton ✕ supprime le terme, après confirmation." },
    { tab: "dict", sel: "#dict details.test", title: "Tester une phrase",
      text: "Ouvrez cette zone pour vérifier ce que le dictionnaire corrige dans une phrase, sans toucher à vos enregistrements." },
    { tab: "dict", sel: "#recorrect", title: "Appliquer aux anciens enregistrements",
      text: "Vos changements servent aux prochains enregistrements. Ce bouton les applique aussi à toutes les transcriptions existantes, sans re-transcrire l'audio." },
    { tab: "admin", sel: "#admNew-category", title: "Ajouter une catégorie ou une sous-catégorie",
      text: "Laissez « Nouvelle catégorie », ou choisissez la catégorie à laquelle rattacher une sous-catégorie. La description est ce que l'analyse cherche dans l'appel : écrivez une phrase complète et précise. Sans elle, le nom est utilisé." },
    { tab: "admin", sel: "#admRows-category", title: "Modifier les catégories",
      text: "Changez un nom, une description ou un rattachement directement dans le tableau : c'est enregistré aussitôt. Décochez « Active » pour ne plus attribuer un élément, ou supprimez-le avec ✕." },
    { tab: "admin", sel: "#admNew-attitude, #admRows-attitude", title: "Gérer l'attitude et le comportement",
      text: "L'attitude est l'opinion du client sur la marque et les produits. Le comportement, dans la liste suivante, est ce qu'il achète ou n'achète plus. Les deux se gèrent comme les catégories. Un appel qui n'exprime rien de tel ne reçoit rien." },
    { tab: "admin", sel: "#admNewIntent, #admIntents", title: "Gérer les intentions",
      text: "Les intentions, c'est-à-dire les raisons de l'appel, se gèrent de la même façon. Après vos changements, « Ré-analyser tous les appels » les applique aux appels déjà traités." },
    { sel: "#helpBtn", title: "Revoir cette aide",
      text: "Cliquez sur « ? » à tout moment pour rouvrir ce guide." },
  ];
  const GAP = 44, EDGE = 12, PAD = 6; // arrow length, screen margin, space around the framed area

  const dlg = document.createElement("dialog");
  dlg.id = "help";
  dlg.setAttribute("aria-label", "Aide");
  dlg.innerHTML = `
    <div class="help-frame"></div>
    <svg class="help-arrow" viewBox="0 0 24 36" aria-hidden="true"><path d="M12 35V4M3 13l9-10 9 10"/></svg>
    <div class="help-pop">
      <button class="help-close" aria-label="Fermer l'aide">✕</button>
      <div class="help-view"><div class="help-track">${STEPS.map((s, n) =>
        `<section><small class="sub">Étape ${n + 1} sur ${STEPS.length}</small><h2>${esc(s.title)}</h2><p>${esc(s.text)}</p></section>`).join("")}</div></div>
      <div class="help-dots">${STEPS.map((s, n) => `<button data-n="${n}" aria-label="Étape ${n + 1} : ${esc(s.title)}"></button>`).join("")}</div>
      <div class="help-nav"><button class="secondary" data-prev>Précédent</button><button data-next>Suivant</button></div>
    </div>`;
  document.body.append(dlg);
  const el = (s) => dlg.querySelector(s);
  const frame = el(".help-frame"), arrow = el(".help-arrow"), pop = el(".help-pop"), track = el(".help-track");
  const slides = [...track.children], dots = [...el(".help-dots").children];
  let i = 0, before = null;

  const openTab = (name) => {
    const b = $(`.tab[data-tab="${name}"]`);
    if (!b.classList.contains("active")) b.click();
  };

  // Scrolls so that the framed area and the popup under it fit together on screen.
  function place() {
    if (!dlg.open) return;
    const rects = [...document.querySelectorAll(STEPS[i].sel)].map((e) => e.getBoundingClientRect()).filter((r) => r.width);
    if (!rects.length) return;
    const vw = dlg.clientWidth, vh = dlg.clientHeight, popH = pop.offsetHeight, popW = pop.offsetWidth;
    const docTop = Math.min(...rects.map((r) => r.top)) - PAD + scrollY;
    const left = Math.max(4, Math.min(...rects.map((r) => r.left)) - PAD);
    const right = Math.min(vw - 4, Math.max(...rects.map((r) => r.right)) + PAD);
    const full = Math.max(...rects.map((r) => r.bottom)) + PAD + scrollY - docTop;
    const height = Math.min(full, Math.max(48, vh - popH - GAP - 2 * EDGE)); // long tables: frame the first rows
    const wanted = Math.max(0, docTop - Math.max(EDGE, (vh - height - GAP - popH) / 2));

    // Near the end of the page, add just enough room to scroll
    document.body.style.paddingBottom = "";
    const missing = wanted + vh - document.documentElement.scrollHeight;
    if (missing > 0) document.body.style.paddingBottom = `${Math.ceil(missing)}px`;
    scrollTo(0, wanted);

    const top = docTop - scrollY, mid = (left + right) / 2;
    const popLeft = Math.max(EDGE, Math.min(vw - popW - EDGE, mid - popW / 2));
    const arrowX = Math.max(popLeft + 20, Math.min(popLeft + popW - 20, mid));
    Object.assign(frame.style, { left: `${left}px`, top: `${top}px`, width: `${right - left}px`, height: `${height}px` });
    arrow.style.transform = `translate(${arrowX - 12}px, ${top + height + 4}px)`;
    pop.style.transform = `translate(${popLeft}px, ${top + height + GAP}px)`;
  }

  function show(n) {
    i = Math.max(0, Math.min(STEPS.length - 1, n));
    if (STEPS[i].tab) openTab(STEPS[i].tab);
    track.style.transform = `translateX(${-100 * i}%)`;
    slides.forEach((s, k) => (s.inert = k !== i));
    dots.forEach((d, k) => (k === i ? d.setAttribute("aria-current", "step") : d.removeAttribute("aria-current")));
    el("[data-prev]").disabled = i === 0;
    el("[data-next]").textContent = i === STEPS.length - 1 ? "Terminer" : "Suivant";
    place();
  }
  const next = () => (i === STEPS.length - 1 ? close() : show(i + 1));

  $("#helpBtn").onclick = () => {
    before = { tab: $(".tab.active").dataset.tab, y: scrollY };
    document.documentElement.classList.add("help-open");
    dlg.showModal();
    show(0);
    el("[data-next]").focus();
  };
  // Puts the page back as it was. Runs at once on our buttons, or on the close event for Escape.
  function restore() {
    if (dlg.open || !before) return;
    document.documentElement.classList.remove("help-open");
    document.body.style.paddingBottom = "";
    openTab(before.tab);
    scrollTo(0, before.y);
    before = null;
  }
  const close = () => { dlg.close(); restore(); };
  dlg.addEventListener("close", restore);
  el(".help-close").onclick = close;
  el("[data-prev]").onclick = () => show(i - 1);
  el("[data-next]").onclick = next;
  el(".help-dots").onclick = (e) => { if (e.target.dataset.n) show(+e.target.dataset.n); };
  dlg.addEventListener("keydown", (e) => {
    if (e.key === "ArrowRight") show(i + 1);
    if (e.key === "ArrowLeft") show(i - 1);
  });
  let touchX = null;
  pop.addEventListener("touchstart", (e) => (touchX = e.touches[0].clientX), { passive: true });
  pop.addEventListener("touchend", (e) => {
    const dx = e.changedTouches[0].clientX - touchX;
    if (Math.abs(dx) > 50) show(i + (dx < 0 ? 1 : -1));
  });

  // The page refreshes itself: keep the frame on its target
  new ResizeObserver(place).observe($("main"));
  addEventListener("resize", place);
})();
