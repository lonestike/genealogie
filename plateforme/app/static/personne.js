// Fiche personne (console) : présentation de l'arbre, branches repliables et filtres de documents.
// Sans JavaScript, la vue compacte et tous les documents restent affichés.
document.querySelectorAll("[data-vue-arbre]").forEach(b => b.addEventListener("click", () => {
  document.querySelectorAll("[data-vue-arbre]").forEach(x => x.setAttribute("aria-pressed", String(x === b)));
  document.querySelectorAll("[data-vue-section]").forEach(p => { p.hidden = p.dataset.vueSection !== b.dataset.vueArbre; });
}));

const plan = document.querySelector(".c-plan");
if (plan) {
  plan.querySelectorAll("li").forEach(li => {
    const sous = li.querySelector(":scope > ul");
    if (!sous) return;
    const bouton = document.createElement("button");
    bouton.type = "button";
    bouton.className = "c-bascule";
    bouton.textContent = "−";
    bouton.setAttribute("aria-expanded", "true");
    bouton.setAttribute("aria-label", "Replier cette branche");
    bouton.addEventListener("click", () => {
      const ouvert = bouton.getAttribute("aria-expanded") === "true";
      bouton.setAttribute("aria-expanded", String(!ouvert));
      bouton.setAttribute("aria-label", ouvert ? "Déplier cette branche" : "Replier cette branche");
      bouton.textContent = ouvert ? "+" : "−";
      sous.hidden = ouvert;
    });
    li.prepend(bouton);
  });
  document.querySelectorAll("[data-action]").forEach(b => b.addEventListener("click", () => {
    const replier = b.dataset.action === "replier";
    plan.querySelectorAll(".c-bascule").forEach(x => {
      x.setAttribute("aria-expanded", String(!replier));
      x.setAttribute("aria-label", replier ? "Déplier cette branche" : "Replier cette branche");
      x.textContent = replier ? "+" : "−";
      x.closest("li").querySelector(":scope > ul").hidden = replier;
    });
  }));
}

document.querySelectorAll("[data-filtre]").forEach(b => b.addEventListener("click", () => {
  document.querySelectorAll("[data-filtre]").forEach(x => x.setAttribute("aria-pressed", String(x === b)));
  document.querySelectorAll("[data-controle]").forEach(tr => {
    tr.hidden = !(b.dataset.filtre === "tous" || tr.dataset.controle === b.dataset.filtre ||
      (b.dataset.filtre === "douteux" && tr.dataset.douteux === "1"));
  });
}));
